"""Playwright browser lifecycle for webtest-agent.

The browser process is expensive to start, so it is owned by a
:class:`BrowserManager` and reused for a whole run. Each test case gets its own
:class:`BrowserSession`: a fresh context and page, so cookies, storage and
navigation history never leak between tests (PLAN.md §6, M2).

The locale is fixed (``en-US``) so Chromium's native validation messages are
predictable. v1 supports Chromium with ``en-US`` only; there is no environment
variable or CLI flag to change it.

A ``BrowserSession`` can also run standalone (``with BrowserSession(config)``),
which starts and stops a private manager. The harness uses the shared form::

    with BrowserManager(headless=True) as browser:
        for case in cases:
            with browser.new_session(config) as session:
                ...

The project uses **sync** Playwright everywhere. The agent loop in M5 runs
tests sequentially, so async buys nothing and only complicates the CLI.

Playwright tracing is always on. When ``trace_path`` is configured, closing the
session writes a ``trace.zip`` that can be opened with ``playwright show-trace``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

from webtest_agent.models import validate_http_url

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Playwright


class BrowserSessionError(RuntimeError):
    """Raised when the browser cannot be started, used or closed."""


def short_error(error: BaseException) -> str:
    """Return the error's headline and a short Playwright call-log excerpt.

    Playwright's call log explains which actionability condition timed out.
    Keep only a few lines so step records remain concise.
    """
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    if not lines:
        return type(error).__name__

    message = [lines[0][:300]]
    try:
        call_log = lines.index("Call log:")
    except ValueError:
        return message[0]

    message.extend(lines[call_log : call_log + 4])
    return "\n".join(message)[:800]


@dataclass(slots=True)
class BrowserSessionConfig:
    """Options for one test session, usually built from ``Settings``.

    ``headless`` and ``slow_mo_ms`` only apply when the session runs
    standalone; a session created from a :class:`BrowserManager` borrows that
    manager's browser process.
    """

    headless: bool = True
    step_timeout_s: float = 15.0
    base_url: str | None = None
    viewport_width: int = 1280
    viewport_height: int = 720
    trace_path: Path | None = None
    slow_mo_ms: int = 0
    locale: str = "en-US"

    def __post_init__(self) -> None:
        if self.step_timeout_s <= 0:
            raise ValueError("step_timeout_s must be greater than zero")
        if self.viewport_width <= 0 or self.viewport_height <= 0:
            raise ValueError("viewport dimensions must be greater than zero")
        if self.slow_mo_ms < 0:
            raise ValueError("slow_mo_ms must not be negative")
        self.locale = self.locale.strip()
        if not self.locale:
            raise ValueError("locale must be a non-empty string")
        if self.base_url is not None:
            self.base_url = validate_http_url(self.base_url)


class BrowserManager:
    """Owns the Playwright driver and one Chromium process for a whole run."""

    def __init__(
        self,
        *,
        headless: bool = True,
        slow_mo_ms: int = 0,
        locale: str = "en-US",
    ) -> None:
        if slow_mo_ms < 0:
            raise ValueError("slow_mo_ms must not be negative")
        locale = locale.strip()
        if not locale:
            raise ValueError("locale must be a non-empty string")
        self.headless = headless
        self.slow_mo_ms = slow_mo_ms
        self.locale = locale
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    def start(self) -> BrowserManager:
        """Start Playwright and launch Chromium."""
        if self._browser is not None:
            raise BrowserSessionError("Browser manager is already started")

        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError as error:  # pragma: no cover - dependency is declared
            raise BrowserSessionError(
                "Playwright is not installed. Run `pip install -e '.[dev]'`."
            ) from error

        playwright: Playwright | None = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(
                headless=self.headless,
                slow_mo=self.slow_mo_ms,
                args=[f"--lang={self.locale}"],
            )
        except PlaywrightError as error:
            if playwright is not None:
                try:
                    playwright.stop()
                except Exception:  # cleanup must never raise
                    pass
            raise BrowserSessionError(
                f"Could not start Chromium: {short_error(error)}. "
                "Run `playwright install chromium` and try again."
            ) from error

        self._playwright = playwright
        self._browser = browser
        return self

    def new_session(self, config: BrowserSessionConfig | None = None) -> BrowserSession:
        """Create an unstarted session that borrows this manager's browser."""
        return BrowserSession(config, manager=self)

    def close(self) -> None:
        """Close Chromium and stop Playwright. Idempotent, never raises."""
        browser, playwright = self._browser, self._playwright
        self._browser = None
        self._playwright = None

        if browser is not None:
            try:
                browser.close()
            except Exception:  # cleanup must never raise
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:  # cleanup must never raise
                pass

    def __enter__(self) -> BrowserManager:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def browser(self) -> Browser:
        """The launched Chromium browser."""
        if self._browser is None:
            raise BrowserSessionError("Browser manager is not started")
        return self._browser


