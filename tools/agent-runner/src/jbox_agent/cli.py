"""jbox-agent CLI エントリーポイント。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from .config import (
    EXIT_CANCELLED,
    EXIT_INFRA_ERROR,
    EXIT_TIMEOUT,
    STATUS_TO_EXIT_CODE,
)
from .jobs import (
    TERMINAL_JOB_STATUSES,
    cancel_job,
    gc_jobs,
    get_job_result,
    get_job_status,
    get_queue_stats,
    list_jobs,
    submit_job,
    wait_for_job,
)
from .runner import get_capabilities
from .session import (
    call_session_method,
    gc_sessions,
    list_sessions,
    start_session_client,
)


def _print_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    """CLI パーサーを構築する。"""
    parser = argparse.ArgumentParser(
        prog="jbox-agent",
        description="JupyterSandbox Headless Agent Runner CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser("run", help="ノートブックを隔離環境で一括実行する")
    p_run.add_argument("notebook", type=Path, help="入力 .ipynb パス")
    p_run.add_argument("--input-file", action="append", default=[], type=Path, help="追加ステージングファイル")
    p_run.add_argument("--out", type=Path, default=None, help="artifacts 出力先ディレクトリ")
    p_run.add_argument("--timeout", type=float, default=300.0, help="全体タイムアウト（秒）")
    p_run.add_argument("--cell-timeout", type=float, default=60.0, help="セル単位タイムアウト（秒）")
    p_run.add_argument("--browser", choices=["webkit", "chromium"], default="webkit")
    err_group = p_run.add_mutually_exclusive_group()
    err_group.add_argument("--stop-on-error", dest="stop_on_error", action="store_true", default=True)
    err_group.add_argument("--continue-on-error", dest="stop_on_error", action="store_false")
    p_run.add_argument("--publish-to", type=Path, default=None, help="成功時の非破壊書き戻し先")
    p_run.add_argument("--workers", type=int, default=None, help="同時実行上限（既定: JBOX_WORKERS または 1）")
    p_run.add_argument("--detach", action="store_true", help="ジョブを投入して即座に job_id を返し終了する")

    # capabilities
    p_cap = sub.add_parser("capabilities", help="JupyterLite プリロード設定・既定上限・キュー状態を返す")
    p_cap.add_argument("--workers", type=int, default=None, help="同時実行上限（既定: JBOX_WORKERS または 1）")

    # jobs
    p_jobs = sub.add_parser("jobs", help="バッチ実行ジョブの管理")
    jobs_sub = p_jobs.add_subparsers(dest="jobs_cmd", required=True)

    p_jlist = jobs_sub.add_parser("list", help="ジョブ一覧を返す")
    p_jlist.add_argument("--status", type=str, default=None, help="状態で絞り込み")
    p_jlist.add_argument("--limit", type=int, default=50, help="最大返却件数")

    p_jstatus = jobs_sub.add_parser("status", help="ジョブ状態を取得する")
    p_jstatus.add_argument("job_id")

    p_jresult = jobs_sub.add_parser("result", help="ジョブ結果を取得する")
    p_jresult.add_argument("job_id")
    p_jresult.add_argument("--wait", action="store_true", help="完了まで待機する")
    p_jresult.add_argument("--timeout", type=float, default=600.0, help="待機タイムアウト（秒）")

    p_jcancel = jobs_sub.add_parser("cancel", help="ジョブをキャンセルする")
    p_jcancel.add_argument("job_id")

    p_jgc = jobs_sub.add_parser("gc", help="死亡ジョブと古いジョブディレクトリを回収する")
    p_jgc.add_argument("--max-age-hours", type=float, default=24.0)

    # mcp
    p_mcp = sub.add_parser("mcp", help="stdio MCP サーバを起動する")
    p_mcp.add_argument("--workers", type=int, default=None, help="同時実行上限（既定: JBOX_WORKERS または 1）")

    # session
    p_sess = sub.add_parser("session", help="セル粒度セッション操作")
    sess_sub = p_sess.add_subparsers(dest="session_cmd", required=True)

    p_start = sess_sub.add_parser("start", help="セッションを開始する")
    p_start.add_argument("notebook", type=Path)
    p_start.add_argument("--input-file", action="append", default=[], type=Path)
    p_start.add_argument("--browser", choices=["webkit", "chromium"], default="webkit")
    p_start.add_argument("--idle-ttl", type=float, default=900.0)
    p_start.add_argument("--absolute-ttl", type=float, default=3600.0)
    p_start.add_argument("--cell-timeout", type=float, default=60.0, help="セル単位タイムアウト（秒）")

    p_exec = sess_sub.add_parser("exec", help="任意 Python コードを実行する")
    p_exec.add_argument("session_id")
    code_grp = p_exec.add_mutually_exclusive_group(required=True)
    code_grp.add_argument("--code", type=str)
    code_grp.add_argument("--code-file", type=Path)

    p_gc = sess_sub.add_parser("get-cells", help="セル一覧を取得する")
    p_gc.add_argument("session_id")

    p_sc = sess_sub.add_parser("set-cell", help="セルのソースを差し替える")
    p_sc.add_argument("session_id")
    p_sc.add_argument("--index", type=int, required=True)
    src_grp = p_sc.add_mutually_exclusive_group(required=True)
    src_grp.add_argument("--source", type=str)
    src_grp.add_argument("--source-file", type=Path)

    p_rc = sess_sub.add_parser("run-cell", help="指定セルを実行する")
    p_rc.add_argument("session_id")
    p_rc.add_argument("--index", type=int, required=True)

    p_ra = sess_sub.add_parser("run-all", help="全コードセルを実行する")
    p_ra.add_argument("session_id")

    p_sv = sess_sub.add_parser("save", help="MEMFS 同期とノートブック保存を実行する")
    p_sv.add_argument("session_id")

    p_st = sess_sub.add_parser("status", help="セッション状態を取得する")
    p_st.add_argument("session_id")

    p_cl = sess_sub.add_parser("close", help="セッションを確定・終了する")
    p_cl.add_argument("session_id")
    p_cl.add_argument("--publish-to", type=Path, default=None)

    sess_sub.add_parser("list", help="生存中のセッション一覧を返す")

    p_gc_cmd = sess_sub.add_parser("gc", help="孤立セッションと古い実行ディレクトリを回収する")
    p_gc_cmd.add_argument("--max-age-hours", type=float, default=24.0)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI メイン関数。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "capabilities":
        try:
            _print_json(get_capabilities(workers=args.workers))
            return 0
        except Exception as exc:
            _print_json({"error": {"ename": type(exc).__name__, "evalue": str(exc)}})
            return EXIT_INFRA_ERROR

    if args.command == "run":
        try:
            job = submit_job(
                notebook_path=args.notebook,
                input_files=args.input_file,
                out_dir=args.out,
                timeout_sec=args.timeout,
                cell_timeout_sec=args.cell_timeout,
                browser_name=args.browser,
                stop_on_error=args.stop_on_error,
                publish_to=args.publish_to,
                workers=args.workers,
            )
        except Exception as exc:
            _print_json({"error": {"ename": type(exc).__name__, "evalue": str(exc)}})
            return EXIT_INFRA_ERROR

        job_id = job["job_id"]
        if args.detach:
            st = get_job_status(job_id)
            _print_json(
                {
                    "job_id": job_id,
                    "run_id": job["run_id"],
                    "status": st["status"],
                    "queue_position": st["queue_position"],
                    "workers_limit": job["workers_limit"],
                    "artifacts_dir": job["artifacts_dir"],
                    "result_path": job["result_path"],
                    "error_message": job.get("error_message"),
                }
            )
            return EXIT_INFRA_ERROR if st["status"] == "infra_error" else 0

        if job["status"] not in TERMINAL_JOB_STATUSES:
            st = get_job_status(job_id)
            if st["status"] == "queued" and st["queue_position"] is not None:
                sys.stderr.write(f"[jbox-agent] job_id={job_id} queued (position={st['queue_position']})\n")
            try:
                asyncio.run(wait_for_job(job_id))
            except KeyboardInterrupt:
                cancel_job(job_id)
                try:
                    asyncio.run(wait_for_job(job_id, timeout_sec=5.0))
                except KeyboardInterrupt:
                    pass
                sys.stderr.write(f"[jbox-agent] job_id={job_id} cancelled\n")
                return EXIT_CANCELLED

        result = get_job_result(job_id)["result"]
        _print_json(result)
        summary = (result or {}).get("summary", {})
        sys.stderr.write(
            f"[jbox-agent] run_id={(result or {}).get('run_id', job_id)} status={(result or {}).get('status')} "
            f"cells={summary.get('executed_cells', 0)}/{summary.get('code_cells', 0)} "
            f"failed={summary.get('failed_cells', 0)}\n"
        )
        return STATUS_TO_EXIT_CODE.get((result or {}).get("status", "infra_error"), EXIT_INFRA_ERROR)

    if args.command == "jobs":
        try:
            jc = args.jobs_cmd
            if jc == "list":
                all_matched = list_jobs(status=args.status, limit=100000)
                _print_json(
                    {
                        "jobs": all_matched[: max(0, args.limit)],
                        "total_matched": len(all_matched),
                        "queue": get_queue_stats(),
                    }
                )
                return 0
            if jc == "status":
                _print_json(get_job_status(args.job_id))
                return 0
            if jc == "result":
                if args.wait:
                    asyncio.run(wait_for_job(args.job_id, timeout_sec=args.timeout))
                res = get_job_result(args.job_id)
                _print_json(res)
                if args.wait and not res["ready"]:
                    return EXIT_TIMEOUT
                return 0
            if jc == "cancel":
                _print_json(cancel_job(args.job_id))
                return 0
            if jc == "gc":
                _print_json(gc_jobs(max_age_hours=args.max_age_hours))
                return 0
        except Exception as exc:
            _print_json({"error": {"ename": type(exc).__name__, "evalue": str(exc)}})
            return EXIT_INFRA_ERROR

    if args.command == "mcp":
        try:
            from .mcp_server import run_mcp_stdio

            run_mcp_stdio(workers=args.workers)
            return 0
        except Exception as exc:
            sys.stderr.write(f"[jbox-agent] mcp error: {exc}\n")
            return EXIT_INFRA_ERROR

    if args.command == "session":
        try:
            sc = args.session_cmd
            if sc == "start":
                res = asyncio.run(
                    start_session_client(
                        notebook_path=args.notebook,
                        input_files=args.input_file,
                        browser_name=args.browser,
                        idle_ttl=args.idle_ttl,
                        absolute_ttl=args.absolute_ttl,
                        cell_timeout=args.cell_timeout,
                    )
                )
                _print_json(res)
                return 0
            if sc == "exec":
                code = args.code if args.code is not None else args.code_file.read_text(encoding="utf-8")
                _print_json(asyncio.run(call_session_method(args.session_id, "exec", {"code": code})))
                return 0
            if sc == "get-cells":
                _print_json(asyncio.run(call_session_method(args.session_id, "get_cells")))
                return 0
            if sc == "set-cell":
                src = args.source if args.source is not None else args.source_file.read_text(encoding="utf-8")
                _print_json(
                    asyncio.run(
                        call_session_method(args.session_id, "set_cell", {"index": args.index, "source": src})
                    )
                )
                return 0
            if sc == "run-cell":
                _print_json(
                    asyncio.run(call_session_method(args.session_id, "run_cell", {"index": args.index}))
                )
                return 0
            if sc == "run-all":
                _print_json(asyncio.run(call_session_method(args.session_id, "run_all")))
                return 0
            if sc == "save":
                _print_json(asyncio.run(call_session_method(args.session_id, "save")))
                return 0
            if sc == "status":
                _print_json(asyncio.run(call_session_method(args.session_id, "status")))
                return 0
            if sc == "close":
                params = {"publish_to": str(args.publish_to)} if args.publish_to else {}
                _print_json(asyncio.run(call_session_method(args.session_id, "close", params)))
                return 0
            if sc == "list":
                _print_json(asyncio.run(list_sessions()))
                return 0
            if sc == "gc":
                _print_json(asyncio.run(gc_sessions(max_age_hours=args.max_age_hours)))
                return 0
        except Exception as exc:
            _print_json({"error": {"ename": "SessionError", "evalue": str(exc)}})
            return EXIT_INFRA_ERROR

    return EXIT_INFRA_ERROR


if __name__ == "__main__":
    sys.exit(main())
