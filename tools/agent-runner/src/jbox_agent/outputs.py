"""出力整形・第2層/第3層キャップ・RunResult 組み立て。"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

from .config import (
    CELL_INLINE_STREAM_LIMIT_BYTES,
    CELL_STREAM_HEAD_BYTES,
    CELL_STREAM_TAIL_BYTES,
    NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES,
    NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES,
    RICH_TEXT_PLAIN_EXCERPT_BYTES,
)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_KERNEL_TRUNC_RE = re.compile(r"\.\.\. \[truncated: per-cell (?:stdout|stderr) limit \d+ bytes exceeded; \d+ bytes dropped\]")
_PYODIDE_CLASS_ENAME_RE = re.compile(r"^<class\s+['\"]?([A-Za-z0-9_.]+)['\"]?>$")


def normalize_ename(ename: str) -> str:
    """Pyodide の '<class ZeroDivisionError>' 形式からクラス名（ドット含む完全名）を取り出す。"""
    m = _PYODIDE_CLASS_ENAME_RE.match(ename.strip())
    return m.group(1) if m else ename


def strip_ansi(text: str) -> str:
    """ANSI エスケープシーケンスを除去する。"""
    return _ANSI_RE.sub("", text)


def format_error(err: dict[str, Any] | None) -> dict[str, Any] | None:
    """カーネルエラーを RunResult の error 形式へ整形する。"""
    if not err:
        return None
    raw_tb = err.get("traceback")
    if isinstance(raw_tb, list):
        tb_raw = [str(line) for line in raw_tb]
    elif raw_tb is None:
        tb_raw = []
    else:
        tb_raw = [str(raw_tb)]

    tb_clean = strip_ansi("\n".join(tb_raw))
    return {
        "ename": normalize_ename(str(err.get("ename", "Error"))),
        "evalue": strip_ansi(str(err.get("evalue", ""))),
        "traceback_raw": tb_raw,
        "traceback_clean": tb_clean,
    }


def _slice_utf8_head_tail(text: str, head_bytes: int, tail_bytes: int) -> tuple[str, str, int]:
    """UTF-8 バイト境界を壊さずに先頭・末尾を切り出す。"""
    raw = text.encode("utf-8")
    head = raw[:head_bytes].decode("utf-8", errors="ignore")
    tail = raw[-tail_bytes:].decode("utf-8", errors="ignore") if tail_bytes > 0 else ""
    dropped = max(0, len(raw) - len(head.encode("utf-8")) - len(tail.encode("utf-8")))
    return head, tail, dropped


def cap_stream_text(
    text: str,
    stream_name: str,
    cell_index: int,
    artifacts_dir: Path | None,
    remaining_run_budget: int,
) -> tuple[dict[str, Any], int]:
    """第3層キャップ（セル 16 KiB / Run 64 KiB）を適用し、超過時は全文をログへ退避する。"""
    raw_bytes = text.encode("utf-8")
    bytes_total = len(raw_bytes)
    kernel_truncated = bool(_KERNEL_TRUNC_RE.search(text))
    effective_limit = min(CELL_INLINE_STREAM_LIMIT_BYTES, max(0, remaining_run_budget))

    if bytes_total <= effective_limit:
        obj = {
            "text": text,
            "bytes_total": bytes_total,
            "bytes_returned": bytes_total,
            "truncated": kernel_truncated,
            "truncation_layer": "kernel" if kernel_truncated else None,
            "full_artifact_ref": None,
        }
        return obj, max(0, remaining_run_budget - bytes_total)

    full_ref: str | None = None
    if artifacts_dir is not None:
        logs_dir = artifacts_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        rel_ref = f"artifacts/logs/cell_{cell_index:02d}_{stream_name}.txt"
        (logs_dir / f"cell_{cell_index:02d}_{stream_name}.txt").write_text(text, encoding="utf-8")
        full_ref = rel_ref

    if effective_limit <= 0:
        returned_text = ""
    elif effective_limit >= CELL_INLINE_STREAM_LIMIT_BYTES:
        head, tail, dropped = _slice_utf8_head_tail(
            text, CELL_STREAM_HEAD_BYTES, CELL_STREAM_TAIL_BYTES
        )
        returned_text = f"{head}\n... [truncated {dropped} bytes by api] ...\n{tail}"
    elif effective_limit >= 128:
        half = effective_limit // 2
        head, tail, dropped = _slice_utf8_head_tail(text, half, effective_limit - half)
        returned_text = f"{head}\n... [truncated {dropped} bytes by api] ...\n{tail}"
    else:
        returned_text = raw_bytes[:effective_limit].decode("utf-8", errors="ignore")

    bytes_returned = len(returned_text.encode("utf-8"))
    obj = {
        "text": returned_text,
        "bytes_total": bytes_total,
        "bytes_returned": bytes_returned,
        "truncated": True,
        "truncation_layer": "api",
        "full_artifact_ref": full_ref,
    }
    return obj, max(0, remaining_run_budget - bytes_returned)


def process_rich_outputs(
    raw_outputs: list[dict[str, Any]],
    cell_index: int,
    artifacts_dir: Path | None,
) -> list[dict[str, Any]]:
    """display_data / execute_result から画像をファイル書き出しし、要約メタデータを返す。"""
    rich_list: list[dict[str, Any]] = []
    for out_idx, out in enumerate(raw_outputs):
        out_type = out.get("output_type")
        if out_type not in ("display_data", "execute_result"):
            continue
        data = out.get("data") or {}
        if not isinstance(data, dict):
            continue

        mime_types = list(data.keys())
        artifact_refs: dict[str, str] = {}
        total_size = 0

        for mime, val in data.items():
            val_str = "".join(val) if isinstance(val, list) else str(val)
            total_size += len(val_str.encode("utf-8"))

            if artifacts_dir is not None and mime in ("image/png", "image/svg+xml"):
                outputs_dir = artifacts_dir / "outputs"
                outputs_dir.mkdir(parents=True, exist_ok=True)
                ext = "png" if mime == "image/png" else "svg"
                fname = f"cell_{cell_index:02d}_out_{out_idx:02d}.{ext}"
                target = outputs_dir / fname
                if mime == "image/png":
                    try:
                        target.write_bytes(base64.b64decode(val_str))
                    except Exception:
                        target.write_text(val_str, encoding="utf-8")
                else:
                    target.write_text(val_str, encoding="utf-8")
                artifact_refs[mime] = f"artifacts/outputs/{fname}"

        text_plain_raw = data.get("text/plain", "")
        if isinstance(text_plain_raw, list):
            text_plain_raw = "".join(text_plain_raw)
        else:
            text_plain_raw = str(text_plain_raw) if text_plain_raw else ""

        tp_bytes = text_plain_raw.encode("utf-8")
        truncated = False
        if len(tp_bytes) > RICH_TEXT_PLAIN_EXCERPT_BYTES:
            text_plain = tp_bytes[:RICH_TEXT_PLAIN_EXCERPT_BYTES].decode("utf-8", errors="ignore") + "..."
            truncated = True
        else:
            text_plain = text_plain_raw

        rich_list.append(
            {
                "output_type": out_type,
                "mime_types": mime_types,
                "text_plain": text_plain,
                "artifact_refs": artifact_refs,
                "size_bytes": total_size,
                "truncated": truncated,
            }
        )
    return rich_list


def build_cell_result(
    index: int,
    cell_id: str,
    cell_type: str,
    raw_result: dict[str, Any],
    duration_ms: int,
    artifacts_dir: Path | None,
    remaining_run_budget: int,
) -> tuple[dict[str, Any], int]:
    """ブリッジのセル実行結果を RunResult のセル構造へ変換する。"""
    raw_outputs = raw_result.get("outputs") or []
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    for out in raw_outputs:
        if out.get("output_type") == "stream":
            txt = out.get("text", "")
            if isinstance(txt, list):
                txt = "".join(txt)
            if out.get("name") == "stderr":
                stderr_parts.append(str(txt))
            else:
                stdout_parts.append(str(txt))

    stdout_obj, remaining_run_budget = cap_stream_text(
        "".join(stdout_parts), "stdout", index, artifacts_dir, remaining_run_budget
    )
    stderr_obj, remaining_run_budget = cap_stream_text(
        "".join(stderr_parts), "stderr", index, artifacts_dir, remaining_run_budget
    )
    rich_outputs = process_rich_outputs(raw_outputs, index, artifacts_dir)
    err_obj = format_error(raw_result.get("error"))
    status = "error" if raw_result.get("status") == "error" or err_obj is not None else "ok"
    if raw_result.get("skipped"):
        status = "skipped"

    cell_entry = {
        "index": index,
        "cell_id": cell_id,
        "cell_type": cell_type,
        "execution_count": raw_result.get("executionCount"),
        "status": status,
        "duration_ms": duration_ms,
        "stdout": stdout_obj,
        "stderr": stderr_obj,
        "rich_outputs": rich_outputs,
        "error": err_obj,
    }
    return cell_entry, remaining_run_budget


def enforce_notebook_caps(ipynb_data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """第2層キャップ（単一リッチ出力 5 MiB、.ipynb 全体 20 MiB）を検査・適用する。"""
    warnings: list[dict[str, Any]] = []
    cells = ipynb_data.get("cells") or []

    # 1. 単一リッチ出力 5 MiB 検査
    for c_idx, cell in enumerate(cells):
        outputs = cell.get("outputs")
        if not isinstance(outputs, list):
            continue
        for o_idx, out in enumerate(outputs):
            if not isinstance(out, dict):
                continue
            serialized_len = len(json.dumps(out, ensure_ascii=False).encode("utf-8"))
            if serialized_len > NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES:
                if out.get("output_type") in ("display_data", "execute_result"):
                    out["data"] = {
                        "text/plain": f"[output truncated: exceeded {NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES} bytes notebook limit]"
                    }
                    out["metadata"] = {}
                elif out.get("output_type") == "stream":
                    out["text"] = f"[stream truncated: exceeded {NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES} bytes notebook limit]\n"
                warnings.append(
                    {
                        "truncation_layer": "notebook",
                        "cell_index": c_idx,
                        "output_index": o_idx,
                        "original_bytes": serialized_len,
                        "reason": "single_output_limit_exceeded",
                    }
                )

    # 2. .ipynb 全体 20 MiB 検査
    total_bytes = len(json.dumps(ipynb_data, ensure_ascii=False).encode("utf-8"))
    if total_bytes > NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES:
        candidates: list[tuple[int, int, int]] = []
        for c_idx, cell in enumerate(cells):
            for o_idx, out in enumerate(cell.get("outputs") or []):
                sz = len(json.dumps(out, ensure_ascii=False).encode("utf-8"))
                candidates.append((sz, c_idx, o_idx))
        candidates.sort(reverse=True)
        for sz, c_idx, o_idx in candidates:
            if total_bytes <= NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES:
                break
            out = cells[c_idx]["outputs"][o_idx]
            if out.get("output_type") in ("display_data", "execute_result"):
                out["data"] = {
                    "text/plain": f"[output truncated: notebook exceeded {NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES} bytes total limit]"
                }
                out["metadata"] = {}
            elif out.get("output_type") == "stream":
                out["text"] = f"[stream truncated: notebook exceeded {NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES} bytes total limit]\n"
            warnings.append(
                {
                    "truncation_layer": "notebook",
                    "cell_index": c_idx,
                    "output_index": o_idx,
                    "original_bytes": sz,
                    "reason": "notebook_total_size_limit_exceeded",
                }
            )
            total_bytes = len(json.dumps(ipynb_data, ensure_ascii=False).encode("utf-8"))

    return ipynb_data, warnings
