"""Rich live console for a running test suite (M8).

The harness sends two kinds of events, which map directly onto this module:
``on_step(case_id, StepResult)`` and ``on_case(TestResult)``. A Rich ``Live``
panel shows the current case, the most recent tool calls and their results, and
a running pass/fail count. ``finish(RunReport)`` stops the live view and prints
the final per-case summary.

The panel is deliberately a *view*: it owns no test logic and never raises into
the harness. Callbacks can therefore be attached without risking a run. When
output is redirected (CI, a pipe), the live panel is skipped and only the final
summary is printed.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from rich import box
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from webtest_agent.models import (
    ApprovalRecord,
    ApprovalScope,
    RunReport,
    StepResult,
    TestCase,
    TestResult,
    TestStatus,
)
from webtest_agent.safety.redact import SecretRedactor

_STATUS_STYLES: dict[TestStatus, str] = {
    TestStatus.PASS: "green",
    TestStatus.FAIL: "red",
    TestStatus.ERROR: "yellow",
}

_SCOPE_LABELS: dict[ApprovalScope, str] = {
    ApprovalScope.ONCE: "once",
    ApprovalScope.CASE: "case",
    ApprovalScope.RUN: "run",
}


@dataclass(frozen=True, slots=True)
class StepRow:
    """One line in the live step table."""

    index: int
    tool: str
    arguments: str
    ok: bool
    error: str | None
    duration_ms: int | None


class RunConsole:
    """Render a live panel and the final run summary.

    Use :meth:`configure` after the run folder is known, attach :meth:`on_step`
    and :meth:`on_case` to the harness, enter the context manager while the run
    executes, then call :meth:`finish` with the completed report.
    """

    def __init__(
        self,
        *,
        console: Console | None = None,
        redactor: SecretRedactor | None = None,
        max_steps: int = 8,
        refresh_per_second: float = 10.0,
        use_live: bool = True,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        if refresh_per_second <= 0:
            raise ValueError("refresh_per_second must be greater than zero")

        self.console = console or Console()
        self.redactor = redactor or SecretRedactor()
        self.max_steps = max_steps
        self.refresh_per_second = refresh_per_second
        self.use_live = use_live

        self.run_id = ""
        self.spec_id = ""
        self.base_url = ""
        self.model: str | None = None
        self.total_cases = 0

        self.current_case_id: str | None = None
        self.current_case_title: str | None = None
        self.current_case_index = 0
        self.finished = False

        self._titles: dict[str, str] = {}
        self._order: dict[str, int] = {}
        self._rows: deque[StepRow] = deque(maxlen=max_steps)
        self._results: list[TestResult] = []
        self._report: RunReport | None = None
        self._live: Live | None = None

    # -- lifecycle ---------------------------------------------------------

    def configure(
        self,
        *,
        run_id: str,
        spec_id: str,
        base_url: str,
        cases: Sequence[TestCase],
        model: str | None = None,
    ) -> RunConsole:
        """Attach the run metadata and the cases that are about to execute."""
        self.run_id = run_id
        self.spec_id = spec_id
        self.base_url = base_url
        self.model = model
        self.total_cases = len(cases)
        self._titles = {case.id: case.title for case in cases}
        self._order = {case.id: index for index, case in enumerate(cases)}

        self._rows.clear()
        self._results.clear()
        self._report = None
        self.finished = False
        self.current_case_id = None
        self.current_case_title = None
        self.current_case_index = 0
        return self

    def __enter__(self) -> RunConsole:
        self._start_live()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop_live()

    def _start_live(self) -> None:
        if self._live is not None:
            return
        if not (self.use_live and self.console.is_terminal):
            return
        self._live = Live(
            self.render(),
            console=self.console,
            refresh_per_second=self.refresh_per_second,
            transient=False,
        )
        self._live.start(refresh=False)

    def pause_live(self) -> None:
        """Stop the live panel so a prompt can be read without being clobbered.

        Safe to call when no panel is running (CI, a pipe, ``--no-live``): it is
        a no-op, and :meth:`resume_live` then does nothing either.
        """
        if self._live is not None:
            try:
                self._live.update(self.render())
            except Exception:  # a view must never break a run
                pass
        self._stop_live()

    def resume_live(self) -> None:
        """Restart the live panel after :meth:`pause_live`."""
        self._start_live()

    # -- harness callbacks -------------------------------------------------

    def on_step(self, case_id: str, step: StepResult) -> None:
        """Record one redacted tool call and refresh the live panel."""
        self.current_case_id = case_id
        self.current_case_title = self._titles.get(case_id)
        if case_id in self._order:
            self.current_case_index = self._order[case_id] + 1

        safe_arguments = self.redactor.redact_data(dict(step.arguments))
        self._rows.append(
            StepRow(
                index=step.index,
                tool=step.tool,
                arguments=_format_arguments(safe_arguments),
                ok=step.ok,
                error=self.redactor.redact(step.error) if step.error else None,
                duration_ms=step.duration_ms,
            )
        )
        self._refresh()

    def on_case(self, result: TestResult) -> None:
        """Record a finished case and refresh the live panel."""
        self._results.append(result)
        self.current_case_id = result.case_id
        self.current_case_title = result.title
        if result.case_id in self._order:
            self.current_case_index = self._order[result.case_id] + 1
        self._refresh()

    def on_approval(self, record: ApprovalRecord) -> None:
        """Print one human approval decision (prompt, pre-approval or denial)."""
        line = Text()
        if record.granted:
            scope = _SCOPE_LABELS.get(record.scope, "once") if record.scope else "once"
            line.append("approved", style="green")
            line.append(f" '{record.label}' {scope}")
        else:
            line.append("denied", style="red")
            line.append(f" '{record.label}'")
        line.append(
            f" · {self.redactor.redact(record.case_id or 'run')}"
            f" · step {record.step} · {self.redactor.redact(record.tool)}",
            style="dim",
        )
        self.console.print(line)
        self._refresh()

    def finish(self, report: RunReport) -> None:
        """Stop the live view and print the final panel and summary."""
        if self.finished:
            return
        self._report = report
        self.finished = True

        if self._live is not None:
            try:
                self._live.update(self.render())
            except Exception:  # a view must never break a run
                pass
            self._stop_live()
        else:
            self.console.print(self.render())

        self.console.print(render_summary(report, redactor=self.redactor))

    # -- rendering ---------------------------------------------------------

    def render(self) -> RenderableType:
        """Build the current live panel."""
        body: list[RenderableType] = [self._render_header()]
        if self.total_cases:
            body.append(self._render_progress())
        body.append(self._render_steps_table())
        body.append(self._render_counts())

        return Panel(
            Group(*body),
            title=Text("webtest-agent", style="bold"),
            subtitle=Text(
                "finished" if self.finished else "running",
                style="green" if self.finished else "cyan",
            ),
            border_style=self._border_style(),
            expand=True,
        )

    def _render_header(self) -> Text:
        header = Text()
        header.append(self.spec_id or "run", style="bold cyan")
        if self.run_id:
            header.append(" · ", style="dim")
            header.append(self.run_id)
        if self.model:
            header.append(" · ", style="dim")
            header.append(self.model, style="dim")
        if self.base_url:
            header.append(" · ", style="dim")
            header.append(self.base_url, style="dim")
        return header

    def _render_progress(self) -> Text:
        progress = Text()
        progress.append("Case ", style="bold")
        progress.append(
            f"{self.current_case_index or 1}/{self.total_cases}",
            style="bold",
        )
        if self.current_case_id:
            progress.append(" · ")
            progress.append(self.current_case_id, style="bold")
        if self.current_case_title:
            progress.append(" · ")
            progress.append(self.current_case_title)
        return progress

    def _render_steps_table(self) -> Table:
        table = Table(
            box=box.SIMPLE_HEAD,
            expand=True,
            show_edge=False,
            padding=(0, 1),
        )
        table.add_column("#", justify="right", width=3, style="dim")
        table.add_column("Tool", no_wrap=True, style="bold")
        table.add_column("Arguments", overflow="fold")
        table.add_column("Result", overflow="fold")
        table.add_column("ms", justify="right", width=6, style="dim")

        if not self._rows:
            table.add_row(
                "",
                Text("waiting for the first tool call…", style="dim"),
                "",
                "",
                "",
            )
            return table

        for row in self._rows:
            if row.ok:
                result = Text("ok", style="green")
            else:
                result = Text(
                    f"failed: {_shorten(row.error or 'unknown error', 70)}",
                    style="red",
                )
            table.add_row(
                f"{row.index + 1:02d}",
                Text(row.tool),
                Text(row.arguments),
                result,
                Text(str(row.duration_ms) if row.duration_ms is not None else "—"),
            )
        return table

    def _render_counts(self) -> Text:
        counts = self._counts()
        line = Text()
        line.append(f"{counts['total']} case(s)", style="bold")
        line.append(" · ")
        line.append(f"{counts['passed']} passed", style="green")
        line.append(" · ")
        line.append(f"{counts['failed']} failed", style="red")
        line.append(" · ")
        line.append(f"{counts['errors']} error(s)", style="yellow")
        return line

    def _counts(self) -> dict[str, int]:
        if self._report is not None:
            return self._report.summary()
        return {
            "total": len(self._results),
            "passed": sum(
                1 for result in self._results if result.status is TestStatus.PASS
            ),
            "failed": sum(
                1 for result in self._results if result.status is TestStatus.FAIL
            ),
            "errors": sum(
                1 for result in self._results if result.status is TestStatus.ERROR
            ),
        }

    def _border_style(self) -> str:
        if not self.finished:
            return "cyan"
        counts = self._counts()
        if counts["errors"]:
            return "yellow"
        if counts["failed"]:
            return "red"
        return "green"

    def _refresh(self) -> None:
        live = self._live
        if live is None:
            return
        try:
            live.update(self.render())
        except Exception:  # a view must never break a run
            pass

    def _stop_live(self) -> None:
        live = self._live
        self._live = None
        if live is None:
            return
        try:
            live.stop()
        except Exception:  # cleanup must never raise
            pass


def render_summary(
    report: RunReport, *, redactor: SecretRedactor | None = None
) -> RenderableType:
    """Build the final, per-case app-verdict summary panel."""
    safe = redactor or SecretRedactor()
    summary = report.summary()

    header = Text()
    header.append("Run ", style="bold")
    header.append(report.run_id)
    header.append(" · ")
    header.append(report.spec_id)
    header.append(" · ")
    header.append(report.base_url, style="dim")
    if report.finished_at is not None:
        header.append(" · finished ", style="dim")
        header.append(
            report.finished_at.strftime("%Y-%m-%d %H:%M:%SZ"),
            style="dim",
        )

    counts = Text()
    counts.append(f"{summary['total']} test(s)", style="bold")
    counts.append(" · ")
    counts.append(f"{summary['passed']} passed", style="green")
    counts.append(" · ")
    counts.append(f"{summary['failed']} failed", style="red")
    counts.append(" · ")
    counts.append(f"{summary['errors']} error(s)", style="yellow")

    body: list[RenderableType] = [header, counts]
    approvals = report.approval_summary()
    if approvals["requested"]:
        body.append(_render_approvals(approvals))
    if report.results:
        table = Table(
            box=box.SIMPLE_HEAD,
            expand=True,
            show_edge=False,
            padding=(0, 1),
        )
        table.add_column("Status", no_wrap=True)
        table.add_column("Case", no_wrap=True)
        table.add_column("Title")
        table.add_column("Time", justify="right", no_wrap=True)
        table.add_column("Reason")
        for result in report.results:
            status = Text(
                result.status.value.upper(),
                style=_STATUS_STYLES.get(result.status, "white"),
            )
            duration = (
                f"{(result.duration_ms or 0) / 1000:.1f}s"
                if result.duration_ms is not None
                else "—"
            )
            reason = safe.redact(result.reason or result.error or "")
            table.add_row(
                status,
                Text(safe.redact(result.case_id)),
                Text(safe.redact(result.title)),
                Text(duration, style="dim"),
                Text(_shorten(reason, 90)),
            )
        body.append(table)
    else:
        body.append(Text("No test results.", style="yellow"))

    if report.audit is not None:
        body.append(
            Text(
                "Agent audit attached (separate verdict; see audit/).",
                style="dim",
            )
        )

    border = "red" if summary["failed"] else "yellow" if summary["errors"] else "green"
    return Panel(
        Group(*body),
        title=Text("Run summary", style="bold"),
        border_style=border,
        expand=True,
    )


def _render_approvals(counts: dict[str, int]) -> Text:
    """Build the one-line human-approval tally for the run summary."""
    line = Text()
    line.append("Approvals ", style="bold")
    line.append(f"{counts['requested']} requested", style="bold")
    line.append(" · ")
    line.append(f"{counts['granted']} granted", style="green")
    scopes = [
        f"{counts[key]} {label}"
        for key, label in (("once", "once"), ("case", "case"), ("run", "run"))
        if counts[key]
    ]
    if scopes:
        line.append(f" ({', '.join(scopes)})", style="dim")
    if counts["denied"]:
        line.append(" · ")
        line.append(f"{counts['denied']} denied", style="red")
    return line


def print_summary(
    report: RunReport,
    *,
    console: Console | None = None,
    redactor: SecretRedactor | None = None,
) -> None:
    """Print :func:`render_summary` to ``console``."""
    (console or Console()).print(render_summary(report, redactor=redactor))


def _format_arguments(arguments: Mapping[str, Any], *, limit: int = 80) -> str:
    if not arguments:
        return "—"
    try:
        text = json.dumps(
            dict(arguments),
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
    except (TypeError, ValueError):
        text = str(arguments)
    return _shorten(text, limit)


def _shorten(value: str, limit: int) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text
