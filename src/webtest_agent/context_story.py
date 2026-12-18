"""Plain-English stories for context mode and their bridge to ``Story``.

In context mode the tester writes a story and points at an application-context
directory. :class:`ContextStory` keeps that text next to the loaded
:class:`~webtest_agent.context.AppContext`; :func:`to_story` later turns it into
the synthetic :class:`webtest_agent.models.Story` that the existing generator,
review and run pipelines already understand.

The story text alone may not describe every expectation, so once cases exist
their cited rule IDs become the acceptance criteria of that synthetic story:
one criterion per cited rule, in ``features.md`` order. With no citations the
whole story text is the single fallback criterion.

This module imports neither the generator, the CLI, ``rich`` nor ``typer`` so it
stays cheap and safe to use from unit tests.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from webtest_agent.context import AppContext, ContextError
from webtest_agent.models import AcceptanceCriterion, Story, TestCase

MAX_TITLE_CHARS = 120
STORY_ID_MAX_CHARS = 40
FALLBACK_CRITERION_ID = "STORY-1"

_ELLIPSIS = "..."
_STORY_ID_PREFIX = "story-"
_SLUG = re.compile(r"[^a-z0-9]+")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class ContextStory:
    """A plain-English story together with the application context."""

    id: str
    title: str
    text: str
    context: AppContext


def make_story_id(text: str, *, limit: int = STORY_ID_MAX_CHARS) -> str:
    """Return a deterministic Identifier-safe id: ``story-<slug>``.

    Runs of characters outside ``[a-z0-9]`` collapse to one ``-``; the slug is
    capped so the whole id stays within ``limit`` characters. Text without any
    usable characters falls back to ``story-1``.
    """
    slug = _SLUG.sub("-", text.lower()).strip("-")
    budget = max(limit - len(_STORY_ID_PREFIX), 0)
    slug = slug[:budget].strip("-")
    if not slug:
        return f"{_STORY_ID_PREFIX}1"
    return f"{_STORY_ID_PREFIX}{slug}"


def make_context_story(
    context: AppContext,
    text: str,
    *,
    story_id: str | None = None,
    title: str | None = None,
) -> ContextStory:
    """Validate the story text and build a :class:`ContextStory`."""
    cleaned = text.strip()
    if not cleaned:
        raise ContextError("story text is empty")

    if story_id is None:
        resolved_id = make_story_id(cleaned)
    else:
        resolved_id = story_id.strip()
        if not _IDENTIFIER.match(resolved_id):
            raise ContextError(
                f"Invalid story id {resolved_id!r}: must match "
                f"{_IDENTIFIER.pattern}"
            )

    resolved_title = _WHITESPACE.sub(" ", title).strip() if title else ""
    if not resolved_title:
        resolved_title = _derive_title(cleaned)

    return ContextStory(
        id=resolved_id,
        title=resolved_title,
        text=cleaned,
        context=context,
    )


def to_story(
    story: ContextStory,
    cases: Sequence[TestCase] = (),
) -> Story:
    """Build the ``models.Story`` the existing review/run pipeline expects.

    Every rule ID cited by ``cases`` becomes one acceptance criterion, in
    ``features.md`` order and deduplicated. An unknown ID is an error, because a
    case must not claim a rule the documents do not contain. With no citations
    the story text is the single ``STORY-1`` criterion.
    """
    context = story.context
    rules = context.rules

    cited: set[str] = set()
    unknown: dict[str, list[str]] = {}
    for case in cases:
        for rule_id in case.rule_ids:
            if rule_id in rules:
                cited.add(rule_id)
            elif rule_id not in unknown.setdefault(case.id, []):
                unknown[case.id].append(rule_id)
    if unknown:
        details = "; ".join(
            f"case {case_id} cites unknown rule id(s) "
            f"{', '.join(repr(rule_id) for rule_id in rule_ids)}"
            for case_id, rule_ids in unknown.items()
        )
        raise ContextError(
            f"{details}; every cited rule id must exist in features.md"
        )

    if cited:
        criteria = [
            AcceptanceCriterion(id=rule_id, criterion=rule.text)
            for rule_id, rule in rules.items()
            if rule_id in cited
        ]
    else:
        criteria = [
            AcceptanceCriterion(id=FALLBACK_CRITERION_ID, criterion=story.text)
        ]

    return Story(
        id=story.id,
        title=story.title,
        base_url=context.base_url,
        start_path=context.start_path,
        user_story=story.text,
        preconditions=[],
        acceptance_criteria=criteria,
        test_data=context.test_data,
    )


def _derive_title(text: str) -> str:
    """Return the first non-empty line, collapsed and clipped."""
    for line in text.splitlines():
        collapsed = _WHITESPACE.sub(" ", line).strip()
        if collapsed:
            return _clip(collapsed, MAX_TITLE_CHARS)
    return _clip(_WHITESPACE.sub(" ", text).strip(), MAX_TITLE_CHARS)


def _clip(text: str, limit: int) -> str:
    """Return ``text`` capped at ``limit`` characters, marking the cut."""
    if len(text) <= limit:
        return text
    if limit <= len(_ELLIPSIS):
        return text[:limit]
    return text[: limit - len(_ELLIPSIS)] + _ELLIPSIS
