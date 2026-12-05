"""入力ステージング・スナップショット差分・非破壊 publish。"""

from __future__ import annotations

import hashlib
import mimetypes
import shutil
from pathlib import Path
from typing import Any

from .config import PRELOAD_MAX_SYNC_FILE_SIZE


def sha256_file(path: Path) -> str:
    """ファイルの SHA-256 ハッシュを返す。"""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def stage_inputs(
    notebook_path: Path,
    input_files: list[Path],
    notebooks_dir: Path,
) -> str:
    """入力 .ipynb と追加ファイルを隔離 notebooks/ へコピーする（原本不干渉）。"""
    notebooks_dir.mkdir(parents=True, exist_ok=True)
    dest_nb = notebooks_dir / notebook_path.name
    shutil.copy2(notebook_path, dest_nb)

    for src in input_files:
        if src.is_dir():
            shutil.copytree(src, notebooks_dir / src.name, dirs_exist_ok=True)
        else:
            shutil.copy2(src, notebooks_dir / src.name)

    return notebook_path.name


def snapshot_directory(notebooks_dir: Path) -> dict[str, dict[str, Any]]:
    """notebooks/ 配下の全ファイルのスナップショット（relative_path, size, sha256）を返す。"""
    snap: dict[str, dict[str, Any]] = {}
    if not notebooks_dir.is_dir():
        return snap
    for path in sorted(notebooks_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(notebooks_dir).as_posix()
        # チェックポイントや隠しファイルは除外
        if rel.startswith(".") or "/.ipynb_checkpoints/" in f"/{rel}":
            continue
        snap[rel] = {
            "relative_path": rel,
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        }
    return snap


def compute_snapshot_diff(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
    notebooks_dir: Path,
    artifacts_files_dir: Path,
    input_notebook_rel: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """実行前後のスナップショット差分から生成・変更ファイルを artifacts/files/ へコピーする。"""
    artifacts: list[dict[str, Any]] = []
    warnings: list[str] = []

    for rel, info in after.items():
        if rel == input_notebook_rel:
            continue

        # 同期対象外になり得る条件（20 MB 超・サブディレクトリ内）を警告記録
        if info["size"] > PRELOAD_MAX_SYNC_FILE_SIZE:
            warnings.append(
                f"file '{rel}' exceeds {PRELOAD_MAX_SYNC_FILE_SIZE} bytes preload sync limit"
            )
        if "/" in rel and rel not in before:
            warnings.append(
                f"file '{rel}' is inside a subdirectory and may not be synced by flat MEMFS sync"
            )

        prev = before.get(rel)
        if prev is None:
            change_type = "created"
        elif prev["sha256"] != info["sha256"] or prev["size"] != info["size"]:
            change_type = "modified"
        else:
            continue

        src_file = notebooks_dir / rel
        dest_file = artifacts_files_dir / rel
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dest_file)

        mime, _ = mimetypes.guess_type(rel)
        artifacts.append(
            {
                "kind": "generated_file",
                "relative_path": rel,
                "artifact_path": f"artifacts/files/{rel}",
                "size_bytes": info["size"],
                "sha256": info["sha256"],
                "mime_type": mime or "application/octet-stream",
                "change_type": change_type,
            }
        )

    return artifacts, warnings


def non_destructive_copy(src: Path, dest_dir: Path, run_id: str) -> Path:
    """既存ファイルを上書きしないよう衝突回避名でコピーする。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / src.name
    if not candidate.exists():
        shutil.copy2(src, candidate)
        return candidate

    stem = src.stem
    suffix = src.suffix
    candidate = dest_dir / f"{stem}.{run_id}{suffix}"
    counter = 1
    while candidate.exists():
        candidate = dest_dir / f"{stem}.{run_id}.{counter}{suffix}"
        counter += 1
    shutil.copy2(src, candidate)
    return candidate


def publish_artifacts(
    executed_ipynb: Path | None,
    generated_files: list[Path],
    publish_dir: Path,
    run_id: str,
) -> list[str]:
    """実行済み .ipynb と生成ファイルを publish_dir へ非破壊コピーする。"""
    published: list[str] = []
    if executed_ipynb is not None and executed_ipynb.is_file():
        dst = non_destructive_copy(executed_ipynb, publish_dir, run_id)
        published.append(str(dst))
    for fpath in generated_files:
        if fpath.is_file():
            dst = non_destructive_copy(fpath, publish_dir, run_id)
            published.append(str(dst))
    return published
