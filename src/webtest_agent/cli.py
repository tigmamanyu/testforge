"""Typer entrypoint for webtest-agent.

The commands below are registered as stubs during project setup so that the
console script and ``--help`` work. Each is implemented in the milestone that
owns it (see PLAN.md §6): generate in M7, run in M8, audit in M9, report in M8.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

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
def generate(spec: SpecArg) -> None:
    """Generate test cases from a story spec and review them before execution."""
    _todo("M7")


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
