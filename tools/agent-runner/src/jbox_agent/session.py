"""UDS + NDJSON によるセッション保持デーモンとクライアント操作（決定 #9）。"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import (
    RUN_INLINE_STREAM_LIMIT_BYTES,
    resolve_jupyterlite_dir,
    resolve_runs_root,
    resolve_server_bin,
    resolve_socket_dir,
)
from .outputs import build_cell_result
from .sandbox import SandboxCore, make_run_id
from .staging import (
    finalize_workspace_files,
    snapshot_directory,
    stage_inputs,
    validate_notebook_file,
)

DEFAULT_CELL_TIMEOUT_SEC = 60.0
BRIDGE_CELL_META_TIMEOUT_SEC = 15.0
BRIDGE_SYNC_TIMEOUT_SEC = 30.0
HUNG_FINALIZE_SAVE_TIMEOUT_SEC = 5.0

_KERNEL_HUNG_ERROR = (
    "Session kernel is hung after cell timeout; close this session and start a new one"
)


def _validate_positive_timeout(value: float, name: str = "cell_timeout") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0.0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    return fval


def _client_timeout_for_method(method: str, meta: dict[str, Any]) -> float:
    """RPC メソッドと session.json メタから UDS クライアント側タイムアウトを算出する。"""
    raw_ct = meta.get("cell_timeout", DEFAULT_CELL_TIMEOUT_SEC)
    try:
        cell_timeout = _validate_positive_timeout(raw_ct, "cell_timeout")
    except ValueError:
        cell_timeout = DEFAULT_CELL_TIMEOUT_SEC

    raw_at = meta.get("absolute_ttl", 3600.0)
    try:
        absolute_ttl = _validate_positive_timeout(raw_at, "absolute_ttl")
    except ValueError:
        absolute_ttl = 3600.0

    if method in {"run_cell", "exec"}:
        return max(60.0, cell_timeout + 30.0)
    if method == "run_all":
        return max(cell_timeout + 30.0, min(absolute_ttl + 30.0, max(300.0, cell_timeout * 10.0 + 30.0)))
    if method in {"save", "close"}:
        return 90.0
    if method in {"get_cells", "set_cell"}:
        return 30.0
    if method == "status":
        return 10.0
    return 30.0


def _build_timeout_cell_result(
    idx: int,
    cid: str,
    ctype: str,
    timeout_sec: float,
    dur_ms: int,
    artifacts_dir: Path,
    budget: int,
) -> tuple[dict[str, Any], int]:
    """セルタイムアウト時の構造化セル結果を生成する。"""
    error_message = f"Cell {idx} ({cid}) timed out after {timeout_sec}s"
    timeout_raw = {
        "outputs": [],
        "status": "error",
        "error": {
            "ename": "CellTimeoutError",
            "evalue": error_message,
            "traceback": [],
        },
    }
    cell_res, new_budget = build_cell_result(
        idx,
        cid,
        ctype,
        timeout_raw,
        dur_ms,
        artifacts_dir,
        budget,
    )
    cell_res["status"] = "timeout"
    return cell_res, new_budget


def _session_dir(session_id: str) -> Path:
    return resolve_runs_root() / session_id


def _session_meta_path(session_id: str) -> Path:
    return _session_dir(session_id) / "session.json"


def _load_session_meta(session_id: str) -> dict[str, Any]:
    meta_path = _session_meta_path(session_id)
    if not meta_path.is_file():
        raise FileNotFoundError(f"Session '{session_id}' not found")
    return json.loads(meta_path.read_text(encoding="utf-8"))


async def _send_uds_request(
    socket_path: str,
    method: str,
    params: dict[str, Any] | None = None,
    timeout_sec: float = 120.0,
) -> dict[str, Any]:
    """UDS 経由で NDJSON リクエストを 1 件送信し、応答を返す。"""
    req_id = os.urandom(4).hex()
    payload = json.dumps({"id": req_id, "method": method, "params": params or {}}, ensure_ascii=False) + "\n"

    reader, writer = await asyncio.wait_for(
        asyncio.open_unix_connection(socket_path), timeout=min(5.0, timeout_sec)
    )
    try:
        writer.write(payload.encode("utf-8"))
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=timeout_sec)
        if not line:
            raise ConnectionError("Session daemon closed connection without response")
        return json.loads(line.decode("utf-8"))
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


class SessionDaemon:
    """1 セッション = 1 専用デーモン（UDS NDJSON サーバ）。"""

    def __init__(
        self,
        session_id: str,
        notebook_path: Path,
        input_files: list[Path],
        browser_name: str,
        idle_ttl: float,
        absolute_ttl: float,
        socket_path: Path,
        cell_timeout: float = DEFAULT_CELL_TIMEOUT_SEC,
    ) -> None:
        self.session_id = session_id
        self.notebook_path = notebook_path
        self.input_files = input_files
        self.browser_name = browser_name
        self.idle_ttl = idle_ttl
        self.absolute_ttl = absolute_ttl
        self.socket_path = socket_path
        self.cell_timeout = _validate_positive_timeout(cell_timeout, "cell_timeout")

        self.run_dir = _session_dir(session_id)
        self.artifacts_dir = self.run_dir / "artifacts"
        self.started_monotonic = time.monotonic()
        self.last_activity = self.started_monotonic
        self.lock = asyncio.Lock()
        self.stop_event = asyncio.Event()
        self.closed = False
        self.kernel_hung = False
        self.hung_reason: str | None = None

        self.core: SandboxCore | None = None
        self.staged_nb_rel: str = ""
        self.staging_warnings: list[str] = []
        self.before_snap: dict[str, dict[str, Any]] = {}
        self.exec_counter = 0

    async def start(self) -> None:
        """隔離環境を起動し、UDS サーバの待ち受けを開始する。"""
        server_bin = resolve_server_bin()
        jl_dir = resolve_jupyterlite_dir()
        if server_bin is None or jl_dir is None:
            raise RuntimeError("Server binary or JupyterLite directory not found")

        self.core = SandboxCore(
            run_dir=self.run_dir,
            artifacts_dir=self.artifacts_dir,
            server_bin=server_bin,
            jupyterlite_dir=jl_dir,
            browser_name=self.browser_name,
        )
        self.core.prepare_dirs()
        self.staged_nb_rel, self.staging_warnings = stage_inputs(
            self.notebook_path, self.input_files, self.core.notebooks_dir
        )
        self.before_snap = snapshot_directory(self.core.notebooks_dir)

        await self.core.start_server()
        await self.core.start_browser()
        open_res = await self.core.call_bridge("openNotebook", self.staged_nb_rel, timeout_sec=120.0)
        if isinstance(open_res, dict) and "error" in open_res:
            raise RuntimeError(open_res["error"].get("evalue", "openNotebook failed"))

        if self.socket_path.exists():
            self.socket_path.unlink()

        server = await asyncio.start_unix_server(self._handle_client, path=str(self.socket_path))
        os.chmod(self.socket_path, 0o600)

        meta = {
            "session_id": self.session_id,
            "pid": os.getpid(),
            "socket": str(self.socket_path),
            "notebook": str(self.notebook_path),
            "artifacts_dir": str(self.artifacts_dir),
            "browser": self.browser_name,
            "idle_ttl": self.idle_ttl,
            "absolute_ttl": self.absolute_ttl,
            "cell_timeout": self.cell_timeout,
            "created_at": time.time(),
        }
        _session_meta_path(self.session_id).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        watchdog_task = asyncio.create_task(self._ttl_watchdog())
        try:
            await self.stop_event.wait()
        finally:
            watchdog_task.cancel()
            server.close()
            await server.wait_closed()
            await self._cleanup()

    async def _ttl_watchdog(self) -> None:
        """アイドル TTL・絶対 TTL を監視し、超過時に自動終了する。"""
        while not self.stop_event.is_set():
            await asyncio.sleep(1.0)
            now = time.monotonic()
            if (now - self.last_activity) >= self.idle_ttl or (
                now - self.started_monotonic
            ) >= self.absolute_ttl:
                await self._finalize_and_stop(publish_to=None, reason="ttl_expired")
                break

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            line = await reader.readline()
            if not line:
                return
            req = json.loads(line.decode("utf-8"))
            req_id = req.get("id")
            method = req.get("method", "")
            params = req.get("params") or {}

            if method == "status":
                touch_activity = bool(params.get("touch_activity", True))
                resp = self._build_status_response(touch_activity=touch_activity)
            else:
                async with self.lock:
                    self.last_activity = time.monotonic()
                    resp = await self._dispatch(method, params)

            out = {"id": req_id, **resp}
            writer.write((json.dumps(out, ensure_ascii=False) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            err_out = {"id": None, "ok": False, "error": str(exc)}
            with contextlib.suppress(Exception):
                writer.write((json.dumps(err_out, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _build_status_response(self, touch_activity: bool = True) -> dict[str, Any]:
        now = time.monotonic()
        if touch_activity:
            self.last_activity = now
        return {
            "ok": True,
            "result": {
                "session_id": self.session_id,
                "pid": os.getpid(),
                "socket": str(self.socket_path),
                "artifacts_dir": str(self.artifacts_dir),
                "idle_elapsed_sec": round(now - self.last_activity, 2),
                "total_elapsed_sec": round(now - self.started_monotonic, 2),
                "server_alive": bool(self.core and self.core.is_server_alive()),
                "cell_timeout": self.cell_timeout,
                "kernel_hung": self.kernel_hung,
                "hung_reason": self.hung_reason,
            },
        }

    async def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "status":
            return self._build_status_response(
                touch_activity=bool(params.get("touch_activity", True))
            )

        assert self.core is not None

        if method == "close":
            pub = params.get("publish_to")
            pub_path = Path(pub) if pub else None
            summary = await self._finalize_and_stop(publish_to=pub_path, reason="closed")
            return {"ok": True, "result": summary}

        if self.kernel_hung and method in {
            "get_cells",
            "set_cell",
            "run_cell",
            "exec",
            "run_all",
            "save",
        }:
            return {"ok": False, "error": _KERNEL_HUNG_ERROR}

        if method == "get_cells":
            try:
                res = await self.core.call_bridge("getCells", timeout_sec=BRIDGE_CELL_META_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                return {"ok": False, "error": f"getCells timed out after {BRIDGE_CELL_META_TIMEOUT_SEC}s"}
            return {"ok": True, "result": res}

        if method == "set_cell":
            try:
                res = await self.core.call_bridge(
                    "setCell",
                    params["index"],
                    params["source"],
                    timeout_sec=BRIDGE_CELL_META_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                return {"ok": False, "error": f"setCell timed out after {BRIDGE_CELL_META_TIMEOUT_SEC}s"}
            return {"ok": True, "result": res}

        if method == "run_cell":
            idx = int(params["index"])
            t0 = time.monotonic()
            try:
                cells = await self.core.call_bridge("getCells", timeout_sec=BRIDGE_CELL_META_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                return {"ok": False, "error": f"getCells timed out after {BRIDGE_CELL_META_TIMEOUT_SEC}s"}
            cell_meta = next((c for c in cells if c.get("index") == idx), {}) if isinstance(cells, list) else {}
            cid = cell_meta.get("id", f"cell-{idx}")
            ctype = cell_meta.get("type", "code")
            try:
                raw = await self.core.call_bridge(
                    "runCell",
                    idx,
                    {"stopOnError": params.get("stop_on_error", True)},
                    timeout_sec=self.cell_timeout,
                )
            except asyncio.TimeoutError:
                dur = int((time.monotonic() - t0) * 1000)
                self.kernel_hung = True
                self.hung_reason = f"run_cell index={idx} timed out after {self.cell_timeout}s"
                cell_res, _ = _build_timeout_cell_result(
                    idx,
                    cid,
                    ctype,
                    self.cell_timeout,
                    dur,
                    self.artifacts_dir,
                    RUN_INLINE_STREAM_LIMIT_BYTES,
                )
                return {"ok": True, "result": cell_res}
            dur = int((time.monotonic() - t0) * 1000)
            if isinstance(raw, dict) and "error" in raw and "status" not in raw:
                return {"ok": False, "result": raw}
            cell_res, _ = build_cell_result(
                idx,
                cid,
                ctype,
                raw,
                dur,
                self.artifacts_dir,
                RUN_INLINE_STREAM_LIMIT_BYTES,
            )
            return {"ok": True, "result": cell_res}

        if method == "exec":
            self.exec_counter += 1
            exec_idx = 9000 + self.exec_counter
            exec_cid = f"exec-{self.exec_counter}"
            t0 = time.monotonic()
            try:
                raw = await self.core.call_bridge(
                    "exec",
                    params["code"],
                    timeout_sec=self.cell_timeout,
                )
            except asyncio.TimeoutError:
                dur = int((time.monotonic() - t0) * 1000)
                self.kernel_hung = True
                self.hung_reason = f"exec id={exec_cid} timed out after {self.cell_timeout}s"
                cell_res, _ = _build_timeout_cell_result(
                    exec_idx,
                    exec_cid,
                    "code",
                    self.cell_timeout,
                    dur,
                    self.artifacts_dir,
                    RUN_INLINE_STREAM_LIMIT_BYTES,
                )
                return {"ok": True, "result": cell_res}
            dur = int((time.monotonic() - t0) * 1000)
            if isinstance(raw, dict) and "error" in raw and "status" not in raw:
                return {"ok": False, "result": raw}
            cell_res, _ = build_cell_result(
                exec_idx,
                exec_cid,
                "code",
                raw,
                dur,
                self.artifacts_dir,
                RUN_INLINE_STREAM_LIMIT_BYTES,
            )
            return {"ok": True, "result": cell_res}

        if method == "run_all":
            try:
                cells = await self.core.call_bridge("getCells", timeout_sec=BRIDGE_CELL_META_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                return {"ok": False, "error": f"getCells timed out after {BRIDGE_CELL_META_TIMEOUT_SEC}s"}
            if not isinstance(cells, list):
                return {"ok": False, "result": cells}
            stop_on_error = params.get("stop_on_error", True)
            budget = RUN_INLINE_STREAM_LIMIT_BYTES
            results = []
            for c in cells:
                if c.get("type") != "code":
                    continue
                idx = c["index"]
                cid = c.get("id", f"cell-{idx}")
                t0 = time.monotonic()
                try:
                    raw = await self.core.call_bridge(
                        "runCell",
                        idx,
                        {"stopOnError": stop_on_error},
                        timeout_sec=self.cell_timeout,
                    )
                except asyncio.TimeoutError:
                    dur = int((time.monotonic() - t0) * 1000)
                    self.kernel_hung = True
                    self.hung_reason = f"run_all index={idx} timed out after {self.cell_timeout}s"
                    cell_res, budget = _build_timeout_cell_result(
                        idx,
                        cid,
                        "code",
                        self.cell_timeout,
                        dur,
                        self.artifacts_dir,
                        budget,
                    )
                    results.append(cell_res)
                    break
                dur = int((time.monotonic() - t0) * 1000)
                cell_res, budget = build_cell_result(
                    idx, cid, "code", raw, dur, self.artifacts_dir, budget
                )
                results.append(cell_res)
                if cell_res["status"] == "error" and stop_on_error:
                    break
            return {"ok": True, "result": results}

        if method == "save":
            try:
                sync_res = await self.core.call_bridge("syncNow", timeout_sec=BRIDGE_SYNC_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                self.kernel_hung = True
                self.hung_reason = f"syncNow timed out after {BRIDGE_SYNC_TIMEOUT_SEC}s"
                return {"ok": False, "error": self.hung_reason}
            try:
                save_res = await self.core.call_bridge("save", timeout_sec=BRIDGE_SYNC_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                return {"ok": False, "error": f"save timed out after {BRIDGE_SYNC_TIMEOUT_SEC}s"}
            return {"ok": True, "result": {"sync": sync_res, "save": save_res}}

        return {"ok": False, "error": f"Unknown method: {method}"}

    async def _finalize_and_stop(self, publish_to: Path | None, reason: str) -> dict[str, Any]:
        """syncNow + save + artifacts 確定 + session_result.json 出力を行い停止する。"""
        if self.closed:
            return {"session_id": self.session_id, "status": reason}
        self.closed = True
        assert self.core is not None

        try:
            warnings: list[str] = list(self.staging_warnings)
            if self.kernel_hung:
                warnings.append(
                    f"Skipped memfs check and syncNow because kernel is hung ({self.hung_reason or 'cell timeout'})"
                )
                try:
                    await self.core.call_bridge("save", timeout_sec=HUNG_FINALIZE_SAVE_TIMEOUT_SEC)
                except Exception as exc:
                    warnings.append(f"save after kernel hang skipped/failed: {type(exc).__name__}: {exc}")
            else:
                with contextlib.suppress(Exception):
                    warnings.extend(await self.core.check_memfs_warnings())
                with contextlib.suppress(Exception):
                    await self.core.call_bridge("syncNow", timeout_sec=BRIDGE_SYNC_TIMEOUT_SEC)
                with contextlib.suppress(Exception):
                    await self.core.call_bridge("save", timeout_sec=BRIDGE_SYNC_TIMEOUT_SEC)

            fin = finalize_workspace_files(
                notebooks_dir=self.core.notebooks_dir,
                staged_nb_rel=self.staged_nb_rel,
                notebook_name=self.notebook_path.name,
                before_snap=self.before_snap,
                artifacts_dir=self.artifacts_dir,
                run_or_session_id=self.session_id,
                publish_to=publish_to,
                allow_publish=True,
            )
            warnings.extend(fin["warnings"])

            summary = {
                "session_id": self.session_id,
                "status": reason,
                "artifacts_dir": str(self.artifacts_dir),
                "executed_path": fin["executed_path"],
                "executed_sha256": fin["executed_sha256"],
                "artifacts": fin["artifacts"],
                "published_paths": fin["published_paths"],
                "warnings": warnings,
                "policy_audit": self.core.policy_audit(),
            }
            (self.artifacts_dir / "session_result.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            return summary
        finally:
            self.stop_event.set()

    async def _cleanup(self) -> None:
        if self.core is not None:
            await self.core.shutdown()
        if self.socket_path.exists():
            with contextlib.suppress(OSError):
                self.socket_path.unlink()


async def start_session_client(
    notebook_path: Path,
    input_files: list[Path],
    browser_name: str,
    idle_ttl: float,
    absolute_ttl: float,
    cell_timeout: float = DEFAULT_CELL_TIMEOUT_SEC,
) -> dict[str, Any]:
    """セッションデーモンをデタッチ起動し、ソケット応答可能になるまで待機する。"""
    cell_timeout = _validate_positive_timeout(cell_timeout, "cell_timeout")
    if not notebook_path.is_file():
        raise FileNotFoundError(f"Input notebook not found: {notebook_path}")
    validate_notebook_file(notebook_path)
    session_id = make_run_id("sess")
    sdir = _session_dir(session_id)
    sdir.mkdir(parents=True, exist_ok=True)
    sock_path = resolve_socket_dir() / f"{session_id}.sock"
    daemon_log = sdir / "daemon.log"

    cmd = [
        sys.executable,
        "-m",
        "jbox_agent.session",
        "--session-id",
        session_id,
        "--notebook",
        str(notebook_path.resolve()),
        "--browser",
        browser_name,
        "--idle-ttl",
        str(idle_ttl),
        "--absolute-ttl",
        str(absolute_ttl),
        "--cell-timeout",
        str(cell_timeout),
        "--socket",
        str(sock_path),
    ]
    for f in input_files:
        cmd.extend(["--input-file", str(f.resolve())])

    log_f = daemon_log.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log_f.close()

    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err_tail = daemon_log.read_text(encoding="utf-8", errors="replace")[-1000:]
            raise RuntimeError(f"Session daemon exited prematurely ({proc.returncode}): {err_tail}")
        if sock_path.exists():
            try:
                resp = await _send_uds_request(str(sock_path), "status", timeout_sec=5.0)
                if resp.get("ok"):
                    return {
                        "session_id": session_id,
                        "socket": str(sock_path),
                        "artifacts_dir": str(sdir / "artifacts"),
                    }
            except Exception:
                pass
        await asyncio.sleep(0.3)

    raise TimeoutError("Timed out waiting for session daemon to become ready")


async def call_session_method(
    session_id: str,
    method: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """既存セッションデーモンへ RPC を送信し、result を返す。"""
    meta = _load_session_meta(session_id)
    timeout_sec = _client_timeout_for_method(method, meta)
    resp = await _send_uds_request(meta["socket"], method, params, timeout_sec=timeout_sec)
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error") or resp.get("result") or "Session call failed")
    return resp.get("result")


async def list_sessions() -> list[dict[str, Any]]:
    """session.json を走査し、応答可能な生存セッションのみ返す。"""
    runs_root = resolve_runs_root()
    if not runs_root.is_dir():
        return []
    alive: list[dict[str, Any]] = []
    for meta_file in sorted(runs_root.glob("*/session.json")):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            resp = await _send_uds_request(
                meta["socket"],
                "status",
                params={"touch_activity": False},
                timeout_sec=2.0,
            )
            if resp.get("ok"):
                alive.append({**meta, "live_status": resp["result"]})
        except Exception:
            continue
    return alive


async def gc_sessions(max_age_hours: float = 24.0) -> dict[str, Any]:
    """応答しないセッション残骸・死亡ジョブと古い run/session ディレクトリを回収する。"""
    from .jobs import ACTIVE_JOB_STATUSES, gc_jobs

    runs_root = resolve_runs_root()
    cleaned_sessions: list[str] = []
    cleaned_jobs: list[str] = []
    cleaned_dirs: list[str] = []
    if not runs_root.is_dir():
        return {
            "cleaned_sessions": cleaned_sessions,
            "cleaned_jobs": cleaned_jobs,
            "cleaned_dirs": cleaned_dirs,
        }

    for meta_file in sorted(runs_root.glob("*/session.json")):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        is_alive = False
        for attempt in range(2):
            try:
                resp = await _send_uds_request(
                    meta["socket"],
                    "status",
                    params={"touch_activity": False},
                    timeout_sec=2.0,
                )
                is_alive = bool(resp.get("ok"))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                is_alive = False
                break
            except asyncio.TimeoutError:
                is_alive = False
                if attempt == 0:
                    continue
                break
            except Exception:
                is_alive = False
                break

        if not is_alive:
            pid = meta.get("pid")
            if isinstance(pid, int) and pid > 0:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
            sock = Path(meta.get("socket", ""))
            if sock.exists():
                with contextlib.suppress(OSError):
                    sock.unlink()
            with contextlib.suppress(OSError):
                meta_file.unlink()
            cleaned_sessions.append(meta.get("session_id", meta_file.parent.name))

    job_gc = gc_jobs(max_age_hours=max_age_hours, runs_root=runs_root)
    cleaned_jobs.extend(job_gc["cleaned_jobs"])
    cleaned_dirs.extend(job_gc["cleaned_dirs"])

    cutoff = time.time() - max_age_hours * 3600.0
    for entry in sorted(runs_root.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name.startswith("."):
            continue
        if (entry / "session.json").is_file():
            continue
        job_file = entry / "job.json"
        if job_file.is_file():
            try:
                job_data = json.loads(job_file.read_text(encoding="utf-8"))
                if job_data.get("status") in ACTIVE_JOB_STATUSES:
                    continue
            except Exception:
                continue
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                cleaned_dirs.append(entry.name)
        except OSError:
            continue

    return {
        "cleaned_sessions": cleaned_sessions,
        "cleaned_jobs": cleaned_jobs,
        "cleaned_dirs": cleaned_dirs,
    }


def _daemon_main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--notebook", required=True)
    parser.add_argument("--input-file", action="append", default=[])
    parser.add_argument("--browser", default="webkit")
    parser.add_argument("--idle-ttl", type=float, default=900.0)
    parser.add_argument("--absolute-ttl", type=float, default=3600.0)
    parser.add_argument("--cell-timeout", type=float, default=DEFAULT_CELL_TIMEOUT_SEC)
    parser.add_argument("--socket", required=True)
    args = parser.parse_args()

    daemon = SessionDaemon(
        session_id=args.session_id,
        notebook_path=Path(args.notebook),
        input_files=[Path(p) for p in args.input_file],
        browser_name=args.browser,
        idle_ttl=args.idle_ttl,
        absolute_ttl=args.absolute_ttl,
        socket_path=Path(args.socket),
        cell_timeout=args.cell_timeout,
    )
    asyncio.run(daemon.start())


if __name__ == "__main__":
    _daemon_main()
