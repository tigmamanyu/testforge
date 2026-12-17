"""Human review of generated test cases before any browser time is spent (M7).

The review step is deliberately boring: show one case, let the human approve
it, edit a field, drop it, approve everything that remains, or quit. Nothing
here calls the LLM or the browser, and the interactive I/O is behind a small
:class:`ReviewPrompter` protocol so the decision logic can be tested with a
scripted prompter.

:func:`write_review` persists only the approved cases, which is what makes
"rejecting a case removes it from the run" true: the harness never sees a
dropped case.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from webtest_agent.models import Story, TestCase, format_validation_error
from webtest_agent.safety.redact import SecretRedactor


class ReviewError(RuntimeError):
    """Raised when a review result is inconsistent or cannot be saved."""


class ReviewPrompter(Protocol):
    """The terminal I/O the reviewer needs.

    Implementations render a case and ask for answers; the reviewer owns all
    parsing and validation so a scripted prompter behaves exactly like a human.
    """

    def show_case(self, case: TestCase, *, index: int, total: int) -> None: ...

    def ask(self, question: str, *, default: str = "") -> str: ...

    def info(self, message: str) -> None: ...

    def warning(self, message: str) -> None: ...


class RichPrompter:
    """Interactive prompter backed by ``rich``.

    Dynamic case text is rendered with :class:`rich.text.Text`, never as markup,
    so a title containing ``[`` cannot break the panel. Secrets are redacted
    before they are displayed.
    """

    def __init__(
        self, *, console: Console | None = None, redactor: SecretRedactor | None = None
    ) -> None:
        self.console = console or Console()
        self.redactor = redactor or SecretRedactor()

    def show_case(self, case: TestCase, *, index: int, total: int) -> None:
        body = Text()
        body.append("Goal: ", style="bold")
        body.append(self._safe(case.goal))

        if case.tags:
            body.append("\nTags: ", style="bold")
            body.append(self._safe(", ".join(case.tags)))

        body.append("\nRules: ", style="bold")
        if case.rule_ids:
            body.append(self._safe(", ".join(case.rule_ids)))
        else:
            body.append("none")

        body.append("\nPreconditions: ", style="bold")
        if case.preconditions:
            for number, item in enumerate(case.preconditions, start=1):
                body.append(f"\n  {number}. ")
                body.append(self._safe(item))
        else:
            body.append("none")

        body.append("\nExpected outcomes: ", style="bold")
        for number, item in enumerate(case.expected, start=1):
            body.append(f"\n  {number}. ")
            body.append(self._safe(item))

        body.append("\nData: ", style="bold")
        if case.data:
            body.append(self._safe(json.dumps(case.data, ensure_ascii=False, default=str)))
        else:
            body.append("none")

        self.console.print(
            Panel(
                body,
                title=f"Case {index}/{total} · {self._safe(case.id)}",
                border_style="cyan",
                expand=False,
            )
        )

    def ask(self, question: str, *, default: str = "") -> str:
        return Prompt.ask(
            escape(question),
            default=default,
            console=self.console,
            show_default=bool(default),
        ).strip()

    def info(self, message: str) -> None:
        self.console.print(f"[green]{escape(message)}[/green]")

    def warning(self, message: str) -> None:
        self.console.print(f"[yellow]{escape(message)}[/yellow]")

    def _safe(self, value: str) -> str:
        return self.redactor.redact(str(value))


@dataclass(frozen=True, slots=True)
class ReviewResult:
    """What the human approved, dropped and edited.

    ``approved`` is the only set the harness may execute. ``edited`` lists the
    ids that were changed before approval, for the console summary.
    """

    approved: tuple[TestCase, ...] = ()
    dropped: tuple[TestCase, ...] = ()
    edited: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        approved_ids = [case.id for case in self.approved]
        dropped_ids = [case.id for case in self.dropped]
        if len(set(approved_ids)) != len(approved_ids):
            raise ReviewError("the approved cases contain duplicate ids")
        if len(set(dropped_ids)) != len(dropped_ids):
            raise ReviewError("the dropped cases contain duplicate ids")
        overlap = sorted(set(approved_ids) & set(dropped_ids))
        if overlap:
            raise ReviewError(f"cases cannot be both approved and dropped: {', '.join(overlap)}")
        unknown_edited = sorted(set(self.edited) - set(approved_ids))
        if unknown_edited:
            raise ReviewError(
                "edited ids must refer to approved cases; unknown: "
                f"{', '.join(unknown_edited)}"
            )

    @property
    def total(self) -> int:
        return len(self.approved) + len(self.dropped)

    def summary(self) -> dict[str, int]:
        return {
            "generated": self.total,
            "approved": len(self.approved),
            "dropped": len(self.dropped),
            "edited": len(self.edited),
        }


MENU = "[a]pprove  [e]dit  [d]rop  [A]pprove all remaining  [q]uit"
EDIT_MENU = "[t]itle  [g]oal  [p]reconditions  [x]expected  [d]ata  [s]tags  [r]ules  [f]inish"


class CaseReviewer:
    """Drive the approve/edit/drop loop for a list of cases."""

    def __init__(
        self,
        prompter: ReviewPrompter | None = None,
        *,
        auto_approve: bool = False,
        redactor: SecretRedactor | None = None,
    ) -> None:
        self.redactor = redactor or SecretRedactor()
        self.prompter = prompter or RichPrompter(redactor=self.redactor)
        self.auto_approve = auto_approve

    def review(self, cases: Sequence[TestCase]) -> ReviewResult:
        """Return the approved and dropped subsets, in input order."""
        remaining = list(cases)
        if self.auto_approve:
            return ReviewResult(approved=tuple(remaining))

        approved: list[TestCase] = []
        dropped: list[TestCase] = []
        edited: list[str] = []
        index = 0

        while index < len(remaining):
            current = remaining[index]
            self.prompter.show_case(current, index=index + 1, total=len(remaining))
            was_edited = False
            decided = False

            while not decided:
                raw = self.prompter.ask(f"Decision ({MENU})", default="a")
                choice = raw.strip().lower()

                if raw.strip() == "A" or choice in {"all", "approve-all", "approve all"}:
                    approved.append(current)
                    if was_edited:
                        edited.append(current.id)
                    approved.extend(remaining[index + 1 :])
                    index = len(remaining)
                    decided = True
                elif choice in {"a", "approve", "y", "yes"}:
                    approved.append(current)
                    if was_edited:
                        edited.append(current.id)
                    decided = True
                elif choice in {"e", "edit"}:
                    updated = self._edit_case(current)
                    if updated != current:
                        current = updated
                        was_edited = True
                        self.prompter.info(f"Updated {current.id}.")
                    else:
                        self.prompter.info("No changes made.")
                elif choice in {"d", "drop", "n", "no"}:
                    dropped.append(current)
                    decided = True
                elif choice in {"q", "quit"}:
                    dropped.append(current)
                    dropped.extend(remaining[index + 1 :])
                    index = len(remaining)
                    decided = True
                else:
                    self.prompter.warning("Choose a, e, d, A or q.")

            index += 1

        return ReviewResult(
            approved=tuple(approved),
            dropped=tuple(dropped),
            edited=tuple(edited),
        )

    # -- editing -----------------------------------------------------------

    def _edit_case(self, case: TestCase) -> TestCase:
        """Edit fields one at a time, validating before accepting each change."""
        updated = case
        while True:
            field = self.prompter.ask(f"Edit which field? ({EDIT_MENU})", default="f")
            choice = field.strip().lower()
            if choice in {"", "f", "finish", "done"}:
                return updated
            try:
                candidate = self._apply_edit(updated, choice)
                if candidate is None:
                    self.prompter.warning("Unknown field; choose t, g, p, x, d, s, r or f.")
                    continue
                updated = candidate
                self.prompter.info(f"Updated {updated.id}.")
            except (ValidationError, ValueError) as error:
                self.prompter.warning(_edit_error(error))

    def _apply_edit(self, case: TestCase, choice: str) -> TestCase | None:
        if choice in {"t", "title"}:
            title = self.prompter.ask("New title", default=self._safe(case.title))
            return _validated(case, {"title": title})
        if choice in {"g", "goal"}:
            goal = self.prompter.ask("New goal", default=self._safe(case.goal))
            return _validated(case, {"goal": goal})
        if choice in {"p", "preconditions"}:
            raw = self.prompter.ask(
                "New preconditions (separate with ' | ', or a JSON list)",
                default=" | ".join(self._safe(item) for item in case.preconditions),
            )
            return _validated(case, {"preconditions": _parse_items(raw)})
        if choice in {"x", "expected"}:
            raw = self.prompter.ask(
                "New expected outcomes (separate with ' | ', or a JSON list)",
                default=" | ".join(self._safe(item) for item in case.expected),
            )
            return _validated(case, {"expected": _parse_items(raw)})
        if choice in {"d", "data"}:
            redacted = self.redactor.redact_data(case.data)
            raw = self.prompter.ask(
                "New data as a JSON object",
                default=json.dumps(redacted, ensure_ascii=False, default=str),
            )
            return _validated(case, {"data": _parse_data(raw)})
        if choice in {"s", "tags"}:
            raw = self.prompter.ask(
                "New tags (separate with ' | ', or a JSON list)",
                default=" | ".join(self._safe(item) for item in case.tags),
            )
            return _validated(case, {"tags": _parse_items(raw)})
        if choice in {"r", "rules", "rule_ids"}:
            raw = self.prompter.ask(
                "New rule IDs (separate with ' | ', or a JSON list)",
                default=" | ".join(self._safe(item) for item in case.rule_ids),
            )
            return _validated(case, {"rule_ids": _parse_items(raw)})
        return None

    def _safe(self, value: str) -> str:
        return self.redactor.redact(str(value))


def _validated(case: TestCase, update: Mapping[str, Any]) -> TestCase:
    """Apply ``update`` and re-run the domain validators."""
    candidate = case.model_copy(update=dict(update))
    return TestCase.model_validate(candidate.model_dump())


def _parse_items(raw: str) -> list[str]:
    """Parse a ``a | b`` line or a JSON list into a list of non-empty strings."""
    text = raw.strip()
    if not text or text in {"-", "none", "[]"}:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("expected a JSON list of strings")
        return [item.strip() for item in parsed if item.strip()]
    return [part.strip() for part in text.split("|") if part.strip()]


def _parse_data(raw: str) -> dict[str, Any]:
    """Parse a JSON object, accepting ``{}``/``none`` as an empty mapping."""
    text = raw.strip()
    if not text or text in {"-", "none", "{}"}:
        return {}
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object")
    return parsed


def _edit_error(error: BaseException) -> str:
    if isinstance(error, ValidationError):
        return format_validation_error(error, source="edited case")
    return f"Edit rejected: {error}"


def review_cases(
    cases: Sequence[TestCase],
    *,
    prompter: ReviewPrompter | None = None,
    auto_approve: bool = False,
    redactor: SecretRedactor | None = None,
) -> ReviewResult:
    """Review ``cases`` and return the approved/dropped split."""
    return CaseReviewer(
        prompter, auto_approve=auto_approve, redactor=redactor
    ).review(cases)


def write_review(
    result: ReviewResult,
    path: Path | str,
    *,
    story: Story,
    model: str | None = None,
    redactor: SecretRedactor | None = None,
) -> Path:
    """Write the approved cases to ``path`` as JSON, atomically.

    Only ``result.approved`` is serialised. The payload mirrors the metadata in
    ``runs/<id>/cases.json`` so a reviewer can tell which story, model and
    cases produced it.
    """
    if not result.approved:
        raise ReviewError("no cases were approved; nothing to write")

    target = Path(path)
    payload: dict[str, Any] = {
        "spec_id": story.id,
        "title": story.title,
        "base_url": story.base_url,
        "model": model,
        "generated_count": result.total,
        "approved_count": len(result.approved),
        "dropped_count": len(result.dropped),
        "dropped_case_ids": [case.id for case in result.dropped],
        "edited_case_ids": list(result.edited),
        "cases": [case.model_dump(mode="json") for case in result.approved],
    }
    safe_payload = (redactor or SecretRedactor()).redact_data(payload)
    text = json.dumps(safe_payload, ensure_ascii=False, indent=2, default=str)

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.tmp")
        temporary.write_text(text + "\n", encoding="utf-8")
        os.replace(temporary, target)
    except OSError as error:
        raise ReviewError(f"could not write {target}: {error}") from error
    return target
