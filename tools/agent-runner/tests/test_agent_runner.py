"""jbox-agent の単体テスト（切り詰め・traceback 整形・スナップショット差分・終了コード）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# tools/agent-runner/src を import パスへ追加
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jbox_agent.cli import main
from jbox_agent.config import (
    CELL_INLINE_STREAM_LIMIT_BYTES,
    EXIT_CANCELLED,
    EXIT_CELL_ERROR,
    EXIT_CRASH,
    EXIT_INFRA_ERROR,
    EXIT_SUCCEEDED,
    EXIT_TIMEOUT,
    NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES,
    RUN_INLINE_STREAM_LIMIT_BYTES,
    STATUS_TO_EXIT_CODE,
)
from jbox_agent.outputs import (
    cap_stream_text,
    enforce_notebook_caps,
    format_error,
    normalize_ename,
    strip_ansi,
)
from jbox_agent.sandbox import SandboxCore, extract_csp_blocked_url
from jbox_agent.staging import (
    compute_snapshot_diff,
    non_destructive_copy,
    snapshot_directory,
    stage_inputs,
)


def test_cap_stream_text_truncates_over_16kib_and_writes_full_log(tmp_path: Path) -> None:
    """16 KiB 超過時に先頭 8 KiB + 末尾 8 KiB へ切り詰め、全文を artifacts/logs に保存する。"""
    artifacts_dir = tmp_path / "artifacts"
    big_text = ("A" * 10000) + ("Z" * 10000)

    capped, remaining = cap_stream_text(
        big_text, "stdout", cell_index=3, artifacts_dir=artifacts_dir, remaining_run_budget=RUN_INLINE_STREAM_LIMIT_BYTES
    )

    assert capped["truncated"] is True
    assert capped["truncation_layer"] == "api"
    assert capped["bytes_total"] == 20000
    assert capped["bytes_returned"] < 20000
    assert capped["text"].startswith("AAAA")
    assert capped["text"].endswith("ZZZZ")
    assert "truncated" in capped["text"]
    assert capped["full_artifact_ref"] == "artifacts/logs/cell_03_stdout.txt"
    assert (artifacts_dir / "logs" / "cell_03_stdout.txt").read_text(encoding="utf-8") == big_text
    assert remaining == RUN_INLINE_STREAM_LIMIT_BYTES - capped["bytes_returned"]


def test_cap_stream_text_respects_run_budget_and_kernel_marker(tmp_path: Path) -> None:
    """Run 全体予算が小さい場合の切り詰めと、カーネル側切り詰め検出を確認する。"""
    kernel_msg = "hello\n... [truncated: per-cell stdout limit 524288 bytes exceeded; 100 bytes dropped]\n"
    capped, remaining = cap_stream_text(
        kernel_msg, "stdout", cell_index=0, artifacts_dir=tmp_path, remaining_run_budget=RUN_INLINE_STREAM_LIMIT_BYTES
    )
    assert capped["truncated"] is True
    assert capped["truncation_layer"] == "kernel"
    assert capped["full_artifact_ref"] is None
    assert remaining == RUN_INLINE_STREAM_LIMIT_BYTES - len(kernel_msg.encode("utf-8"))

    # 予算が 0 のときはインラインを空にし、全文退避する
    capped_zero, rem_zero = cap_stream_text(
        "overflow text", "stderr", cell_index=1, artifacts_dir=tmp_path, remaining_run_budget=0
    )
    assert capped_zero["truncated"] is True
    assert capped_zero["truncation_layer"] == "api"
    assert capped_zero["text"] == ""
    assert capped_zero["bytes_returned"] == 0
    assert capped_zero["full_artifact_ref"] == "artifacts/logs/cell_01_stderr.txt"
    assert rem_zero == 0


def test_enforce_notebook_caps_replaces_oversized_output() -> None:
    """単一リッチ出力が 5 MiB を超える場合にプレースホルダへ置換される。"""
    huge_b64 = "A" * (NOTEBOOK_SINGLE_OUTPUT_LIMIT_BYTES + 1024)
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "cells": [
            {
                "cell_type": "code",
                "outputs": [
                    {
                        "output_type": "display_data",
                        "data": {"image/png": huge_b64, "text/plain": "<Figure>"},
                        "metadata": {},
                    }
                ],
            }
        ],
    }

    capped_nb, warnings = enforce_notebook_caps(nb)
    assert len(warnings) == 1
    assert warnings[0]["truncation_layer"] == "notebook"
    assert warnings[0]["reason"] == "single_output_limit_exceeded"
    out_data = capped_nb["cells"][0]["outputs"][0]["data"]
    assert "image/png" not in out_data
    assert "truncated" in out_data["text/plain"]


def test_format_error_strips_ansi_sequences() -> None:
    """traceback_raw を保持しつつ traceback_clean から ANSI エスケープを除去する。"""
    raw_tb = [
        "\x1b[0;31m---------------------------------------------------------------------------\x1b[0m",
        "\x1b[0;31mZeroDivisionError\x1b[0m: division by zero",
    ]
    formatted = format_error(
        {"ename": "ZeroDivisionError", "evalue": "\x1b[31mdivision by zero\x1b[0m", "traceback": raw_tb}
    )
    assert formatted is not None
    assert formatted["ename"] == "ZeroDivisionError"
    assert formatted["evalue"] == "division by zero"
    assert formatted["traceback_raw"] == raw_tb
    assert "\x1b[" not in formatted["traceback_clean"]
    assert "ZeroDivisionError: division by zero" in formatted["traceback_clean"]
    assert strip_ansi("\x1b[1;32mok\x1b[0m") == "ok"


def test_snapshot_diff_and_non_destructive_publish(tmp_path: Path) -> None:
    """ステージング・スナップショット差分（created/modified/警告）・非破壊コピーを検証する。"""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    nb = src_dir / "test.ipynb"
    nb.write_text('{"cells": []}', encoding="utf-8")
    csv = src_dir / "input.csv"
    csv.write_text("a,b\n1,2\n", encoding="utf-8")

    notebooks_dir = tmp_path / "data" / "notebooks"
    staged_rel = stage_inputs(nb, [csv], notebooks_dir)
    assert staged_rel == "test.ipynb"

    before = snapshot_directory(notebooks_dir)

    # 実行後の変更をシミュレート: 新規ファイル作成 + 既存 CSV 変更 + サブディレクトリ作成
    (notebooks_dir / "out.txt").write_text("hello", encoding="utf-8")
    (notebooks_dir / "input.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    (notebooks_dir / "sub").mkdir()
    (notebooks_dir / "sub" / "nested.txt").write_text("nested", encoding="utf-8")

    after = snapshot_directory(notebooks_dir)
    artifacts_files = tmp_path / "artifacts" / "files"
    diffs, warnings = compute_snapshot_diff(before, after, notebooks_dir, artifacts_files, staged_rel)

    by_rel = {d["relative_path"]: d for d in diffs}
    assert by_rel["out.txt"]["change_type"] == "created"
    assert by_rel["input.csv"]["change_type"] == "modified"
    assert (artifacts_files / "out.txt").read_text(encoding="utf-8") == "hello"
    assert any("sub/nested.txt" in w for w in warnings)

    # 非破壊 publish（既存ファイルがあっても上書きしない）
    pub_dir = tmp_path / "publish"
    pub_dir.mkdir()
    (pub_dir / "out.txt").write_text("existing-user-file", encoding="utf-8")
    dst = non_destructive_copy(artifacts_files / "out.txt", pub_dir, "run_123")
    assert dst.name == "out.run_123.txt"
    assert (pub_dir / "out.txt").read_text(encoding="utf-8") == "existing-user-file"
    assert dst.read_text(encoding="utf-8") == "hello"


def test_exit_codes_and_cli_missing_notebook(tmp_path: Path, monkeypatch, capsys) -> None:
    """終了コードマッピングと存在しない入力時の infra_error (13) を確認する。"""
    assert STATUS_TO_EXIT_CODE == {
        "succeeded": EXIT_SUCCEEDED,
        "cell_error": EXIT_CELL_ERROR,
        "timeout": EXIT_TIMEOUT,
        "crash": EXIT_CRASH,
        "infra_error": EXIT_INFRA_ERROR,
        "cancelled": EXIT_CANCELLED,
    }
    assert EXIT_SUCCEEDED == 0
    assert EXIT_CELL_ERROR == 10
    assert EXIT_TIMEOUT == 11
    assert EXIT_CRASH == 12
    assert EXIT_INFRA_ERROR == 13
    assert EXIT_CANCELLED == 14

    monkeypatch.setenv("JBOX_RUNS_ROOT", str(tmp_path / "runs"))
    code = main(["run", str(tmp_path / "nonexistent.ipynb")])
    assert code == EXIT_INFRA_ERROR

    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["schema_version"] == "1.0"
    assert parsed["status"] == "infra_error"
    assert CELL_INLINE_STREAM_LIMIT_BYTES == 16 * 1024


def test_normalize_ename_extracts_class_name_and_preserves_traceback_raw() -> None:
    """Pyodide の '<class ...>' 形式からクラス名を取り出し、traceback_raw はそのまま残す。"""
    assert normalize_ename("<class ZeroDivisionError>") == "ZeroDivisionError"
    assert normalize_ename("<class 'pkg.mod.CustomError'>") == "pkg.mod.CustomError"
    assert normalize_ename("ValueError") == "ValueError"

    raw_tb = ["<class ZeroDivisionError>: division by zero"]
    formatted = format_error(
        {"ename": "<class ZeroDivisionError>", "evalue": "division by zero", "traceback": raw_tb}
    )
    assert formatted is not None
    assert formatted["ename"] == "ZeroDivisionError"
    assert formatted["traceback_raw"] == raw_tb


def test_csp_console_extraction_and_dedup_policy_audit(tmp_path: Path) -> None:
    """CSP console メッセージからの URL 抽出と route/csp の重複排除を確認する。"""
    msg1 = (
        "Refused to connect to https://example.com/api because it does not appear "
        "in the connect-src directive of the Content Security Policy."
    )
    msg2 = (
        "Refused to load the script 'https://cdn.example.net/app.js' because it violates "
        "the following Content Security Policy directive: \"script-src 'self'\"."
    )
    assert extract_csp_blocked_url(msg1) == "https://example.com/api"
    assert extract_csp_blocked_url(msg2) == "https://cdn.example.net/app.js"
    assert extract_csp_blocked_url("normal console log") is None

    core = SandboxCore(
        run_dir=tmp_path / "run",
        artifacts_dir=tmp_path / "artifacts",
        server_bin=tmp_path / "srv",
        jupyterlite_dir=tmp_path / "jl",
    )
    core.record_blocked_request("https://example.com/api", "fetch", "route")
    core.record_blocked_request("https://example.com/api", "csp", "csp")
    core.record_blocked_request("https://cdn.example.net/app.js", "csp", "csp")

    audit = core.policy_audit()
    assert audit["blocked_requests_count"] == 2
    assert audit["blocked_requests"] == [
        {"url": "https://example.com/api", "resource_type": "fetch", "source": "route"},
        {"url": "https://cdn.example.net/app.js", "resource_type": "csp", "source": "csp"},
    ]
