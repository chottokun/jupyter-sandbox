"""Phase 2 単体テスト（ジョブストア・HoL FIFO ゲート・キャンセル・GC・成果物・CLI・MCP）。"""

from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jbox_agent import config, jobs, session
from jbox_agent.artifacts import read_artifact
from jbox_agent.cli import main as cli_main
from jbox_agent.mcp_server import (
    create_mcp_server,
    tool_cancel_job,
    tool_get_job_result,
    tool_get_job_status,
    tool_list_capabilities,
    tool_list_jobs,
    tool_read_artifact,
    tool_run_notebook,
)
from jbox_agent.runner import utc_iso
from jbox_agent.session import gc_sessions


def _setup_fake_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    runs_root = tmp_path / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JBOX_RUNS_ROOT", str(runs_root))

    srv = tmp_path / "jupyter-sandbox"
    srv.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    srv.chmod(0o755)
    monkeypatch.setenv("JBOX_SERVER_BIN", str(srv))

    jl = tmp_path / "jupyterlite"
    jl.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EJS_JUPYTERLITE_DIR", str(jl))

    nb = tmp_path / "sample.ipynb"
    nb.write_text(
        json.dumps(
            {
                "nbformat": 4,
                "nbformat_minor": 5,
                "metadata": {},
                "cells": [{"cell_type": "code", "source": "print(1)", "metadata": {}, "outputs": []}],
            }
        ),
        encoding="utf-8",
    )
    return runs_root, nb


def _fake_run_result(job_id: str, nb_path: str, status: str = "succeeded") -> dict[str, Any]:
    now = utc_iso()
    return {
        "schema_version": "1.0",
        "run_id": job_id,
        "status": status,
        "timing": {
            "started_at": now,
            "finished_at": now,
            "preload_ms": 1,
            "execution_ms": 5,
            "sync_ms": 1,
            "total_ms": 7,
        },
        "environment": {"browser_engine": "webkit"},
        "notebook": {
            "input_path": nb_path,
            "executed_path": None,
            "executed_sha256": None,
            "nbformat": 4,
            "nbformat_minor": 5,
        },
        "summary": {
            "total_cells": 1,
            "code_cells": 1,
            "executed_cells": 1,
            "failed_cells": 0 if status == "succeeded" else 1,
            "generated_files_count": 0,
            "any_output_truncated": False,
        },
        "cells": [],
        "artifacts": [],
        "policy_audit": {"strict_enforced": True, "blocked_requests_count": 0, "blocked_requests": []},
    }


def test_resolve_workers_precedence_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JBOX_WORKERS", raising=False)
    assert config.resolve_workers(None) == (1, "default")

    monkeypatch.setenv("JBOX_WORKERS", "3")
    assert config.resolve_workers(None) == (3, "env")
    assert config.resolve_workers(2) == (2, "cli")

    for bad in (0, -1, True):
        with pytest.raises(ValueError):
            config.resolve_workers(bad)  # type: ignore[arg-type]

    monkeypatch.setenv("JBOX_WORKERS", "0")
    with pytest.raises(ValueError):
        config.resolve_workers(None)

    monkeypatch.setenv("JBOX_WORKERS", "abc")
    with pytest.raises(ValueError):
        config.resolve_workers(None)


def test_job_store_lifecycle_and_atomic_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    job = jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    job_id = job["job_id"]

    assert job["status"] == "queued"
    assert job["queue_seq"] == 1
    assert job["workers_limit"] == 1
    assert job["created_at"].endswith("Z")

    def _exec_sync() -> Any:
        async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
            # 実行中に外部から cancel_requested 以外の更新や並列 update_job が来ても失われないこと
            jobs.update_job(job_id, lambda j: j.__setitem__("error_message", "note"), runs_root)
            res = _fake_run_result(job_id, request["notebook_path"], status="succeeded")
            rpath = Path(jobs.load_job(job_id, runs_root)["result_path"])
            rpath.write_text(json.dumps(res), encoding="utf-8")
            return res

        return jobs.run_job_worker(
            job_id, workers=1, runs_root=runs_root, executor=_fake_exec, poll_interval_sec=0.02
        )

    final_job = asyncio.run(_exec_sync())
    assert final_job["status"] == "succeeded"
    assert final_job["started_at"] is not None
    assert final_job["finished_at"] is not None
    assert final_job["slot_index"] == 0
    assert final_job["summary"]["executed_cells"] == 1


def test_submit_job_missing_notebook_fails_fast_infra_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, _ = _setup_fake_env(tmp_path, monkeypatch)
    missing = tmp_path / "missing.ipynb"
    job = jobs.submit_job(missing, spawn_worker=True, runs_root=runs_root)

    assert job["status"] == "infra_error"
    assert job["worker_pid"] is None
    rpath = Path(job["result_path"])
    assert rpath.is_file()
    res = json.loads(rpath.read_text(encoding="utf-8"))
    assert res["status"] == "infra_error"
    assert res["run_id"] == job["job_id"]


def test_submit_job_respects_max_queue_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    monkeypatch.setattr(jobs, "MAX_QUEUE_SIZE", 2)

    j1 = jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    j2 = jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    assert j1["status"] == "queued"
    assert j2["status"] == "queued"

    with pytest.raises(RuntimeError, match="Queue limit reached"):
        jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)


