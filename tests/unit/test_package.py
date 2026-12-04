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


def test_remaining_stub_commands_exit_nonzero(tmp_path) -> None:
    spec = tmp_path / "spec.yaml"
    spec.write_text("id: smoke\n", encoding="utf-8")

    for args in (
        ["run", str(spec)],
        ["audit", str(tmp_path)],
        ["report", str(tmp_path)],
    ):
        result = CliRunner().invoke(app, args)

        assert result.exit_code == 2
        assert "not implemented" in result.output
