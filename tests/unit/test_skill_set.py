"""Tests for the built-in skill-set loader, versioning and packaging."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

import webtest_agent
from webtest_agent.skill_set import (
    Skill,
    SkillError,
    SkillSet,
    get_skill_set,
    load_skill_set,
)

EXPECTED_SKILL_NAMES = (
    "accessibility-testing",
    "assertions-and-waits",
    "authentication-and-state",
    "browser-interactions",
    "debugging-and-flaky-tests",
    "locators",
    "test-data-management",
    "test-strategy",
    "web-testing-foundations",
)


def _write_skill(
    root: Path,
    slug: str,
    *,
    name: str | None = None,
    description: str | None = "Load when testing something.",
    body: str = "# Skill\n\nGuidance text.",
    frontmatter: str | None = None,
) -> Path:
    skill_dir = root / slug
    skill_dir.mkdir(parents=True, exist_ok=True)
    path = skill_dir / "SKILL.md"
    if frontmatter is None:
        skill_name = slug if name is None else name
        frontmatter = f"---\nname: {skill_name}\ndescription: {description}\n---\n\n{body}\n"
    path.write_bytes(frontmatter.encode("utf-8"))
    return path


def test_bundled_skill_set_has_the_nine_sorted_skills() -> None:
    for skill_set in (get_skill_set(), load_skill_set()):
        assert isinstance(skill_set, SkillSet)
        assert skill_set.names() == EXPECTED_SKILL_NAMES
        assert tuple(skill.name for skill in skill_set.skills) == EXPECTED_SKILL_NAMES


def test_every_bundled_skill_has_description_and_clean_body() -> None:
    skill_set = get_skill_set()

    for skill in skill_set.skills:
        assert isinstance(skill, Skill)
        assert skill.name
        assert skill.description
        assert skill.body
        assert not skill.body.startswith("---")
        assert "\n---" not in skill.body
        assert "name:" not in skill.body

    browser = skill_set.get("browser-interactions")
    assert "Browser Interaction Patterns" in browser.body


def test_skill_set_names_and_get() -> None:
    skill_set = get_skill_set()

    assert skill_set.names() == tuple(skill.name for skill in skill_set.skills)
    for name in skill_set.names():
        skill = skill_set.get(name)
        assert isinstance(skill, Skill)
        assert skill.name == name

    with pytest.raises(SkillError, match=r"Unknown skill 'no-such-skill'"):
        skill_set.get("no-such-skill")


def test_version_is_deterministic_and_tied_to_package_version() -> None:
    first = load_skill_set()
    second = load_skill_set()

    pattern = rf"{re.escape(webtest_agent.__version__)}\+[0-9a-f]{{12}}"
    assert re.fullmatch(pattern, first.version)
    assert first.version == second.version
    assert first.version == get_skill_set().version


def test_get_skill_set_is_cached() -> None:
    first = get_skill_set()
    second = get_skill_set()

    assert first is second
    assert load_skill_set() == first


def test_temporary_source_loads_one_skill_and_tracks_changes(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    path = _write_skill(root, "only-skill", name="only-skill")

    original = load_skill_set(root)
    assert original.names() == ("only-skill",)
    skill = original.get("only-skill")
    assert skill.description == "Load when testing something."
    assert skill.body == "# Skill\n\nGuidance text."

    _write_skill(root, "only-skill", name="only-skill", body="# Skill\n\nChanged guidance.")
    changed = load_skill_set(root)
    assert changed.names() == ("only-skill",)
    assert changed.get("only-skill").body == "# Skill\n\nChanged guidance."
    assert changed.version != original.version
    assert path.exists()


def test_temporary_source_is_sorted_by_skill_name(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _write_skill(root, "zeta")
    _write_skill(root, "alpha")
    _write_skill(root, "middle")

    skill_set = load_skill_set(root)
    assert skill_set.names() == ("alpha", "middle", "zeta")


def test_parses_long_description_and_crlf_frontmatter(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    long_description = "Load when " + ", ".join(f"scenario {index}" for index in range(20)) + "."
    _write_skill(
        root,
        "long-desc",
        frontmatter=(
            "---\r\n"
            "name: long-desc\r\n"
            f"description: {long_description}\r\n"
            "---\r\n"
            "\r\n"
            "# Body\r\n"
            "\r\n"
            "Details.\r\n"
        ),
    )

    skill_set = load_skill_set(root)
    skill = skill_set.get("long-desc")
    assert skill.description == long_description
    assert skill.body == "# Body\n\nDetails."


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("missing_opening", "missing opening '---'"),
        ("missing_closing", "missing closing '---'"),
        ("invalid_yaml", "invalid YAML"),
        ("non_mapping_frontmatter", "frontmatter must be a YAML mapping"),
        ("missing_name", "missing 'name'"),
        ("blank_name", "blank 'name'"),
        ("non_string_name", "'name' in frontmatter must be a string"),
        ("missing_description", "missing 'description'"),
        ("blank_description", "blank 'description'"),
        ("non_string_description", "'description' in frontmatter must be a string"),
        ("empty_body", "empty Markdown body"),
    ],
)
def test_invalid_skill_files_raise_skill_error_with_path_and_reason(
    tmp_path: Path, case: str, reason: str
) -> None:
    root = tmp_path / "skills"
    frontmatter = {
        "missing_opening": "name: broken\ndescription: Load when broken.\n---\n\nBody",
        "missing_closing": "---\nname: broken\ndescription: Load when broken.\n\nBody",
        "invalid_yaml": "---\nname: [unclosed\ndescription: Load when broken.\n---\n\nBody",
        "non_mapping_frontmatter": "---\n- just\n- a\n- list\n---\n\nBody",
        "missing_name": "---\ndescription: Load when broken.\n---\n\nBody",
        "blank_name": "---\nname: '   '\ndescription: Load when broken.\n---\n\nBody",
        "non_string_name": "---\nname: 123\ndescription: Load when broken.\n---\n\nBody",
        "missing_description": "---\nname: broken\n---\n\nBody",
        "blank_description": "---\nname: broken\ndescription: '   '\n---\n\nBody",
        "non_string_description": "---\nname: broken\ndescription: [a, b]\n---\n\nBody",
        "empty_body": "---\nname: broken\ndescription: Load when broken.\n---\n\n   \n",
    }[case]
    path = _write_skill(root, "broken", frontmatter=frontmatter)

    with pytest.raises(SkillError) as exc_info:
        load_skill_set(root)

    message = str(exc_info.value)
    assert str(path) in message
    assert reason in message


def test_name_mismatch_directory_slug_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    path = _write_skill(root, "wrong-slug", name="actual-name")

    with pytest.raises(SkillError) as exc_info:
        load_skill_set(root)

    message = str(exc_info.value)
    assert str(path) in message
    assert "does not match directory 'wrong-slug'" in message


def test_duplicate_skill_names_are_an_error(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _write_skill(root, "duplicate", name="duplicate")
    second_path = _write_skill(root, "second", name="duplicate")

    with pytest.raises(SkillError) as exc_info:
        load_skill_set(root)

    message = str(exc_info.value)
    assert str(second_path) in message
    assert "duplicate skill name 'duplicate'" in message


def test_child_directory_without_skill_file_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    (root / "missing-file").mkdir(parents=True)

    with pytest.raises(SkillError) as exc_info:
        load_skill_set(root)

    message = str(exc_info.value)
    assert "missing-file" in message
    assert "missing SKILL.md" in message


def test_empty_source_directory_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    root.mkdir()

    with pytest.raises(SkillError, match="No skill files found"):
        load_skill_set(root)


def test_source_with_only_files_is_an_error(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    root.mkdir()
    (root / "README.md").write_text("not a skill directory", encoding="utf-8")

    with pytest.raises(SkillError, match="No skill files found"):
        load_skill_set(root)


def test_pyproject_declares_skill_package_data() -> None:
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with pyproject_path.open("rb") as handle:
        toml = tomllib.load(handle)

    package_data = toml["tool"]["setuptools"]["package-data"]["webtest_agent"]
    assert "skills/*/SKILL.md" in package_data
