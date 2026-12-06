"""バッチ・セッション共通の隔離実行コア（Rust サーバ + Playwright async）。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Route,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

_SERVER_URL_RE = re.compile(r"EJS_SERVER_URL=(http://127\.0\.0\.1:\d+)")
_CSP_REFUSED_URL_RE = re.compile(
    r"Refused to\s+.+?\s+['\"]?([a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"]+)['\"]?\s+because\b.*Content Security Policy",
    re.IGNORECASE,
)


def extract_csp_blocked_url(console_text: str) -> str | None:
    """ブラウザコンソールの CSP 拒否メッセージからブロックされた URL を抽出する。"""
    m = _CSP_REFUSED_URL_RE.search(console_text)
    return m.group(1) if m else None


class SandboxInfraError(RuntimeError):
    """サーバ起動やブラウザ起動などインフラ層のエラー。"""


class SandboxCrashError(RuntimeError):
    """実行中のブラウザ・サーバのクラッシュ。"""


class SandboxCore:
    """1 Run / 1 Session が所有する隔離環境（Rust サーバ + ヘッドレスブラウザ）。"""

    def __init__(
        self,
        run_dir: Path,
        artifacts_dir: Path,
        server_bin: Path,
        jupyterlite_dir: Path,
        browser_name: str = "webkit",
    ) -> None:
        self.run_dir = run_dir
        self.data_dir = run_dir / "data"
        self.notebooks_dir = self.data_dir / "notebooks"
        self.artifacts_dir = artifacts_dir
        self.server_log_path = run_dir / "server.log"
        self.server_bin = server_bin
        self.jupyterlite_dir = jupyterlite_dir
        self.browser_name = browser_name

        self.server_url: str | None = None
        self._server_proc: asyncio.subprocess.Process | None = None
        self._log_task: asyncio.Task[None] | None = None
        self._log_file: Any = None

        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

        self.blocked_requests: list[dict[str, str]] = []
        self._blocked_urls: set[str] = set()
        self.page_errors: list[str] = []

    def record_blocked_request(self, url: str, resource_type: str, source: str) -> None:
        """遮断されたリクエストを URL 重複なしで記録する。"""
        if url in self._blocked_urls:
            return
        self._blocked_urls.add(url)
        self.blocked_requests.append(
            {
                "url": url,
                "resource_type": resource_type,
                "source": source,
            }
        )

    def prepare_dirs(self) -> None:
        """作業ディレクトリを作成する。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.notebooks_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    async def start_server(self, timeout_sec: float = 30.0) -> str:
        """EJS_SERVER_ONLY=1 と EJS_AGENT_BRIDGE=1 で Rust サーバを起動し、EJS_SERVER_URL を取得する。"""
        env = os.environ.copy()
        env["EJS_SERVER_ONLY"] = "1"
        env["EJS_AGENT_BRIDGE"] = "1"
        env["EJS_DATA_DIR"] = str(self.data_dir)
        env["EJS_NO_SEED"] = "1"
        env["EJS_JUPYTERLITE_DIR"] = str(self.jupyterlite_dir)

        self._log_file = self.server_log_path.open("w", encoding="utf-8")
        self._server_proc = await asyncio.create_subprocess_exec(
            str(self.server_bin),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )

        url_future: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        async def _pump_logs() -> None:
            assert self._server_proc is not None and self._server_proc.stdout is not None
            while True:
                line_bytes = await self._server_proc.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace")
                if self._log_file is not None and not self._log_file.closed:
                    self._log_file.write(line)
                    self._log_file.flush()
                if not url_future.done():
                    m = _SERVER_URL_RE.search(line)
                    if m:
                        url_future.set_result(m.group(1))
            if not url_future.done():
                url_future.set_exception(
                    SandboxInfraError("Rust server exited before emitting EJS_SERVER_URL")
                )

        self._log_task = asyncio.create_task(_pump_logs())
        try:
            self.server_url = await asyncio.wait_for(url_future, timeout=timeout_sec)
        except asyncio.TimeoutError as exc:
            raise SandboxInfraError(
                f"Timed out waiting for Rust server URL after {timeout_sec}s"
            ) from exc
        return self.server_url

    def _is_allowed_url(self, url: str) -> bool:
        """許可リスト（ローカルサーバ・blob:・data:・about:blank）を判定する。"""
        if url == "about:blank" or url.startswith("blob:") or url.startswith("data:"):
            return True
        if self.server_url is None:
            return False
        parsed_srv = urlparse(self.server_url)
        parsed_req = urlparse(url)
        return (
            parsed_req.scheme == parsed_srv.scheme
            and parsed_req.hostname == parsed_srv.hostname
            and parsed_req.port == parsed_srv.port
        )

    async def start_browser(self, timeout_sec: float = 60.0) -> None:
        """Playwright ブラウザを起動し、URL 遮断ルートを設定してブリッジを待機する。"""
        if self.server_url is None:
            raise SandboxInfraError("Server must be started before browser")

        self._playwright = await async_playwright().start()
        launcher = (
            self._playwright.chromium
            if self.browser_name == "chromium"
            else self._playwright.webkit
        )
        self._browser = await launcher.launch(headless=True)
        self._context = await self._browser.new_context()

        async def _route_handler(route: Route) -> None:
            req_url = route.request.url
            if self._is_allowed_url(req_url):
                await route.continue_()
            else:
                self.record_blocked_request(req_url, route.request.resource_type, "route")
                await route.abort()

        await self._context.route("**/*", _route_handler)

        self._page = await self._context.new_page()
        self._page.on("popup", lambda popup: asyncio.create_task(popup.close()))
        self._page.on("pageerror", lambda exc: self.page_errors.append(str(exc)))

        def _on_console(msg: Any) -> None:
            if getattr(msg, "type", None) != "error":
                return
            blocked_url = extract_csp_blocked_url(getattr(msg, "text", "") or "")
            if blocked_url:
                self.record_blocked_request(blocked_url, "csp", "csp")

        self._page.on("console", _on_console)

        target_url = f"{self.server_url}/lab/index.html"
        await self._page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_sec * 1000)
        try:
            await self._page.wait_for_function(
                "() => Boolean(window.__JBOX_AGENT_BRIDGE__)",
                timeout=timeout_sec * 1000,
            )
        except PlaywrightTimeoutError:
            await self._page.reload(wait_until="domcontentloaded", timeout=timeout_sec * 1000)
            await self._page.wait_for_function(
                "() => Boolean(window.__JBOX_AGENT_BRIDGE__)",
                timeout=timeout_sec * 1000,
            )

    async def call_bridge(self, method: str, *args: Any, timeout_sec: float | None = None) -> Any:
        """window.__JBOX_AGENT_BRIDGE__[method](*args) を呼び出す。"""
        if self._page is None or self._page.is_closed():
            raise SandboxCrashError("Browser page is closed")

        coro = self._page.evaluate(
            """async ([m, a]) => {
                const b = window.__JBOX_AGENT_BRIDGE__;
                if (!b || typeof b[m] !== 'function') {
                    return { error: { ename: 'BridgeError', evalue: `Unknown bridge method: ${m}` } };
                }
                return await b[m](...a);
            }""",
            [method, list(args)],
        )
        try:
            if timeout_sec is not None:
                return await asyncio.wait_for(coro, timeout=timeout_sec)
            return await coro
        except asyncio.TimeoutError:
            raise
        except Exception as exc:
            if self._page.is_closed() or not self.is_server_alive():
                raise SandboxCrashError(f"Sandbox crashed during {method}: {exc}") from exc
            raise SandboxCrashError(f"Bridge call {method} failed: {exc}") from exc

    def is_server_alive(self) -> bool:
        """Rust サーバプロセスが生存しているかを返す。"""
        return self._server_proc is not None and self._server_proc.returncode is None

    async def check_memfs_warnings(self) -> list[str]:
        """Pyodide MEMFS 上でサブディレクトリや 20MB 超など同期漏れの可能性があるファイルを検出する。"""
        code = """
import os, json
warnings = []
for root, dirs, files in os.walk("."):
    rel_root = os.path.relpath(root, ".")
    for fn in files:
        if fn.startswith(".") or fn.endswith(".ipynb"):
            continue
        p = os.path.join(root, fn)
        try:
            sz = os.path.getsize(p)
        except Exception:
            continue
        if rel_root != ".":
            warnings.append(f"MEMFS file in subdirectory not synced by flat preload sync: {os.path.join(rel_root, fn)}")
        elif sz > 20 * 1024 * 1024:
            warnings.append(f"MEMFS file exceeds 20MB sync limit: {fn} ({sz} bytes)")
print(json.dumps(warnings))
"""
        try:
            res = await self.call_bridge("exec", code, timeout_sec=15.0)
            if isinstance(res, dict) and res.get("status") == "ok":
                for out in res.get("outputs") or []:
                    if out.get("output_type") == "stream" and out.get("name") == "stdout":
                        txt = out.get("text", "")
                        if isinstance(txt, list):
                            txt = "".join(txt)
                        parsed = json.loads(txt.strip() or "[]")
                        if isinstance(parsed, list):
                            return [str(x) for x in parsed]
        except Exception:
            pass
        return []

    async def shutdown(self) -> None:
        """ブラウザと Rust サーバを確実に終了する（タイムアウト時は SIGKILL）。"""
        if self._context is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._context.close(), timeout=3.0)
            self._context = None
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._browser.close(), timeout=3.0)
            self._browser = None
        if self._playwright is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._playwright.stop(), timeout=3.0)
            self._playwright = None
        self._page = None

        if self._server_proc is not None:
            if self._server_proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._server_proc.terminate()
                try:
                    await asyncio.wait_for(self._server_proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(os.getpgid(self._server_proc.pid), signal.SIGKILL)
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(self._server_proc.wait(), timeout=2.0)
            self._server_proc = None

        if self._log_task is not None:
            self._log_task.cancel()
            with contextlib.suppress(BaseException):
                await self._log_task
            self._log_task = None

        if self._log_file is not None:
            with contextlib.suppress(Exception):
                self._log_file.close()
            self._log_file = None

    def policy_audit(self) -> dict[str, Any]:
        """URL 遮断監査情報を返す。"""
        return {
            "strict_enforced": True,
            "blocked_requests_count": len(self.blocked_requests),
            "blocked_requests": list(self.blocked_requests),
        }


def read_jupyterlite_environment(jupyterlite_dir: Path | None) -> dict[str, Any]:
    """jupyter-lite.json からプリロード設定を読み取る。"""
    pyodide_pkgs = ["matplotlib", "pandas", "numpy"]
    piplite_pkgs = ["japanize-noto-sans-jp", "openpyxl"]
    pyodide_version = "314.0.5"

    if jupyterlite_dir is not None:
        jl_json = jupyterlite_dir / "jupyter-lite.json"
        if jl_json.is_file():
            try:
                data = json.loads(jl_json.read_text(encoding="utf-8"))
                cfg = data.get("jupyter-config-data") or data
                settings = cfg.get("litePluginSettings") or {}
                k_settings = settings.get("@jupyterlite/pyodide-kernel-extension:kernel") or {}
                load_opts = k_settings.get("loadPyodideOptions") or {}
                if isinstance(load_opts.get("packages"), list):
                    pyodide_pkgs = list(load_opts["packages"])
                if isinstance(k_settings.get("piplitePreloadPackages"), list):
                    piplite_pkgs = list(k_settings["piplitePreloadPackages"])
            except Exception:
                pass

    return {
        "pyodide_version": pyodide_version,
        "preloaded_pyodide_packages": pyodide_pkgs,
        "preloaded_piplite_packages": piplite_pkgs,
    }


def make_run_id(prefix: str = "run") -> str:
    """一意な Run / Session ID を生成する。"""
    ts = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    rand = os.urandom(3).hex()
    return f"{prefix}_{ts}_{rand}"
