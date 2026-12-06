"""パス解決・定数・終了コード定義。"""

from __future__ import annotations

import math
import os
import shutil
from pathlib import Path

# 終了コード定義（argparse の引数エラー 2 との衝突を回避）
EXIT_SUCCEEDED = 0
EXIT_CELL_ERROR = 10
EXIT_TIMEOUT = 11
EXIT_CRASH = 12
EXIT_INFRA_ERROR = 13
EXIT_CANCELLED = 14

STATUS_TO_EXIT_CODE: dict[str, int] = {
    "succeeded": EXIT_SUCCEEDED,
    "cell_error": EXIT_CELL_ERROR,
    "timeout": EXIT_TIMEOUT,
    "crash": EXIT_CRASH,
    "infra_error": EXIT_INFRA_ERROR,
    "cancelled": EXIT_CANCELLED,
}

# Phase 2 キュー / ワーカー / MCP / 成果物定数
DEFAULT_WORKERS = 1
MAX_QUEUE_SIZE = 64
JOB_POLL_INTERVAL_SEC = 0.5
WORKER_SPAWN_GRACE_SEC = 5.0
AUTO_GC_INTERVAL_SEC = 3600.0
DEFAULT_GC_MAX_AGE_HOURS = 24.0

MCP_RUN_MAX_WAIT_SEC = 60.0
MCP_STATUS_MAX_WAIT_SEC = 30.0

TEXT_ARTIFACT_MAX_BYTES = 128 * 1024  # 128 KiB
IMAGE_ARTIFACT_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB
BINARY_BASE64_MAX_BYTES = 512 * 1024  # 512 KiB

# 第1層（カーネル側）既定上限
KERNEL_STDOUT_LIMIT_BYTES = 512 * 1024  # 512 KiB
KERNEL_STDERR_LIMIT_BYTES = 256 * 1024  # 256 KiB

# 第2層（.ipynb 永続化）上限
NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES = 5 * 1024 * 1024  # 5 MiB
NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES = 20 * 1024 * 1024  # 20 MiB

# 第3層（API JSON 応答）上限
CELL_INLINE_STREAM_LIMIT_BYTES = 16 * 1024  # 16 KiB
CELL_STREAM_HEAD_BYTES = 8 * 1024  # 先頭 8 KiB
CELL_STREAM_TAIL_BYTES = 8 * 1024  # 末尾 8 KiB
RUN_INLINE_STREAM_LIMIT_BYTES = 64 * 1024  # Run 全体 64 KiB
RICH_TEXT_PLAIN_EXCERPT_BYTES = 4 * 1024  # text/plain 抜粋上限

# preload-extension の MEMFS 同期上限（20 MB）
PRELOAD_MAX_SYNC_FILE_SIZE = 20 * 1024 * 1024


def find_repo_root(start: Path | None = None) -> Path | None:
    """リポジトリルートを探索する。"""
    candidates = [start or Path.cwd(), Path(__file__).resolve()]
    for base in candidates:
        cur = base if base.is_dir() else base.parent
        for parent in (cur, *cur.parents):
            if (parent / "src-tauri" / "Cargo.toml").is_file() and (
                parent / "jupyter_lite_config.json"
            ).is_file():
                return parent
    return None


def resolve_server_bin() -> Path | None:
    """Rust サーババイナリを環境変数 > リポジトリ release > PATH の順で解決する。"""
    env_bin = os.environ.get("JBOX_SERVER_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        return p if p.is_file() else None

    repo = find_repo_root()
    if repo is not None:
        release_bin = repo / "src-tauri" / "target" / "release" / "jupyter-sandbox"
        if release_bin.is_file():
            return release_bin

    which_bin = shutil.which("jupyter-sandbox")
    return Path(which_bin) if which_bin else None


def resolve_jupyterlite_dir() -> Path | None:
    """JupyterLite ビルドディレクトリを環境変数 > リポジトリ jupyterlite/ の順で解決する。"""
    env_dir = os.environ.get("EJS_JUPYTERLITE_DIR", "").strip()
    if env_dir:
        p = Path(env_dir).expanduser()
        return p if p.is_dir() else None

    repo = find_repo_root()
    if repo is not None:
        jl_dir = repo / "jupyterlite"
        if jl_dir.is_dir():
            return jl_dir
    return None


def resolve_runs_root() -> Path:
    """Run / Session の一時作業ルートディレクトリを返す。"""
    env_root = os.environ.get("JBOX_RUNS_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser()
    return Path.home() / ".cache" / "jupyter-sandbox-agent" / "runs"


def resolve_socket_dir() -> Path:
    """UDS 配置用ディレクトリ（sun_path 108 バイト上限回避）を 0700 で作成して返す。"""
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        sock_dir = Path(xdg) / "jbox-agent"
    else:
        sock_dir = Path(f"/tmp/jbox-agent-{os.getuid()}")
    sock_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(sock_dir, 0o700)
    return sock_dir


def resolve_workers(cli_workers: int | None = None) -> tuple[int, str]:
    """同時実行上限 (workers) を CLI/MCP 引数 > 環境変数 JBOX_WORKERS > 既定 1 の順で解決する。"""
    if cli_workers is not None:
        if isinstance(cli_workers, bool) or not isinstance(cli_workers, int) or cli_workers < 1:
            raise ValueError(f"workers must be an integer >= 1, got {cli_workers!r}")
        return cli_workers, "cli"

    env_val = os.environ.get("JBOX_WORKERS", "").strip()
    if env_val:
        try:
            parsed = int(env_val)
        except ValueError as exc:
            raise ValueError(f"JBOX_WORKERS must be an integer >= 1, got {env_val!r}") from exc
        if parsed < 1:
            raise ValueError(f"JBOX_WORKERS must be an integer >= 1, got {parsed}")
        return parsed, "env"

    return DEFAULT_WORKERS, "default"


def resolve_slots_dir(runs_root: Path | None = None) -> Path:
    """同時実行ゲート用 .slots ディレクトリパスを返す。"""
    base = runs_root if runs_root is not None else resolve_runs_root()
    return base / ".slots"


def resolve_auto_gc_enabled() -> bool:
    """自動 GC が有効かを環境変数 JBOX_AUTO_GC から解決する（既定: True）。"""
    val = os.environ.get("JBOX_AUTO_GC", "").strip().lower()
    return val not in {"0", "false", "no", "off"}


def resolve_gc_max_age_hours() -> float:
    """自動 GC の保持期間（時間）を環境変数 JBOX_GC_MAX_AGE_HOURS から解決する（既定: 24.0）。"""
    raw = os.environ.get("JBOX_GC_MAX_AGE_HOURS", "").strip()
    if not raw:
        return DEFAULT_GC_MAX_AGE_HOURS
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_GC_MAX_AGE_HOURS
    if not math.isfinite(parsed) or parsed < 0.0:
        return DEFAULT_GC_MAX_AGE_HOURS
    return parsed
