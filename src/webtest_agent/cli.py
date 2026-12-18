"""Typer entrypoint for webtest-agent.

The commands mirror the flow in PLAN.md §2:

``generate``  story -> test cases -> human review -> approved cases file (M7)
``run``       approved cases -> harness -> live stream -> JSON + JUnit (M8)
``report``    completed run folder -> re-rendered JSON + JUnit (M8)
``audit``     completed run folder -> agentest verdict (M9)

A missing approved-cases file is not silently guessed at: ``run`` either
generates and reviews cases interactively (the default) or fails with a clear
hint when ``--no-generate`` is used. The harness remains the only place that
drives the browser, so the CLI stays a thin orchestration layer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape

from webtest_agent.audit.agentest_runner import (
    AuditError,
    audit_findings,
    audit_headline,
    run_audit,
)
from webtest_agent.clarify import (
    Answer,
    Clarifier,
    ClarifyError,
    build_question_model,
    collect_answers,
    find_gaps,
)
from webtest_agent.config import ConfigError, Settings, get_settings
from webtest_agent.context import DEFAULT_CONTEXT_DIR, ContextError, load_app_context
from webtest_agent.context_story import ContextStory, make_context_story, to_story
from webtest_agent.generator import (
    DEFAULT_MAX_CASES,
    GenerationError,
    GeneratorConfig,
    TestCaseGenerator,
)
from webtest_agent.harness.artifacts import ArtifactError, RunArtifacts
from webtest_agent.harness.runner import HarnessConfigError, run_cases
from webtest_agent.models import Story, TestCase, format_validation_error
from webtest_agent.reporting import ReportError
from webtest_agent.reporting.approval_prompt import ConsoleApprover
from webtest_agent.reporting.clarify_prompt import ConsoleClarifier
from webtest_agent.reporting.console import RunConsole, print_summary
from webtest_agent.reporting.human_prompt import ConsoleHumanActionPrompt
from webtest_agent.reporting.json_report import load_json_report, write_json_report
from webtest_agent.reporting.junit_report import write_junit_report
from webtest_agent.review import (
    ReviewError,
    ReviewResult,
    RichPrompter,
    review_cases,
    write_review,
)
from webtest_agent.safety.approval import DenyingApprover
from webtest_agent.safety.guardrails import DEFAULT_BLOCKED_ACTION_PATTERNS
from webtest_agent.safety.human import NonInteractiveHumanActionPrompt
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.spec_loader import SpecError, load_spec

app = typer.Typer(
    name="webtest-agent",
    help="Test a web application from a user story with an AI agent, then audit the agent.",
    no_args_is_help=True,
    add_completion=False,
)

DEFAULT_RUNS_DIR = Path("runs")

RunDirArg = Annotated[Path, typer.Argument(help="Run folder produced by `run`.", exists=True)]


class CliError(RuntimeError):
    """Raised for a user-facing CLI problem that is not a layer-specific error."""


def _print_error(console: Console, error: BaseException) -> None:
    console.print(f"[red]Error:[/red] {escape(str(error))}")


def _print_audit(console: Console, summary: dict[str, object], *, limit: int = 20) -> None:
    """Print the agent verdict without touching the app-verdict counts."""
    console.print(audit_headline(summary))
    findings = audit_findings(summary)
    for item in findings[:limit]:
        identifier = escape(str(item.get("id") or "?"))
        status = escape(str(item.get("status") or "?"))
        detail = escape(str(item.get("detail") or ""))
        console.print(f"  [red]{identifier}[/red] {status}: {detail}")
    if len(findings) > limit:
        console.print(f"  ... and {len(findings) - limit} more check(s); see the audit folder.")


def _default_cases_path(spec: Path) -> Path:
    """Return the approved-cases file written by ``generate``."""
    return spec.with_name(f"{spec.stem}.cases.json")


def _default_context_cases_path(story_id: str) -> Path:
    """Return the default approved-cases file for a context-mode story."""
    return Path("specs") / f"{story_id}.cases.json"


@dataclass(frozen=True, slots=True)
class StoryInput:
    """The single story source supplied to ``generate``."""

    kind: Literal["spec", "story"]
    spec_path: Path | None = None
    story_text: str | None = None


_STORY_INPUTS = "a spec file (SPEC), --story TEXT, or --story-file PATH"


def _resolve_story_input(
    spec: Path | None, story: str | None, story_file: Path | None
) -> StoryInput:
    """Validate that exactly one story source was supplied and load its text."""
    supplied = [
        name
        for name, value in (
            ("SPEC", spec),
            ("--story", story),
            ("--story-file", story_file),
        )
        if value is not None
    ]
    if not supplied:
        raise CliError(f"Provide exactly one story input: {_STORY_INPUTS}.")
    if len(supplied) > 1:
        raise CliError(
            f"Provide exactly one story input: {_STORY_INPUTS}; "
            f"got {', '.join(supplied)}."
        )

    if spec is not None:
        return StoryInput(kind="spec", spec_path=spec, story_text=None)

    if story is not None:
        return StoryInput(kind="story", story_text=story)

    assert story_file is not None
    try:
        text = story_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise CliError(f"could not read story file {story_file}: {error}") from error
    if not text.strip():
        raise CliError(f"{story_file}: story text is empty")
    return StoryInput(kind="story", story_text=text)


def _normalise_approvals(values: list[str] | None) -> tuple[str, ...]:
    """Validate and de-duplicate ``--approve`` categories.

    Only the labels the guardrail actually blocks are accepted; a typo must not
    silently approve nothing (or everything).
    """
    known = {pattern.label for pattern in DEFAULT_BLOCKED_ACTION_PATTERNS}
    requested = {
        value.strip().lower() for value in (values or []) if value.strip()
    }
    unknown = sorted(requested - known)
    if unknown:
        raise CliError(
            f"unknown approval category: {', '.join(unknown)}; "
            f"valid categories: {', '.join(sorted(known))}"
        )
    return tuple(sorted(requested))


def _generate_and_review(
    story: Story,
    *,
    settings: Settings,
    redactor: SecretRedactor,
    max_cases: int,
    approve_all: bool,
    console: Console,
) -> ReviewResult:
    """Generate cases and run the terminal review, without writing anything."""
    model_name = settings.gemini_model or "the configured model"
    console.print(
        f"Generating test cases for [bold]{escape(story.id)}[/bold] with "
        f"[bold]{escape(model_name)}[/bold]..."
    )
    generator = TestCaseGenerator(
        settings=settings,
        config=GeneratorConfig(max_cases=max_cases),
        redactor=redactor,
    )
    cases = generator.generate(story)
    console.print(f"Generated [bold]{len(cases)}[/bold] case(s).")
    return review_cases(
        cases,
        prompter=RichPrompter(console=console, redactor=redactor),
        auto_approve=approve_all,
        redactor=redactor,
    )


def _generate_context_and_review(
    story: ContextStory,
    *,
    settings: Settings,
    redactor: SecretRedactor,
    max_cases: int,
    approve_all: bool,
    no_clarify: bool,
    console: Console,
    clarifier: Clarifier | None = None,
) -> ReviewResult:
    """Ask clarifying questions, generate cases from context and review them."""
    model_name = settings.gemini_model or "the configured model"
    console.print(
        f"Generating test cases for [bold]{escape(story.id)}[/bold] with "
        f"[bold]{escape(model_name)}[/bold]..."
    )

    answers: tuple[Answer, ...] = ()
    if not no_clarify:
        question_model = build_question_model(settings)
        questions = find_gaps(
            story.context,
            story,
            model=question_model,
            redactor=redactor,
        )
        active_clarifier = clarifier or ConsoleClarifier(
            console=console, redactor=redactor
        )
        if questions:
            if active_clarifier.interactive:
                answers = collect_answers(questions, active_clarifier)
            else:
                for question in questions:
                    console.print(
                        "[yellow]Not asking (no interactive terminal): "
                        f"{escape(question.question)}[/yellow]"
                    )
                answers = ()

    generator = TestCaseGenerator(
        settings=settings,
        config=GeneratorConfig(max_cases=max_cases),
        redactor=redactor,
    )
    cases = generator.generate_from_context(story, answers=answers)
    console.print(f"Generated [bold]{len(cases)}[/bold] case(s).")
    return review_cases(
        cases,
        prompter=RichPrompter(console=console, redactor=redactor),
        auto_approve=approve_all,
        redactor=redactor,
    )


def _print_review_counts(console: Console, result: ReviewResult) -> None:
    counts = result.summary()
    console.print(
        f"Approved [bold]{counts['approved']}[/bold] of {counts['generated']} case(s); "
        f"dropped {counts['dropped']}, edited {counts['edited']}."
    )


def _load_cases(path: Path) -> list[TestCase]:
    """Load and validate approved cases from a generate or run folder file."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise CliError(
            f"No approved cases found at {path}. Run `webtest-agent generate` or "
            "pass --cases."
        ) from error
    except OSError as error:
        raise CliError(f"could not read cases file {path}: {error}") from error

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        raise CliError(f"cases file {path} is not valid JSON: {error}") from error

    if isinstance(payload, list):
        raw_cases = payload
    elif isinstance(payload, dict):
        raw_cases = payload.get("cases")
    else:
        raise CliError(
            f"cases file {path} must contain a JSON object or list, "
            f"got {type(payload).__name__}"
        )

    if not isinstance(raw_cases, list) or not raw_cases:
        raise CliError(
            f"cases file {path} contains no approved cases. "
            "Run `webtest-agent generate <spec>` first."
        )

    try:
        cases = [TestCase.model_validate(item) for item in raw_cases]
    except ValidationError as error:
        raise CliError(
            format_validation_error(error, source=f"cases file {path}")
        ) from error

    seen: set[str] = set()
    duplicates: set[str] = set()
    for case in cases:
        if case.id in seen:
            duplicates.add(case.id)
        seen.add(case.id)
    if duplicates:
        raise CliError(
            "cases file contains duplicate case id(s): " + ", ".join(sorted(duplicates))
        )
    return cases


