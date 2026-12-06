"""バッチ実行 (`jbox-agent run`) と `jbox-agent capabilities` の実装。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    CELL_INLINE_STREAM_LIMIT_BYTES,
    KERNEL_STDERR_LIMIT_BYTES,
    KERNEL_STDOUT_LIMIT_BYTES,
    NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES,
    NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES,
    RUN_INLINE_STREAM_LIMIT_BYTES,
    resolve_jupyterlite_dir,
    resolve_runs_root,
    resolve_server_bin,
)
from .outputs import build_cell_result
from .sandbox import SandboxCore, SandboxCrashError, SandboxInfraError, make_run_id, read_jupyterlite_environment
from .staging import (
    finalize_workspace_files,
    snapshot_directory,
    stage_inputs,
    validate_notebook_file,
)


def utc_iso() -> str:
    """現在時刻の UTC ISO-8601 ミリ秒文字列を返す。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


_utc_iso = utc_iso


def get_capabilities(workers: int | None = None) -> dict[str, Any]:
    """JupyterLite 設定と既定上限値、キュー状態を JSON 互換辞書で返す。"""
    from .jobs import get_queue_stats

    jl_dir = resolve_jupyterlite_dir()
    server_bin = resolve_server_bin()
    env_info = read_jupyterlite_environment(jl_dir)
    return {
        "schema_version": "1.0",
        "server_bin": str(server_bin) if server_bin else None,
        "jupyterlite_dir": str(jl_dir) if jl_dir else None,
        "environment": env_info,
        "limits": {
            "default_timeout_sec": 300,
            "default_cell_timeout_sec": 60,
            "kernel_stdout_limit_bytes": KERNEL_STDOUT_LIMIT_BYTES,
            "kernel_stderr_limit_bytes": KERNEL_STDERR_LIMIT_BYTES,
            "notebook_single_output_limit_bytes": NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES,
            "notebook_total_size_limit_bytes": NOTEBOOK_TOTAL_SIZE_LIMIT_BYTES,
            "api_cell_inline_stream_limit_bytes": CELL_INLINE_STREAM_LIMIT_BYTES,
            "api_run_inline_stream_limit_bytes": RUN_INLINE_STREAM_LIMIT_BYTES,
        },
        "queue": get_queue_stats(workers=workers),
    }


