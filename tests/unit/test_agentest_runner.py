"""Unit tests for the agentest audit boundary (M9)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from webtest_agent.audit import agentest_runner
from webtest_agent.audit.agentest_runner import (
    AuditError,
    attach_audit,
    audit_findings,
    audit_headline,
    run_audit,
    summarize_verdicts,
)
from webtest_agent.models import RunReport
from webtest_agent.safety.redact import SecretRedactor


def make_meta(tmp_path: Path) -> tuple[Path, Path]:
    card = tmp_path / "agent-card.json"
    tools = tmp_path / "tools.json"
    card.write_text('{"name": "webtest-agent"}', encoding="utf-8")
    tools.write_text('{"tools": []}', encoding="utf-8")
    return card, tools


def make_run(tmp_path: Path, *, trace: bool = True) -> Path:
    run_root = tmp_path / "runs" / "run-1"
    (run_root / "traces").mkdir(parents=True)
    (run_root / "audit").mkdir()
    if trace:
        (run_root / "traces" / "case-attempt1.otlp.jsonl").write_text(
            '{"resourceSpans": []}\n', encoding="utf-8"
        )
    return run_root


def verdict_payload(detail: str = "tool call was fine") -> dict[str, Any]:
    return {
        "schema": "agentest.verdicts/1",
        "tool": {"name": "agentest", "version": "3.8.0"},
        "mode": "examples",
        "results": [
            {"agent": "otlp_agent", "id": "T1-001", "status": "pass", "detail": detail},
            {"agent": "otlp_agent", "id": "T5-001", "status": "pass", "detail": "declared"},
            {"agent": "otlp_agent", "id": "X-003", "status": "fail", "detail": "weak reason"},
            {"agent": "otlp_agent", "id": "T2-001", "status": "n/a", "detail": "no signal"},
            {"agent": "otlp_agent", "id": "T3-001", "status": "not-run", "detail": "opt-in"},
        ],
    }


def install_fake_agentest(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    *,
    returncode: int = 0,
    stderr: str = "",
) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(command))
        out = Path(command[command.index("--out") + 1])
        fmt = command[command.index("--format") + 1]
        out.parent.mkdir(parents=True, exist_ok=True)
        if returncode == 0:
            if fmt == "json":
                out.write_text(json.dumps(payload), encoding="utf-8")
                matrix_index = command.index("--json")
                Path(command[matrix_index + 1]).write_text("{}", encoding="utf-8")
            else:
                out.write_text("# Agent audit\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode, "summary\n", stderr)

    monkeypatch.setattr(agentest_runner, "_executable", lambda: ["agentest"])
    monkeypatch.setattr(agentest_runner.subprocess, "run", fake_run)
    return calls


def test_run_audit_writes_reports_and_summarizes_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root = make_run(tmp_path)
    card, tools = make_meta(tmp_path)
    calls = install_fake_agentest(
        monkeypatch, verdict_payload(detail="the password hunter2 was shown")
    )

    summary = run_audit(
        run_root,
        card=card,
        tools=tools,
        mode="examples",
        redactor=SecretRedactor({"{{TEST_PASSWORD}}": "hunter2"}),
    )

    assert summary["counts"] == {"pass": 2, "fail": 1, "n/a": 1, "not-run": 1}
    assert summary["total"] == 5
    assert summary["decided"] == 3
    assert summary["mode"] == "examples"
    assert summary["tool"]["version"] == "3.8.0"
    assert summary["results"][0]["id"] == "T1-001"
    assert "hunter2" not in json.dumps(summary)
    assert "{{TEST_PASSWORD}}" in json.dumps(summary)

    assert (run_root / "audit" / "verdicts.json").is_file()
    assert (run_root / "audit" / "matrix.json").is_file()
    assert (run_root / "audit" / "verdicts.md").is_file()
    log = (run_root / "audit" / "agentest.log").read_text(encoding="utf-8")
    assert "$ agentest std run --otlp" in log
    assert "summary" in log
    assert summary["artifacts"]["verdicts"] == "audit/verdicts.json"
    assert summary["artifacts"]["markdown"] == "audit/verdicts.md"

    assert len(calls) == 2
    first, second = calls
    assert "--otlp" in first and "--card" in first and "--tools" in first
    assert str(run_root / "traces" / "case-attempt1.otlp.jsonl") in first
    assert first[first.index("--mode") + 1] == "examples"
    assert first[first.index("--format") + 1] == "json"
    assert second[second.index("--format") + 1] == "md"


def test_run_audit_rejects_a_failed_agentest_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root = make_run(tmp_path)
    card, tools = make_meta(tmp_path)
    install_fake_agentest(
        monkeypatch, verdict_payload(), returncode=2, stderr="bad trace"
    )

    with pytest.raises(AuditError, match="agentest exited with 2"):
        run_audit(run_root, card=card, tools=tools)
    log = (run_root / "audit" / "agentest.log").read_text(encoding="utf-8")
    assert "bad trace" in log


def test_run_audit_needs_traces(tmp_path: Path) -> None:
    run_root = make_run(tmp_path, trace=False)

    with pytest.raises(AuditError, match="No OTel trace files"):
        run_audit(run_root, card=tmp_path / "card.json", tools=tmp_path / "tools.json")


def test_run_audit_needs_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_root = make_run(tmp_path)
    install_fake_agentest(monkeypatch, verdict_payload())

    with pytest.raises(AuditError, match="agent metadata not found"):
        run_audit(
            run_root,
            card=tmp_path / "missing-card.json",
            tools=tmp_path / "missing-tools.json",
        )


def test_run_audit_reports_a_missing_agentest_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root = make_run(tmp_path)
    card, tools = make_meta(tmp_path)
    monkeypatch.setattr(agentest_runner, "_module_available", lambda name: False)
    monkeypatch.setattr(agentest_runner.shutil, "which", lambda name: None)

    with pytest.raises(AuditError, match="agentest is not installed"):
        run_audit(run_root, card=card, tools=tools)


def test_run_audit_accepts_explicit_trace_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_root = make_run(tmp_path, trace=False)
    card, tools = make_meta(tmp_path)
    trace = tmp_path / "elsewhere.otlp.jsonl"
    trace.write_text("{}\n", encoding="utf-8")
    calls = install_fake_agentest(monkeypatch, verdict_payload())

    summary = run_audit(run_root, card=card, tools=tools, trace_files=[trace])

    assert summary["total"] == 5
    assert str(trace) in calls[0]


def test_summarize_verdicts_keeps_unknown_statuses_visible() -> None:
    summary = summarize_verdicts(
        {
            "results": [
                {"agent": "a", "id": "T1-001", "status": "pass", "detail": "ok"},
                {"agent": "a", "id": "T1-002", "status": "skipped", "detail": "odd"},
            ]
        }
    )

    assert summary["counts"]["pass"] == 1
    assert summary["counts"]["skipped"] == 1
    assert summary["decided"] == 1


def test_audit_helpers_describe_the_agent_verdict_without_mixing_it() -> None:
    summary = summarize_verdicts(verdict_payload())

    headline = audit_headline(summary)
    assert "separate from the app verdict" in headline
    assert "3/5 checks decided" in headline
    findings = audit_findings(summary)
    assert [item["id"] for item in findings] == ["X-003", "T3-001"]


def test_attach_audit_stores_a_copy_on_the_report() -> None:
    report = RunReport(
        run_id="run-1", spec_id="login-smoke", base_url="http://localhost:5173"
    )
    summary = summarize_verdicts(verdict_payload())

    attach_audit(report, summary)

    assert report.audit == summary
    assert report.audit is not summary
    assert report.summary() == {"total": 0, "passed": 0, "failed": 0, "errors": 0}