@app.command()
def generate(
    spec: Annotated[
        Path | None,
        typer.Argument(
            help="Path to a story spec file (YAML).",
            exists=True,
        ),
    ] = None,
    story: Annotated[
        str | None,
        typer.Option(
            "--story",
            help="Plain-English user story (uses the application context).",
        ),
    ] = None,
    story_file: Annotated[
        Path | None,
        typer.Option(
            "--story-file",
            exists=True,
            dir_okay=False,
            help="File containing the plain-English user story.",
        ),
    ] = None,
    context_dir: Annotated[
        Path,
        typer.Option(
            "--context",
            help="Application-context directory (default: docs/app-context).",
        ),
    ] = DEFAULT_CONTEXT_DIR,
    story_id: Annotated[
        str | None,
        typer.Option(
            "--story-id",
            help="Id for the story (default: derived from the text).",
        ),
    ] = None,
    no_clarify: Annotated[
        bool,
        typer.Option(
            "--no-clarify/--clarify",
            help="Skip the gap-analysis questions before generating (context mode).",
        ),
    ] = False,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Where to write the approved cases (default: next to the spec, "
                "or specs/<story-id>.cases.json in context mode)."
            ),
        ),
    ] = None,
    approve_all: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Approve every generated case without prompting.",
        ),
    ] = False,
    max_cases: Annotated[
        int,
        typer.Option(
            "--max-cases",
            min=1,
            max=25,
            help="Upper bound on the number of generated cases.",
        ),
    ] = DEFAULT_MAX_CASES,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Generate and review, but do not write an approved-cases file.",
        ),
    ] = False,
) -> None:
    """Generate test cases from a YAML spec or plain-English story and review them.

    Context mode uses --story or --story-file with the application context at
    --context (default: docs/app-context).
    """
    console = Console()
    redactor = SecretRedactor()
    context_story: ContextStory | None = None
    spec_path: Path | None = None
    story_model: Story | None = None
    try:
        settings = get_settings()
        redactor = SecretRedactor.from_settings(settings)
        source = _resolve_story_input(spec, story, story_file)
        if source.kind == "spec":
            if source.spec_path is None:
                raise CliError("missing spec path")
            spec_path = source.spec_path
            story_model = load_spec(
                spec_path, known_placeholders=redactor.placeholder_names
            )
            result = _generate_and_review(
                story_model,
                settings=settings,
                redactor=redactor,
                max_cases=max_cases,
                approve_all=approve_all,
                console=console,
            )
        else:
            app_context = load_app_context(
                context_dir, known_placeholders=redactor.placeholder_names
            )
            context_story = make_context_story(
                app_context,
                source.story_text or "",
                story_id=story_id,
            )
            result = _generate_context_and_review(
                context_story,
                settings=settings,
                redactor=redactor,
                max_cases=max_cases,
                approve_all=approve_all,
                no_clarify=no_clarify,
                console=console,
            )
    except (
        ConfigError,
        SpecError,
        GenerationError,
        ReviewError,
        CliError,
        ContextError,
        ClarifyError,
    ) as error:
        _print_error(console, error)
        raise typer.Exit(code=1) from error

    _print_review_counts(console, result)
    if not result.approved:
        console.print("[yellow]No cases approved; nothing to run.[/yellow]")
        return
    if dry_run:
        console.print("[yellow]Dry run: no file written.[/yellow]")
        return

    try:
        if context_story is not None:
            target = output or _default_context_cases_path(context_story.id)
            story_for_review = to_story(context_story, result.approved)
        else:
            if spec_path is None or story_model is None:
                raise CliError("missing spec story")
            target = output or _default_cases_path(spec_path)
            story_for_review = story_model
        written = write_review(
            result,
            target,
            story=story_for_review,
            model=settings.gemini_model,
            redactor=redactor,
        )
    except (ReviewError, ContextError, CliError) as error:
        _print_error(console, error)
        raise typer.Exit(code=1) from error
    console.print(f"Approved cases written to [bold]{escape(str(written))}[/bold].")


