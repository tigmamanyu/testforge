"""Request log for the "no API request was sent" assertion (M3 extension).

:class:`NetworkCapture` subscribes to Playwright's ``request`` event and keeps
an append-only log of what the page asked for: method, URL, resource type and
the monotonic start time. Nothing else.

The capture deliberately never reads ``post_data``, ``post_data_json()``,
``headers`` or ``all_headers()``. Those fields carry credentials, bearer tokens
and form payloads, and a log that never touches them cannot leak them into a
step stream, a trace or an evidence string. URLs stay raw here as well:
redaction happens later, where :class:`~webtest_agent.browser.assertions.Assertions`
builds its evidence, so this module stays independent of the safety wiring.

The capture is bound to a started
:class:`~webtest_agent.browser.session.BrowserSession`. A page may have several
listeners for the same event, so it can share a page with
:class:`~webtest_agent.browser.observe.PageObserver`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from webtest_agent.browser.session import BrowserSession

if TYPE_CHECKING:
    from playwright.sync_api import Request


@dataclass(frozen=True, slots=True)
class RequestRecord:
    """One observed request, with no header, cookie or body value."""

    method: str
    url: str
    resource_type: str
    started_at: float


class NetworkCapture:
    """Record the requests a page sends so a test can assert none was sent.

    The record starts at construction and must be created while the session is
    started, because it binds to the session's page.
    """

    def __init__(self, session: BrowserSession) -> None:
        self._session = session
        self._records: list[RequestRecord] = []
        self._closed = False
        session.page.on("request", self._record)

    @property
    def records(self) -> tuple[RequestRecord, ...]:
        """Every request recorded so far, in the order it started."""
        return tuple(self._records)

    def mark(self) -> int:
        """Return the current position in the log, for a later :meth:`since`."""
        return len(self._records)

    def since(self, mark: int) -> tuple[RequestRecord, ...]:
        """Return the records appended after ``mark``."""
        if mark < 0:
            raise ValueError("mark must not be negative")
        return tuple(self._records[mark:])

    def close(self) -> None:
        """Stop recording. Idempotent."""
        self._closed = True

    def _record(self, request: Request) -> None:
        if self._closed:
            return
        self._records.append(
            RequestRecord(
                method=str(request.method).upper(),
                url=str(request.url),
                resource_type=str(getattr(request, "resource_type", "") or ""),
                started_at=time.monotonic(),
            )
        )
