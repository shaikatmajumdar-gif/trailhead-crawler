"""Minimal in-memory stand-in for ``playwright.async_api``."""

from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Error as PlaywrightError


@dataclass
class FakeResponse:
    status: int


@dataclass
class Script:
    """Behaviour knobs shared by every fake object."""

    statuses: list[int | None] = field(default_factory=lambda: [200])
    goto_error: str | None = None
    idle_error: bool = False
    banner_error: bool = True
    evaluate_error: bool = False
    visible: list[object] = field(default_factory=list)  # True / False / "raise"
    click_error: bool = False
    raw: dict[str, Any] = field(default_factory=lambda: {"title": "T", "blocks": []})
    launch_error: bool = False
    details: Any = 2  # result of the 'Show Details' script
    details_error: bool = False
    signed_out: list[bool] = field(default_factory=list)  # one per login check
    saved_state: str = ""
    gotos: int = 0
    clicks: int = 0
    closed_pages: int = 0
    events: list[str] = field(default_factory=list)


class FakeButton:
    def __init__(self, script: Script) -> None:
        self.s = script

    @property
    def first(self) -> FakeButton:
        return self

    async def is_visible(self) -> bool:
        value = self.s.visible.pop(0) if self.s.visible else False
        if value == "raise":
            raise PlaywrightError("detached")
        return bool(value)

    async def click(self, timeout: int = 0) -> None:
        if self.s.click_error:
            raise PlaywrightError("click failed")
        self.s.clicks += 1


class FakeLocator:
    def __init__(self, script: Script) -> None:
        self.s = script

    async def click(self, timeout: int = 0) -> None:
        if self.s.banner_error:
            raise PlaywrightError("no banner")
        self.s.events.append("banner")


class FakePage:
    url = "https://trailhead.salesforce.com/final"

    def __init__(self, script: Script) -> None:
        self.s = script

    async def goto(self, url: str, **_: Any) -> FakeResponse | None:
        self.s.gotos += 1
        if self.s.goto_error:
            raise PlaywrightError(self.s.goto_error + "\nCall log: ...")
        status = self.s.statuses.pop(0) if len(self.s.statuses) > 1 else self.s.statuses[0]
        return None if status is None else FakeResponse(status)

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        if self.s.idle_error:
            raise PlaywrightError("timeout")

    def locator(self, _selector: str) -> FakeLocator:
        return FakeLocator(self.s)

    def get_by_role(self, *_: Any, **__: Any) -> FakeButton:
        return FakeButton(self.s)

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def evaluate(self, _js: str) -> Any:
        if "sign up" in _js:
            return self.s.signed_out.pop(0) if self.s.signed_out else False
        if "show details" in _js:
            if self.s.details_error:
                raise PlaywrightError("details failed")
            self.s.events.append("details")
            return self.s.details
        if self.s.evaluate_error:
            raise PlaywrightError("evaluate failed")
        return self.s.raw

    async def close(self) -> None:
        self.s.closed_pages += 1


class FakeContext:
    def __init__(self, script: Script) -> None:
        self.s = script

    async def route(self, *_: Any) -> None:
        self.s.events.append("route")

    async def new_page(self) -> FakePage:
        return FakePage(self.s)

    async def storage_state(self, path: str) -> None:
        self.s.saved_state = path

    async def close(self) -> None:
        self.s.events.append("context.close")


class FakeBrowser:
    def __init__(self, script: Script) -> None:
        self.s = script

    async def new_context(self, **kwargs: Any) -> FakeContext:
        self.s.events.append(f"context:{sorted(kwargs)}")
        return FakeContext(self.s)

    async def close(self) -> None:
        self.s.events.append("browser.close")


class FakeChromium:
    def __init__(self, script: Script) -> None:
        self.s = script

    async def launch(self, **kwargs: Any) -> FakeBrowser:
        if self.s.launch_error:
            raise PlaywrightError("Executable doesn't exist\nrun install")
        self.s.events.append(f"launch:{kwargs}")
        return FakeBrowser(self.s)


class FakePlaywright:
    def __init__(self, script: Script) -> None:
        self.chromium = FakeChromium(script)
        self.s = script

    async def stop(self) -> None:
        self.s.events.append("pw.stop")


class FakeStarter:
    def __init__(self, script: Script) -> None:
        self.s = script

    async def start(self) -> FakePlaywright:
        return FakePlaywright(self.s)
