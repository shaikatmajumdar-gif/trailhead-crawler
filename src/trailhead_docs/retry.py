"""Tiny async retry helper with exponential backoff (sleep is injectable)."""

import asyncio
from collections.abc import Awaitable, Callable


async def retry_async[T](
    func: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    base_delay: float,
    should_retry: Callable[[Exception], bool],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_retry: Callable[[int, Exception], None] | None = None,
) -> T:
    """Run ``func`` up to ``attempts`` times, backing off ``base_delay * 2**n``."""
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    attempt = 1
    while True:
        try:
            return await func()
        except Exception as exc:
            if attempt >= attempts or not should_retry(exc):
                raise
            if on_retry:
                on_retry(attempt, exc)
            await sleep(base_delay * 2 ** (attempt - 1))
            attempt += 1
