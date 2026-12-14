"""Unit tests for the request log behind the network assertions.

No browser is involved: a fake page stores the ``request`` handler and the
tests call it directly, which keeps the module's contract testable without
Playwright or a running Chromium.
"""

from __future__ import annotations

import dataclasses

import pytest

from webtest_agent.browser.network import NetworkCapture, RequestRecord


class FakeRequest:
    """The only attributes :class:`NetworkCapture` is allowed to read."""

    def __init__(self, method: str, url: str, resource_type: str = "document") -> None:
        self.method = method
        self.url = url
        self.resource_type = resource_type


class FakeResponse:
    def __init__(self, request: FakeRequest, status: int) -> None:
        self.request = request
        self.status = status


class FakePage:
    def __init__(self) -> None:
        self.handlers: dict[str, object] = {}

    def on(self, event: str, handler: object) -> None:
        self.handlers[event] = handler

    def emit(self, request: FakeRequest) -> None:
        handler = self.handlers["request"]
        assert callable(handler)
        handler(request)

    def emit_response(self, response: FakeResponse) -> None:
        handler = self.handlers["response"]
        assert callable(handler)
        handler(response)


class FakeSession:
    def __init__(self) -> None:
        self.page = FakePage()


def capture_with_page() -> tuple[NetworkCapture, FakePage]:
    session = FakeSession()
    capture = NetworkCapture(session)  # type: ignore[arg-type]
    return capture, session.page


def test_the_capture_subscribes_to_the_request_event() -> None:
    _, page = capture_with_page()

    assert "request" in page.handlers


def test_the_method_is_upper_cased() -> None:
    capture, page = capture_with_page()

    page.emit(FakeRequest("post", "https://example.test/vendor/products"))

    assert capture.records[0].method == "POST"


def test_the_resource_type_and_url_are_recorded() -> None:
    capture, page = capture_with_page()

    page.emit(FakeRequest("GET", "https://example.test/data.json", resource_type="fetch"))

    record = capture.records[0]
    assert record.url == "https://example.test/data.json"
    assert record.resource_type == "fetch"
    assert isinstance(record.started_at, float)


def test_a_missing_resource_type_is_recorded_as_empty() -> None:
    capture, page = capture_with_page()

    page.emit(FakeRequest("GET", "https://example.test/index.html", resource_type=""))

    assert capture.records[0].resource_type == ""


def test_mark_and_since_return_only_the_later_records() -> None:
    capture, page = capture_with_page()
    page.emit(FakeRequest("GET", "https://example.test/first"))
    page.emit(FakeRequest("GET", "https://example.test/second"))

    mark = capture.mark()
    assert mark == 2

    page.emit(FakeRequest("POST", "https://example.test/later-one"))
    page.emit(FakeRequest("POST", "https://example.test/later-two"))

    later = capture.since(mark)

    assert [record.url for record in later] == [
        "https://example.test/later-one",
        "https://example.test/later-two",
    ]
    assert len(capture.records) == 4


def test_since_a_mark_past_the_end_is_empty() -> None:
    capture, page = capture_with_page()
    page.emit(FakeRequest("GET", "https://example.test/index.html"))

    assert capture.since(capture.mark() + 5) == ()


def test_a_negative_mark_is_rejected() -> None:
    capture, _ = capture_with_page()

    with pytest.raises(ValueError, match="mark must not be negative"):
        capture.since(-1)


def test_close_stops_recording_and_is_idempotent() -> None:
    capture, page = capture_with_page()
    page.emit(FakeRequest("GET", "https://example.test/before-close"))

    capture.close()
    capture.close()
    page.emit(FakeRequest("POST", "https://example.test/after-close"))

    assert [record.url for record in capture.records] == [
        "https://example.test/before-close"
    ]


def test_records_is_the_whole_log_as_a_tuple() -> None:
    capture, page = capture_with_page()
    page.emit(FakeRequest("GET", "https://example.test/first"))
    page.emit(FakeRequest("GET", "https://example.test/second"))

    assert isinstance(capture.records, tuple)
    assert len(capture.records) == 2


def test_a_record_has_no_header_or_body_field() -> None:
    names = {field.name for field in dataclasses.fields(RequestRecord)}

    assert names == {"method", "url", "resource_type", "started_at", "status"}


def test_the_capture_subscribes_to_the_response_event() -> None:
    _, page = capture_with_page()

    assert "response" in page.handlers


def test_a_response_status_is_attached_to_its_request() -> None:
    capture, page = capture_with_page()
    request = FakeRequest("POST", "https://example.test/vendor/products")
    page.emit(request)

    assert capture.records[0].status is None

    page.emit_response(FakeResponse(request, 201))

    assert capture.records[0].status == 201


def test_a_response_attaches_to_the_oldest_identical_request() -> None:
    capture, page = capture_with_page()
    first = FakeRequest("POST", "https://example.test/vendor/products")
    second = FakeRequest("POST", "https://example.test/vendor/products")
    page.emit(first)
    page.emit(second)

    page.emit_response(FakeResponse(first, 201))
    page.emit_response(FakeResponse(second, 500))

    assert [record.status for record in capture.records] == [201, 500]


def test_a_response_with_an_equivalent_request_object_is_matched() -> None:
    capture, page = capture_with_page()
    page.emit(FakeRequest("POST", "https://example.test/vendor/products"))

    # Playwright may wrap ``response.request`` in a new Python object.
    page.emit_response(
        FakeResponse(FakeRequest("POST", "https://example.test/vendor/products"), 201)
    )

    assert capture.records[0].status == 201


def test_a_response_for_an_unknown_request_is_ignored() -> None:
    capture, page = capture_with_page()

    page.emit_response(FakeResponse(FakeRequest("GET", "https://example.test/other"), 200))

    assert capture.records == ()


def test_a_response_after_close_is_ignored() -> None:
    capture, page = capture_with_page()
    request = FakeRequest("POST", "https://example.test/vendor/products")
    page.emit(request)

    capture.close()
    page.emit_response(FakeResponse(request, 201))

    assert capture.records[0].status is None
