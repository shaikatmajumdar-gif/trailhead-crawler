from pathlib import Path

import pytest

from tests.fake_playwright import FakeStarter, Script
from trailhead_docs import browser as browser_mod
from trailhead_docs.browser import PlaywrightFetcher, _block_assets, save_login
from trailhead_docs.errors import FetchError

URL = "https://trailhead.salesforce.com/content/learn/modules/x"


def make(monkeypatch: pytest.MonkeyPatch, script: Script, **kwargs: object) -> PlaywrightFetcher:
    monkeypatch.setattr(browser_mod, "async_playwright", lambda: FakeStarter(script))
    sleeps: list[float] = []

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    fetcher = PlaywrightFetcher(sleep=sleep, jitter=lambda lo, hi: lo, **kwargs)  # type: ignore[arg-type]
    fetcher.sleeps = sleeps  # type: ignore[attr-defined]
    return fetcher


async def test_lifecycle_and_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(
        banner_error=False,
        visible=[True, True, False],
        raw={"title": "Mod | Trailhead", "blocks": [{"kind": "p", "text": "hello"}]},
    )
    async with make(monkeypatch, script) as fetcher:
        content = await fetcher.fetch(URL)
    assert content.title == "Mod"
    assert content.blocks[0].text == "hello"
    assert script.clicks == 2
    assert script.closed_pages == 1
    assert "banner" in script.events
    assert script.events[-3:] == ["context.close", "browser.close", "pw.stop"]


async def test_expand_is_bounded_and_tolerates_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(visible=[True] * 10)
    async with make(monkeypatch, script, max_expand=3) as fetcher:
        await fetcher.fetch(URL)
    assert script.clicks == 3

    broken = Script(visible=["raise"])
    async with make(monkeypatch, broken) as fetcher:
        await fetcher.fetch(URL)
    assert broken.clicks == 0

    flaky = Script(visible=[True], click_error=True)
    async with make(monkeypatch, flaky) as fetcher:
        await fetcher.fetch(URL)
    assert flaky.clicks == 0


async def test_networkidle_timeout_is_tolerated_and_none_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(statuses=[None], idle_error=True)
    async with make(monkeypatch, script) as fetcher:
        assert (await fetcher.fetch(URL)).title == "T"


async def test_retries_retryable_status_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(statuses=[503, 429, 200])
    async with make(monkeypatch, script) as fetcher:
        assert (await fetcher.fetch(URL)).title == "T"
        assert script.gotos == 3
        assert fetcher.sleeps.count(1.5) == 1 and 3.0 in fetcher.sleeps  # type: ignore[attr-defined]


async def test_non_retryable_status(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(statuses=[404])
    async with make(monkeypatch, script) as fetcher:
        with pytest.raises(FetchError, match="HTTP 404") as info:
            await fetcher.fetch(URL)
    assert script.gotos == 1 and not info.value.retryable
    assert script.closed_pages == 1


async def test_goto_error_retries_then_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(goto_error="Timeout 30000ms exceeded")
    async with make(monkeypatch, script, attempts=2) as fetcher:
        with pytest.raises(FetchError, match="Timeout 30000ms exceeded"):
            await fetcher.fetch(URL)
    assert script.gotos == 2


async def test_evaluate_error(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(evaluate_error=True)
    async with make(monkeypatch, script, attempts=1) as fetcher:
        with pytest.raises(FetchError, match="extraction failed"):
            await fetcher.fetch(URL)


async def test_launch_failure_has_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(launch_error=True)
    fetcher = make(monkeypatch, script)
    with pytest.raises(FetchError, match="playwright install chromium"):
        await fetcher.__aenter__()
    assert script.events == ["pw.stop"]


async def test_block_assets_aborts() -> None:
    aborted = []

    class Route:
        async def abort(self) -> None:
            aborted.append(True)

    await _block_assets(Route())  # type: ignore[arg-type]
    assert aborted == [True]
    assert browser_mod._ASSETS.search("https://x/y.PNG?v=1")
    assert not browser_mod._ASSETS.search("https://x/y.html")


async def test_403_is_reported_as_bot_block_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from trailhead_docs.errors import BotBlockedError

    script = Script(statuses=[403])
    async with make(monkeypatch, script) as fetcher:
        with pytest.raises(BotBlockedError, match="--from-file") as info:
            await fetcher.fetch(URL)
    assert script.gotos == 1 and not info.value.retryable and info.value.exit_code == 4


async def test_show_details_opened_and_tolerated(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = Script()
    async with make(monkeypatch, opened) as fetcher:
        await fetcher.fetch(URL)
    assert "details" in opened.events

    none_opened = Script(details=0)
    async with make(monkeypatch, none_opened) as fetcher:
        assert (await fetcher.fetch(URL)).title == "T"

    broken = Script(details_error=True)
    async with make(monkeypatch, broken) as fetcher:
        assert (await fetcher.fetch(URL)).title == "T"


async def test_auth_state_is_passed_to_the_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = tmp_path / "auth.json"
    script = Script()
    async with make(monkeypatch, script, auth_state=state):
        pass
    assert any("storage_state" in e for e in script.events if e.startswith("context:"))

    plain = Script()
    async with make(monkeypatch, plain):
        pass
    assert not any("storage_state" in e for e in plain.events)


async def test_save_login_writes_private_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = Script()
    monkeypatch.setattr(browser_mod, "async_playwright", lambda: FakeStarter(script))
    waited: list[bool] = []

    async def wait() -> None:
        waited.append(True)

    target = tmp_path / "sub" / "auth.json"
    target.parent.mkdir()
    target.write_text("{}")
    await save_login(target, wait=wait)
    assert waited and script.saved_state == str(target)
    assert target.stat().st_mode & 0o777 == 0o600
    assert script.events[-2:] == ["browser.close", "pw.stop"]


async def test_save_login_retries_then_saves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = Script(signed_out=[True, False])
    monkeypatch.setattr(browser_mod, "async_playwright", lambda: FakeStarter(script))
    waits: list[int] = []

    async def wait() -> None:
        waits.append(1)

    target = tmp_path / "x" / "a.json"
    (tmp_path / "x").mkdir()
    target.write_text("{}")
    await save_login(target, wait=wait)
    assert len(waits) == 2 and script.saved_state


async def test_save_login_refuses_when_still_signed_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = Script(signed_out=[True, True])
    monkeypatch.setattr(browser_mod, "async_playwright", lambda: FakeStarter(script))

    async def wait() -> None:
        return None

    with pytest.raises(FetchError, match="still shows you as signed out"):
        await save_login(tmp_path / "a.json", wait=wait, tries=2)
    assert not script.saved_state and script.events[-1] == "pw.stop"
