"""入力ステージング・スナップショット差分・非破壊 publish。"""

from __future__ import annotations

import hashlib
import json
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


def validate_notebook_file(notebook_path: Path) -> None:
    """ノートブックファイルの JSON 構文と最低限の構造を検証する。不正なら ValueError を送出する。"""
    try:
        raw = notebook_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Failed to read input notebook '{notebook_path}': {exc}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid notebook JSON in '{notebook_path}': {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(
            f"Invalid notebook structure in '{notebook_path}': top-level JSON must be an object, got {type(data).__name__}"
        )

    cells = data.get("cells")
    if not isinstance(cells, list):
        raise ValueError(
            f"Invalid notebook structure in '{notebook_path}': 'cells' must be a list"
        )

    if "nbformat" in data:
        nbformat = data["nbformat"]
        if isinstance(nbformat, bool) or not isinstance(nbformat, int):
            raise ValueError(
                f"Invalid notebook structure in '{notebook_path}': 'nbformat' must be an integer"
            )

    if "nbformat_minor" in data:
        nbformat_minor = data["nbformat_minor"]
        if isinstance(nbformat_minor, bool) or not isinstance(nbformat_minor, int):
            raise ValueError(
                f"Invalid notebook structure in '{notebook_path}': 'nbformat_minor' must be an integer"
            )


def _normalize_staged_kernelspec(dest_nb: Path) -> str | None:
    """ステージング済み .ipynb の kernelspec を必要に応じて 'python' へ正規化・補完する。"""
    try:
        data = json.loads(dest_nb.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(data, dict):
        return None

    metadata = data.get("metadata")
    if metadata is None:
        metadata = {}
        data["metadata"] = metadata
    elif not isinstance(metadata, dict):
        return None

    kernelspec = metadata.get("kernelspec")
    if kernelspec is None:
        metadata["kernelspec"] = {
            "name": "python",
            "display_name": "Python (Pyodide)",
            "language": "python",
        }
        dest_nb.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return "kernelspec added: python (staged copy only)"

    if not isinstance(kernelspec, dict):
        return None

    orig_name = kernelspec.get("name")
    if orig_name == "python":
        return None

    kernelspec["name"] = "python"
    kernelspec["display_name"] = "Python (Pyodide)"
    if not isinstance(orig_name, str) or not orig_name:
        kernelspec.setdefault("language", "python")
        dest_nb.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return "kernelspec added: python (staged copy only)"

    dest_nb.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return f"kernelspec normalized: '{orig_name}' -> 'python' (staged copy only)"


def stage_inputs(
    notebook_path: Path,
    input_files: list[Path],
    notebooks_dir: Path,
) -> tuple[str, list[str]]:
    """入力 .ipynb と追加ファイルを隔離 notebooks/ へコピーする（原本不干渉）。"""
    validate_notebook_file(notebook_path)
    notebooks_dir.mkdir(parents=True, exist_ok=True)
    dest_nb = notebooks_dir / notebook_path.name
    shutil.copy2(notebook_path, dest_nb)

    notes: list[str] = []
    note = _normalize_staged_kernelspec(dest_nb)
    if note is not None:
        notes.append(note)

    for src in input_files:
        if src.is_dir():
            shutil.copytree(src, notebooks_dir / src.name, dirs_exist_ok=True)
        else:
            shutil.copy2(src, notebooks_dir / src.name)

    return notebook_path.name, notes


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


def finalize_workspace_files(
    notebooks_dir: Path,
    staged_nb_rel: str,
    notebook_name: str,
    before_snap: dict[str, dict[str, Any]],
    artifacts_dir: Path,
    run_or_session_id: str,
    publish_to: Path | None = None,
    allow_publish: bool = True,
) -> dict[str, Any]:
    """実行済み .ipynb の第2層キャップ適用・スナップショット差分収集・非破壊 publish を共通実行する。"""
    from .outputs import enforce_notebook_caps

    warnings: list[str] = []
    staged_nb_file = notebooks_dir / staged_nb_rel
    executed_dir = artifacts_dir / "executed"
    executed_dir.mkdir(parents=True, exist_ok=True)
    executed_dest = executed_dir / notebook_name

    executed_path: str | None = None
    executed_sha256: str | None = None
    nb_major = 4
    nb_minor = 5

    if staged_nb_file.is_file():
        nb_json = json.loads(staged_nb_file.read_text(encoding="utf-8"))
        nb_major = int(nb_json.get("nbformat", 4))
        nb_minor = int(nb_json.get("nbformat_minor", 5))
        capped_nb, nb_warnings = enforce_notebook_caps(nb_json)
        for nw in nb_warnings:
            warnings.append(f"notebook cap ({nw['reason']}) on cell {nw['cell_index']}")
        executed_dest.write_text(json.dumps(capped_nb, ensure_ascii=False, indent=2), encoding="utf-8")
        executed_path = str(executed_dest.resolve())
        executed_sha256 = sha256_file(executed_dest)

    after_snap = snapshot_directory(notebooks_dir)
    generated_artifacts, diff_warnings = compute_snapshot_diff(
        before_snap, after_snap, notebooks_dir, artifacts_dir / "files", staged_nb_rel
    )
    warnings.extend(diff_warnings)

    published_paths: list[str] = []
    if publish_to is not None and allow_publish:
        gen_files = [artifacts_dir / "files" / a["relative_path"] for a in generated_artifacts]
        published_paths = publish_artifacts(
            executed_dest if executed_dest.is_file() else None,
            gen_files,
            publish_to,
            run_or_session_id,
        )

    return {
        "executed_path": executed_path,
        "executed_sha256": executed_sha256,
        "nbformat": nb_major,
        "nbformat_minor": nb_minor,
        "artifacts": generated_artifacts,
        "published_paths": published_paths,
        "warnings": warnings,
    }
