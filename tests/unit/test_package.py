"""Packaging smoke tests: the skeleton imports and the CLI is wired up."""

from typer.testing import CliRunner

import webtest_agent
from webtest_agent.cli import app


def test_version_is_set() -> None:
    assert webtest_agent.__version__ == "0.1.0"


def test_cli_help_lists_all_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    for command in ("generate", "run", "audit", "report"):
        assert command in result.output


def test_audit_reports_a_missing_run_folder_clearly(tmp_path) -> None:
    result = CliRunner().invoke(app, ["audit", str(tmp_path)])

    assert result.exit_code == 1
    assert "No results file found" in result.output
