"""Unit tests for loading and validating story specs."""

from __future__ import annotations

from pathlib import Path

import pytest

from webtest_agent.spec_loader import SpecError, load_spec, load_spec_text

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_SPEC = REPO_ROOT / "specs" / "example_login.yaml"


def spec_yaml(*, acceptance_criteria: str | None = None, **overrides: str) -> str:
    values = {
        "id": "login-smoke",
        "title": "Registered user can log in",
        "base_url": "http://localhost:5173",
        "user_story": "As a registered user I want to log in.",
    }
    values.update(overrides)
    lines = [f"{key}: {value}" for key, value in values.items()]
    lines.append("acceptance_criteria:")
    if acceptance_criteria is None:
        lines.append("  - id: ac-1")
        lines.append("    criterion: Valid credentials log in.")
    else:
        lines.append(acceptance_criteria)
    return "\n".join(lines) + "\n"


def test_loads_the_sample_spec() -> None:
    story = load_spec(SAMPLE_SPEC, env={"BASE_URL": "http://localhost:5173"})

    assert story.id == "login-smoke"
    assert story.title == "Registered user can log in"
    assert story.base_url == "http://localhost:5173"
    assert [criterion.id for criterion in story.acceptance_criteria] == ["ac-1", "ac-2"]
    assert story.tags == ["smoke", "auth"]
    assert story.start_path == "http://localhost:5173/login"
    assert story.preconditions == [
        "Test user is not logged in and has a valid account with email "
        "`{{TEST_USERNAME}}` and password `{{TEST_PASSWORD}}`.",
        "Login form is on `http://localhost:5173/login` (no modal)",
    ]
    assert story.acceptance_criteria[0].expect is not None
    assert story.acceptance_criteria[0].expect.url_path == "http://localhost:5173/"
    assert story.acceptance_criteria[1].expect is not None
    assert story.acceptance_criteria[1].expect.url_path == "http://localhost:5173/login"
    assert (
        story.acceptance_criteria[1].expect.text_visible == "Invalid email or password"
    )
    assert story.hints.known_routes == {
        "login": "http://localhost:5173/login",
        "home": "http://localhost:5173/",
    }
    assert story.hints.out_of_scope == ["sign-up, forgot-password, social login"]
    assert story.limits.max_steps == 20
    assert story.start_url() == "http://localhost:5173/login"


def test_test_data_placeholders_are_preserved_verbatim() -> None:
    story = load_spec(
        SAMPLE_SPEC,
        env={
            "BASE_URL": "http://localhost:5173",
            "TEST_USERNAME": "real-user@example.com",
            "TEST_PASSWORD": "real-secret",
        },
    )

    assert story.test_data["username"] == "{{TEST_USERNAME}}"
    assert story.test_data["password"] == "{{TEST_PASSWORD}}"
    assert story.test_data["invalid_password"] == "not-the-password-1!"
    assert "real-secret" not in story.model_dump_json()
    assert "real-user@example.com" not in story.model_dump_json()


def test_known_placeholders_are_accepted() -> None:
    text = spec_yaml() + 'test_data:\n  admin_password: "{{ADMIN_PASSWORD}}"\n'

    story = load_spec_text(
        text,
        env={},
        known_placeholders={"ADMIN_PASSWORD", "TEST_USERNAME"},
    )

    assert story.test_data["admin_password"] == "{{ADMIN_PASSWORD}}"


def test_known_placeholder_in_acceptance_criterion_is_accepted() -> None:
    text = spec_yaml(
        acceptance_criteria=(
            "  - id: ac-1\n"
            "    criterion: The registration PIN is shown.\n"
            "    expect:\n"
            '      text_visible: "{{REGISTRATION_PIN}}"'
        )
    )

    story = load_spec_text(
        text,
        env={},
        known_placeholders={"REGISTRATION_PIN"},
    )

    assert story.acceptance_criteria[0].expect is not None
    assert story.acceptance_criteria[0].expect.text_visible == "{{REGISTRATION_PIN}}"


