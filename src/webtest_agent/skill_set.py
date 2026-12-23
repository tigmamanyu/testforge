"""Built-in testing skill files: loader, deterministic version and lookup."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

import yaml

from . import __version__

SKILLS_DIR = "skills"
SKILL_FILENAME = "SKILL.md"


class SkillError(ValueError):
    """Raised when a bundled skill file is missing, unreadable, or invalid."""


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    body: str


@dataclass(frozen=True, slots=True)
class SkillSet:
    skills: tuple[Skill, ...]
    version: str

    def names(self) -> tuple[str, ...]:
        return tuple(skill.name for skill in self.skills)

    def get(self, name: str) -> Skill:
        for skill in self.skills:
            if skill.name == name:
                return skill
        raise SkillError(f"Unknown skill {name!r}")


def _invalid(path: object, reason: str) -> SkillError:
    return SkillError(f"Invalid skill file {path}: {reason}")


def _parse_skill(path: object, raw_text: str) -> Skill:
    lines = raw_text.splitlines()

    opening_index: int | None = None
    for index, line in enumerate(lines):
        if line.strip():
            opening_index = index
            break
    if opening_index is None or lines[opening_index].strip() != "---":
        raise _invalid(path, "missing opening '---' frontmatter delimiter")

    closing_index: int | None = None
    for index in range(opening_index + 1, len(lines)):
        if lines[index].strip() == "---":
            closing_index = index
            break
    if closing_index is None:
        raise _invalid(path, "missing closing '---' frontmatter delimiter")

    frontmatter_text = "\n".join(lines[opening_index + 1 : closing_index])
    try:
        metadata: Any = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as exc:
        raise _invalid(path, f"invalid YAML frontmatter: {exc}") from exc

    if not isinstance(metadata, dict):
        raise _invalid(path, "frontmatter must be a YAML mapping")

    values: dict[str, str] = {}
    for key in ("name", "description"):
        if key not in metadata:
            raise _invalid(path, f"missing {key!r} in frontmatter")
        value = metadata[key]
        if not isinstance(value, str):
            raise _invalid(path, f"{key!r} in frontmatter must be a string")
        stripped = value.strip()
        if not stripped:
            raise _invalid(path, f"blank {key!r} in frontmatter")
        values[key] = stripped

    body = "\n".join(lines[closing_index + 1 :]).strip()
    if not body:
        raise _invalid(path, "empty Markdown body")

    return Skill(name=values["name"], description=values["description"], body=body)


def _child_directories(source: Path | Traversable) -> list[Path | Traversable]:
    try:
        children = list(source.iterdir())
    except OSError as exc:
        raise SkillError(f"No skill files found in {source}: {exc}") from exc
    directories = [child for child in children if child.is_dir()]
    directories.sort(key=lambda child: child.name)
    return directories


def _read_text(path: Path | Traversable) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise SkillError(f"Invalid skill file {path}: missing {SKILL_FILENAME}") from exc
    except (OSError, UnicodeError) as exc:
        raise SkillError(f"Invalid skill file {path}: unreadable ({exc})") from exc


def _compute_version(entries: Iterable[tuple[Skill, str]]) -> str:
    digest = hashlib.sha256()
    for skill, raw_text in sorted(entries, key=lambda entry: entry[0].name):
        digest.update(skill.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(raw_text.encode("utf-8"))
        digest.update(b"\0")
    return f"{__version__}+{digest.hexdigest()[:12]}"


def load_skill_set(source: Path | Traversable | None = None) -> SkillSet:
    if source is None:
        source = files("webtest_agent").joinpath(SKILLS_DIR)

    directories = _child_directories(source)
    if not directories:
        raise SkillError(f"No skill files found in {source}")

    skills: list[Skill] = []
    entries: list[tuple[Skill, str]] = []
    seen_names: dict[str, object] = {}
    for directory in directories:
        skill_path = directory.joinpath(SKILL_FILENAME)
        if not skill_path.is_file():
            raise SkillError(f"Invalid skill file {skill_path}: missing {SKILL_FILENAME}")
        raw_text = _read_text(skill_path)
        skill = _parse_skill(skill_path, raw_text)
        if skill.name in seen_names:
            raise _invalid(
                skill_path,
                f"duplicate skill name {skill.name!r} "
                f"(already defined in {seen_names[skill.name]})",
            )
        if skill.name != directory.name:
            raise _invalid(
                skill_path,
                f"name {skill.name!r} does not match directory {directory.name!r}",
            )
        seen_names[skill.name] = skill_path
        skills.append(skill)
        entries.append((skill, raw_text))

    skills.sort(key=lambda skill: skill.name)
    return SkillSet(skills=tuple(skills), version=_compute_version(entries))


@lru_cache(maxsize=1)
def get_skill_set() -> SkillSet:
    return load_skill_set()
