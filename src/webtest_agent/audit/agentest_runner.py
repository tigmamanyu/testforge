"""Run agentest over a completed run's traces (M9).

The application verdict and the agent verdict are deliberately separate: this
module only reads the OTLP traces written by :mod:`webtest_agent.telemetry.otel`
and returns a compact audit summary. Callers decide whether to attach it to
``results.json``.

The runner shells out to the pinned ``agentest`` CLI because that is the
documented integration boundary (``agentest std run --otlp ... --card ...
--tools ...``). It writes the versioned verdict JSON, the raw verdict matrix and
a Markdown report into ``runs/<id>/audit/`` and keeps the CLI's stdout/stderr in
``audit/agentest.log``. A missing agentest install or a failed command raises
:class:`AuditError`; a routine app failure never does.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from webtest_agent.safety.redact import SecretRedactor

AUDIT_SCHEMA: Final = "webtest-agent.audit/1"
TRACE_SUFFIXES: Final = frozenset({".json", ".jsonl", ".pb"})
DEFAULT_TIMEOUT_S: Final = 300.0
MODES: Final = frozenset({"strict", "examples"})


class AuditError(RuntimeError):
    """Raised when the agentest audit cannot run or its output is unusable."""


def _executable() -> list[str]:
    """Return a command prefix for agentest, preferring the running interpreter."""
    if _module_available("agentest"):
        return [sys.executable, "-m", "agentest"]
    found = shutil.which("agentest")
    if found:
        return [found]
    raise AuditError(
        "agentest is not installed. Install the audit extra with "
        "`pip install -e .[audit]` and try again."
    )


def _module_available(name: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def default_agent_meta_dir() -> Path:
    """Best-effort location of the checked-in ``agent_meta`` descriptors."""
    package_root = Path(__file__).resolve().parents[3]
    candidates = (Path.cwd() / "agent_meta", package_root / "agent_meta")
    for candidate in candidates:
        if (candidate / "agent-card.json").is_file():
            return candidate
    return candidates[0]


def _resolve_meta(
    card: Path | str | None, tools: Path | str | None
) -> tuple[Path, Path]:
    meta_dir = default_agent_meta_dir()
    card_path = Path(card) if card is not None else meta_dir / "agent-card.json"
    tools_path = Path(tools) if tools is not None else meta_dir / "tools.json"
    missing = [str(path) for path in (card_path, tools_path) if not path.is_file()]
    if missing:
        raise AuditError(
            "agent metadata not found: "
            + ", ".join(missing)
            + ". Pass --card/--tools or run from the project root."
        )
    return card_path, tools_path


def _trace_files(traces_dir: Path) -> list[Path]:
    if not traces_dir.is_dir():
        raise AuditError(
            f"No trace folder at {traces_dir}. Run `webtest-agent run` first."
        )
    files = [
        path
        for path in sorted(traces_dir.iterdir())
        if path.is_file()
        and path.suffix.lower() in TRACE_SUFFIXES
        and not path.name.endswith(".tmp")
    ]
    if not files:
        raise AuditError(
            f"No OTel trace files in {traces_dir}. Run `webtest-agent run` first."
        )
    return files


def _command(
    executable: Sequence[str],
    *,
    traces: Sequence[Path],
    card: Path,
    tools: Path,
    mode: str,
    output: Path,
    matrix: Path | None = None,
    markdown: bool = False,
) -> list[str]:
    command = [
        *executable,
        "std",
        "run",
        "--otlp",
        *(str(path) for path in traces),
        "--card",
        str(card),
        "--tools",
        str(tools),
        "--mode",
        mode,
        "--format",
        "md" if markdown else "json",
        "--out",
        str(output),
    ]
    if matrix is not None:
        command.extend(["--json", str(matrix)])
    return command


def _invoke(command: Sequence[str], *, timeout_s: float) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    # agentest prints box-drawing characters and Windows' default code page
    # cannot encode them; force UTF-8 for the child and for our decoding.
    environment["PYTHONIOENCODING"] = "utf-8"
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=environment,
            check=False,
        )
    except FileNotFoundError as error:
        raise AuditError(
            "could not start agentest; install the audit extra with "
            "`pip install -e .[audit]`."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise AuditError(
            f"agentest did not finish within {timeout_s:.0f}s."
        ) from error
    except OSError as error:
        raise AuditError(f"could not start agentest: {error}") from error


def _log_text(completed: subprocess.CompletedProcess[str]) -> str:
    return (
        f"$ {' '.join(completed.args)}\n"
        f"[exit {completed.returncode}]\n"
        f"{completed.stdout or ''}\n"
        f"{completed.stderr or ''}\n"
    )


def _write_text(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as error:
        raise AuditError(f"could not write {path}: {error}") from error


def summarize_verdicts(
    data: Mapping[str, Any], *, mode: str | None = None
) -> dict[str, Any]:
    """Turn the versioned agentest JSON into compact, stable counts."""
    results = data.get("results")
    if not isinstance(results, list):
        raise AuditError("agentest verdicts JSON has no 'results' list.")
    counts = {"pass": 0, "fail": 0, "n/a": 0, "not-run": 0}
    clean_results: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, Mapping):
            continue
        status = str(item.get("status") or "not-run")
        if status not in counts:
            counts[status] = 0
        counts[status] += 1
        clean_results.append(
            {
                "agent": item.get("agent"),
                "id": item.get("id"),
                "status": status,
                "detail": item.get("detail", ""),
            }
        )
    decided = counts["pass"] + counts["fail"]
    return {
        "schema": AUDIT_SCHEMA,
        "agentest_schema": data.get("schema"),
        "tool": data.get("tool") or {},
        "mode": mode or data.get("mode") or "examples",
        "counts": counts,
        "total": len(clean_results),
        "decided": decided,
        "results": clean_results,
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def run_audit(
    run_dir: Path | str,
    *,
    card: Path | str | None = None,
    tools: Path | str | None = None,
    mode: str = "examples",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    trace_files: Sequence[Path | str] | None = None,
    redactor: SecretRedactor | None = None,
) -> dict[str, Any]:
    """Audit one run folder and return the summary stored in ``results.json``."""
    if mode not in MODES:
        raise AuditError(f"mode must be one of {', '.join(sorted(MODES))}, got {mode!r}.")
    if timeout_s <= 0:
        raise AuditError("timeout_s must be greater than zero.")

    root = Path(run_dir)
    if not root.is_dir():
        raise AuditError(f"No run folder at {root}.")
    traces = (
        [Path(path) for path in trace_files]
        if trace_files is not None
        else _trace_files(root / "traces")
    )
    if not traces:
        raise AuditError(
            f"No OTel trace files in {root / 'traces'}. Run `webtest-agent run` first."
        )
    missing_traces = [str(path) for path in traces if not path.is_file()]
    if missing_traces:
        raise AuditError("trace file(s) not found: " + ", ".join(missing_traces))

    card_path, tools_path = _resolve_meta(card, tools)
    audit_dir = root / "audit"
    try:
        audit_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise AuditError(f"could not create audit folder {audit_dir}: {error}") from error

    verdicts_path = audit_dir / "verdicts.json"
    matrix_path = audit_dir / "matrix.json"
    markdown_path = audit_dir / "verdicts.md"
    log_path = audit_dir / "agentest.log"

    executable = _executable()
    command = _command(
        executable,
        traces=traces,
        card=card_path,
        tools=tools_path,
        mode=mode,
        output=verdicts_path,
        matrix=matrix_path,
    )
    log_parts: list[str] = []
    completed = _invoke(command, timeout_s=timeout_s)
    log_parts.append(_log_text(completed))
    if completed.returncode != 0:
        _write_text(log_path, "\n".join(log_parts))
        detail = (completed.stderr or completed.stdout or "").strip()
        tail = detail[-2000:] if detail else "no output"
        raise AuditError(
            f"agentest exited with {completed.returncode} while auditing {root}:\n{tail}"
        )

    try:
        payload = json.loads(verdicts_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        _write_text(log_path, "\n".join(log_parts))
        raise AuditError(
            f"agentest did not write {verdicts_path}; see {log_path}."
        ) from error
    except (OSError, json.JSONDecodeError) as error:
        _write_text(log_path, "\n".join(log_parts))
        raise AuditError(f"could not read agentest verdicts: {error}") from error
    if not isinstance(payload, dict):
        _write_text(log_path, "\n".join(log_parts))
        raise AuditError("agentest verdicts JSON must be an object.")

    try:
        summary = summarize_verdicts(payload, mode=mode)
    except AuditError:
        _write_text(log_path, "\n".join(log_parts))
        raise
    summary["artifacts"] = {
        "verdicts": _relative(verdicts_path, root),
        "matrix": _relative(matrix_path, root) if matrix_path.is_file() else None,
        "log": _relative(log_path, root),
        "markdown": None,
    }
    summary["command"] = [str(part) for part in command]

    # A human-readable report is a convenience, not part of the verdict.
    markdown_command = _command(
        executable,
        traces=traces,
        card=card_path,
        tools=tools_path,
        mode=mode,
        output=markdown_path,
        markdown=True,
    )
    try:
        markdown_completed = _invoke(markdown_command, timeout_s=timeout_s)
        log_parts.append(_log_text(markdown_completed))
        if markdown_completed.returncode == 0 and markdown_path.is_file():
            summary["artifacts"]["markdown"] = _relative(markdown_path, root)
    except AuditError as error:
        log_parts.append(f"[markdown report skipped] {error}\n")

    _write_text(log_path, "\n".join(log_parts))
    if redactor is not None:
        summary = redactor.redact_data(summary)
    return summary


# A readable alias for callers that prefer the noun first.
audit_run = run_audit


def audit_headline(summary: Mapping[str, Any]) -> str:
    """One-line description that never mixes in the application verdict."""
    counts = summary.get("counts") or {}
    tool = summary.get("tool") or {}
    version = tool.get("version") if isinstance(tool, Mapping) else None
    label = f"agentest {version}" if version else "agentest"
    return (
        f"{label} agent audit (separate from the app verdict): "
        f"{counts.get('pass', 0)} pass, {counts.get('fail', 0)} fail, "
        f"{counts.get('n/a', 0)} n/a, {counts.get('not-run', 0)} not-run; "
        f"{summary.get('decided', 0)}/{summary.get('total', 0)} checks decided."
    )


def audit_findings(
    summary: Mapping[str, Any], *, statuses: Sequence[str] = ("fail", "not-run")
) -> list[dict[str, Any]]:
    """Return the verdicts worth showing after the headline."""
    wanted = set(statuses)
    results = summary.get("results") or []
    return [
        dict(item)
        for item in results
        if isinstance(item, Mapping) and item.get("status") in wanted
    ]


def attach_audit(report: Any, summary: Mapping[str, Any]) -> None:
    """Attach the audit summary to a :class:`~webtest_agent.models.RunReport`."""
    report.audit = dict(summary)
