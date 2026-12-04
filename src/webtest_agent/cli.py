"""Typer entrypoint for webtest-agent.

The commands below are registered as stubs during project setup so that the
console script and ``--help`` work. Each is implemented in the milestone that
owns it (see PLAN.md §6): generate in M7, run in M8, audit in M9, report in M8.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from webtest_agent.config import ConfigError, get_settings
from webtest_agent.generator import (
    DEFAULT_MAX_CASES,
    GenerationError,
    GeneratorConfig,
    TestCaseGenerator,
)
from webtest_agent.review import (
    ReviewError,
    RichPrompter,
    review_cases,
    write_review,
)
from webtest_agent.safety.redact import SecretRedactor
from webtest_agent.spec_loader import SpecError, load_spec

app = typer.Typer(
    name="webtest-agent",
    help="Test a web application from a user story with an AI agent, then audit the agent.",
    no_args_is_help=True,
    add_completion=False,
)

_NOT_IMPLEMENTED = "not implemented yet; see PLAN.md §6 for the owning milestone"

SpecArg = Annotated[Path, typer.Argument(help="Path to a story spec file (YAML).", exists=True)]
RunDirArg = Annotated[Path, typer.Argument(help="Run folder produced by `run`.", exists=True)]


def _todo(milestone: str) -> None:
    typer.secho(f"{_NOT_IMPLEMENTED} ({milestone}).", fg="yellow", err=True)
    raise typer.Exit(code=2)


@app.command()
def generate(
    spec: SpecArg,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Where to write the approved cases (default: next to the spec).",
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
    """Generate test cases from a story spec and review them before execution."""
    console = Console()
    try:
        settings = get_settings()
        story = load_spec(spec)
        redactor = SecretRedactor.from_settings(settings)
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
    except (ConfigError, SpecError, GenerationError, ValueError) as error:
        console.print(f"[red]Error:[/red] {escape(str(error))}")
        raise typer.Exit(code=1) from error

    console.print(f"Generated [bold]{len(cases)}[/bold] case(s).")
    try:
        result = review_cases(
            cases,
            prompter=RichPrompter(console=console, redactor=redactor),
            auto_approve=approve_all,
            redactor=redactor,
        )
    except ReviewError as error:
        console.print(f"[red]Error:[/red] {escape(str(error))}")
        raise typer.Exit(code=1) from error

    counts = result.summary()
    console.print(
        f"Approved [bold]{counts['approved']}[/bold] of {counts['generated']} case(s); "
        f"dropped {counts['dropped']}, edited {counts['edited']}."
    )
    if not result.approved:
        console.print("[yellow]No cases approved; nothing to run.[/yellow]")
        return
    if dry_run:
        console.print("[yellow]Dry run: no file written.[/yellow]")
        return

    target = output or spec.with_name(f"{spec.stem}.cases.json")
    try:
        written = write_review(
            result,
            target,
            story=story,
            model=settings.gemini_model,
            redactor=redactor,
        )
    except ReviewError as error:
        console.print(f"[red]Error:[/red] {escape(str(error))}")
        raise typer.Exit(code=1) from error
    console.print(f"Approved cases written to [bold]{escape(str(written))}[/bold].")


@app.command()
def run(
    spec: SpecArg,
    resume_run: Annotated[
        Path | None,
        typer.Option("--resume", help="Re-run the approved cases from an existing run folder."),
    ] = None,
) -> None:
    """Execute approved test cases against the target application."""
    _todo("M8")


@app.command()
def audit(run_dir: RunDirArg) -> None:
    """Audit a completed run's traces with agentest."""
    _todo("M9")


@app.command()
def report(run_dir: RunDirArg) -> None:
    """Re-render the JSON and JUnit reports for a completed run."""
    _todo("M8")


if __name__ == "__main__":
    app()
