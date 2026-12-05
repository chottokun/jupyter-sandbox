"""パス解決・定数・終了コード定義。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# 終了コード定義（argparse の引数エラー 2 との衝突を回避）
EXIT_SUCCEEDED = 0
EXIT_CELL_ERROR = 10
EXIT_TIMEOUT = 11
EXIT_CRASH = 12
EXIT_INFRA_ERROR = 13

STATUS_TO_EXIT_CODE: dict[str, int] = {
    "succeeded": EXIT_SUCCEEDED,
    "cell_error": EXIT_CELL_ERROR,
    "timeout": EXIT_TIMEOUT,
    "crash": EXIT_CRASH,
    "infra_error": EXIT_INFRA_ERROR,
}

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