class BrowserSession:
    """A fresh browser context and page for one test case.

    The session starts tracing on entry and writes ``trace_path`` on exit.
    ``context`` and ``page`` are only valid between :meth:`start` and
    :meth:`close`.
    """

    def __init__(
        self,
        config: BrowserSessionConfig | None = None,
        *,
        manager: BrowserManager | None = None,
    ) -> None:
        self.config = config or BrowserSessionConfig()
        self._manager = manager
        self._owns_manager = manager is None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    def start(self) -> BrowserSession:
        """Open a fresh context, start tracing and create a page."""
        if self._context is not None:
            raise BrowserSessionError("Browser session is already started")

        manager = self._manager
        if manager is None:
            manager = BrowserManager(
                headless=self.config.headless,
                slow_mo_ms=self.config.slow_mo_ms,
                locale=self.config.locale,
            )
            manager.start()
            self._manager = manager

        try:
            from playwright.sync_api import Error as PlaywrightError
        except ImportError as error:  # pragma: no cover - dependency is declared
            raise BrowserSessionError(
                "Playwright is not installed. Run `pip install -e '.[dev]'`."
            ) from error

        if self.config.trace_path is not None:
            self.config.trace_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            context = manager.browser.new_context(
                viewport={
                    "width": self.config.viewport_width,
                    "height": self.config.viewport_height,
                },
                locale=self.config.locale,
            )
            self._context = context
            timeout_ms = int(self.config.step_timeout_s * 1000)
            context.set_default_timeout(timeout_ms)
            context.set_default_navigation_timeout(timeout_ms)
            context.tracing.start(screenshots=True, snapshots=True, sources=True)
            self._page = context.new_page()
        except PlaywrightError as error:
            self._close_context_quietly()
            self._release_manager_quietly()
            raise BrowserSessionError(
                f"Could not open a browser context: {short_error(error)}"
            ) from error

        return self

    def close(self) -> None:
        """Stop tracing, close the context and release an owned manager."""
        self._close_context_quietly()
        self._release_manager_quietly()

    def _close_context_quietly(self) -> None:
        context = self._context
        self._page = None
        self._context = None
        if context is None:
            return
        try:
            trace_path = self.config.trace_path
            context.tracing.stop(path=str(trace_path) if trace_path is not None else None)
        except Exception:  # cleanup must never raise
            pass
        try:
            context.close()
        except Exception:  # cleanup must never raise
            pass

    def _release_manager_quietly(self) -> None:
        if not self._owns_manager:
            return
        manager = self._manager
        self._manager = None
        if manager is not None:
            manager.close()

    def __enter__(self) -> BrowserSession:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def page(self) -> Page:
        """The current Playwright page."""
        if self._page is None:
            raise BrowserSessionError("Browser session is not started")
        return self._page

    @property
    def context(self) -> BrowserContext:
        """The current Playwright browser context."""
        if self._context is None:
            raise BrowserSessionError("Browser session is not started")
        return self._context

    @property
    def browser(self) -> Browser:
        """The browser process serving this session."""
        if self._manager is None:
            raise BrowserSessionError("Browser session is not started")
        return self._manager.browser

    @property
    def current_url(self) -> str | None:
        """The page URL, or ``None`` when the session is closed."""
        if self._page is None:
            return None
        try:
            return str(self._page.url)
        except Exception:  # a closing page may be unreadable
            return None

    def resolve_url(self, url: str) -> str:
        """Resolve an absolute URL or a path relative to ``base_url``.

        Fragments are allowed here (unlike a story's ``base_url``) because a
        navigation may legitimately jump to an in-page anchor.
        """
        candidate = url.strip()
        if not candidate:
            raise BrowserSessionError("URL must not be empty")

        parts = urlsplit(candidate)
        if parts.scheme:
            if parts.scheme not in {"http", "https"}:
                raise BrowserSessionError(
                    f"Refusing to navigate to non-http(s) URL: {candidate}"
                )
            return candidate

        if self.config.base_url is None:
            raise BrowserSessionError(
                f"Relative URL {candidate!r} needs a base_url in the session config"
            )
        return urljoin(self.config.base_url, candidate)