def test_unknown_placeholder_reports_the_path_and_the_fix() -> None:
    text = spec_yaml() + 'test_data:\n  admin_password: "{{ADMIN_PASSWROD}}"\n'

    with pytest.raises(SpecError) as excinfo:
        load_spec_text(text, env={}, known_placeholders={"ADMIN_PASSWORD"})

    message = str(excinfo.value)
    assert "test_data.admin_password" in message
    assert "{{ADMIN_PASSWROD}}" in message
    assert "SECRET_ADMIN_PASSWROD" in message


def test_unknown_placeholder_in_expectation_reports_the_path() -> None:
    text = spec_yaml(
        acceptance_criteria=(
            "  - id: ac-1\n"
            "    criterion: The registration PIN is shown.\n"
            "    expect:\n"
            '      text_visible: "{{PIN_TYPO}}"'
        )
    )

    with pytest.raises(SpecError) as excinfo:
        load_spec_text(text, env={}, known_placeholders={"REGISTRATION_PIN"})

    assert "acceptance_criteria[0].expect.text_visible" in str(excinfo.value)


def test_placeholder_validation_is_skipped_without_known_placeholders() -> None:
    text = spec_yaml() + 'test_data:\n  admin_password: "{{ADMIN_PASSWROD}}"\n'

    story = load_spec_text(text, env={})

    assert story.test_data["admin_password"] == "{{ADMIN_PASSWROD}}"


def test_secret_environment_references_are_refused() -> None:
    text = spec_yaml() + "test_data:\n  pin: ${SECRET_REGISTRATION_PIN}\n"

    with pytest.raises(SpecError) as excinfo:
        load_spec_text(text, env={"SECRET_REGISTRATION_PIN": "4821"})

    message = str(excinfo.value)
    assert "test_data.pin" in message
    assert "{{REGISTRATION_PIN}}" in message


def test_expands_environment_references() -> None:
    story = load_spec_text(
        spec_yaml(base_url="${APP_ORIGIN}/login"),
        env={"APP_ORIGIN": "http://localhost:5173"},
    )

    assert story.base_url == "http://localhost:5173/login"


def test_expands_references_nested_in_test_data() -> None:
    text = spec_yaml() + "test_data:\n  tenant: ${TENANT}\n"

    story = load_spec_text(text, env={"TENANT": "acme"})

    assert story.test_data == {"tenant": "acme"}


def test_missing_environment_variable_is_reported_with_its_location() -> None:
    with pytest.raises(SpecError) as excinfo:
        load_spec_text(spec_yaml(base_url="${BASE_URL}"), env={})

    message = str(excinfo.value)
    assert "base_url" in message
    assert "BASE_URL" in message
    assert "not set" in message


def test_dotenv_file_is_used_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("BASE_URL", raising=False)
    (tmp_path / ".env").write_text("BASE_URL=http://localhost:5173\n", encoding="utf-8")
    spec_path = tmp_path / "spec.yaml"
    spec_path.write_text(spec_yaml(base_url="${BASE_URL}"), encoding="utf-8")

    story = load_spec(spec_path)

    assert story.base_url == "http://localhost:5173"


def test_keeps_unknown_fields_for_forward_compatibility() -> None:
    story = load_spec_text(spec_yaml(unexpected="typo"), env={})

    assert story.model_extra == {"unexpected": "typo"}


def test_still_rejects_a_missing_required_field() -> None:
    text = spec_yaml().replace("acceptance_criteria:", "acceptance_criterion:")

    with pytest.raises(SpecError, match="acceptance_criteria"):
        load_spec_text(text, env={})


def test_rejects_missing_required_fields() -> None:
    text = spec_yaml()
    text = text.replace("title: Registered user can log in\n", "")

    with pytest.raises(SpecError) as excinfo:
        load_spec_text(text, env={})

    assert "title: Field required" in str(excinfo.value)


