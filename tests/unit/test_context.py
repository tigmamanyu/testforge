"""Unit tests for loading and validating the application context."""

from __future__ import annotations

from pathlib import Path

import pytest

from webtest_agent.context import (
    MAX_APP_MD_CHARS,
    MAX_FEATURE_SECTION_CHARS,
    AppContext,
    ContextError,
    RuleRef,
    load_app_context,
    parse_features,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_CONTEXT = REPO_ROOT / "tests" / "fixtures" / "app-context"
FIXTURE_PLACEHOLDERS = {
    "VENDOR_USERNAME",
    "VENDOR_PASSWORD",
    "ADMIN_USERNAME",
    "ADMIN_PASSWORD",
}

DEFAULT_APP_MD = "# Acme Store\n\nA small test shop.\n"
DEFAULT_FEATURES_MD = (
    "## Vendor adds a product\n"
    "Tags: vendor\n"
    "\n"
    "- VENDOR-ADD-1: After login the vendor lands on the dashboard.\n"
)
DEFAULT_CONFIG_YAML = (
    'base_url: "http://localhost:5173"\n'
    'start_path: "/login"\n'
    "test_accounts:\n"
    "  vendor:\n"
    '    username: "{{VENDOR_USERNAME}}"\n'
    '    password: "{{VENDOR_PASSWORD}}"\n'
)


def write_context(
    root: Path,
    *,
    app_md: str | None = DEFAULT_APP_MD,
    features_md: str | None = DEFAULT_FEATURES_MD,
    config_yaml: str | None = DEFAULT_CONFIG_YAML,
    known_bugs_md: str | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    files = {
        "app.md": app_md,
        "features.md": features_md,
        "config.yaml": config_yaml,
        "known-bugs.md": known_bugs_md,
    }
    for name, content in files.items():
        if content is not None:
            (root / name).write_text(content, encoding="utf-8")
    return root


# 1. Fixture directory
def test_loads_the_fixture_context() -> None:
    context = load_app_context(
        FIXTURE_CONTEXT,
        env={},
        known_placeholders=FIXTURE_PLACEHOLDERS,
    )

    assert context.root == FIXTURE_CONTEXT
    assert context.base_url == "http://localhost:5173"
    assert context.start_path == "/login"
    assert context.allowed_hosts == ("localhost",)
    assert [account.name for account in context.accounts] == ["vendor", "admin"]
    assert context.test_data == {
        "vendor_username": "{{VENDOR_USERNAME}}",
        "vendor_password": "{{VENDOR_PASSWORD}}",
        "admin_username": "{{ADMIN_USERNAME}}",
        "admin_password": "{{ADMIN_PASSWORD}}",
    }
    assert context.known_bugs is not None
    assert "Do not test" in context.known_bugs
    assert "Acme Store" in context.app_md
    assert list(context.rules) == [
        "VENDOR-ADD-1",
        "VENDOR-ADD-4",
        "VENDOR-ADD-7",
        "VENDOR-ADD-8",
        "ADMIN-VENDOR-1",
        "ADMIN-VENDOR-2",
        "ADMIN-VENDOR-3",
    ]
    assert len(context.features) == 2


# 2. parse_features grammar
def test_parse_features_handles_tags_bold_rules_and_em_dash() -> None:
    text = (
        "# Features\n"
        "Ignored introduction before the first section.\n"
        "\n"
        "## Vendor adds a product\n"
        "Tags: Vendor, Products, vendor\n"
        "\n"
        "Flow: sign in and open the product form.\n"
        "\n"
        "- VENDOR-ADD-1: Plain colon rule.\n"
        "- **VENDOR-ADD-4**: Bold rule id.\n"
        "- VENDOR-ADD-7 — Em dash rule.\n"
        "\n"
        "## Admin reviews vendors\n"
        "Tags: Admin\n"
        "\n"
        "Only prose and edge cases here, no rules yet.\n"
    )

    sections = parse_features(text, source="features.md")

    assert [section.title for section in sections] == [
        "Vendor adds a product",
        "Admin reviews vendors",
    ]
    vendor, admin = sections
    assert vendor.tags == ("vendor", "products")
    assert "Flow: sign in and open the product form." in vendor.body
    assert "Tags: Vendor, Products, vendor" in vendor.body
    assert "## Vendor adds a product" not in vendor.body
    assert "Ignored introduction" not in vendor.body
    assert not vendor.body.endswith("\n")

    assert [rule.id for rule in vendor.rules] == [
        "VENDOR-ADD-1",
        "VENDOR-ADD-4",
        "VENDOR-ADD-7",
    ]
    assert [rule.line for rule in vendor.rules] == [9, 10, 11]
    assert [rule.text for rule in vendor.rules] == [
        "Plain colon rule.",
        "Bold rule id.",
        "Em dash rule.",
    ]
    assert all(rule.feature == "Vendor adds a product" for rule in vendor.rules)
    assert all(rule.tags == ("vendor", "products") for rule in vendor.rules)

    assert admin.rules == ()
    assert admin.tags == ("admin",)
    assert "Only prose and edge cases here" in admin.body


# 3. Typo-shaped rules
def test_lowercase_rule_id_is_rejected_with_line_number() -> None:
    text = (
        "## Vendor adds a product\n"
        "- vendor-add-1: lowercase rule id\n"
    )

    with pytest.raises(ContextError) as excinfo:
        parse_features(text, source="features.md")

    message = str(excinfo.value)
    assert "features.md" in message
    assert "line 2" in message
    assert "- RULE-1: text" in message


def test_rule_without_separator_is_rejected_with_line_number() -> None:
    text = (
        "## Vendor adds a product\n"
        "\n"
        "- VENDOR-ADD-1 missing separator\n"
    )

    with pytest.raises(ContextError) as excinfo:
        parse_features(text, source="features.md")

    message = str(excinfo.value)
    assert "line 3" in message
    assert "- RULE-1: text" in message


# 4. Duplicate rule IDs
def test_duplicate_rule_ids_name_both_lines() -> None:
    text = (
        "## First feature\n"
        "- DUP-1: first occurrence\n"
        "\n"
        "## Second feature\n"
        "- DUP-1: second occurrence\n"
    )

    with pytest.raises(ContextError) as excinfo:
        parse_features(text, source="features.md")

    message = str(excinfo.value)
    assert "duplicate rule id DUP-1" in message
    assert "(lines 2 and 5)" in message


# 5. Rule outside a feature section
def test_rule_outside_any_section_is_rejected() -> None:
    text = (
        "# Features\n"
        "- OUTSIDE-1: not inside a feature section\n"
    )

    with pytest.raises(ContextError) as excinfo:
        parse_features(text, source="features.md")

    message = str(excinfo.value)
    assert "line 2" in message
    assert "outside" in message


# 6. Missing required files
@pytest.mark.parametrize("missing", ["app.md", "features.md", "config.yaml"])
def test_missing_required_file_raises_with_its_path(
    tmp_path: Path, missing: str
) -> None:
    root = write_context(tmp_path / "context")
    missing_path = root / missing
    missing_path.unlink()

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    assert str(missing_path) in str(excinfo.value)


# 7. Optional known-bugs file
def test_known_issues_is_used_when_known_bugs_is_absent(tmp_path: Path) -> None:
    root = write_context(tmp_path)
    (root / "known-issues.md").write_text("Fallback known issue.\n", encoding="utf-8")

    context = load_app_context(root, env={})

    assert context.known_bugs == "Fallback known issue.\n"


def test_known_bugs_wins_when_both_files_exist(tmp_path: Path) -> None:
    root = write_context(tmp_path, known_bugs_md="Primary known bug.\n")
    (root / "known-issues.md").write_text("Fallback known issue.\n", encoding="utf-8")

    context = load_app_context(root, env={})

    assert context.known_bugs == "Primary known bug.\n"


def test_known_bugs_is_none_when_neither_file_exists(tmp_path: Path) -> None:
    root = write_context(tmp_path)

    context = load_app_context(root, env={})

    assert context.known_bugs is None


# 8. Size caps
def test_over_cap_app_md_raises_with_size_and_cap(tmp_path: Path) -> None:
    root = write_context(tmp_path, app_md="x" * (MAX_APP_MD_CHARS + 1))

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert str(root / "app.md") in message
    assert str(MAX_APP_MD_CHARS + 1) in message
    assert str(MAX_APP_MD_CHARS) in message


def test_over_cap_feature_section_body_raises(tmp_path: Path) -> None:
    long_body = "a" * (MAX_FEATURE_SECTION_CHARS + 1)
    root = write_context(
        tmp_path,
        features_md=f"## Large feature\n{long_body}\n",
    )

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "features.md" in message
    assert str(MAX_FEATURE_SECTION_CHARS + 1) in message
    assert str(MAX_FEATURE_SECTION_CHARS) in message


# 9. Config validation
def test_config_rejects_unknown_keys(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML + 'allowed_host: ["localhost"]\n'
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "config.yaml" in message
    assert "allowed_host" in message


def test_config_rejects_invalid_base_url(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'base_url: "http://localhost:5173"', 'base_url: "ftp://example.com"'
    )
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "config.yaml" in message
    assert "base_url" in message
    assert "http(s)" in message


def test_config_rejects_protocol_relative_start_path(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'start_path: "/login"', 'start_path: "//evil.example/path"'
    )
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "config.yaml" in message
    assert "start_path" in message
    assert "site-relative" in message


def test_config_rejects_literal_password(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'password: "{{VENDOR_PASSWORD}}"', 'password: "hunter2"'
    )
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert (
        "test_accounts.vendor.password must be a {{NAME}} placeholder; "
        "put the real value in .env as SECRET_<NAME>"
    ) in message


def test_config_rejects_bad_account_name(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace("  vendor:\n", "  Vendor:\n")
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "config.yaml" in message
    assert "Vendor" in message
    assert "account name" in message


def test_config_unknown_placeholder_when_known_placeholders_given(
    tmp_path: Path,
) -> None:
    config = DEFAULT_CONFIG_YAML.replace("{{VENDOR_USERNAME}}", "{{VENDOR_TYPO}}")
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(
            root,
            env={},
            known_placeholders={"VENDOR_USERNAME", "VENDOR_PASSWORD"},
        )

    message = str(excinfo.value)
    assert "config.yaml" in message
    assert "{{VENDOR_TYPO}}" in message
    assert "SECRET_VENDOR_TYPO" in message


# 10. Environment expansion in config.yaml
def test_config_expands_environment_variable_from_env(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'base_url: "http://localhost:5173"', 'base_url: "${BASE_URL}"'
    )
    root = write_context(tmp_path, config_yaml=config)

    context = load_app_context(
        root,
        env={"BASE_URL": "http://localhost:5173"},
    )

    assert context.base_url == "http://localhost:5173"


def test_config_refuses_secret_environment_reference(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'base_url: "http://localhost:5173"', 'base_url: "${SECRET_BASE_URL}"'
    )
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={"SECRET_BASE_URL": "http://localhost:5173"})

    message = str(excinfo.value)
    assert "base_url" in message
    assert "SECRET_BASE_URL" in message
    assert "{{BASE_URL}}" in message


def test_config_reports_missing_environment_variable_with_key(
    tmp_path: Path,
) -> None:
    config = DEFAULT_CONFIG_YAML.replace(
        'base_url: "http://localhost:5173"', 'base_url: "${BASE_URL}"'
    )
    root = write_context(tmp_path, config_yaml=config)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(root, env={})

    message = str(excinfo.value)
    assert "base_url" in message
    assert "BASE_URL" in message
    assert "not set" in message


# 11. allowed_hosts default and normalisation
def test_allowed_hosts_defaults_to_base_url_host(tmp_path: Path) -> None:
    config = (
        'base_url: "http://LocalHost:5173/app"\n'
        'start_path: "/login"\n'
        "test_accounts:\n"
        "  vendor:\n"
        '    username: "{{VENDOR_USERNAME}}"\n'
        '    password: "{{VENDOR_PASSWORD}}"\n'
    )
    root = write_context(tmp_path, config_yaml=config)

    context = load_app_context(root, env={})

    assert context.allowed_hosts == ("localhost:5173",)


def test_allowed_hosts_is_normalised(tmp_path: Path) -> None:
    config = DEFAULT_CONFIG_YAML + 'allowed_hosts: [" Example.COM ", "example.com", ""]\n'
    root = write_context(tmp_path, config_yaml=config)

    context = load_app_context(root, env={})

    assert context.allowed_hosts == ("example.com",)


# 12. Rule lookup helpers
def test_rule_and_feature_for_look_up_rules() -> None:
    context = load_app_context(FIXTURE_CONTEXT, env={})

    rule = context.rule("VENDOR-ADD-1")

    assert isinstance(rule, RuleRef)
    assert rule.id == "VENDOR-ADD-1"
    assert rule.feature == "Vendor adds a product"
    feature = context.feature_for("VENDOR-ADD-1")
    assert feature is not None
    assert feature.title == "Vendor adds a product"
    assert context.feature_for("NO-SUCH-1") is None
    with pytest.raises(ContextError, match="NO-SUCH-1"):
        context.rule("NO-SUCH-1")


def test_app_context_is_frozen() -> None:
    context: AppContext = load_app_context(FIXTURE_CONTEXT, env={})

    with pytest.raises(AttributeError):
        context.base_url = "http://example.com"  # type: ignore[misc]


# 13. Placeholder validation
def test_known_placeholders_in_app_md_are_accepted(tmp_path: Path) -> None:
    app_md = DEFAULT_APP_MD + "\nUse {{VENDOR_USERNAME}} to sign in.\n"
    root = write_context(tmp_path, app_md=app_md)

    context = load_app_context(
        root,
        env={},
        known_placeholders={"VENDOR_USERNAME", "VENDOR_PASSWORD"},
    )

    assert "{{VENDOR_USERNAME}}" in context.app_md


def test_unknown_placeholder_in_app_md_is_reported(tmp_path: Path) -> None:
    app_md = DEFAULT_APP_MD + "\nUse {{UNKNOWN_PLACEHOLDER}} to sign in.\n"
    root = write_context(tmp_path, app_md=app_md)

    with pytest.raises(ContextError) as excinfo:
        load_app_context(
            root,
            env={},
            known_placeholders={"VENDOR_USERNAME", "VENDOR_PASSWORD"},
        )

    message = str(excinfo.value)
    assert "app.md" in message
    assert "unknown placeholder {{UNKNOWN_PLACEHOLDER}}" in message
    assert "SECRET_UNKNOWN_PLACEHOLDER" in message


def test_unknown_placeholder_in_known_bugs_is_reported(tmp_path: Path) -> None:
    root = write_context(
        tmp_path,
        known_bugs_md="Flaky when {{BUG_TOKEN}} is set.\n",
    )

    with pytest.raises(ContextError) as excinfo:
        load_app_context(
            root,
            env={},
            known_placeholders={"VENDOR_USERNAME", "VENDOR_PASSWORD"},
        )

    message = str(excinfo.value)
    assert "known-bugs.md" in message
    assert "unknown placeholder {{BUG_TOKEN}}" in message
    assert "SECRET_BUG_TOKEN" in message


def test_placeholder_validation_is_skipped_when_known_placeholders_is_none(
    tmp_path: Path,
) -> None:
    app_md = DEFAULT_APP_MD + "\nLiteral {{ANY_UNKNOWN}} in a note.\n"
    root = write_context(
        tmp_path,
        app_md=app_md,
        known_bugs_md="Another {{OTHER_UNKNOWN}} note.\n",
    )

    context = load_app_context(root, env={}, known_placeholders=None)

    assert "{{ANY_UNKNOWN}}" in context.app_md
    assert context.known_bugs is not None
    assert "{{OTHER_UNKNOWN}}" in context.known_bugs