@app.command()
def run(
    spec: Annotated[
        Path | None,
        typer.Argument(
            help="Path to a story spec file (YAML).",
            exists=True,
        ),
    ] = None,
    story: Annotated[
        str | None,
        typer.Option(
            "--story",
            help="Plain-English user story (uses the application context).",
        ),
    ] = None,
    story_file: Annotated[
        Path | None,
        typer.Option(
            "--story-file",
            exists=True,
            dir_okay=False,
            help="File containing the plain-English user story.",
        ),
    ] = None,
    context_dir: Annotated[
        Path,
        typer.Option(
            "--context",
            help="Application-context directory (default: docs/app-context).",
        ),
    ] = DEFAULT_CONTEXT_DIR,
    story_id: Annotated[
        str | None,
        typer.Option(
            "--story-id",
            help="Id for the story (default: derived from the text).",
        ),
    ] = None,
    no_clarify: Annotated[
        bool,
        typer.Option(
            "--no-clarify/--clarify",
            help="Skip the gap-analysis questions before generating (context mode).",
        ),
    ] = False,
    cases: Annotated[
        Path | None,
        typer.Option(
            "--cases",
            "-c",
            help="Approved cases JSON (default: <spec>.cases.json next to the spec).",
        ),
    ] = None,
    runs_dir: Annotated[
        Path,
        typer.Option(
            "--runs-dir",
            help="Parent folder for run artifacts.",
        ),
    ] = DEFAULT_RUNS_DIR,
    run_id: Annotated[
        str | None,
        typer.Option(
            "--run-id",
            help="Folder name for this run (default: a UTC timestamp).",
        ),
    ] = None,
    max_cases: Annotated[
        int,
        typer.Option(
            "--max-cases",
            min=1,
            max=25,
            help="Upper bound when run generates missing cases.",
        ),
    ] = DEFAULT_MAX_CASES,
    approve_all: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Approve every generated case when no approved file exists.",
        ),
    ] = False,
    generate_missing: Annotated[
        bool,
        typer.Option(
            "--generate/--no-generate",
            help="Generate and review cases when no approved-cases file exists.",
        ),
    ] = True,
    regenerate: Annotated[
        bool,
        typer.Option(
            "--regenerate",
            help="Generate and review fresh cases even when an approved file exists.",
        ),
    ] = False,
    live: Annotated[
        bool,
        typer.Option(
            "--live/--no-live",
            help="Show the live step panel while cases execute.",
        ),
    ] = True,
    audit_enabled: Annotated[
        bool,
        typer.Option(
            "--audit/--no-audit",
            help="Audit the agent's own traces with agentest after the run.",
        ),
    ] = True,
    approve: Annotated[
        list[str] | None,
        typer.Option(
            "--approve",
            help=(
                "Pre-approve a blocked action category for the run "
                "(delete, pay or send). Repeatable; a human-only control."
            ),
        ),
    ] = None,
    non_interactive: Annotated[
        bool,
        typer.Option(
            "--non-interactive",
            help="Never prompt; deny every blocked action (fail closed).",
        ),
    ] = False,
) -> None:
    """Execute approved test cases against the target application.

    Context mode uses --story or --story-file with the application context at
    --context (default: docs/app-context), mirroring ``generate``.
    """
    console = Console()
    redactor = SecretRedactor()
    try:
        settings = get_settings()
        redactor = SecretRedactor.from_settings(settings)
        settings.require_google_api_key()
        settings.require_gemini_model()
        source = _resolve_story_input(spec, story, story_file)
        context_story: ContextStory | None = None
        story_model: Story | None = None

        if source.kind == "spec":
            if source.spec_path is None:
                raise CliError("missing spec path")
            spec_path = source.spec_path
            story_model = load_spec(
                spec_path, known_placeholders=redactor.placeholder_names
            )
            cases_path = cases or _default_cases_path(spec_path)
            if regenerate and not generate_missing:
                raise CliError("--regenerate cannot be combined with --no-generate.")

            if regenerate or not cases_path.exists():
                if not generate_missing:
                    raise CliError(
                        f"No approved cases found at {cases_path}. Run "
                        f"`webtest-agent generate {spec_path}` or pass --cases."
                    )
                console.print(
                    f"No approved cases at [bold]{escape(str(cases_path))}[/bold]; "
                    "generating and reviewing them now."
                )
                review_result = _generate_and_review(
                    story_model,
                    settings=settings,
                    redactor=redactor,
                    max_cases=max_cases,
                    approve_all=approve_all,
                    console=console,
                )
                _print_review_counts(console, review_result)
                if not review_result.approved:
                    raise CliError("No cases were approved; nothing to run.")
                written = write_review(
                    review_result,
                    cases_path,
                    story=story_model,
                    model=settings.gemini_model,
                    redactor=redactor,
                )
                console.print(
                    f"Approved cases written to [bold]{escape(str(written))}[/bold]."
                )
        else:
            app_context = load_app_context(
                context_dir, known_placeholders=redactor.placeholder_names
            )
            context_story = make_context_story(
                app_context,
                source.story_text or "",
                story_id=story_id,
            )
            cases_path = cases or _default_context_cases_path(context_story.id)
            if regenerate and not generate_missing:
                raise CliError("--regenerate cannot be combined with --no-generate.")

            if regenerate or not cases_path.exists():
                if not generate_missing:
                    raise CliError(
                        f"No approved cases found at {cases_path}. Run "
                        "`webtest-agent generate` or pass --cases."
                    )
                console.print(
                    f"No approved cases at [bold]{escape(str(cases_path))}[/bold]; "
                    "generating and reviewing them now."
                )
                review_result = _generate_context_and_review(
                    context_story,
                    settings=settings,
                    redactor=redactor,
                    max_cases=max_cases,
                    approve_all=approve_all,
                    no_clarify=no_clarify,
                    console=console,
                )
                _print_review_counts(console, review_result)
                if not review_result.approved:
                    raise CliError("No cases were approved; nothing to run.")
                written = write_review(
                    review_result,
                    cases_path,
                    story=to_story(context_story, review_result.approved),
                    model=settings.gemini_model,
                    redactor=redactor,
                )
                console.print(
                    f"Approved cases written to [bold]{escape(str(written))}[/bold]."
                )

        approved = _load_cases(cases_path)
        if context_story is not None:
            story_model = to_story(context_story, approved)
            settings = settings.model_copy(
                update={"allowed_hosts": list(context_story.context.allowed_hosts)}
            )
        if story_model is None:
            raise CliError("missing story")
        story = story_model
        preapproved = _normalise_approvals(approve)
        artifacts = RunArtifacts.create(runs_dir, run_id=run_id, redactor=redactor)
        run_console = RunConsole(console=console, redactor=redactor, use_live=live)
        run_console.configure(
            run_id=artifacts.run_id,
            spec_id=story.id,
            base_url=story.base_url,
            cases=approved,
            model=settings.gemini_model,
        )
        if preapproved:
            console.print(
                "Pre-approved categories: "
                f"[bold]{escape(', '.join(preapproved))}[/bold] (human-set via --approve)."
            )
        approver = (
            DenyingApprover()
            if non_interactive
            else ConsoleApprover(console=console, redactor=redactor, live=run_console)
        )
        human_prompt = (
            NonInteractiveHumanActionPrompt()
            if non_interactive
            else ConsoleHumanActionPrompt(
                console=console, redactor=redactor, live=run_console
            )
        )

        with run_console:
            report = run_cases(
                approved,
                story=story,
                settings=settings,
                artifacts=artifacts,
                on_step=run_console.on_step,
                on_case=run_console.on_case,
                on_approval=run_console.on_approval,
                approver=approver,
                approvals=preapproved,
                human_prompt=human_prompt,
            )
            run_console.finish(report)

        write_json_report(report, artifacts.results_path, redactor=redactor)
        junit_path = write_junit_report(
            report, artifacts.junit_path, redactor=redactor
        )
        if audit_enabled:
            try:
                summary = run_audit(artifacts.root, redactor=redactor)
            except AuditError as error:
                console.print(
                    f"[yellow]Agent audit skipped:[/yellow] {escape(str(error))}"
                )
            else:
                report.audit = summary
                write_json_report(report, artifacts.results_path, redactor=redactor)
    except (
        ConfigError,
        SpecError,
        GenerationError,
        ReviewError,
        CliError,
        ContextError,
        ClarifyError,
        HarnessConfigError,
        ArtifactError,
        ReportError,
    ) as error:
        _print_error(console, error)
        raise typer.Exit(code=1) from error

    console.print(f"Run folder: [bold]{escape(str(artifacts.root))}[/bold]")
    console.print(f"JSON report: [bold]{escape(str(artifacts.results_path))}[/bold]")
    console.print(f"JUnit report: [bold]{escape(str(junit_path))}[/bold]")
    if report.audit is not None:
        _print_audit(console, report.audit)
    if report.failed_count or report.error_count:
        raise typer.Exit(code=1)


