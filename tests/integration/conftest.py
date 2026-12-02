"""Fixtures for integration tests: a local static site and a real browser.

The HTTP server binds to an ephemeral port on localhost, so tests never depend
on the developer's environment or an external network.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from webtest_agent.browser.session import (
    BrowserManager,
    BrowserSession,
    BrowserSessionConfig,
)
from webtest_agent.browser.tools import BrowserTools

SITE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "site"


class _QuietHandler(SimpleHTTPRequestHandler):
    """Serve the fixture site from a fixed directory without access logs."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, directory=str(SITE_DIR), **kwargs)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="session")
def fixture_base_url() -> Iterator[str]:
    """Serve ``tests/fixtures/site`` and yield its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="session")
def browser_manager() -> Iterator[BrowserManager]:
    """One Chromium process for the whole test session."""
    with BrowserManager(headless=True) as manager:
        yield manager


@pytest.fixture
def browser_session(
    browser_manager: BrowserManager,
    fixture_base_url: str,
    tmp_path: Path,
) -> Iterator[BrowserSession]:
    """A fresh context with tracing on, one per test."""
    session = browser_manager.new_session(
        BrowserSessionConfig(
            step_timeout_s=3.0,
            base_url=fixture_base_url,
            trace_path=tmp_path / "trace.zip",
        )
    )
    with session:
        yield session


@pytest.fixture
def tools(browser_session: BrowserSession) -> BrowserTools:
    return BrowserTools(browser_session)
