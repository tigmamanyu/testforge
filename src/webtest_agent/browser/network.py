"""Request log for the network assertions (M3 extension).

:class:`NetworkCapture` subscribes to Playwright's ``request`` and ``response``
events and keeps an append-only log of what the page asked for: method, URL,
resource type, the monotonic start time and, once it arrives, the response
status. Nothing else.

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
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from webtest_agent.browser.session import BrowserSession

if TYPE_CHECKING:
    from playwright.sync_api import Request, Response


@dataclass(frozen=True, slots=True)
class RequestRecord:
    """One observed request, with no header, cookie or body value.

    ``status`` is ``None`` until Playwright reports the response. Requests that
    never receive a response (for example a navigation that fails) keep
    ``None``.
    """

    method: str
    url: str
    resource_type: str
    started_at: float
    status: int | None = None


class NetworkCapture:
    """Record the requests a page sends so a test can assert on them.

    The record starts at construction and must be created while the session is
    started, because it binds to the session's page.
    """

    def __init__(self, session: BrowserSession) -> None:
        self._session = session
        self._records: list[RequestRecord] = []
        self._index_by_request: dict[int, int] = {}
        self._live_requests: dict[int, object] = {}
        self._closed = False
        session.page.on("request", self._record)
        session.page.on("response", self._record_response)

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
        self._index_by_request.clear()
        self._live_requests.clear()

    def _record(self, request: Request) -> None:
        if self._closed:
            return
        key = id(request)
        index = len(self._records)
        self._records.append(
            RequestRecord(
                method=str(request.method).upper(),
                url=str(request.url),
                resource_type=str(getattr(request, "resource_type", "") or ""),
                started_at=time.monotonic(),
            )
        )
        self._index_by_request[key] = index
        # Hold a reference so the id cannot be reused before the response event.
        self._live_requests[key] = request

    def _record_response(self, response: Response) -> None:
        if self._closed:
            return
        request = getattr(response, "request", None)
        if request is None:
            return
        index = self._claim(request)
        if index is None:
            return
        try:
            status = int(response.status)
        except (AttributeError, TypeError, ValueError):
            return
        self._records[index] = replace(self._records[index], status=status)

    def _claim(self, request: Request) -> int | None:
        """Return the record a response belongs to and stop tracking it.

        Playwright normally hands the same Python ``Request`` object to the
        ``request`` and ``response`` handlers, so the identity lookup wins. If
        it hands over a new wrapper for ``response.request``, fall back to the
        oldest unanswered record with the same method and URL.
        """
        key = id(request)
        index = self._index_by_request.pop(key, None)
        if index is not None:
            self._live_requests.pop(key, None)
            return index

        method = str(getattr(request, "method", "")).upper()
        url = str(getattr(request, "url", ""))
        for other_key, candidate in list(self._index_by_request.items()):
            record = self._records[candidate]
            if (
                record.status is None
                and record.method == method
                and record.url == url
            ):
                del self._index_by_request[other_key]
                self._live_requests.pop(other_key, None)
                return candidate
        return None
