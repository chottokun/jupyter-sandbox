"""ジョブ成果物（artifacts/）の安全な読み取り（4 段階パストラバーサル防御・ページング）。"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path, PurePosixPath
from typing import Any

from .config import (
    BINARY_BASE64_MAX_BYTES,
    IMAGE_ARTIFACT_MAX_BYTES,
    TEXT_ARTIFACT_MAX_BYTES,
)
from .jobs import job_dir, load_job, validate_job_id
from .staging import sha256_file

_RASTER_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_TEXT_MIMES = frozenset(
    {
        "application/json",
        "application/x-ipynb+json",
        "image/svg+xml",
        "application/xml",
        "application/yaml",
    }
)
_TEXT_EXTS = frozenset(
    {".ipynb", ".py", ".csv", ".tsv", ".md", ".log", ".yaml", ".yml", ".xml", ".json", ".txt", ".svg"}
)
_EXT_MIME_OVERRIDES = {
    ".ipynb": "application/x-ipynb+json",
    ".md": "text/markdown",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".log": "text/plain",
    ".tsv": "text/tab-separated-values",
    ".svg": "image/svg+xml",
}


def resolve_artifact_path(
    job_id: str,
    artifact_path: str,
    runs_root: Path | None = None,
) -> tuple[Path, Path]:
    """4 段階パストラバーサル防御を通して (base_artifacts_dir, resolved_file_path) を返す。"""
    # Stage 1: job_id 検証
    validate_job_id(job_id)

    # Stage 2: artifact_path 構文検証
    if not isinstance(artifact_path, str) or not artifact_path:
        raise PermissionError("artifact_path must be a non-empty string")
    if "\x00" in artifact_path or "\\" in artifact_path:
        raise PermissionError(f"Illegal character in artifact_path: {artifact_path!r}")
    if artifact_path.startswith("/"):
        raise PermissionError(f"Absolute artifact_path is not allowed: {artifact_path!r}")

    rel = artifact_path
    if rel.startswith("artifacts/"):
        rel = rel[len("artifacts/") :]
    if not rel or rel == ".":
        raise PermissionError(f"Invalid artifact_path: {artifact_path!r}")

    posix_rel = PurePosixPath(rel)
    if posix_rel.is_absolute() or ".." in posix_rel.parts:
        raise PermissionError(f"Path traversal in artifact_path is not allowed: {artifact_path!r}")

    # Stage 3: 許可境界 base_dir の確定
    try:
        job = load_job(job_id, runs_root=runs_root)
        raw_base = Path(job["artifacts_dir"])
    except FileNotFoundError:
        raw_base = job_dir(job_id, runs_root=runs_root) / "artifacts"

    base_dir = raw_base.resolve(strict=True)

    # Stage 4: 実パス解決と境界チェック（シンボリックリンク脱出遮断）
    resolved = (base_dir / rel).resolve(strict=True)
    if not resolved.is_relative_to(base_dir):
        raise PermissionError(f"Artifact escapes artifacts_dir: {artifact_path!r}")
    if not resolved.is_file():
        raise PermissionError(f"Artifact is not a regular file: {artifact_path!r}")

    return base_dir, resolved


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _EXT_MIME_OVERRIDES:
        return _EXT_MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _is_text_file(path: Path, mime_type: str) -> bool:
    if mime_type.startswith("text/") or mime_type in _TEXT_MIMES:
        return True
    if path.suffix.lower() in _TEXT_EXTS:
        return True
    with path.open("rb") as f:
        sample = f.read(8192)
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _decode_utf8_boundary_safe(chunk: bytes, at_eof: bool) -> tuple[str, bytes]:
    """チャンク末尾で UTF-8 マルチバイト文字が分断されないよう境界を調整してデコードする。"""
    if at_eof or not chunk:
        return chunk.decode("utf-8", errors="replace"), chunk
    for trim in range(min(4, len(chunk))):
        candidate = chunk if trim == 0 else chunk[:-trim]
        try:
            return candidate.decode("utf-8"), candidate
        except UnicodeDecodeError as exc:
            # 末尾の不完全なマルチバイト列のみトリム対象とする
            if exc.start >= len(candidate) - 3 and trim < 3:
                continue
            return chunk.decode("utf-8", errors="replace"), chunk
    return chunk.decode("utf-8", errors="replace"), chunk


def read_artifact(
    job_id: str,
    artifact_path: str,
    offset_bytes: int = 0,
    max_bytes: int | None = None,
    encoding: str = "auto",
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """ジョブの成果物を安全なインライン上限・ページング付きで読み取る。"""
    if offset_bytes < 0:
        raise ValueError(f"offset_bytes must be >= 0, got {offset_bytes}")
    if encoding not in {"auto", "text", "base64"}:
        raise ValueError(f"encoding must be 'auto', 'text', or 'base64', got {encoding!r}")
    if max_bytes is not None and max_bytes < 1:
        raise ValueError(f"max_bytes must be >= 1, got {max_bytes}")

    base_dir, resolved = resolve_artifact_path(job_id, artifact_path, runs_root=runs_root)
    rel_path = resolved.relative_to(base_dir).as_posix()
    mime_type = _guess_mime(resolved)
    size_bytes = resolved.stat().st_size
    sha256 = sha256_file(resolved)

    base_meta: dict[str, Any] = {
        "job_id": job_id,
        "artifact_path": artifact_path,
        "relative_path": rel_path,
        "absolute_path": str(resolved),
        "mime_type": mime_type,
        "size_bytes": size_bytes,
        "sha256": sha256,
    }

    if encoding == "text":
        kind = "text"
    elif encoding == "base64":
        kind = "binary"
    else:
        if mime_type in _RASTER_IMAGE_MIMES:
            kind = "image"
        elif _is_text_file(resolved, mime_type):
            kind = "text"
        else:
            kind = "binary"

    if kind == "image":
        limit = min(max_bytes, IMAGE_ARTIFACT_MAX_BYTES) if max_bytes is not None else IMAGE_ARTIFACT_MAX_BYTES
        if size_bytes <= limit:
            b64 = base64.b64encode(resolved.read_bytes()).decode("ascii")
            return {
                **base_meta,
                "kind": "image",
                "encoding": "image",
                "truncated": False,
                "image_base64": b64,
            }
        return {
            **base_meta,
            "kind": "image",
            "encoding": "metadata_only",
            "truncated": True,
            "reason": "image_exceeds_inline_limit",
        }

    if kind == "text":
        limit = min(max_bytes, TEXT_ARTIFACT_MAX_BYTES) if max_bytes is not None else TEXT_ARTIFACT_MAX_BYTES
        if offset_bytes >= size_bytes:
            chunk = b""
        else:
            with resolved.open("rb") as f:
                f.seek(offset_bytes)
                chunk = f.read(limit)
        at_eof = (offset_bytes + len(chunk)) >= size_bytes
        text, used_chunk = _decode_utf8_boundary_safe(chunk, at_eof=at_eof)
        bytes_returned = len(used_chunk)
        truncated = (offset_bytes + bytes_returned) < size_bytes
        next_offset = (offset_bytes + bytes_returned) if truncated else None
        return {
            **base_meta,
            "kind": "text",
            "encoding": "text",
            "content": text,
            "offset_bytes": offset_bytes,
            "bytes_returned": bytes_returned,
            "bytes_total": size_bytes,
            "truncated": truncated,
            "next_offset_bytes": next_offset,
        }

    # kind == "binary"
    if encoding == "auto":
        return {
            **base_meta,
            "kind": "binary",
            "encoding": "metadata_only",
            "truncated": False,
        }

    limit = min(max_bytes, BINARY_BASE64_MAX_BYTES) if max_bytes is not None else BINARY_BASE64_MAX_BYTES
    if size_bytes <= limit:
        b64 = base64.b64encode(resolved.read_bytes()).decode("ascii")
        return {
            **base_meta,
            "kind": "binary",
            "encoding": "base64",
            "truncated": False,
            "content_base64": b64,
        }
    return {
        **base_meta,
        "kind": "binary",
        "encoding": "metadata_only",
        "truncated": True,
        "reason": "binary_exceeds_inline_limit",
    }