def test_gate_workers_1_enforces_strict_fifo_and_mutual_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    j2 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    j3 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)

    active = 0
    max_active = 0
    completion_order: list[str] = []

    async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.05)
        active -= 1
        completion_order.append(job_id)
        return _fake_run_result(job_id, request["notebook_path"])

    async def _run_all() -> None:
        # 逆順で起動しても queue_seq 1->2->3 の厳密 FIFO になること
        await asyncio.gather(
            jobs.run_job_worker(j3["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
            jobs.run_job_worker(j2["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
            jobs.run_job_worker(j1["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
        )

    asyncio.run(_run_all())
    assert max_active == 1
    assert completion_order == [j1["job_id"], j2["job_id"], j3["job_id"]]


def test_gate_workers_2_allows_two_concurrent_and_queues_third(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=2, spawn_worker=False, runs_root=runs_root)
    j2 = jobs.submit_job(nb, workers=2, spawn_worker=False, runs_root=runs_root)
    j3 = jobs.submit_job(nb, workers=2, spawn_worker=False, runs_root=runs_root)

    active = 0
    max_active = 0

    async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.08)
        active -= 1
        return _fake_run_result(job_id, request["notebook_path"])

    async def _run_all() -> None:
        await asyncio.gather(
            jobs.run_job_worker(j1["job_id"], 2, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
            jobs.run_job_worker(j2["job_id"], 2, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
            jobs.run_job_worker(j3["job_id"], 2, runs_root, executor=_fake_exec, poll_interval_sec=0.02),
        )

    asyncio.run(_run_all())
    assert max_active == 2


def test_gate_mixed_workers_respects_stricter_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    slots_dir = config.resolve_slots_dir(runs_root)
    slots_dir.mkdir(parents=True, exist_ok=True)

    # 別プロセスが slot-1.lock を保持中と仮定
    slot1_path = slots_dir / "slot-1.lock"
    with slot1_path.open("a+", encoding="utf-8") as slot1_f:
        fcntl.flock(slot1_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
            executed = False

            async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
                nonlocal executed
                executed = True
                return _fake_run_result(job_id, request["notebook_path"])

            async def _run_with_timeout() -> None:
                task = asyncio.create_task(
                    jobs.run_job_worker(j1["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02)
                )
                await asyncio.sleep(0.1)
                assert not executed
                # slot-1 を解放すると workers=1 ワーカーが実行へ進む
                fcntl.flock(slot1_f.fileno(), fcntl.LOCK_UN)
                await task

            asyncio.run(_run_with_timeout())
            assert executed
        finally:
            try:
                fcntl.flock(slot1_f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def test_dead_queued_worker_reconciled_without_blocking_fifo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j_dead = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    j_live = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)

    # 先頭ジョブを「起動猶予超過＋worker.lock 不在」の死亡状態にする
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    jobs.update_job(j_dead["job_id"], lambda j: j.__setitem__("created_at", old_ts), runs_root)

    async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        return _fake_run_result(job_id, request["notebook_path"])

    res_live = asyncio.run(
        jobs.run_job_worker(j_live["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02)
    )
    assert res_live["status"] == "succeeded"
    assert jobs.load_job(j_dead["job_id"], runs_root)["status"] == "crash"


def test_cancel_queued_job_skips_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    cancel_res = jobs.cancel_job(j1["job_id"], runs_root)
    assert cancel_res["accepted"] is True

    called = False

    async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        nonlocal called
        called = True
        return _fake_run_result(job_id, request["notebook_path"])

    final_job = asyncio.run(
        jobs.run_job_worker(j1["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02)
    )
    assert called is False
    assert final_job["status"] == "cancelled"
    assert Path(final_job["result_path"]).is_file()


def test_cancel_running_job_cancels_executor_and_runs_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    cleaned_up = False

    async def _slow_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleaned_up
        try:
            await asyncio.sleep(10.0)
            return _fake_run_result(job_id, request["notebook_path"])
        finally:
            cleaned_up = True

    async def _run_and_cancel() -> dict[str, Any]:
        task = asyncio.create_task(
            jobs.run_job_worker(j1["job_id"], 1, runs_root, executor=_slow_exec, poll_interval_sec=0.02)
        )
        for _ in range(50):
            if jobs.load_job(j1["job_id"], runs_root)["status"] == "running":
                break
            await asyncio.sleep(0.02)
        assert jobs.load_job(j1["job_id"], runs_root)["status"] == "running"
        c_res = jobs.cancel_job(j1["job_id"], runs_root)
        assert c_res["accepted"] is True
        return await task

    final_job = asyncio.run(_run_and_cancel())
    assert cleaned_up is True
    assert final_job["status"] == "cancelled"
    assert jobs.get_queue_stats(workers=1, runs_root=runs_root)["active_slots"] == 0


def test_cancel_terminal_job_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)

    async def _fake_exec(*, job_id: str, request: dict[str, Any]) -> dict[str, Any]:
        return _fake_run_result(job_id, request["notebook_path"])

    asyncio.run(jobs.run_job_worker(j1["job_id"], 1, runs_root, executor=_fake_exec, poll_interval_sec=0.02))
    c_res = jobs.cancel_job(j1["job_id"], runs_root)
    assert c_res["accepted"] is False
    assert c_res["status"] == "succeeded"


def test_gc_reclaims_dead_jobs_and_preserves_slots_and_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    slots_dir = config.resolve_slots_dir(runs_root)
    slots_dir.mkdir(parents=True, exist_ok=True)
    (slots_dir / "seq").write_text("5\n", encoding="utf-8")

    # 死亡ジョブと生存中アクティブジョブを投入後、死亡ジョブの created_at を猶予超過させる
    j_dead = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    j_alive = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    old_ts = (datetime.now(timezone.utc) - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    jobs.update_job(j_dead["job_id"], lambda j: j.__setitem__("created_at", old_ts), runs_root)

    wlock = runs_root / j_alive["job_id"] / "worker.lock"
    with wlock.open("a+", encoding="utf-8") as wf:
        fcntl.flock(wf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            gc_res = asyncio.run(gc_sessions(max_age_hours=0.0))
            assert j_dead["job_id"] in gc_res["cleaned_jobs"]
            assert j_dead["job_id"] in gc_res["cleaned_dirs"]
            assert slots_dir.is_dir()
            assert (slots_dir / "seq").is_file()
            assert (runs_root / j_alive["job_id"] / "job.json").is_file()
            assert jobs.load_job(j_alive["job_id"], runs_root)["status"] == "queued"
        finally:
            fcntl.flock(wf.fileno(), fcntl.LOCK_UN)


def test_read_artifact_text_paging_image_and_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    job_id = j1["job_id"]
    art_dir = Path(j1["artifacts_dir"])

    # テキスト（ページング確認）
    long_text = "あ" * 100 + "b" * 100
    (art_dir / "logs").mkdir(parents=True, exist_ok=True)
    (art_dir / "logs" / "out.txt").write_text(long_text, encoding="utf-8")

    p1 = read_artifact(job_id, "artifacts/logs/out.txt", offset_bytes=0, max_bytes=128, runs_root=runs_root)
    assert p1["kind"] == "text"
    assert p1["truncated"] is True
    assert p1["next_offset_bytes"] is not None

    p2 = read_artifact(
        job_id, "logs/out.txt", offset_bytes=p1["next_offset_bytes"], max_bytes=512, runs_root=runs_root
    )
    assert p2["truncated"] is False
    assert p1["content"] + p2["content"] == long_text

    # 画像（通常 & 4 MiB 超フォールバック）
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    (art_dir / "outputs").mkdir(parents=True, exist_ok=True)
    (art_dir / "outputs" / "plot.png").write_bytes(png_bytes)
    img_res = read_artifact(job_id, "outputs/plot.png", runs_root=runs_root)
    assert img_res["kind"] == "image"
    assert img_res["truncated"] is False
    assert base64.b64decode(img_res["image_base64"]) == png_bytes

    img_over = read_artifact(job_id, "outputs/plot.png", max_bytes=10, runs_root=runs_root)
    assert img_over["truncated"] is True
    assert img_over["reason"] == "image_exceeds_inline_limit"

    # バイナリ（auto メタのみ & base64 境界）
    (art_dir / "files").mkdir(parents=True, exist_ok=True)
    (art_dir / "files" / "data.bin").write_bytes(b"\x00\x01\x02\x03\xff")
    bin_auto = read_artifact(job_id, "files/data.bin", runs_root=runs_root)
    assert bin_auto["kind"] == "binary"
    assert bin_auto["encoding"] == "metadata_only"

    bin_b64 = read_artifact(job_id, "files/data.bin", encoding="base64", runs_root=runs_root)
    assert bin_b64["encoding"] == "base64"
    assert base64.b64decode(bin_b64["content_base64"]) == b"\x00\x01\x02\x03\xff"

    bin_over = read_artifact(job_id, "files/data.bin", encoding="base64", max_bytes=2, runs_root=runs_root)
    assert bin_over["truncated"] is True
    assert bin_over["reason"] == "binary_exceeds_inline_limit"


def test_read_artifact_blocks_path_traversal_and_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    j1 = jobs.submit_job(nb, workers=1, spawn_worker=False, runs_root=runs_root)
    job_id = j1["job_id"]
    art_dir = Path(j1["artifacts_dir"])

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")
    (art_dir / "escape_link.txt").symlink_to(secret)

    for bad_id in ("../etc", ".hidden", "bad/id", "bad\\id", "a..b"):
        with pytest.raises(ValueError):
            read_artifact(bad_id, "run_result.json", runs_root=runs_root)

    for bad_path in (
        "../secret.txt",
        "artifacts/../secret.txt",
        "/etc/passwd",
        "a\\b.txt",
        "bad\x00path",
        "escape_link.txt",
    ):
        with pytest.raises(PermissionError):
            read_artifact(job_id, bad_path, runs_root=runs_root)


def test_cli_jobs_subcommands_and_detach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)

    # capabilities --workers 2
    assert cli_main(["capabilities", "--workers", "2"]) == 0
    caps = json.loads(capsys.readouterr().out)
    assert caps["queue"]["effective_workers"] == 2
    assert caps["queue"]["workers_source"] == "cli"

    # run --detach (spawn_job_worker をモックして高速確認)
    monkeypatch.setattr(jobs, "spawn_job_worker", lambda job_id, workers, runs_root=None: 99999)
    assert cli_main(["run", str(nb), "--detach", "--workers", "1"]) == 0
    detach_out = json.loads(capsys.readouterr().out)
    job_id = detach_out["job_id"]
    assert detach_out["status"] == "queued"

    # jobs list / status / result / cancel
    assert cli_main(["jobs", "list"]) == 0
    list_out = json.loads(capsys.readouterr().out)
    assert any(j["job_id"] == job_id for j in list_out["jobs"])

    assert cli_main(["jobs", "status", job_id]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["job_id"] == job_id

    assert cli_main(["jobs", "result", job_id]) == 0
    res_out = json.loads(capsys.readouterr().out)
    assert res_out["ready"] is False

    assert cli_main(["jobs", "cancel", job_id]) == 0
    can_out = json.loads(capsys.readouterr().out)
    assert can_out["accepted"] is True

    # 不在ジョブは EXIT_INFRA_ERROR (13)
    assert cli_main(["jobs", "status", "nonexistent_job"]) == 13
    _ = capsys.readouterr()


def test_mcp_tools_direct_and_schema_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)

    async def _check() -> None:
        mcp = create_mcp_server(workers=1)
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert names == {
            "sandbox_run_notebook",
            "sandbox_get_job_status",
            "sandbox_get_job_result",
            "sandbox_cancel_job",
            "sandbox_list_jobs",
            "sandbox_list_capabilities",
            "sandbox_read_artifact",
        }

        cap_res = await tool_list_capabilities(workers=1)
        cap_json = json.loads(cap_res[0].text)
        assert cap_json["queue"]["effective_workers"] == 1

        # ワーカー起動をモックして sandbox_run_notebook → status → result → cancel → list → read_artifact を検証
        monkeypatch.setattr("jbox_agent.mcp_server.submit_job", lambda **kw: jobs.submit_job(**{**kw, "spawn_worker": False}))
        run_res = await tool_run_notebook(notebook_path=str(nb), wait_sec=0.0, workers=1)
        run_json = json.loads(run_res[0].text)
        job_id = run_json["job_id"]
        assert run_json["status"] == "queued"

        st_res = await tool_get_job_status(job_id=job_id, wait_sec=0.0)
        assert json.loads(st_res[0].text)["job_id"] == job_id

        res_res = await tool_get_job_result(job_id=job_id)
        assert json.loads(res_res[0].text)["ready"] is False

        list_res = await tool_list_jobs(workers=1)
        assert json.loads(list_res[0].text)["total_matched"] >= 1

        can_res = await tool_cancel_job(job_id=job_id)
        assert json.loads(can_res[0].text)["accepted"] is True

        # 成果物読取 (画像 ImageContent + テキスト TextContent)
        art_dir = Path(run_json["artifacts_dir"])
        (art_dir / "outputs").mkdir(parents=True, exist_ok=True)
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        (art_dir / "outputs" / "fig.png").write_bytes(png_bytes)
        art_contents = await tool_read_artifact(job_id=job_id, artifact_path="artifacts/outputs/fig.png")
        assert len(art_contents) == 2
        assert art_contents[0].type == "text"
        assert art_contents[1].type == "image"
        assert art_contents[1].mimeType == "image/png"

    asyncio.run(_check())


def test_submit_job_rejects_invalid_notebook_json(tmp_path: Path, monkeypatch) -> None:
    """submit_job は不正 JSON / 非ノートブック構造を即時 infra_error にする。"""
    _setup_fake_env(tmp_path, monkeypatch)

    nb_bad = tmp_path / "broken.ipynb"
    nb_bad.write_text("{ this is not valid json !!!", encoding="utf-8")
    job = jobs.submit_job(notebook_path=nb_bad, spawn_worker=False)
    assert job["status"] == "infra_error"
    assert "Invalid notebook JSON" in job["error_message"]
    assert "line 1 column" in job["error_message"]

    nb_not_nb = tmp_path / "not_nb.ipynb"
    nb_not_nb.write_text('{"foo": "bar"}', encoding="utf-8")
    job2 = jobs.submit_job(notebook_path=nb_not_nb, spawn_worker=False)
    assert job2["status"] == "infra_error"
    assert "'cells' must be a list" in job2["error_message"]


def test_session_status_unlocked_and_touch_activity_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """self.lock 保持中でも status が即応答し、gc_sessions が誤殺せず、touch_activity 契約を守ること。"""
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    sess_id = "sess_locked_01"
    sdir = runs_root / sess_id
    sdir.mkdir(parents=True, exist_ok=True)
    sock_path = tmp_path / "sess_locked_01.sock"

    meta = {
        "session_id": sess_id,
        "pid": 99999999,
        "socket": str(sock_path),
        "artifacts_dir": str(sdir / "artifacts"),
    }
    (sdir / "session.json").write_text(json.dumps(meta), encoding="utf-8")

    daemon = session.SessionDaemon(
        session_id=sess_id,
        notebook_path=nb,
        input_files=[],
        browser_name="webkit",
        idle_ttl=60.0,
        absolute_ttl=300.0,
        socket_path=sock_path,
    )
    daemon.last_activity = daemon.started_monotonic - 10.0
    initial_activity = daemon.last_activity

    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(session.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    async def _run() -> None:
        server = await asyncio.start_unix_server(daemon._handle_client, path=str(sock_path))
        try:
            async with daemon.lock:
                # 1. touch_activity=False では last_activity が更新されない
                resp_probe = await session._send_uds_request(
                    str(sock_path),
                    "status",
                    params={"touch_activity": False},
                    timeout_sec=1.0,
                )
                assert resp_probe["ok"] is True
                assert resp_probe["result"]["server_alive"] is False
                assert daemon.last_activity == initial_activity
                assert resp_probe["result"]["idle_elapsed_sec"] >= 9.0

                # 2. gc_sessions() はロック中でも誤殺せず、last_activity も更新しない
                gc_res = await gc_sessions(max_age_hours=24.0)
                assert sess_id not in gc_res["cleaned_sessions"]
                assert killpg_calls == []
                assert (sdir / "session.json").is_file()
                assert daemon.last_activity == initial_activity

                # 3. 既定の status 呼び出しは last_activity を更新する
                resp_default = await session._send_uds_request(
                    str(sock_path), "status", timeout_sec=1.0
                )
                assert resp_default["ok"] is True
                assert daemon.last_activity > initial_activity
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run())


def test_gc_sessions_no_retry_on_dead_socket_and_retries_once_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """死亡ソケットはリトライせず即回収し、タイムアウト時は 1 回リトライ後に回収すること。"""
    runs_root, _ = _setup_fake_env(tmp_path, monkeypatch)
    monkeypatch.setattr(session.os, "getpgid", lambda pid: pid)
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(session.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    # (A) ソケット不在 (FileNotFoundError) と接続拒否 (ConnectionRefusedError) は各 1 回で即回収
    s_missing = runs_root / "sess_missing"
    s_missing.mkdir(parents=True, exist_ok=True)
    missing_sock = tmp_path / "missing.sock"
    (s_missing / "session.json").write_text(
        json.dumps({"session_id": "sess_missing", "pid": 11111, "socket": str(missing_sock)}),
        encoding="utf-8",
    )

    s_refused = runs_root / "sess_refused"
    s_refused.mkdir(parents=True, exist_ok=True)
    refused_sock = tmp_path / "refused.sock"
    (s_refused / "session.json").write_text(
        json.dumps({"session_id": "sess_refused", "pid": 22222, "socket": str(refused_sock)}),
        encoding="utf-8",
    )

    # (B) タイムアウトする擬似 UDS サーバ
    s_hung = runs_root / "sess_hung"
    s_hung.mkdir(parents=True, exist_ok=True)
    hung_sock = tmp_path / "hung.sock"
    (s_hung / "session.json").write_text(
        json.dumps({"session_id": "sess_hung", "pid": 33333, "socket": str(hung_sock)}),
        encoding="utf-8",
    )

    calls_by_sock: dict[str, int] = {}
    orig_send = session._send_uds_request

    async def _wrapped_send(
        socket_path: str,
        method: str,
        params: dict[str, Any] | None = None,
        timeout_sec: float = 120.0,
    ) -> dict[str, Any]:
        calls_by_sock[socket_path] = calls_by_sock.get(socket_path, 0) + 1
        if socket_path == str(refused_sock):
            raise ConnectionRefusedError("refused")
        if socket_path == str(hung_sock):
            # 短縮タイムアウトで実際の無応答 UDS サーバをタイムアウトさせる
            return await orig_send(socket_path, method, params=params, timeout_sec=0.05)
        return await orig_send(socket_path, method, params=params, timeout_sec=timeout_sec)

    monkeypatch.setattr(session, "_send_uds_request", _wrapped_send)

    async def _hung_handler(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readline()
            await asyncio.sleep(2.0)
        finally:
            writer.close()

    async def _run() -> None:
        hung_server = await asyncio.start_unix_server(_hung_handler, path=str(hung_sock))
        try:
            gc_res = await gc_sessions(max_age_hours=24.0)
        finally:
            hung_server.close()
            await hung_server.wait_closed()

        assert set(gc_res["cleaned_sessions"]) == {"sess_missing", "sess_refused", "sess_hung"}
        assert calls_by_sock[str(missing_sock)] == 1
        assert calls_by_sock[str(refused_sock)] == 1
        assert calls_by_sock[str(hung_sock)] == 2
        assert not (s_missing / "session.json").is_file()
        assert not (s_refused / "session.json").is_file()
        assert not (s_hung / "session.json").is_file()

    asyncio.run(_run())


def _create_expired_terminal_job_dir(runs_root: Path, job_id: str, age_hours: float = 48.0) -> Path:
    jdir = runs_root / job_id
    jdir.mkdir(parents=True, exist_ok=True)
    (jdir / "job.json").write_text(
        json.dumps({"job_id": job_id, "status": "succeeded"}),
        encoding="utf-8",
    )
    old_time = time.time() - age_hours * 3600.0
    os.utime(jdir, (old_time, old_time))
    return jdir


def test_submit_job_auto_gc_reclaims_expired_and_throttles_within_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """submit_job 経由で期限切れ終端ジョブが自動回収され、1時間以内の2回目はスキップされること。"""
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    expired_1 = _create_expired_terminal_job_dir(runs_root, "run_expired_1")

    jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    assert not expired_1.exists()

    last_gc = config.resolve_slots_dir(runs_root) / "last_gc"
    assert last_gc.is_file()
    assert last_gc.stat().st_size > 0

    # 1 時間以内の 2 回目の submit_job ではスキップされる
    expired_2 = _create_expired_terminal_job_dir(runs_root, "run_expired_2")
    jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    assert expired_2.exists()


def test_maybe_auto_gc_skips_when_last_gc_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """last_gc に別オープン記述子が LOCK_EX を保持している場合はブロックせずスキップされること。"""
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    expired = _create_expired_terminal_job_dir(runs_root, "run_locked_skip")
    slots_dir = config.resolve_slots_dir(runs_root)
    slots_dir.mkdir(parents=True, exist_ok=True)
    last_gc = slots_dir / "last_gc"

    with last_gc.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            ran = jobs.maybe_auto_gc_jobs(runs_root=runs_root)
            assert ran is False
            assert expired.exists()
            # submit_job もブロックせずに完了する
            job = jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
            assert job["status"] == "queued"
            assert expired.exists()
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def test_auto_gc_env_controls_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JBOX_AUTO_GC と JBOX_GC_MAX_AGE_HOURS の有効値・無効値・フォールバックを検証する。"""
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    expired = _create_expired_terminal_job_dir(runs_root, "run_env_test", age_hours=48.0)

    # JBOX_AUTO_GC=0/false/no/off で抑止
    for disabled_val in ("0", "false", "no", "off", "FALSE"):
        monkeypatch.setenv("JBOX_AUTO_GC", disabled_val)
        assert config.resolve_auto_gc_enabled() is False
        assert jobs.maybe_auto_gc_jobs(runs_root=runs_root) is False
        assert expired.exists()

    monkeypatch.delenv("JBOX_AUTO_GC", raising=False)
    assert config.resolve_auto_gc_enabled() is True

    # JBOX_GC_MAX_AGE_HOURS の不正値は 24.0 にフォールバック
    for bad_val in ("abc", "-1", "-0.5", "nan", "inf", "-inf"):
        monkeypatch.setenv("JBOX_GC_MAX_AGE_HOURS", bad_val)
        assert config.resolve_gc_max_age_hours() == 24.0

    # 有効値 (例: 72.0) なら 48h のジョブは残る
    monkeypatch.setenv("JBOX_GC_MAX_AGE_HOURS", "72.0")
    assert config.resolve_gc_max_age_hours() == 72.0
    jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    assert expired.exists()


def test_auto_gc_failure_does_not_break_submit_job_or_pollute_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """gc_jobs が例外を送出しても submit_job が正常終了し、stdout が汚れないこと。"""
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)

    def _boom(*args: Any, **kwargs: Any) -> dict[str, list[str]]:
        raise RuntimeError("simulated gc failure")

    monkeypatch.setattr(jobs, "gc_jobs", _boom)

    job = jobs.submit_job(nb, spawn_worker=False, runs_root=runs_root)
    assert job["status"] == "queued"

    captured = capsys.readouterr()
    assert captured.out == ""


class _FakeSessionCore:
    def __init__(self, notebooks_dir: Path) -> None:
        self.notebooks_dir = notebooks_dir
        self.calls: list[tuple[str, tuple[Any, ...], float | None]] = []
        self.memfs_checks = 0
        self.handlers: dict[str, Any] = {}

    def is_server_alive(self) -> bool:
        return True

    async def check_memfs_warnings(self) -> list[str]:
        self.memfs_checks += 1
        return []

    async def call_bridge(
        self, method: str, *args: Any, timeout_sec: float | None = None
    ) -> Any:
        self.calls.append((method, args, timeout_sec))
        handler = self.handlers.get(method)
        if handler is None:
            return {}
        res = handler(*args, timeout_sec=timeout_sec)
        if asyncio.iscoroutine(res):
            return await res
        return res

    def policy_audit(self) -> dict[str, Any]:
        return {"blocked_requests": [], "blocked_count": 0}


def _make_daemon_with_fake_core(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    sess_id: str,
    cell_timeout: float = 10.0,
) -> tuple[session.SessionDaemon, _FakeSessionCore, Path]:
    runs_root, nb = _setup_fake_env(tmp_path, monkeypatch)
    sdir = runs_root / sess_id
    nb_dir = sdir / "notebooks"
    art_dir = sdir / "artifacts"
    nb_dir.mkdir(parents=True, exist_ok=True)
    art_dir.mkdir(parents=True, exist_ok=True)
    staged_nb = nb_dir / nb.name
    staged_nb.write_text(nb.read_text(encoding="utf-8"), encoding="utf-8")

    sock_path = tmp_path / f"{sess_id}.sock"
    daemon = session.SessionDaemon(
        session_id=sess_id,
        notebook_path=nb,
        input_files=[],
        browser_name="webkit",
        idle_ttl=60.0,
        absolute_ttl=300.0,
        socket_path=sock_path,
        cell_timeout=cell_timeout,
    )
    core = _FakeSessionCore(nb_dir)
    daemon.core = core  # type: ignore[assignment]
    daemon.staged_nb_rel = nb.name
    daemon.before_snap = {}
    return daemon, core, sock_path


def test_session_cell_timeout_validation_and_cli_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """session start --cell-timeout の CLI 解析と正値バリデーションを検証する。"""
    from jbox_agent import cli

    _, nb = _setup_fake_env(tmp_path, monkeypatch)
    parser = cli.build_parser()
    args_default = parser.parse_args(["session", "start", str(nb)])
    assert args_default.cell_timeout == 60.0

    args_custom = parser.parse_args(["session", "start", str(nb), "--cell-timeout", "12.5"])
    assert args_custom.cell_timeout == 12.5

    for bad in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            session.SessionDaemon(
                session_id="sess_bad",
                notebook_path=nb,
                input_files=[],
                browser_name="webkit",
                idle_ttl=60.0,
                absolute_ttl=300.0,
                socket_path=tmp_path / "bad.sock",
                cell_timeout=bad,
            )
        with pytest.raises(ValueError):
            asyncio.run(
                session.start_session_client(
                    notebook_path=nb,
                    input_files=[],
                    browser_name="webkit",
                    idle_ttl=60.0,
                    absolute_ttl=300.0,
                    cell_timeout=bad,
                )
            )


def test_session_run_cell_timeout_transitions_to_kernel_hung_and_close_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_cell タイムアウトで構造化 timeout 返却→ロック解放→kernel_hung→close 完了となること。"""
    daemon, core, sock_path = _make_daemon_with_fake_core(
        tmp_path, monkeypatch, sess_id="sess_hung_rc", cell_timeout=15.0
    )

    def _get_cells(*, timeout_sec: float | None = None) -> list[dict[str, Any]]:
        return [{"index": 0, "id": "c0", "type": "code", "source": "while True: pass"}]

    def _run_cell(idx: int, opts: dict[str, Any], *, timeout_sec: float | None = None) -> Any:
        raise asyncio.TimeoutError()

    def _save(*, timeout_sec: float | None = None) -> Any:
        raise asyncio.TimeoutError()

    core.handlers["getCells"] = _get_cells
    core.handlers["runCell"] = _run_cell
    core.handlers["save"] = _save

    async def _run() -> None:
        server = await asyncio.start_unix_server(daemon._handle_client, path=str(sock_path))
        try:
            # 1. run_cell がタイムアウトしても構造化結果で返り、ロックが解放される
            resp = await session._send_uds_request(
                str(sock_path), "run_cell", {"index": 0}, timeout_sec=5.0
            )
            assert resp["ok"] is True
            assert resp["result"]["status"] == "timeout"
            assert resp["result"]["error"]["ename"] == "CellTimeoutError"
            assert daemon.lock.locked() is False

            # runCell に self.cell_timeout (15.0) が渡されていること
            run_calls = [c for c in core.calls if c[0] == "runCell"]
            assert len(run_calls) == 1
            assert run_calls[0][2] == 15.0

            # 2. status が kernel_hung: True を返す
            st_resp = await session._send_uds_request(str(sock_path), "status", timeout_sec=5.0)
            assert st_resp["ok"] is True
            assert st_resp["result"]["kernel_hung"] is True
            assert st_resp["result"]["cell_timeout"] == 15.0
            assert st_resp["result"]["hung_reason"]

            # 3. 後続の実行・操作 RPC はブリッジを呼ばず即拒否される
            calls_before = len(core.calls)
            for m, p in [
                ("run_cell", {"index": 0}),
                ("exec", {"code": "1+1"}),
                ("run_all", {}),
                ("get_cells", {}),
                ("set_cell", {"index": 0, "source": "1+1"}),
                ("save", {}),
            ]:
                rej = await session._send_uds_request(str(sock_path), m, p, timeout_sec=5.0)
                assert rej["ok"] is False
                assert "hung" in rej["error"].lower()
            assert len(core.calls) == calls_before

            # 4. close は memfs/syncNow をスキップし save(5.0s) タイムアウト時も完走する
            cl_resp = await session._send_uds_request(str(sock_path), "close", {}, timeout_sec=5.0)
            assert cl_resp["ok"] is True
            assert core.memfs_checks == 0
            assert [c[0] for c in core.calls[calls_before:]] == ["save"]
            assert core.calls[-1][2] == session.HUNG_FINALIZE_SAVE_TIMEOUT_SEC
            assert daemon.stop_event.is_set() is True
            assert (daemon.artifacts_dir / "session_result.json").is_file()
            assert any("kernel is hung" in w for w in cl_resp["result"]["warnings"])
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run())


def test_session_exec_and_run_all_timeout_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exec と run_all のタイムアウト時に構造化 timeout が返り、run_all は skipped を付けず break すること。"""
    # Case A: exec timeout
    daemon_exec, core_exec, sock_exec = _make_daemon_with_fake_core(
        tmp_path, monkeypatch, sess_id="sess_hung_exec", cell_timeout=8.0
    )

    def _exec_timeout(code: str, *, timeout_sec: float | None = None) -> Any:
        raise asyncio.TimeoutError()

    core_exec.handlers["exec"] = _exec_timeout

    async def _run_exec() -> None:
        server = await asyncio.start_unix_server(daemon_exec._handle_client, path=str(sock_exec))
        try:
            resp = await session._send_uds_request(
                str(sock_exec), "exec", {"code": "while True: pass"}, timeout_sec=5.0
            )
            assert resp["ok"] is True
            assert resp["result"]["index"] == 9001
            assert resp["result"]["cell_id"] == "exec-1"
            assert resp["result"]["status"] == "timeout"
            assert resp["result"]["error"]["ename"] == "CellTimeoutError"
            assert daemon_exec.kernel_hung is True
            assert core_exec.calls[0][2] == 8.0
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run_exec())

    # Case B: run_all timeout -> cell 0 ok, cell 1 timeout, cell 2 not executed (no skipped)
    daemon_all, core_all, sock_all = _make_daemon_with_fake_core(
        tmp_path, monkeypatch, sess_id="sess_hung_all", cell_timeout=9.0
    )
    core_all.handlers["getCells"] = lambda *, timeout_sec=None: [
        {"index": 0, "id": "c0", "type": "code", "source": "x = 1"},
        {"index": 1, "id": "c1", "type": "code", "source": "while True: pass"},
        {"index": 2, "id": "c2", "type": "code", "source": "y = 2"},
    ]

    def _run_cell_all(idx: int, opts: dict[str, Any], *, timeout_sec: float | None = None) -> Any:
        if idx == 0:
            return {"outputs": [], "status": "ok"}
        if idx == 1:
            raise asyncio.TimeoutError()
        raise AssertionError("Cell 2 should not be executed after timeout")

    core_all.handlers["runCell"] = _run_cell_all

    async def _run_all() -> None:
        server = await asyncio.start_unix_server(daemon_all._handle_client, path=str(sock_all))
        try:
            resp = await session._send_uds_request(str(sock_all), "run_all", {}, timeout_sec=5.0)
            assert resp["ok"] is True
            results = resp["result"]
            assert len(results) == 2
            assert results[0]["status"] == "ok"
            assert results[1]["status"] == "timeout"
            assert results[1]["error"]["ename"] == "CellTimeoutError"
            assert daemon_all.kernel_hung is True
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run_all())


def test_session_bridge_timeouts_for_meta_and_save_rpcs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """get_cells / set_cell / save RPC に明示タイムアウトが渡り、タイムアウト時はエラー返却されること。"""
    daemon, core, sock_path = _make_daemon_with_fake_core(
        tmp_path, monkeypatch, sess_id="sess_meta_to", cell_timeout=20.0
    )
    core.handlers["getCells"] = lambda *, timeout_sec=None: (_ for _ in ()).throw(asyncio.TimeoutError())
    core.handlers["setCell"] = lambda idx, src, *, timeout_sec=None: (_ for _ in ()).throw(asyncio.TimeoutError())
    core.handlers["syncNow"] = lambda *, timeout_sec=None: (_ for _ in ()).throw(asyncio.TimeoutError())

    async def _run() -> None:
        server = await asyncio.start_unix_server(daemon._handle_client, path=str(sock_path))
        try:
            r_gc = await session._send_uds_request(str(sock_path), "get_cells", {}, timeout_sec=5.0)
            assert r_gc["ok"] is False
            assert core.calls[-1][2] == session.BRIDGE_CELL_META_TIMEOUT_SEC

            r_sc = await session._send_uds_request(
                str(sock_path), "set_cell", {"index": 0, "source": "1"}, timeout_sec=5.0
            )
            assert r_sc["ok"] is False
            assert core.calls[-1][2] == session.BRIDGE_CELL_META_TIMEOUT_SEC
            assert daemon.kernel_hung is False

            r_sv = await session._send_uds_request(str(sock_path), "save", {}, timeout_sec=5.0)
            assert r_sv["ok"] is False
            assert core.calls[-1][2] == session.BRIDGE_SYNC_TIMEOUT_SEC
            assert daemon.kernel_hung is True
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run())


def test_session_client_dynamic_uds_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """call_session_method が session.json とメソッドに応じて UDS タイムアウトを動的算出すること。"""
    runs_root, _ = _setup_fake_env(tmp_path, monkeypatch)
    recorded: list[tuple[str, float]] = []

    async def _fake_send(
        socket_path: str,
        method: str,
        params: dict[str, Any] | None = None,
        timeout_sec: float = 120.0,
    ) -> dict[str, Any]:
        recorded.append((method, timeout_sec))
        return {"ok": True, "result": {}}

    monkeypatch.setattr(session, "_send_uds_request", _fake_send)

    # 1. cell_timeout=180.0
    s1 = runs_root / "sess_dyn_180"
    s1.mkdir(parents=True, exist_ok=True)
    (s1 / "session.json").write_text(
        json.dumps({"socket": "/tmp/s1.sock", "cell_timeout": 180.0, "absolute_ttl": 3600.0}),
        encoding="utf-8",
    )
    asyncio.run(session.call_session_method("sess_dyn_180", "run_cell", {"index": 0}))
    asyncio.run(session.call_session_method("sess_dyn_180", "exec", {"code": "1"}))
    assert recorded[-2] == ("run_cell", 210.0)
    assert recorded[-1] == ("exec", 210.0)

    # 2. cell_timeout=60.0 across all methods
    s2 = runs_root / "sess_dyn_60"
    s2.mkdir(parents=True, exist_ok=True)
    (s2 / "session.json").write_text(
        json.dumps({"socket": "/tmp/s2.sock", "cell_timeout": 60.0, "absolute_ttl": 3600.0}),
        encoding="utf-8",
    )
    for m in ("run_all", "save", "close", "get_cells", "set_cell", "status"):
        asyncio.run(session.call_session_method("sess_dyn_60", m, {}))
    expected = {
        "run_all": 630.0,
        "save": 90.0,
        "close": 90.0,
        "get_cells": 30.0,
        "set_cell": 30.0,
        "status": 10.0,
    }
    for m, t in recorded[-6:]:
        assert t == expected[m]

    # 3. legacy session.json without cell_timeout -> fallback 60.0 -> run_cell=90.0
    s3 = runs_root / "sess_dyn_legacy"
    s3.mkdir(parents=True, exist_ok=True)
    (s3 / "session.json").write_text(json.dumps({"socket": "/tmp/s3.sock"}), encoding="utf-8")
    asyncio.run(session.call_session_method("sess_dyn_legacy", "run_cell", {"index": 0}))
    assert recorded[-1] == ("run_cell", 90.0)