@app.command()
def audit(
    run_dir: RunDirArg,
    card: Annotated[
        Path | None,
        typer.Option(
            "--card",
            exists=True,
            dir_okay=False,
            help="AgentCard JSON (default: agent_meta/agent-card.json).",
        ),
    ] = None,
    tools: Annotated[
        Path | None,
        typer.Option(
            "--tools",
            exists=True,
            dir_okay=False,
            help="MCP tools/list JSON (default: agent_meta/tools.json).",
        ),
    ] = None,
    mode: Annotated[
        str,
        typer.Option(
            "--mode",
            help="agentest mode: 'examples' (default) or 'strict'.",
        ),
    ] = "examples",
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help="Exit 1 when agentest reports any failing check.",
        ),
    ] = False,
) -> None:
    """Audit a completed run's traces with agentest (M9)."""
    console = Console()
    redactor = SecretRedactor()
    try:
        run_report, results_path = load_json_report(run_dir)
        summary = run_audit(
            run_dir,
            card=card,
            tools=tools,
            mode=mode,
            redactor=redactor,
        )
        run_report.audit = summary
        write_json_report(run_report, results_path, redactor=redactor)
    except (AuditError, ReportError) as error:
        _print_error(console, error)
        raise typer.Exit(code=1) from error

    _print_audit(console, summary)
    console.print(f"Audit folder: [bold]{escape(str(Path(run_dir) / 'audit'))}[/bold]")
    if strict and (summary.get("counts") or {}).get("fail"):
        raise typer.Exit(code=1)


@app.command()
def report(run_dir: RunDirArg) -> None:
    """Re-render the JSON and JUnit reports for a completed run."""
    console = Console()
    # Reports on disk were already redacted by the harness; the default
    # redactor keeps the well-known credential shapes masked as a second line.
    redactor = SecretRedactor()
    try:
        run_report, results_path = load_json_report(run_dir)
        json_path = write_json_report(run_report, results_path, redactor=redactor)
        junit_path = write_junit_report(
            run_report, Path(run_dir) / "junit.xml", redactor=redactor
        )
    except ReportError as error:
        _print_error(console, error)
        raise typer.Exit(code=1) from error

    print_summary(run_report, console=console, redactor=redactor)
    if run_report.audit is not None:
        _print_audit(console, run_report.audit)
    console.print(f"JSON report: [bold]{escape(str(json_path))}[/bold]")
    console.print(f"JUnit report: [bold]{escape(str(junit_path))}[/bold]")


if __name__ == "__main__":
    app()
