"""Playwright-backed page fetcher (Shadow-DOM aware, polite, retrying)."""

import asyncio
import logging
import random
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Route, async_playwright

from trailhead_docs.errors import BotBlockedError, FetchError
from trailhead_docs.extract import EXTRACT_JS, parse_extraction
from trailhead_docs.models import PageContent
from trailhead_docs.retry import retry_async

LOGGER = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_ASSETS = re.compile(r"\.(?:png|jpe?g|gif|webp|svg|woff2?|mp4|webm)(?:\?.*)?$", re.I)
_SHOW_MORE = re.compile(r"^\s*(?:show|view|load)\s+more", re.I)
_RETRYABLE_STATUS = frozenset({408, 425, 429})
LOGIN_URL = "https://trailhead.salesforce.com/login"
HOME_URL = "https://trailhead.salesforce.com/"
SIGNED_OUT_JS = """() => [...document.querySelectorAll('a, button')].some(
  (e) => /^\\s*sign up\\s*$/i.test(e.textContent || ''))"""
LOGIN_TRIES = 3
DEFAULT_AUTH_STATE = Path.home() / ".trailhead-docs" / "auth.json"

# Trails you have unlocked fold each milestone's steps behind "Show Details".
SHOW_DETAILS_JS = """() => {
  if (document.querySelector('.milestone-step-type')) return 0;
  let n = 0;
  for (const b of document.querySelectorAll('button, [role="button"], a')) {
    if (/^\\s*show details\\s*$/i.test(b.textContent || '')) { b.click(); n++; }
  }
  return n;
}"""


class Fetcher(Protocol):
    """Anything that can turn a URL into :class:`PageContent`."""

    async def fetch(self, url: str) -> PageContent: ...


async def _block_assets(route: Route) -> None:
    await route.abort()


class PlaywrightFetcher:
    """Headless-Chromium fetcher. Use as ``async with PlaywrightFetcher() as f``."""

    def __init__(
        self,
        *,
        headless: bool = True,
        timeout_s: float = 30.0,
        attempts: int = 3,
        min_delay: float = 0.4,
        max_delay: float = 1.2,
        max_expand: int = 50,
        auth_state: Path | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._headless = headless
        self._timeout_ms = int(timeout_s * 1000)
        self._attempts = attempts
        self._delays = (min_delay, max_delay)
        self._max_expand = max_expand
        self._auth_state = auth_state
        self._sleep = sleep
        self._jitter = jitter
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None

    async def __aenter__(self) -> Self:
        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.launch(headless=self._headless)
        except PlaywrightError as exc:
            await self._pw.stop()
            raise FetchError(
                "chromium",
                "could not launch the browser - run `playwright install chromium` "
                f"({str(exc).splitlines()[0]})",
                retryable=False,
            ) from exc
        options: dict[str, Any] = {
            "user_agent": USER_AGENT,
            "viewport": {"width": 1440, "height": 900},
            "locale": "en-US",
        }
        if self._auth_state is not None:
            options["storage_state"] = str(self._auth_state)
        self._context = await self._browser.new_context(**options)
        await self._context.route(_ASSETS, _block_assets)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._context.close()
        await self._browser.close()
        await self._pw.stop()

    async def fetch(self, url: str) -> PageContent:
        def log_retry(attempt: int, exc: Exception) -> None:
            LOGGER.warning("Retrying %s after attempt %d: %s", url, attempt, exc)

        return await retry_async(
            lambda: self._fetch_once(url),
            attempts=self._attempts,
            base_delay=1.5,
            should_retry=lambda e: isinstance(e, FetchError) and e.retryable,
            sleep=self._sleep,
            on_retry=log_retry,
        )

    async def _fetch_once(self, url: str) -> PageContent:
        await self._sleep(self._jitter(*self._delays))
        page = await self._context.new_page()
        try:
            try:
                response = await page.goto(
                    url, wait_until="domcontentloaded", timeout=self._timeout_ms
                )
            except PlaywrightError as exc:
                raise FetchError(url, str(exc).splitlines()[0]) from exc
            if response is not None and response.status == 403:
                raise BotBlockedError(url)
            if response is not None and response.status >= 400:
                status = response.status
                raise FetchError(
                    url,
                    f"HTTP {status}",
                    retryable=status in _RETRYABLE_STATUS or status >= 500,
                )
            await self._settle(page)
            await self._expand(page)
            await self._show_details(page)
            try:
                raw = await page.evaluate(EXTRACT_JS)
            except PlaywrightError as exc:
                raise FetchError(url, f"extraction failed: {exc}") from exc
            return parse_extraction(url, raw, base=page.url)
        finally:
            await page.close()

    async def _settle(self, page: Any) -> None:
        """Wait for LWC hydration and dismiss the cookie banner (best effort)."""
        try:
            await page.wait_for_load_state("networkidle", timeout=10_000)
        except PlaywrightError:
            LOGGER.debug("networkidle timed out; continuing with current DOM")
        try:
            await page.locator("#onetrust-accept-btn-handler").click(timeout=1_500)
        except PlaywrightError:
            LOGGER.debug("no cookie banner to dismiss")

    async def _expand(self, page: Any) -> None:
        """Click 'Show/View/Load more' until exhausted (bounded)."""
        for _ in range(self._max_expand):
            button = page.get_by_role("button", name=_SHOW_MORE).first
            try:
                if not await button.is_visible():
                    return
                await button.click(timeout=3_000)
                await page.wait_for_timeout(900)
            except PlaywrightError:
                return

    async def _show_details(self, page: Any) -> None:
        """Open every collapsed milestone (signed-in view of a trail); best effort."""
        try:
            opened = await page.evaluate(SHOW_DETAILS_JS)
            if opened:
                await page.wait_for_timeout(1_500)
        except PlaywrightError:
            LOGGER.debug("could not open milestone details")


async def save_login(
    path: Path,
    *,
    wait: Callable[[], Awaitable[None]],
    url: str = LOGIN_URL,
    tries: int = LOGIN_TRIES,
) -> None:
    """Open a visible browser, let the user sign in, then save the session to ``path``.

    After each ``wait`` the Trailhead home page is re-opened and checked; the session is
    saved only once Trailhead itself reports a signed-in user (else ``FetchError``).
    The saved file holds *your* session cookies: keep it private (owner-only mode).
    """
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(user_agent=USER_AGENT, locale="en-US")
        page = await context.new_page()
        await page.goto(url)
        for _ in range(tries):
            await wait()
            await page.goto(HOME_URL)
            await page.wait_for_timeout(3_000)
            if not await page.evaluate(SIGNED_OUT_JS):
                break
        else:
            raise FetchError(
                HOME_URL,
                "Trailhead still shows you as signed out; nothing was saved. Finish signing "
                "in on trailhead.salesforce.com (you should see your avatar), then retry",
                retryable=False,
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=str(path))
        path.chmod(0o600)
        await browser.close()
    finally:
        await pw.stop()
