"""FastMCP (mcp v1 系) による stdio MCP サーバと 7 公開ツール。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent

from .artifacts import read_artifact
from .config import MCP_RUN_MAX_WAIT_SEC, MCP_STATUS_MAX_WAIT_SEC, resolve_workers
from .jobs import (
    TERMINAL_JOB_STATUSES,
    cancel_job,
    get_job_result,
    get_job_status,
    get_queue_stats,
    list_jobs,
    submit_job,
    wait_for_job,
)
from .runner import get_capabilities


def _json_text(data: Any) -> TextContent:
    return TextContent(type="text", text=json.dumps(data, ensure_ascii=False, indent=2))


async def tool_run_notebook(
    notebook_path: str,
    input_files: list[str] | None = None,
    out_dir: str | None = None,
    timeout_sec: float = 300.0,
    cell_timeout_sec: float = 60.0,
    browser: Literal["webkit", "chromium"] = "webkit",
    stop_on_error: bool = True,
    publish_to: str | None = None,
    wait_sec: float = 0.0,
    workers: int | None = None,
) -> list[TextContent]:
    """sandbox_run_notebook ツール実体。"""
    if wait_sec < 0:
        raise ValueError(f"wait_sec must be >= 0, got {wait_sec}")
    clamped_wait = min(float(wait_sec), MCP_RUN_MAX_WAIT_SEC)

    job = submit_job(
        notebook_path=Path(notebook_path),
        input_files=[Path(p) for p in (input_files or [])],
        out_dir=Path(out_dir) if out_dir else None,
        timeout_sec=timeout_sec,
        cell_timeout_sec=cell_timeout_sec,
        browser_name=browser,
        stop_on_error=stop_on_error,
        publish_to=Path(publish_to) if publish_to else None,
        workers=workers,
    )
    job_id = job["job_id"]

    if job["status"] in TERMINAL_JOB_STATUSES:
        res_env = get_job_result(job_id)
        return [
            _json_text(
                {
                    "job_id": job_id,
                    "run_id": job["run_id"],
                    "status": job["status"],
                    "queue_position": None,
                    "workers_limit": job["workers_limit"],
                    "artifacts_dir": job["artifacts_dir"],
                    "result": res_env["result"],
                    "message": job.get("error_message") or f"Job finished with status '{job['status']}'.",
                }
            )
        ]

    if clamped_wait > 0:
        st = await wait_for_job(job_id, timeout_sec=clamped_wait)
        if st["is_terminal"]:
            res_env = get_job_result(job_id)
            return [
                _json_text(
                    {
                        "job_id": job_id,
                        "run_id": job["run_id"],
                        "status": st["status"],
                        "queue_position": None,
                        "workers_limit": job["workers_limit"],
                        "artifacts_dir": job["artifacts_dir"],
                        "result": res_env["result"],
                        "message": f"Job finished with status '{st['status']}'.",
                    }
                )
            ]
        return [
            _json_text(
                {
                    "job_id": job_id,
                    "run_id": job["run_id"],
                    "status": st["status"],
                    "queue_position": st["queue_position"],
                    "workers_limit": job["workers_limit"],
                    "artifacts_dir": job["artifacts_dir"],
                    "result": None,
                    "message": "Job is still active after wait_sec. Use sandbox_get_job_status to poll and sandbox_get_job_result to retrieve RunResult.",
                }
            )
        ]

    st = get_job_status(job_id)
    return [
        _json_text(
            {
                "job_id": job_id,
                "run_id": job["run_id"],
                "status": st["status"],
                "queue_position": st["queue_position"],
                "workers_limit": job["workers_limit"],
                "artifacts_dir": job["artifacts_dir"],
                "result": None,
                "message": "Job queued. Use sandbox_get_job_status to poll and sandbox_get_job_result to retrieve RunResult.",
            }
        )
    ]


async def tool_get_job_status(job_id: str, wait_sec: float = 0.0) -> list[TextContent]:
    """sandbox_get_job_status ツール実体。"""
    if wait_sec < 0:
        raise ValueError(f"wait_sec must be >= 0, got {wait_sec}")
    clamped_wait = min(float(wait_sec), MCP_STATUS_MAX_WAIT_SEC)
    if clamped_wait > 0:
        st = await wait_for_job(job_id, timeout_sec=clamped_wait)
    else:
        st = get_job_status(job_id)
    return [_json_text(st)]


async def tool_get_job_result(job_id: str) -> list[TextContent]:
    """sandbox_get_job_result ツール実体。"""
    return [_json_text(get_job_result(job_id))]


async def tool_cancel_job(job_id: str) -> list[TextContent]:
    """sandbox_cancel_job ツール実体。"""
    return [_json_text(cancel_job(job_id))]


async def tool_list_jobs(
    status: str | None = None,
    limit: int = 20,
    workers: int | None = None,
) -> list[TextContent]:
    """sandbox_list_jobs ツール実体。"""
    clamped_limit = max(1, min(200, int(limit)))
    all_matched = list_jobs(status=status, limit=100000)
    q = get_queue_stats(workers=workers)
    return [
        _json_text(
            {
                "jobs": all_matched[:clamped_limit],
                "total_matched": len(all_matched),
                "queue": {
                    "running_count": q["running_count"],
                    "queued_count": q["queued_count"],
                    "active_slots": q["active_slots"],
                    "effective_workers": q["effective_workers"],
                },
            }
        )
    ]


async def tool_list_capabilities(workers: int | None = None) -> list[TextContent]:
    """sandbox_list_capabilities ツール実体。"""
    return [_json_text(get_capabilities(workers=workers))]


async def tool_read_artifact(
    job_id: str,
    artifact_path: str,
    offset_bytes: int = 0,
    max_bytes: int | None = None,
    encoding: Literal["auto", "text", "base64"] = "auto",
) -> list[TextContent | ImageContent]:
    """sandbox_read_artifact ツール実体。"""
    res = read_artifact(
        job_id=job_id,
        artifact_path=artifact_path,
        offset_bytes=offset_bytes,
        max_bytes=max_bytes,
        encoding=encoding,
    )
    if res.get("kind") == "image" and "image_base64" in res:
        b64 = res.pop("image_base64")
        return [
            _json_text(res),
            ImageContent(type="image", data=b64, mimeType=res["mime_type"]),
        ]
    return [_json_text(res)]


def create_mcp_server(workers: int | None = None) -> FastMCP:
    """7 ツールを静的登録した FastMCP サーバインスタンスを構築する。"""
    effective_workers, _ = resolve_workers(workers)
    mcp = FastMCP("jupyter-sandbox")

    @mcp.tool(
        name="sandbox_run_notebook",
        description="隔離 Pyodide 環境でノートブックを一括実行するジョブを投入する。枠が埋まっている場合はキューで待機し、既定では即座に job_id を返す。",
    )
    async def sandbox_run_notebook(
        notebook_path: str,
        input_files: list[str] | None = None,
        out_dir: str | None = None,
        timeout_sec: float = 300.0,
        cell_timeout_sec: float = 60.0,
        browser: Literal["webkit", "chromium"] = "webkit",
        stop_on_error: bool = True,
        publish_to: str | None = None,
        wait_sec: float = 0.0,
    ) -> list[TextContent]:
        return await tool_run_notebook(
            notebook_path=notebook_path,
            input_files=input_files,
            out_dir=out_dir,
            timeout_sec=timeout_sec,
            cell_timeout_sec=cell_timeout_sec,
            browser=browser,
            stop_on_error=stop_on_error,
            publish_to=publish_to,
            wait_sec=wait_sec,
            workers=effective_workers,
        )

    @mcp.tool(
        name="sandbox_get_job_status",
        description="指定ジョブの現在状態・キュー位置・経過時間・完了時サマリを取得する。wait_sec でロングポーリング可能。",
    )
    async def sandbox_get_job_status(job_id: str, wait_sec: float = 0.0) -> list[TextContent]:
        return await tool_get_job_status(job_id=job_id, wait_sec=wait_sec)

    @mcp.tool(
        name="sandbox_get_job_result",
        description="完了ジョブの RunResult JSON (schema 1.0) を取得する。未完了時は ready=false を返す。",
    )
    async def sandbox_get_job_result(job_id: str) -> list[TextContent]:
        return await tool_get_job_result(job_id=job_id)

    @mcp.tool(
        name="sandbox_cancel_job",
        description="queued または running のジョブに対してキャンセル要求を発行する。",
    )
    async def sandbox_cancel_job(job_id: str) -> list[TextContent]:
        return await tool_cancel_job(job_id=job_id)

    @mcp.tool(
        name="sandbox_list_jobs",
        description="ジョブ一覧を新しい順（created_at 降順）で返す。",
    )
    async def sandbox_list_jobs(
        status: str | None = None,
        limit: int = 20,
    ) -> list[TextContent]:
        return await tool_list_jobs(status=status, limit=limit, workers=effective_workers)

    @mcp.tool(
        name="sandbox_list_capabilities",
        description="同梱 Pyodide/piplite パッケージ一覧、タイムアウト・3 層キャップ上限、および現在の queue 状態を返す。",
    )
    async def sandbox_list_capabilities() -> list[TextContent]:
        return await tool_list_capabilities(workers=effective_workers)

    @mcp.tool(
        name="sandbox_read_artifact",
        description="指定ジョブ (job_id) の artifacts/ 配下の成果物（画像・ログ・CSV・実行済み .ipynb 等）を安全に読み取る。",
    )
    async def sandbox_read_artifact(
        job_id: str,
        artifact_path: str,
        offset_bytes: int = 0,
        max_bytes: int | None = None,
        encoding: Literal["auto", "text", "base64"] = "auto",
    ) -> list[TextContent | ImageContent]:
        return await tool_read_artifact(
            job_id=job_id,
            artifact_path=artifact_path,
            offset_bytes=offset_bytes,
            max_bytes=max_bytes,
            encoding=encoding,
        )

    return mcp


def run_mcp_stdio(workers: int | None = None) -> None:
    """stdio トランスポートで MCP サーバを起動する（stdout は JSON-RPC 専用）。"""
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True)
    mcp = create_mcp_server(workers=workers)
    mcp.run(transport="stdio")
