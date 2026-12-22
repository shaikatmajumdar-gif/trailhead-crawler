import pytest

from trailhead_docs.retry import retry_async


async def test_retries_then_succeeds() -> None:
    calls, sleeps, seen = [], [], []

    async def func() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise ValueError("boom")
        return "ok"

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    result = await retry_async(
        func,
        attempts=3,
        base_delay=2,
        should_retry=lambda e: isinstance(e, ValueError),
        sleep=sleep,
        on_retry=lambda n, e: seen.append((n, str(e))),
    )
    assert result == "ok"
    assert sleeps == [2, 4]
    assert seen == [(1, "boom"), (2, "boom")]


async def test_gives_up_after_attempts_and_without_hook() -> None:
    async def func() -> None:
        raise ValueError("x")

    async def sleep(_: float) -> None:
        return None

    with pytest.raises(ValueError, match="x"):
        await retry_async(func, attempts=2, base_delay=0, should_retry=lambda e: True, sleep=sleep)


async def test_non_retryable_raises_immediately() -> None:
    calls = []

    async def func() -> None:
        calls.append(1)
        raise KeyError("k")

    with pytest.raises(KeyError):
        await retry_async(func, attempts=5, base_delay=0, should_retry=lambda e: False)
    assert calls == [1]


async def test_attempts_validation() -> None:
    async def func() -> None:
        return None

    with pytest.raises(ValueError, match="attempts"):
        await retry_async(func, attempts=0, base_delay=0, should_retry=lambda e: True)
