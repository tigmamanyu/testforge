"""Selector handling shared by the action and assertion tools (M2/M3).

The agent may send the selector in any of three shapes:

* Playwright's own selector syntax, passed through unchanged: ``#login``,
  ``input[placeholder="Enter your email"]``, ``role=button[name="Log in"]``,
  ``text=Log in``.
* An ARIA snapshot line copied out of the observation, such as
  ``textbox "Email"`` or ``heading "Welcome" [level=1]``. That line is valid
  ARIA YAML but **not** valid CSS, so Playwright rejects it with
  ``Unexpected token ... while parsing css selector``.
* A text line from the snapshot, ``text: Welcome back``.

Only the last two are rewritten. Copying a snapshot line verbatim is the most
common selector mistake a model makes, and the rewrite turns an inevitable
parse error into the locator the model meant. Everything else keeps Playwright's
normal semantics, including strict parse errors for genuinely bad selectors.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page

# ARIA roles accepted by Playwright's role engine (WAI-ARIA 1.2 plus the few
# extra abstract-free roles Playwright maps). A leading word that is not one of
# these is treated as a normal selector instead of producing an "unknown role"
# error, so e.g. a CSS selector like ``input "x"`` stays a CSS error.
ARIA_ROLES: frozenset[str] = frozenset(
    {
        "alert",
        "alertdialog",
        "application",
        "article",
        "banner",
        "blockquote",
        "button",
        "caption",
        "cell",
        "checkbox",
        "code",
        "columnheader",
        "combobox",
        "complementary",
        "contentinfo",
        "definition",
        "deletion",
        "dialog",
        "directory",
        "document",
        "emphasis",
        "feed",
        "figure",
        "form",
        "generic",
        "grid",
        "gridcell",
        "group",
        "heading",
        "iframe",
        "image",
        "img",
        "insertion",
        "link",
        "list",
        "listbox",
        "listitem",
        "log",
        "main",
        "marquee",
        "math",
        "menu",
        "menubar",
        "menuitem",
        "menuitemcheckbox",
        "menuitemradio",
        "meter",
        "navigation",
        "none",
        "note",
        "option",
        "paragraph",
        "presentation",
        "progressbar",
        "radio",
        "radiogroup",
        "region",
        "row",
        "rowgroup",
        "rowheader",
        "scrollbar",
        "search",
        "searchbox",
        "separator",
        "slider",
        "spinbutton",
        "status",
        "strong",
        "subscript",
        "superscript",
        "switch",
        "tab",
        "table",
        "tablist",
        "tabpanel",
        "term",
        "textbox",
        "time",
        "timer",
        "toolbar",
        "tooltip",
        "tree",
        "treegrid",
        "treeitem",
    }
)

# Snapshot states that map onto a ``get_by_role`` keyword argument.
_ROLE_STATE_ATTRIBUTES: frozenset[str] = frozenset(
    {"checked", "disabled", "expanded", "pressed", "selected"}
)

# ``textbox "Email"`` and ``heading "Welcome" [level=1]``.
# The role is a bare word, then one or more spaces, then a quoted name. A CSS
# selector never has a quoted string directly after a tag name, so this cannot
# swallow a legitimate selector.
_ARIA_NODE = re.compile(
    r"^(?P<role>[A-Za-z][A-Za-z0-9_-]*)[ \t]+"
    r'"(?P<name>(?:[^"\\]|\\.)*)"'
    r"[ \t]*(?P<attributes>(?:\[[^\[\]]*\][ \t]*)*)$"
)
_TEXT_NODE = re.compile(r"^text:[ \t]*(?P<text>.+)$", re.IGNORECASE)
_LIST_BULLET = re.compile(r"^[-*][ \t]+")


@dataclass(frozen=True, slots=True)
class SelectorPlan:
    """How one selector string should be turned into a Playwright locator.

    ``selector`` is always the string the agent sent, so error messages and
    evidence quote what was actually requested. Exactly one of ``role`` and
    ``text`` is set when the selector was rewritten from snapshot syntax.
    """

    selector: str
    role: str | None = None
    name: str | None = None
    text: str | None = None
    options: Mapping[str, Any] = field(default_factory=dict)

    @property
    def rewritten(self) -> bool:
        """Whether the selector came from ARIA snapshot syntax."""
        return self.role is not None or self.text is not None


def parse_selector(selector: str) -> SelectorPlan:
    """Classify ``selector`` and pre-compute the locator arguments.

    This is pure string handling, so it can be tested without a browser.
    """
    raw = str(selector).strip()
    candidate = _LIST_BULLET.sub("", raw)

    node = _ARIA_NODE.match(candidate)
    if node is not None:
        role = node.group("role").lower()
        if role in ARIA_ROLES:
            return SelectorPlan(
                selector=raw,
                role=role,
                name=_unescape(node.group("name")) or None,
                options=_role_options(node.group("attributes")),
            )

    text_node = _TEXT_NODE.match(candidate)
    if text_node is not None:
        return SelectorPlan(selector=raw, text=_unescape(text_node.group("text").strip()))

    return SelectorPlan(selector=raw)


def to_locator(page: Page, selector: str) -> Locator:
    """Return the locator for ``selector``, accepting snapshot syntax too."""
    plan = parse_selector(selector)
    if plan.role is not None:
        return page.get_by_role(plan.role, name=plan.name, **dict(plan.options))
    if plan.text is not None:
        return page.get_by_text(plan.text)
    return page.locator(plan.selector)


def _unescape(value: str) -> str:
    """Undo the backslash escapes used for quotes inside a snapshot name."""
    return value.replace('\\"', '"').replace("\\\\", "\\")


def _role_options(attributes: str) -> dict[str, Any]:
    """Turn ``[level=1][checked]`` into ``{"level": 1, "checked": True}``.

    Unsupported snapshot states (``[active]``, ``[focusable]``, ...) are
    dropped: they describe the element but cannot narrow a role locator.
    """
    options: dict[str, Any] = {}
    for raw in re.findall(r"\[([^\[\]]*)\]", attributes):
        key, separator, value = raw.strip().partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key == "level" and separator and value.isdigit():
            options["level"] = int(value)
        elif not separator and key in _ROLE_STATE_ATTRIBUTES:
            options[key] = True
    return options