async def run_notebook(
    notebook_path: Path,
    input_files: list[Path] | None = None,
    out_dir: Path | None = None,
    timeout_sec: float = 300.0,
    cell_timeout_sec: float = 60.0,
    browser_name: str = "webkit",
    stop_on_error: bool = True,
    publish_to: Path | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """ノートブックを隔離環境で一括実行し、RunResult v1.0 を返す。"""
    run_id = run_id or make_run_id("run")
    started_at = utc_iso()
    t_start = time.monotonic()

    runs_root = resolve_runs_root()
    run_dir = runs_root / run_id
    artifacts_dir = out_dir.resolve() if out_dir else (run_dir / "artifacts")
    run_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    server_bin = resolve_server_bin()
    jl_dir = resolve_jupyterlite_dir()
    env_info = read_jupyterlite_environment(jl_dir)
    env_info["browser_engine"] = browser_name

    def _finish_infra_error(msg: str) -> dict[str, Any]:
        finished_at = _utc_iso()
        total_ms = int((time.monotonic() - t_start) * 1000)
        res = {
            "schema_version": "1.0",
            "run_id": run_id,
            "status": "infra_error",
            "error_message": msg,
            "timing": {
                "started_at": started_at,
                "finished_at": finished_at,
                "preload_ms": 0,
                "execution_ms": 0,
                "sync_ms": 0,
                "total_ms": total_ms,
            },
            "environment": env_info,
            "notebook": {
                "input_path": str(notebook_path),
                "executed_path": None,
                "executed_sha256": None,
                "nbformat": 4,
                "nbformat_minor": 5,
            },
            "summary": {
                "total_cells": 0,
                "code_cells": 0,
                "executed_cells": 0,
                "failed_cells": 0,
                "generated_files_count": 0,
                "any_output_truncated": False,
            },
            "cells": [],
            "artifacts": [],
            "warnings": [],
            "policy_audit": {
                "strict_enforced": True,
                "blocked_requests_count": 0,
                "blocked_requests": [],
            },
        }
        (artifacts_dir / "run_result.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return res

    if not notebook_path.is_file():
        return _finish_infra_error(f"Input notebook not found: {notebook_path}")
    try:
        validate_notebook_file(notebook_path)
    except ValueError as exc:
        return _finish_infra_error(str(exc))
    for f in input_files or []:
        if not f.exists():
            return _finish_infra_error(f"Input file not found: {f}")
    if server_bin is None:
        return _finish_infra_error("Server binary not found (checked JBOX_SERVER_BIN, release target, PATH)")
    if jl_dir is None:
        return _finish_infra_error("JupyterLite directory not found (checked EJS_JUPYTERLITE_DIR, ./jupyterlite)")

    core = SandboxCore(
        run_dir=run_dir,
        artifacts_dir=artifacts_dir,
        server_bin=server_bin,
        jupyterlite_dir=jl_dir,
        browser_name=browser_name,
    )
    core.prepare_dirs()

    staged_nb_rel, staging_notes = stage_inputs(notebook_path, input_files or [], core.notebooks_dir)
    before_snap = snapshot_directory(core.notebooks_dir)

    preload_ms = 0
    execution_ms = 0
    sync_ms = 0
    status = "succeeded"
    error_message: str | None = None
    cell_results: list[dict[str, Any]] = []
    warnings: list[str] = list(staging_notes)
    executed_rel_path: str | None = None
    executed_sha256: str | None = None
    generated_artifacts: list[dict[str, Any]] = []
    published_paths: list[str] = []
    total_cells = 0
    code_cells = 0
    executed_cells = 0
    failed_cells = 0
    nb_major = 4
    nb_minor = 5

    async def _execute_flow() -> None:
        nonlocal preload_ms, execution_ms, sync_ms, status, error_message
        nonlocal total_cells, code_cells, executed_cells, failed_cells
        nonlocal executed_rel_path, executed_sha256, generated_artifacts, published_paths
        nonlocal nb_major, nb_minor

        await core.start_server(timeout_sec=min(30.0, timeout_sec))
        await core.start_browser(timeout_sec=min(60.0, timeout_sec))

        t_preload = time.monotonic()
        open_res = await core.call_bridge("openNotebook", staged_nb_rel, timeout_sec=min(120.0, timeout_sec))
        preload_ms = int((time.monotonic() - t_preload) * 1000)
        if isinstance(open_res, dict) and "error" in open_res:
            raise SandboxInfraError(open_res["error"].get("evalue", "openNotebook failed"))

        cells_meta = await core.call_bridge("getCells", timeout_sec=15.0)
        if isinstance(cells_meta, dict) and "error" in cells_meta:
            raise SandboxInfraError(cells_meta["error"].get("evalue", "getCells failed"))

        total_cells = len(cells_meta)
        code_cells = sum(1 for c in cells_meta if c.get("type") == "code")

        remaining_budget = RUN_INLINE_STREAM_LIMIT_BYTES
        t_exec = time.monotonic()
        aborted_by_error = False
        cell_timed_out = False

        for c in cells_meta:
            idx = c["index"]
            cid = c.get("id", f"cell-{idx}")
            ctype = c.get("type", "code")
            if ctype != "code":
                continue

            if aborted_by_error or cell_timed_out:
                cell_entry, remaining_budget = build_cell_result(
                    idx, cid, ctype, {"skipped": True, "outputs": []}, 0, artifacts_dir, remaining_budget
                )
                cell_results.append(cell_entry)
                continue

            t_cell = time.monotonic()
            try:
                raw_cell_res = await core.call_bridge(
                    "runCell", idx, {"stopOnError": stop_on_error}, timeout_sec=cell_timeout_sec
                )
            except asyncio.TimeoutError:
                cell_ms = int((time.monotonic() - t_cell) * 1000)
                executed_cells += 1
                failed_cells += 1
                status = "timeout"
                cell_timed_out = True
                error_message = f"Cell {idx} ({cid}) timed out after {cell_timeout_sec}s"
                timeout_raw = {
                    "outputs": [],
                    "status": "error",
                    "error": {
                        "ename": "CellTimeoutError",
                        "evalue": error_message,
                        "traceback": [],
                    },
                }
                cell_entry, remaining_budget = build_cell_result(
                    idx, cid, ctype, timeout_raw, cell_ms, artifacts_dir, remaining_budget
                )
                cell_entry["status"] = "timeout"
                cell_results.append(cell_entry)
                continue

            cell_ms = int((time.monotonic() - t_cell) * 1000)
            if isinstance(raw_cell_res, dict) and "error" in raw_cell_res and "status" not in raw_cell_res:
                raise SandboxCrashError(raw_cell_res["error"].get("evalue", "runCell bridge error"))

            executed_cells += 1
            cell_entry, remaining_budget = build_cell_result(
                idx, cid, ctype, raw_cell_res, cell_ms, artifacts_dir, remaining_budget
            )
            cell_results.append(cell_entry)

            if cell_entry["status"] == "error":
                failed_cells += 1
                status = "cell_error"
                if stop_on_error:
                    aborted_by_error = True

        execution_ms = int((time.monotonic() - t_exec) * 1000)
        if cell_timed_out:
            return

        t_sync = time.monotonic()
        memfs_warnings = await core.check_memfs_warnings()
        warnings.extend(memfs_warnings)
        sync_res = await core.call_bridge("syncNow", timeout_sec=30.0)
        if isinstance(sync_res, dict) and sync_res.get("status") == "error":
            warnings.append(f"syncNow warning: {sync_res.get('error')}")
        save_res = await core.call_bridge("save", timeout_sec=30.0)
        if isinstance(save_res, dict) and "error" in save_res:
            warnings.append(f"save warning: {save_res['error'].get('evalue')}")
        sync_ms = int((time.monotonic() - t_sync) * 1000)

        fin = finalize_workspace_files(
            notebooks_dir=core.notebooks_dir,
            staged_nb_rel=staged_nb_rel,
            notebook_name=notebook_path.name,
            before_snap=before_snap,
            artifacts_dir=artifacts_dir,
            run_or_session_id=run_id,
            publish_to=publish_to,
            allow_publish=(status == "succeeded"),
        )
        nb_major = fin["nbformat"]
        nb_minor = fin["nbformat_minor"]
        executed_rel_path = fin["executed_path"]
        executed_sha256 = fin["executed_sha256"]
        generated_artifacts = fin["artifacts"]
        published_paths = fin["published_paths"]
        warnings.extend(fin["warnings"])

    try:
        await asyncio.wait_for(_execute_flow(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        status = "timeout"
        error_message = f"Execution timed out (run_timeout={timeout_sec}s, cell_timeout={cell_timeout_sec}s)"
    except SandboxCrashError as exc:
        status = "crash"
        error_message = str(exc)
    except SandboxInfraError as exc:
        status = "infra_error"
        error_message = str(exc)
    except Exception as exc:
        status = "crash"
        error_message = str(exc)
    finally:
        await core.shutdown()

    finished_at = _utc_iso()
    total_ms = int((time.monotonic() - t_start) * 1000)
    any_truncated = any(
        c["stdout"]["truncated"]
        or c["stderr"]["truncated"]
        or any(r.get("truncated") for r in c["rich_outputs"])
        for c in cell_results
    ) or any("notebook cap" in w for w in warnings)

    result: dict[str, Any] = {
        "schema_version": "1.0",
        "run_id": run_id,
        "status": status,
        "timing": {
            "started_at": started_at,
            "finished_at": finished_at,
            "preload_ms": preload_ms,
            "execution_ms": execution_ms,
            "sync_ms": sync_ms,
            "total_ms": total_ms,
        },
        "environment": env_info,
        "notebook": {
            "input_path": str(notebook_path),
            "executed_path": executed_rel_path,
            "executed_sha256": executed_sha256,
            "nbformat": nb_major,
            "nbformat_minor": nb_minor,
        },
        "summary": {
            "total_cells": total_cells,
            "code_cells": code_cells,
            "executed_cells": executed_cells,
            "failed_cells": failed_cells,
            "generated_files_count": len(generated_artifacts),
            "any_output_truncated": any_truncated,
        },
        "cells": cell_results,
        "artifacts": generated_artifacts,
        "policy_audit": core.policy_audit(),
    }
    if error_message:
        result["error_message"] = error_message
    if warnings:
        result["warnings"] = warnings
    if published_paths:
        result["published_paths"] = published_paths

    (artifacts_dir / "run_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result
