"""バッチ実行ジョブストア・同時実行ゲート（HoL FIFO + flock）・デタッチワーカー。"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    AUTO_GC_INTERVAL_SEC,
    DEFAULT_WORKERS,
    JOB_POLL_INTERVAL_SEC,
    MAX_QUEUE_SIZE,
    WORKER_SPAWN_GRACE_SEC,
    resolve_auto_gc_enabled,
    resolve_gc_max_age_hours,
    resolve_jupyterlite_dir,
    resolve_runs_root,
    resolve_server_bin,
    resolve_slots_dir,
    resolve_workers,
)
from .runner import run_notebook, utc_iso
from .sandbox import make_run_id, read_jupyterlite_environment
from .staging import validate_notebook_file

ACTIVE_JOB_STATUSES = frozenset({"queued", "running"})
TERMINAL_JOB_STATUSES = frozenset(
    {"succeeded", "cell_error", "timeout", "crash", "infra_error", "cancelled"}
)

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_job_id(job_id: str) -> str:
    """job_id の形式を検証する（パストラバーサル文字を拒否）。"""
    if not isinstance(job_id, str) or ".." in job_id or not _JOB_ID_RE.fullmatch(job_id):
        raise ValueError(f"Invalid job_id: {job_id!r}")
    return job_id


def job_dir(job_id: str, runs_root: Path | None = None) -> Path:
    """ジョブディレクトリのパスを返す。"""
    validate_job_id(job_id)
    root = runs_root if runs_root is not None else resolve_runs_root()
    return root / job_id


def _atomic_write_text(target: Path, text: str) -> None:
    tmp = target.parent / f"{target.name}.tmp.{os.getpid()}"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    _atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2))


def _parse_utc_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return None


def load_job(job_id: str, runs_root: Path | None = None) -> dict[str, Any]:
    """job.json を読み込む。不在時は FileNotFoundError。"""
    jpath = job_dir(job_id, runs_root) / "job.json"
    if not jpath.is_file():
        raise FileNotFoundError(f"Job not found: {job_id}")
    return json.loads(jpath.read_text(encoding="utf-8"))


def update_job(
    job_id: str,
    mutator: Callable[[dict[str, Any]], None],
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """job.lock の内側で job.json を原子的に Read-Modify-Write する。"""
    jdir = job_dir(job_id, runs_root)
    jpath = jdir / "job.json"
    if not jpath.is_file():
        raise FileNotFoundError(f"Job not found: {job_id}")
    lock_path = jdir / "job.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
        try:
            job = json.loads(jpath.read_text(encoding="utf-8"))
            mutator(job)
            job["updated_at"] = utc_iso()
            _atomic_write_json(jpath, job)
            return job
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _gate_lock(runs_root: Path | None = None) -> Iterator[Path]:
    """`.slots/gate.lock` を排他獲得する短時間コンテキストマネージャ。"""
    slots_dir = resolve_slots_dir(runs_root)
    slots_dir.mkdir(parents=True, exist_ok=True)
    gate_path = slots_dir / "gate.lock"
    with gate_path.open("a+", encoding="utf-8") as gate_f:
        fcntl.flock(gate_f.fileno(), fcntl.LOCK_EX)
        try:
            yield slots_dir
        finally:
            fcntl.flock(gate_f.fileno(), fcntl.LOCK_UN)


def _next_queue_seq(slots_dir: Path, root: Path) -> int:
    """`.slots/seq` を単調インクリメントして返す（`_gate_lock` 内で呼ぶ）。"""
    seq_path = slots_dir / "seq"
    current: int | None = None
    if seq_path.is_file():
        with contextlib.suppress(ValueError, OSError):
            current = int(seq_path.read_text(encoding="utf-8").strip())
    if current is None:
        max_seq = 0
        if root.is_dir():
            for entry in root.iterdir():
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                jpath = entry / "job.json"
                if jpath.is_file():
                    with contextlib.suppress(Exception):
                        data = json.loads(jpath.read_text(encoding="utf-8"))
                        max_seq = max(max_seq, int(data.get("queue_seq") or 0))
        current = max_seq
    nxt = current + 1
    _atomic_write_text(seq_path, f"{nxt}\n")
    return nxt


def _try_acquire_nonblocking(path: Path) -> Any | None:
    """非ブロッキングで排他ロックを試行し、成功時は開いたファイルオブジェクトを返す。"""
    f = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def _count_locked_slots(slots_dir: Path) -> int:
    """現在ロック保持中の `slot-*.lock` 数を数える（`_gate_lock` 内で呼ぶ）。"""
    if not slots_dir.is_dir():
        return 0
    locked = 0
    for p in slots_dir.glob("slot-*.lock"):
        f = _try_acquire_nonblocking(p)
        if f is None:
            locked += 1
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            f.close()
    return locked


def _build_minimal_run_result(job: dict[str, Any], status: str, error_message: str | None) -> dict[str, Any]:
    """キャンセル・クラッシュ確定時に最小の RunResult v1.0 互換 JSON を生成する。"""
    req = job.get("request", {})
    now = utc_iso()
    started = job.get("started_at") or job.get("created_at") or now
    started_ts = _parse_utc_iso(started)
    now_ts = time.time()
    total_ms = max(0, int((now_ts - started_ts) * 1000)) if started_ts is not None else 0
    jl_dir = resolve_jupyterlite_dir()
    env_info = read_jupyterlite_environment(jl_dir)
    env_info["browser_engine"] = req.get("browser_name", "webkit")
    return {
        "schema_version": "1.0",
        "run_id": job["run_id"],
        "status": status,
        "error_message": error_message,
        "timing": {
            "started_at": started,
            "finished_at": now,
            "preload_ms": 0,
            "execution_ms": 0,
            "sync_ms": 0,
            "total_ms": total_ms,
        },
        "environment": env_info,
        "notebook": {
            "input_path": req.get("notebook_path", ""),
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
        "policy_audit": {
            "strict_enforced": True,
            "blocked_requests_count": 0,
            "blocked_requests": [],
        },
    }


def _ensure_terminal_run_result(job: dict[str, Any], status: str, error_message: str | None) -> None:
    rpath = Path(job["result_path"])
    if not rpath.is_file():
        rpath.parent.mkdir(parents=True, exist_ok=True)
        res = _build_minimal_run_result(job, status, error_message)
        _atomic_write_json(rpath, res)


def is_worker_alive(job: dict[str, Any], runs_root: Path | None = None) -> bool:
    """`worker.lock` と起動猶予によりワーカー生存を判定する。"""
    if job.get("status") in TERMINAL_JOB_STATUSES:
        return False

    jdir = job_dir(job["job_id"], runs_root)
    wlock = jdir / "worker.lock"
    if wlock.exists():
        f = _try_acquire_nonblocking(wlock)
        if f is None:
            return True
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        f.close()

    if job.get("worker_pid") is None:
        created_ts = _parse_utc_iso(job.get("created_at"))
        if created_ts is not None and (time.time() - created_ts) < WORKER_SPAWN_GRACE_SEC:
            return True

    return False


def reconcile_job(job_id: str, runs_root: Path | None = None) -> dict[str, Any]:
    """死亡ワーカーの非終端ジョブを crash / cancelled へ遷移させて回収する。"""
    job = load_job(job_id, runs_root)
    if job.get("status") in TERMINAL_JOB_STATUSES:
        return job
    if is_worker_alive(job, runs_root):
        return job

    def _mutate(j: dict[str, Any]) -> None:
        if j.get("status") in TERMINAL_JOB_STATUSES:
            return
        if j.get("cancel_requested"):
            j["status"] = "cancelled"
            j["error_message"] = "Job cancelled (worker exited)"
        else:
            j["status"] = "crash"
            j["error_message"] = "Job worker terminated unexpectedly"
        j["finished_at"] = utc_iso()

    updated = update_job(job_id, _mutate, runs_root)
    if updated.get("status") in {"cancelled", "crash"}:
        _ensure_terminal_run_result(updated, updated["status"], updated.get("error_message"))
    return updated


def _iter_job_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    dirs: list[Path] = []
    for entry in root.iterdir():
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        if (entry / "job.json").is_file():
            dirs.append(entry)
    return dirs


def reconcile_all_jobs(runs_root: Path | None = None) -> list[dict[str, Any]]:
    """全ジョブを走査し、死亡ワーカーを回収した上で一覧を返す。"""
    root = runs_root if runs_root is not None else resolve_runs_root()
    jobs: list[dict[str, Any]] = []
    for entry in _iter_job_dirs(root):
        with contextlib.suppress(Exception):
            job = json.loads((entry / "job.json").read_text(encoding="utf-8"))
            if job.get("status") in ACTIVE_JOB_STATUSES:
                job = reconcile_job(entry.name, root)
            jobs.append(job)
    return jobs


def get_queue_stats(
    workers: int | None = None,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """現在のキュー状態と有効 `workers` 数を返す。"""
    effective_workers, source = resolve_workers(workers)
    root = runs_root if runs_root is not None else resolve_runs_root()
    jobs = reconcile_all_jobs(root)
    running_count = sum(1 for j in jobs if j.get("status") == "running")
    queued_count = sum(1 for j in jobs if j.get("status") == "queued")
    slots_dir = resolve_slots_dir(root)
    active_slots = _count_locked_slots(slots_dir) if slots_dir.is_dir() else 0
    return {
        "default_workers": DEFAULT_WORKERS,
        "effective_workers": effective_workers,
        "workers_source": source,
        "max_queue_size": MAX_QUEUE_SIZE,
        "running_count": running_count,
        "queued_count": queued_count,
        "active_slots": active_slots,
        "scope": "batch_run_only",
    }


def spawn_job_worker(job_id: str, workers: int, runs_root: Path | None = None) -> int:
    """デタッチワーカープロセスを起動し PID を返す（stdin/stdout/stderr を MCP stdio から完全分離）。"""
    validate_job_id(job_id)
    jdir = job_dir(job_id, runs_root)
    jdir.mkdir(parents=True, exist_ok=True)
    log_path = jdir / "worker.log"
    env = os.environ.copy()
    if runs_root is not None:
        env["JBOX_RUNS_ROOT"] = str(runs_root)
    with log_path.open("a", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            [sys.executable, "-m", "jbox_agent.jobs", "--worker", job_id, "--workers", str(workers)],
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
            env=env,
        )
    return proc.pid


def submit_job(
    notebook_path: Path,
    input_files: list[Path] | None = None,
    out_dir: Path | None = None,
    timeout_sec: float = 300.0,
    cell_timeout_sec: float = 60.0,
    browser_name: str = "webkit",
    stop_on_error: bool = True,
    publish_to: Path | None = None,
    workers: int | None = None,
    spawn_worker: bool = True,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """ジョブを投入する（事前検証失敗時は即座に infra_error 確定）。"""
    effective_workers, _ = resolve_workers(workers)
    root = runs_root if runs_root is not None else resolve_runs_root()
    root.mkdir(parents=True, exist_ok=True)
    maybe_auto_gc_jobs(root)

    all_jobs = reconcile_all_jobs(root)
    active_count = sum(1 for j in all_jobs if j.get("status") in ACTIVE_JOB_STATUSES)
    if active_count >= MAX_QUEUE_SIZE:
        raise RuntimeError(f"Queue limit reached (max_queue_size={MAX_QUEUE_SIZE})")

    job_id = make_run_id("run")
    jdir = root / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    artifacts_dir = out_dir.expanduser().resolve() if out_dir is not None else (jdir / "artifacts").resolve()
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    result_path = artifacts_dir / "run_result.json"

    nb_resolved = notebook_path.expanduser().resolve()
    resolved_inputs = [f.expanduser().resolve() for f in (input_files or [])]

    validation_error: str | None = None
    if not nb_resolved.is_file():
        validation_error = f"Input notebook not found: {notebook_path}"
    else:
        try:
            validate_notebook_file(nb_resolved)
        except ValueError as exc:
            validation_error = str(exc)
        if validation_error is None:
            for orig, res_f in zip(input_files or [], resolved_inputs):
                if not res_f.exists():
                    validation_error = f"Input file not found: {orig}"
                    break
        if validation_error is None and resolve_server_bin() is None:
            validation_error = "Server binary not found (checked JBOX_SERVER_BIN, release target, PATH)"
        if validation_error is None and resolve_jupyterlite_dir() is None:
            validation_error = "JupyterLite directory not found (checked EJS_JUPYTERLITE_DIR, ./jupyterlite)"

    request_obj: dict[str, Any] = {
        "notebook_path": str(nb_resolved),
        "input_files": [str(p) for p in resolved_inputs],
        "out_dir": str(out_dir.expanduser().resolve()) if out_dir is not None else None,
        "timeout_sec": float(timeout_sec),
        "cell_timeout_sec": float(cell_timeout_sec),
        "browser_name": browser_name,
        "stop_on_error": bool(stop_on_error),
        "publish_to": str(publish_to.expanduser().resolve()) if publish_to is not None else None,
    }

    if validation_error is not None:
        now = utc_iso()
        job: dict[str, Any] = {
            "schema_version": "1.0",
            "job_id": job_id,
            "run_id": job_id,
            "queue_seq": 0,
            "status": "infra_error",
            "cancel_requested": False,
            "cancel_requested_at": None,
            "created_at": now,
            "started_at": now,
            "finished_at": now,
            "updated_at": now,
            "worker_pid": None,
            "slot_index": None,
            "workers_limit": effective_workers,
            "request": request_obj,
            "artifacts_dir": str(artifacts_dir),
            "result_path": str(result_path),
            "error_message": validation_error,
            "summary": None,
        }
        res = _build_minimal_run_result(job, "infra_error", validation_error)
        job["summary"] = res["summary"]
        _atomic_write_json(result_path, res)
        _atomic_write_json(jdir / "job.json", job)
        return job

    with _gate_lock(root) as slots_dir:
        queue_seq = _next_queue_seq(slots_dir, root)
        now = utc_iso()
        job = {
            "schema_version": "1.0",
            "job_id": job_id,
            "run_id": job_id,
            "queue_seq": queue_seq,
            "status": "queued",
            "cancel_requested": False,
            "cancel_requested_at": None,
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "updated_at": now,
            "worker_pid": None,
            "slot_index": None,
            "workers_limit": effective_workers,
            "request": request_obj,
            "artifacts_dir": str(artifacts_dir),
            "result_path": str(result_path),
            "error_message": None,
            "summary": None,
        }
        _atomic_write_json(jdir / "job.json", job)

    if spawn_worker:
        spawn_job_worker(job_id, effective_workers, runs_root=root)

    return job


def _compute_queue_position(job: dict[str, Any], all_jobs: list[dict[str, Any]]) -> int | None:
    if job.get("status") != "queued" or job.get("cancel_requested"):
        return None
    queued = [
        j
        for j in all_jobs
        if j.get("status") == "queued" and not j.get("cancel_requested")
    ]
    queued.sort(key=lambda j: (int(j.get("queue_seq") or 0), j.get("created_at") or "", j.get("job_id") or ""))
    for idx, j in enumerate(queued, start=1):
        if j.get("job_id") == job.get("job_id"):
            return idx
    return None


def _enrich_job_status(job: dict[str, Any], all_jobs: list[dict[str, Any]]) -> dict[str, Any]:
    status = job.get("status")
    is_terminal = status in TERMINAL_JOB_STATUSES
    qpos = _compute_queue_position(job, all_jobs) if not is_terminal else None

    start_ts = _parse_utc_iso(job.get("started_at") or job.get("created_at"))
    end_ts = _parse_utc_iso(job.get("finished_at")) if is_terminal else time.time()
    elapsed_ms = 0
    if start_ts is not None and end_ts is not None:
        elapsed_ms = max(0, int((end_ts - start_ts) * 1000))

    enriched = dict(job)
    enriched["queue_position"] = qpos
    enriched["is_terminal"] = is_terminal
    enriched["elapsed_ms"] = elapsed_ms
    return enriched


def get_job_status(job_id: str, runs_root: Path | None = None) -> dict[str, Any]:
    """ジョブの現在状態と動的算出フィールド（queue_position, is_terminal, elapsed_ms）を返す。"""
    job = reconcile_job(job_id, runs_root)
    all_jobs = reconcile_all_jobs(runs_root)
    return _enrich_job_status(job, all_jobs)


def get_job_result(job_id: str, runs_root: Path | None = None) -> dict[str, Any]:
    """統一エンベロープでジョブ結果を返す（未完了時は ready=False, result=None）。"""
    job = reconcile_job(job_id, runs_root)
    status = job.get("status")
    if status not in TERMINAL_JOB_STATUSES:
        qpos = _compute_queue_position(job, reconcile_all_jobs(runs_root))
        return {
            "job_id": job_id,
            "status": status,
            "ready": False,
            "queue_position": qpos,
            "result": None,
        }

    rpath = Path(job["result_path"])
    result_obj = json.loads(rpath.read_text(encoding="utf-8")) if rpath.is_file() else None
    return {
        "job_id": job_id,
        "status": status,
        "ready": True,
        "queue_position": None,
        "result": result_obj,
    }


def list_jobs(
    status: str | None = None,
    limit: int = 50,
    runs_root: Path | None = None,
) -> list[dict[str, Any]]:
    """ジョブ一覧を新しい順（created_at 降順）で返す。"""
    all_jobs = reconcile_all_jobs(runs_root)
    all_jobs.sort(
        key=lambda j: (j.get("created_at") or "", int(j.get("queue_seq") or 0)),
        reverse=True,
    )
    filtered = [j for j in all_jobs if status is None or j.get("status") == status]
    return [_enrich_job_status(j, all_jobs) for j in filtered[: max(0, limit)]]


def cancel_job(job_id: str, runs_root: Path | None = None) -> dict[str, Any]:
    """queued または running ジョブにキャンセル要求を発行する（終端済みは非破壊・べき等）。"""
    job = reconcile_job(job_id, runs_root)
    if job.get("status") in TERMINAL_JOB_STATUSES:
        return {
            "job_id": job_id,
            "status": job["status"],
            "cancel_requested": bool(job.get("cancel_requested")),
            "accepted": False,
            "message": f"Job is already in terminal state '{job['status']}'",
        }

    now = utc_iso()

    def _mutate(j: dict[str, Any]) -> None:
        if j.get("status") in TERMINAL_JOB_STATUSES:
            return
        j["cancel_requested"] = True
        if not j.get("cancel_requested_at"):
            j["cancel_requested_at"] = now

    updated = update_job(job_id, _mutate, runs_root)
    if updated.get("status") in TERMINAL_JOB_STATUSES:
        return {
            "job_id": job_id,
            "status": updated["status"],
            "cancel_requested": bool(updated.get("cancel_requested")),
            "accepted": False,
            "message": f"Job is already in terminal state '{updated['status']}'",
        }

    return {
        "job_id": job_id,
        "status": updated["status"],
        "cancel_requested": True,
        "accepted": True,
        "message": "Cancellation requested.",
    }


async def wait_for_job(
    job_id: str,
    timeout_sec: float | None = None,
    poll_interval_sec: float = 0.3,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """ジョブが終端状態になるまで待機し、最新ステータスを返す。"""
    deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
    while True:
        st = get_job_status(job_id, runs_root=runs_root)
        if st["is_terminal"]:
            return st
        if deadline is not None and time.monotonic() >= deadline:
            return st
        sleep_for = poll_interval_sec
        if deadline is not None:
            sleep_for = min(sleep_for, max(0.01, deadline - time.monotonic()))
        await asyncio.sleep(sleep_for)


def _is_gc_fresh(last_gc_path: Path, now: float, interval_sec: float) -> bool:
    """last_gc が存在し、サイズ > 0 で、経過時間 < interval_sec の場合 True。"""
    try:
        st = last_gc_path.stat()
    except OSError:
        return False
    return st.st_size > 0 and (now - st.st_mtime) < interval_sec


def maybe_auto_gc_jobs(
    runs_root: Path | None = None,
    interval_sec: float = AUTO_GC_INTERVAL_SEC,
) -> bool:
    """前回から interval_sec 経過していれば非ブロッキング flock で gc_jobs() を実行する。"""
    try:
        if not resolve_auto_gc_enabled():
            return False

        root = runs_root if runs_root is not None else resolve_runs_root()
        slots_dir = resolve_slots_dir(root)
        last_gc_path = slots_dir / "last_gc"

        now = time.time()
        if _is_gc_fresh(last_gc_path, now, interval_sec):
            return False

        slots_dir.mkdir(parents=True, exist_ok=True)
        with last_gc_path.open("a+", encoding="utf-8") as lf:
            try:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False

            try:
                now = time.time()
                if _is_gc_fresh(last_gc_path, now, interval_sec):
                    return False

                max_age_hours = resolve_gc_max_age_hours()
                gc_jobs(max_age_hours=max_age_hours, runs_root=root)

                lf.seek(0)
                lf.truncate()
                lf.write(f"{utc_iso()}\n")
                lf.flush()
                return True
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception:
        return False


def gc_jobs(
    max_age_hours: float = 24.0,
    runs_root: Path | None = None,
) -> dict[str, list[str]]:
    """死亡ワーカーのジョブ回収と、期限切れ終端ジョブディレクトリの削除を行う。"""
    root = runs_root if runs_root is not None else resolve_runs_root()
    cleaned_jobs: list[str] = []
    cleaned_dirs: list[str] = []
    if not root.is_dir():
        return {"cleaned_jobs": cleaned_jobs, "cleaned_dirs": cleaned_dirs}

    cutoff = time.time() - max_age_hours * 3600.0
    for entry in _iter_job_dirs(root):
        jpath = entry / "job.json"
        try:
            job = json.loads(jpath.read_text(encoding="utf-8"))
        except Exception:
            continue

        if job.get("status") in ACTIVE_JOB_STATUSES:
            if not is_worker_alive(job, root):
                pid = job.get("worker_pid")
                if isinstance(pid, int):
                    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                        os.killpg(os.getpgid(pid), signal.SIGKILL)

                def _mutate(j: dict[str, Any]) -> None:
                    if j.get("status") in TERMINAL_JOB_STATUSES:
                        return
                    if j.get("cancel_requested"):
                        j["status"] = "cancelled"
                        j["error_message"] = "Job cancelled (reclaimed by gc)"
                    else:
                        j["status"] = "crash"
                        j["error_message"] = "Job worker terminated unexpectedly (reclaimed by gc)"
                    j["finished_at"] = utc_iso()

                updated = update_job(entry.name, _mutate, root)
                _ensure_terminal_run_result(updated, updated["status"], updated.get("error_message"))
                cleaned_jobs.append(entry.name)
                job = updated

        if job.get("status") in TERMINAL_JOB_STATUSES:
            with contextlib.suppress(OSError):
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
                    cleaned_dirs.append(entry.name)

    return {"cleaned_jobs": cleaned_jobs, "cleaned_dirs": cleaned_dirs}


async def _default_executor(
    *,
    job_id: str,
    request: dict[str, Any],
) -> dict[str, Any]:
    out_dir = Path(request["out_dir"]) if request.get("out_dir") else None
    publish_to = Path(request["publish_to"]) if request.get("publish_to") else None
    input_files = [Path(p) for p in request.get("input_files", [])]
    return await run_notebook(
        notebook_path=Path(request["notebook_path"]),
        input_files=input_files,
        out_dir=out_dir,
        timeout_sec=float(request.get("timeout_sec", 300.0)),
        cell_timeout_sec=float(request.get("cell_timeout_sec", 60.0)),
        browser_name=str(request.get("browser_name", "webkit")),
        stop_on_error=bool(request.get("stop_on_error", True)),
        publish_to=publish_to,
        run_id=job_id,
    )


async def run_job_worker(
    job_id: str,
    workers: int,
    runs_root: Path | None = None,
    executor: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    poll_interval_sec: float = JOB_POLL_INTERVAL_SEC,
) -> dict[str, Any]:
    """ワーカー本体: worker.lock 保持 → HoL FIFO ゲート通過 → 実行/キャンセル監視。"""
    validate_job_id(job_id)
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")

    root = runs_root if runs_root is not None else resolve_runs_root()
    jdir = job_dir(job_id, root)
    jdir.mkdir(parents=True, exist_ok=True)
    wlock_path = jdir / "worker.lock"
    worker_lock_f = _try_acquire_nonblocking(wlock_path)
    if worker_lock_f is None:
        raise RuntimeError(f"Worker lock already held for job {job_id}")

    slot_lock_f: Any | None = None
    sigterm_received = False
    run_task: asyncio.Task[dict[str, Any]] | None = None

    def _on_sigterm(_signum: int, _frame: Any) -> None:
        nonlocal sigterm_received
        sigterm_received = True
        if run_task is not None and not run_task.done():
            run_task.cancel()

    prev_sigterm: Any = None
    installed_sigterm = False
    with contextlib.suppress(ValueError, RuntimeError):
        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
        installed_sigterm = True

    try:
        job = update_job(
            job_id,
            lambda j: j.__setitem__("worker_pid", os.getpid()),
            root,
        )

        # Phase 1: HoL FIFO ゲート待機
        while True:
            acquired_slot = False
            with _gate_lock(root) as slots_dir:
                job = load_job(job_id, root)
                if job.get("status") in TERMINAL_JOB_STATUSES:
                    return job
                if job.get("cancel_requested") or sigterm_received:
                    def _cancel_queued(j: dict[str, Any]) -> None:
                        j["status"] = "cancelled"
                        j["error_message"] = "Job cancelled while queued"
                        j["finished_at"] = utc_iso()

                    cancelled = update_job(job_id, _cancel_queued, root)
                    _ensure_terminal_run_result(cancelled, "cancelled", cancelled.get("error_message"))
                    return cancelled

                # 非終端ジョブの死亡ワーカー回収
                for entry in _iter_job_dirs(root):
                    if entry.name == job_id:
                        continue
                    with contextlib.suppress(Exception):
                        other = json.loads((entry / "job.json").read_text(encoding="utf-8"))
                        if other.get("status") in ACTIVE_JOB_STATUSES:
                            reconcile_job(entry.name, root)

                # 自身より若い queue_seq の未キャンセル queued ジョブがいれば待機
                my_key = (
                    int(job.get("queue_seq") or 0),
                    job.get("created_at") or "",
                    job.get("job_id") or "",
                )
                ahead_exists = False
                for entry in _iter_job_dirs(root):
                    if entry.name == job_id:
                        continue
                    with contextlib.suppress(Exception):
                        other = json.loads((entry / "job.json").read_text(encoding="utf-8"))
                        if other.get("status") == "queued" and not other.get("cancel_requested"):
                            other_key = (
                                int(other.get("queue_seq") or 0),
                                other.get("created_at") or "",
                                other.get("job_id") or "",
                            )
                            if other_key < my_key:
                                ahead_exists = True
                                break

                if not ahead_exists:
                    locked_slots = _count_locked_slots(slots_dir)
                    if locked_slots < workers:
                        for idx in range(workers):
                            cand = _try_acquire_nonblocking(slots_dir / f"slot-{idx}.lock")
                            if cand is not None:
                                slot_lock_f = cand
                                slot_idx = idx
                                acquired_slot = True
                                break
                        if acquired_slot:
                            def _start_running(j: dict[str, Any]) -> None:
                                j["status"] = "running"
                                j["started_at"] = utc_iso()
                                j["slot_index"] = slot_idx

                            job = update_job(job_id, _start_running, root)

            if acquired_slot:
                break
            await asyncio.sleep(poll_interval_sec)

        # Phase 2: 実行 + キャンセル監視
        exec_fn = executor or _default_executor
        run_task = asyncio.create_task(exec_fn(job_id=job_id, request=job["request"]))

        async def _cancel_watcher() -> None:
            while not run_task.done():
                await asyncio.sleep(poll_interval_sec)
                if sigterm_received:
                    run_task.cancel()
                    return
                with contextlib.suppress(Exception):
                    cur = load_job(job_id, root)
                    if cur.get("cancel_requested"):
                        run_task.cancel()
                        return

        watcher_task = asyncio.create_task(_cancel_watcher())
        try:
            result = await run_task
            watcher_task.cancel()
            with contextlib.suppress(BaseException):
                await watcher_task

            def _finish_ok(j: dict[str, Any]) -> None:
                j["status"] = result["status"]
                j["finished_at"] = result["timing"]["finished_at"]
                j["error_message"] = result.get("error_message")
                j["summary"] = result.get("summary")

            return update_job(job_id, _finish_ok, root)

        except asyncio.CancelledError:
            watcher_task.cancel()
            with contextlib.suppress(BaseException):
                await watcher_task

            def _finish_cancel(j: dict[str, Any]) -> None:
                j["status"] = "cancelled"
                j["finished_at"] = utc_iso()
                j["error_message"] = "Job cancelled"

            cancelled = update_job(job_id, _finish_cancel, root)
            _ensure_terminal_run_result(cancelled, "cancelled", cancelled.get("error_message"))
            return cancelled

        except Exception as exc:
            watcher_task.cancel()
            with contextlib.suppress(BaseException):
                await watcher_task

            err_msg = str(exc)

            def _finish_crash(j: dict[str, Any]) -> None:
                j["status"] = "crash"
                j["finished_at"] = utc_iso()
                j["error_message"] = err_msg

            crashed = update_job(job_id, _finish_crash, root)
            _ensure_terminal_run_result(crashed, "crash", err_msg)
            return crashed

    finally:
        if installed_sigterm:
            with contextlib.suppress(ValueError, RuntimeError):
                signal.signal(signal.SIGTERM, prev_sigterm)
        if slot_lock_f is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(slot_lock_f.fileno(), fcntl.LOCK_UN)
                slot_lock_f.close()
        with contextlib.suppress(OSError):
            fcntl.flock(worker_lock_f.fileno(), fcntl.LOCK_UN)
            worker_lock_f.close()


def _worker_main() -> None:
    parser = argparse.ArgumentParser(description="jbox-agent detached job worker")
    parser.add_argument("--worker", required=True, help="job_id")
    parser.add_argument("--workers", type=int, required=True, help="concurrency limit")
    args = parser.parse_args()
    asyncio.run(run_job_worker(job_id=args.worker, workers=args.workers))


if __name__ == "__main__":
    _worker_main()
