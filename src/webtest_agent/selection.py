"""Deterministic selective matching for application context and skills.

This module decides which ``features.md`` sections, built-in skills and
memory notes are relevant to a story or a test case, and which cited rules
belong to one test case. Matching is intentionally simple: headings, tags,
rule text and keywords, with no model calls or I/O.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from webtest_agent.context import AppContext, FeatureSection, RuleRef
from webtest_agent.models import TestCase
from webtest_agent.skill_set import Skill, SkillSet, get_skill_set

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_SKILL_HEADING_PATTERN = re.compile(r"(?m)^#{1,3}\s+(.+)$")

_STOP_WORDS: frozenset[str] = frozenset(
    """
    a an the and or but if then than so to of in on at by for from with without
    into over under again further once here there all any both each few more
    most other some such no nor not only own same too very can will just should
    would could may might must able also when where which who whom this that
    these those it its is are was were be been being have has had do does did
    done about after before between during through while as up down out off test
    tests testing
    """.split()
)

_ALIASES: dict[str, str] = {
    "login": "signin",
    "signin": "signin",
    "sign": "signin",
}


@dataclass(frozen=True, slots=True)
class MemoryNote:
    """Minimal view of one long-term-memory entry for selective loading.

    Module 3 supplies real entries later; it can map its records to this view.
    ``feature`` is either a feature title or a rule ID.
    """

    feature: str
    text: str


@dataclass(frozen=True, slots=True)
class ContextSelection:
    features: tuple[FeatureSection, ...]
    skills: tuple[Skill, ...]
    memory: tuple[MemoryNote, ...] = ()
    skill_set_version: str = ""


def _normalise_word(word: str) -> str:
    """Apply the light suffix rules and the small sign-in alias map."""
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("ing") and len(word) > 5:
        word = word[:-3]
    elif word.endswith(("sses", "xes", "zes", "ches", "shes")) and len(word) > 4:
        word = word[:-2]
    elif (
        word.endswith("s")
        and len(word) > 3
        and not word.endswith(("ss", "us", "is"))
    ):
        word = word[:-1]
    return _ALIASES.get(word, word)


def tokenize(text: str) -> frozenset[str]:
    """Return normalised lowercase keyword tokens for simple matching."""
    tokens: set[str] = set()
    for raw in _TOKEN_PATTERN.findall(text.lower()):
        if len(raw) < 3 or raw in _STOP_WORDS:
            continue
        tokens.add(_normalise_word(raw))
    return frozenset(tokens)


def _feature_keyword_text(feature: FeatureSection) -> str:
    parts = [feature.title, *feature.tags]
    for rule in feature.rules:
        parts.extend((rule.id, rule.text))
    return "\n".join(parts)


def match_features(context: AppContext, text: str) -> tuple[FeatureSection, ...]:
    """Return features whose title, tags, rule IDs or rule texts match text."""
    query_tokens = tokenize(text)
    if not query_tokens:
        return ()
    return tuple(
        feature
        for feature in context.features
        if query_tokens & tokenize(_feature_keyword_text(feature))
    )


def _skill_keyword_text(skill: Skill) -> str:
    headings = _SKILL_HEADING_PATTERN.findall(skill.body)
    return "\n".join([skill.name, skill.description, *headings])


def match_skills(skill_set: SkillSet, text: str) -> tuple[Skill, ...]:
    """Return the skills whose name/description/headings match text."""
    query_tokens = tokenize(text)
    if not query_tokens:
        return ()
    return tuple(
        skill
        for skill in skill_set.skills
        if query_tokens & tokenize(_skill_keyword_text(skill))
    )


def _normalise_reference(value: str) -> str:
    return " ".join(value.split()).casefold()


def _select_memory(
    features: tuple[FeatureSection, ...],
    memory: Sequence[MemoryNote],
) -> tuple[MemoryNote, ...]:
    if not features:
        return ()
    feature_titles = {_normalise_reference(feature.title) for feature in features}
    rule_ids = {
        _normalise_reference(rule.id)
        for feature in features
        for rule in feature.rules
    }
    references = feature_titles | rule_ids
    return tuple(
        note
        for note in memory
        if _normalise_reference(note.feature) in references
    )


def select_for_story(
    context: AppContext,
    story_text: str,
    *,
    skill_set: SkillSet | None = None,
    memory: Sequence[MemoryNote] = (),
) -> ContextSelection:
    """Select features, skills and related memory notes for one story."""
    active = skill_set or get_skill_set()
    features = match_features(context, story_text)

    skill_parts = [story_text]
    for feature in features:
        skill_parts.extend((
            feature.title,
            *feature.tags,
            feature.body,
            *(rule.id for rule in feature.rules),
            *(rule.text for rule in feature.rules),
        ))
    skills = match_skills(active, "\n".join(skill_parts))

    return ContextSelection(
        features=features,
        skills=skills,
        memory=_select_memory(features, memory),
        skill_set_version=active.version,
    )


def rules_for_case(context: AppContext, case: TestCase) -> tuple[RuleRef, ...]:
    """Return only the RuleRefs cited by case.rule_ids, in cited order."""
    return tuple(context.rule(rule_id) for rule_id in case.rule_ids)


def skills_for_case(
    case: TestCase,
    context: AppContext | None = None,
    *,
    story_text: str = "",
    skill_set: SkillSet | None = None,
) -> tuple[Skill, ...]:
    """Return skills relevant to this case (and its cited rules/story)."""
    active = skill_set or get_skill_set()
    parts: list[str] = [
        story_text,
        case.title,
        case.goal,
        *case.preconditions,
        *case.expected,
        *case.tags,
    ]
    if context is not None:
        for rule in rules_for_case(context, case):
            parts.extend((rule.id, rule.text, rule.feature, *rule.tags))
    return match_skills(active, "\n".join(parts))
