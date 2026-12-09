"""Unit tests for the M7 ``generate`` CLI command (no live LLM calls)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.config import ConfigError, Settings
from webtest_agent.generator import GenerationError
from webtest_agent.models import Story
from webtest_agent.models import TestCase as Case
from webtest_agent.review import ReviewResult
from webtest_agent.spec_loader import SpecError

runner = CliRunner()


def make_settings() -> Settings:
    return Settings(
        google_api_key=SecretStr("fake-api-key-for-tests"),
        gemini_model="gemini-test",
    )


def make_story() -> Story:
    return Story.model_validate(
        {
            "id": "login-smoke",
            "title": "Registered user can log in",
            "base_url": "http://localhost:5173",
            "user_story": "As a registered user I want to log in.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Valid credentials log in."}
            ],
            "test_data": {"password": "{{TEST_PASSWORD}}"},
        }
    )


def make_cases() -> list[Case]:
    return [
        Case(
            id="tc-01-login",
            title="Valid login",
            goal="Log in.",
            expected=["The dashboard is shown."],
            data={"password": "{{TEST_PASSWORD}}"},
        ),
        Case(
            id="tc-02-invalid",
            title="Invalid password",
            goal="Reject an invalid password.",
            expected=["An error is shown."],
        ),
    ]


def install_fakes(
    monkeypatch: Any,
    tmp_path: Path,
    *,
    cases: list[Case] | None = None,
    result: ReviewResult | None = None,
    error: Exception | None = None,
    captured: dict[str, Any] | None = None,
) -> Path:
    spec_path = tmp_path / "example_login.yaml"
    spec_path.write_text("id: login-smoke\n", encoding="utf-8")
    fake_cases = cases if cases is not None else make_cases()

    def fake_load_spec(path: Any, **kwargs: Any) -> Story:
        if captured is not None:
            captured.update(kwargs)
        return make_story()

    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    monkeypatch.setattr(cli, "load_spec", fake_load_spec)
    if error is not None:

        def fail(self: Any, story: Story) -> list[Case]:
            raise error

        monkeypatch.setattr(cli.TestCaseGenerator, "generate", fail)
    else:
        monkeypatch.setattr(
            cli.TestCaseGenerator, "generate", lambda self, story: fake_cases
        )
    if result is not None:
        monkeypatch.setattr(cli, "review_cases", lambda cases, **kwargs: result)
    return spec_path


def test_generate_writes_only_approved_cases(monkeypatch: Any, tmp_path: Path) -> None:
    cases = make_cases()
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        cases=cases,
        result=ReviewResult(approved=(cases[0],), dropped=(cases[1],)),
    )

    outcome = runner.invoke(cli.app, ["generate", str(spec_path)])

    assert outcome.exit_code == 0, outcome.output
    target = spec_path.with_name("example_login.cases.json")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert [case["id"] for case in payload["cases"]] == ["tc-01-login"]
    assert payload["dropped_case_ids"] == ["tc-02-invalid"]
    assert "written to" in outcome.output


def test_generate_respects_an_explicit_output_path(
    monkeypatch: Any, tmp_path: Path
) -> None:
    cases = make_cases()
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        cases=cases,
        result=ReviewResult(approved=tuple(cases)),
    )
    target = tmp_path / "approved" / "cases.json"

    outcome = runner.invoke(
        cli.app, ["generate", str(spec_path), "--output", str(target)]
    )

    assert outcome.exit_code == 0, outcome.output
    assert target.is_file()


def test_generate_yes_skips_the_interactive_review(monkeypatch: Any, tmp_path: Path) -> None:
    cases = make_cases()
    seen: dict[str, Any] = {}

    def fake_review(cases: Any, **kwargs: Any) -> ReviewResult:
        seen.update(kwargs)
        return ReviewResult(approved=tuple(cases))

    spec_path = install_fakes(monkeypatch, tmp_path, cases=cases)
    monkeypatch.setattr(cli, "review_cases", fake_review)

    outcome = runner.invoke(cli.app, ["generate", str(spec_path), "--yes"])

    assert outcome.exit_code == 0, outcome.output
    assert seen["auto_approve"] is True


def test_generate_dry_run_writes_nothing(monkeypatch: Any, tmp_path: Path) -> None:
    cases = make_cases()
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        cases=cases,
        result=ReviewResult(approved=tuple(cases)),
    )

    outcome = runner.invoke(cli.app, ["generate", str(spec_path), "--dry-run"])

    assert outcome.exit_code == 0, outcome.output
    assert not spec_path.with_name("example_login.cases.json").exists()
    assert "Dry run" in outcome.output


def test_generate_passes_known_placeholders_to_load_spec(
    monkeypatch: Any, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        result=ReviewResult(approved=()),
        captured=captured,
    )
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: Settings(
            google_api_key=SecretStr("fake-api-key-for-tests"),
            gemini_model="gemini-test",
            extra_secrets={"ADMIN_PASSWORD": SecretStr("s3cret-value")},
        ),
    )

    outcome = runner.invoke(cli.app, ["generate", str(spec_path), "--dry-run"])

    assert outcome.exit_code == 0, outcome.output
    assert "ADMIN_PASSWORD" in captured["known_placeholders"]
    assert "GOOGLE_API_KEY" in captured["known_placeholders"]


def test_generate_with_no_approved_cases_does_not_write(
    monkeypatch: Any, tmp_path: Path
) -> None:
    cases = make_cases()
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        cases=cases,
        result=ReviewResult(dropped=tuple(cases)),
    )

    outcome = runner.invoke(cli.app, ["generate", str(spec_path)])

    assert outcome.exit_code == 0, outcome.output
    assert "No cases approved" in outcome.output
    assert not spec_path.with_name("example_login.cases.json").exists()


def test_generate_reports_a_gemini_error(monkeypatch: Any, tmp_path: Path) -> None:
    spec_path = install_fakes(
        monkeypatch,
        tmp_path,
        error=GenerationError("Gemini API call failed: quota exceeded"),
    )

    outcome = runner.invoke(cli.app, ["generate", str(spec_path)])

    assert outcome.exit_code == 1
    assert "Gemini API call failed" in outcome.output
    assert "quota exceeded" in outcome.output


def test_generate_reports_a_spec_error(monkeypatch: Any, tmp_path: Path) -> None:
    spec_path = install_fakes(monkeypatch, tmp_path)

    def fail(path: Any, **kwargs: Any) -> Story:
        raise SpecError("bad spec")

    monkeypatch.setattr(cli, "load_spec", fail)

    outcome = runner.invoke(cli.app, ["generate", str(spec_path)])

    assert outcome.exit_code == 1
    assert "bad spec" in outcome.output


def test_generate_reports_a_config_error(monkeypatch: Any, tmp_path: Path) -> None:
    spec_path = install_fakes(monkeypatch, tmp_path)

    def fail() -> Settings:
        raise ConfigError("missing key")

    monkeypatch.setattr(cli, "get_settings", fail)

    outcome = runner.invoke(cli.app, ["generate", str(spec_path)])

    assert outcome.exit_code == 1
    assert "missing key" in outcome.output