def test_rejects_duplicate_acceptance_criterion_ids() -> None:
    text = spec_yaml(
        acceptance_criteria=(
            "  - id: ac-1\n"
            "    criterion: First.\n"
            "  - id: ac-1\n"
            "    criterion: Second."
        )
    )

    with pytest.raises(SpecError, match="duplicate acceptance criterion"):
        load_spec_text(text, env={})


def test_rejects_invalid_yaml() -> None:
    with pytest.raises(SpecError, match="Invalid YAML"):
        load_spec_text("id: [unclosed", env={})


def test_rejects_an_empty_spec() -> None:
    with pytest.raises(SpecError, match="is empty"):
        load_spec_text("\n# only a comment\n", env={})


def test_rejects_a_non_mapping_spec() -> None:
    with pytest.raises(SpecError, match="must be a YAML mapping"):
        load_spec_text("- just\n- a list\n", env={})


def test_reports_the_source_path_in_validation_errors(tmp_path: Path) -> None:
    spec_path = tmp_path / "broken.yaml"
    spec_path.write_text(spec_yaml(base_url="not-a-url"), encoding="utf-8")

    with pytest.raises(SpecError) as excinfo:
        load_spec(spec_path, env={})

    assert str(spec_path) in str(excinfo.value)


def test_missing_file_raises_a_spec_error(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="Spec file not found"):
        load_spec(tmp_path / "missing.yaml", env={})


def test_loads_network_watch_entries_in_order() -> None:
    text = spec_yaml() + (
        "network_watch:\n"
        "  - method: post\n"
        "    url_pattern: /vendor/products\n"
        "    mode: contains\n"
        "    description: creating a product must not happen\n"
        "  - method: PUT\n"
        "    url_pattern: /vendor/products\n"
        "    mode: equals\n"
    )

    story = load_spec_text(text, env={})

    assert [watch.method for watch in story.network_watch] == ["POST", "PUT"]
    assert story.network_watch[0].description == "creating a product must not happen"
    assert story.network_watch[1].mode == "equals"
    assert [watch.expect for watch in story.network_watch] == ["absent", "absent"]


def test_loads_vendor_product_required_fields_spec() -> None:
    story = load_spec(
        REPO_ROOT / "specs" / "vendor_product_required_fields.yaml",
        env={"BASE_URL": "http://localhost:8000"},
    )
    assert [criterion.id for criterion in story.acceptance_criteria] == [
        "AC1",
        "AC2",
        "AC3",
        "AC4",
        "AC5",
        "AC6",
    ]
    assert story.user_story.startswith("As a vendor")
    assert story.start_path == "/login"
    assert story.test_data["username"] == "{{VENDOR_USERNAME}}"
    assert [(w.method, w.url_pattern, w.mode) for w in story.network_watch] == [
        ("POST", "/vendor/products", "contains"),
    ]


def test_loads_vendor_create_product_spec() -> None:
    story = load_spec(
        REPO_ROOT / "specs" / "vendor_create_product.yaml",
        env={"BASE_URL": "http://localhost:8000"},
    )
    assert [criterion.id for criterion in story.acceptance_criteria] == [
        "AC1",
        "AC2",
        "AC3",
        "AC4",
        "AC5",
        "AC6",
    ]
    assert story.human_actions == [
        "upload_product_image: upload a product image using the image field on "
        "the form, then confirm with yes/done in the terminal."
    ]
    assert [(w.method, w.url_pattern, w.mode, w.expect, w.status) for w in story.network_watch] == [
        ("POST", "/products/", "contains", "present", 201),
    ]


def test_rejects_old_story_key_when_only_story_is_present() -> None:
    text = (
        "id: old-style\n"
        "title: Old style\n"
        "story: >\n"
        "  As someone I want something.\n"
        "base_url: http://localhost:8000\n"
        'acceptance_criteria:\n  - id: AC1\n    criterion: "X"\n'
    )
    with pytest.raises(SpecError):
        load_spec_text(text, env={})
