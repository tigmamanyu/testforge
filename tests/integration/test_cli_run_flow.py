"""End-to-end CLI ``run`` test against the local fixture site (M8).

The Gemini client is replaced by a scripted model, but everything else is real:
the CLI, the harness, Playwright, the live/summary console and both reporters.
This is the M8 "story to report in one command" path without an API key or
network access.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

import webtest_agent.cli as cli
from webtest_agent.browser.session import BrowserManager
from webtest_agent.config import Settings
from webtest_agent.harness.runner import run_cases as real_run_cases
from webtest_agent.models import Story
from webtest_agent.models import TestCase as CaseModel
from webtest_agent.safety.redact import PLACEHOLDER_PASSWORD, PLACEHOLDER_USERNAME

pytestmark = pytest.mark.integration


class ScriptedModel:
    """Minimal stand-in for ``ChatGoogleGenerativeAI`` with tool calling."""

    def __init__(self, responses: Sequence[AIMessage | Exception]) -> None:
        self.responses = list(responses)
        self._call_number = 0

    def bind_tools(self, tools: Sequence[dict[str, Any]], **kwargs: Any) -> ScriptedModel:
        return self

    def invoke(self, input: Any, **kwargs: Any) -> AIMessage:
        if not self.responses:
            raise AssertionError("the scripted model ran out of responses")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def call(self, name: str, **arguments: Any) -> AIMessage:
        self._call_number += 1
        return AIMessage(
            content="",
            tool_calls=[
                {"name": name, "args": arguments, "id": f"call-{self._call_number}"}
            ],
        )


def login_case() -> CaseModel:
    return CaseModel.model_validate(
        {
            "id": "pass-1",
            "title": "Valid user can log in",
            "goal": "Log in with the test account and reach the dashboard.",
            "expected": [
                "The URL contains dashboard.html.",
                "The dashboard greets the signed-in user.",
            ],
            "data": {
                "username": PLACEHOLDER_USERNAME,
                "password": PLACEHOLDER_PASSWORD,
            },
        }
    )


def login_responses() -> list[AIMessage | Exception]:
    model = ScriptedModel([])
    return [
        model.call("navigate", url="/login.html"),
        model.call("fill", selector="#username", value=PLACEHOLDER_USERNAME),
        model.call("fill", selector="#password", value=PLACEHOLDER_PASSWORD),
        model.call("click", selector="#login"),
        model.call("assert_url", expected="dashboard.html", outcome=1),
        model.call("assert_text", selector="#welcome", expected="Welcome, alice", outcome=2),
        model.call(
            "finish",
            verdict="pass",
            reason="The dashboard URL and the greeting both match.",
        ),
    ]


def test_cli_run_produces_json_and_junit_with_real_browser_artifacts(
    browser_manager: BrowserManager,
    fixture_base_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.model_validate(
        {
            "google_api_key": "fake-api-key-for-tests",
            "gemini_model": "gemini-test",
            "base_url": fixture_base_url,
            "allowed_hosts": [urlsplit(fixture_base_url).netloc],
            "test_username": "alice",
            "test_password": "hunter2",
            "max_steps_per_test": 10,
            "step_timeout_s": 3.0,
            "run_timeout_s": 30.0,
            "headless": True,
        }
    )
    story = Story.model_validate(
        {
            "id": "login-smoke",
            "title": "Registered user can log in",
            "base_url": fixture_base_url,
            "user_story": "As a registered user I want to log in.",
            "acceptance_criteria": [
                {"id": "ac-1", "criterion": "Valid credentials log in."}
            ],
            "test_data": {
                "username": PLACEHOLDER_USERNAME,
                "password": PLACEHOLDER_PASSWORD,
            },
        }
    )
    case = login_case()

    spec = tmp_path / "example_login.yaml"
    spec.write_text("id: login-smoke\n", encoding="utf-8")
    cases_path = tmp_path / "example_login.cases.json"
    cases_path.write_text(
        json.dumps({"spec_id": story.id, "cases": [case.model_dump(mode="json")]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "load_spec", lambda path, **kwargs: story)

    model = ScriptedModel(login_responses())

    def cli_run_cases(cases: Sequence[CaseModel], **kwargs: Any) -> Any:
        return real_run_cases(
            cases,
            model_factory=lambda: model,
            manager=browser_manager,
            **kwargs,
        )

    monkeypatch.setattr(cli, "run_cases", cli_run_cases)

    outcome = CliRunner().invoke(
        cli.app,
        [
            "run",
            str(spec),
            "--runs-dir",
            str(tmp_path / "runs"),
            "--run-id",
            "cli-integration",
            "--no-live",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    run_root = tmp_path / "runs" / "cli-integration"
    payload = json.loads((run_root / "results.json").read_text(encoding="utf-8"))
    assert payload["summary"] == {
        "total": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
    }
    assert (run_root / "junit.xml").is_file()
    assert (run_root / "artifacts" / "pass-1" / "trace.zip").is_file()
    assert (run_root / "artifacts" / "pass-1" / "steps.jsonl").is_file()
    assert "1 passed" in outcome.output

    # M9: the audit is a second, clearly separate verdict. When agentest is not
    # installed the run must still succeed and say so instead of failing the app.
    audit = payload["audit"]
    if audit is None:
        assert "Agent audit skipped" in outcome.output
    else:
        assert audit["agentest_schema"] == "agentest.verdicts/1"
        assert audit["counts"]["pass"] + audit["counts"]["fail"] == audit["decided"]
        assert audit["decided"] > 0
        assert audit["total"] > audit["decided"]
        assert "separate from the app verdict" in outcome.output
        assert (run_root / "audit" / "verdicts.json").is_file()
        assert (run_root / "audit" / "agentest.log").is_file()
