"""
Shared HTTP plumbing: one retry policy, one SSL context, one "GET → text"
helper.

Replaces the five hand-rolled retry loops that used to live in
``ai_adapter``, ``footage_db``, ``github_uploader``, ``scraper`` and
``fighter_facts``.

    from http_client import retry_async, retry_sync, TransientHTTPError, get_text

    data = await retry_async(lambda: _post(...), attempts=3, label="Gemini")

Retry rules
-----------
* ``TransientHTTPError`` (raised by the caller for 5xx / 409 / 429-style
  statuses) and ``RETRYABLE_EXCEPTIONS`` (network / timeout) are retried.
* Anything else propagates immediately.
* ``should_retry(exc)`` can override the decision per call site.
* Back-off is exponential ``base ** attempt`` capped at ``cap`` seconds, with
  optional uniform ``jitter``.
"""
from __future__ import annotations

import asyncio
import logging
import random
import ssl
import time
from typing import Awaitable, Callable, Optional, TypeVar

import aiohttp
import certifi

logger = logging.getLogger(__name__)

T = TypeVar("T")

SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())

# HTTP statuses that are safe to retry for idempotent calls.
RETRYABLE_STATUSES: frozenset[int] = frozenset({409, 429, 500, 502, 503, 504})

RETRYABLE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    aiohttp.ClientConnectionError,
    aiohttp.ServerTimeoutError,
    asyncio.TimeoutError,
    ConnectionError,
    TimeoutError,
    OSError,
)


class TransientHTTPError(Exception):
    """A retryable HTTP failure (status in ``RETRYABLE_STATUSES`` or similar)."""

    def __init__(self, status: int, detail: str = "") -> None:
        super().__init__(f"HTTP {status}{(': ' + detail) if detail else ''}")
        self.status = status
        self.detail = detail


def backoff_delay(attempt: int, *, base: float = 2.0, cap: float = 30.0, jitter: float = 0.0) -> float:
    """Delay before the next try after ``attempt`` (1-based) failed."""
    delay = min(base ** attempt, cap)
    if jitter:
        delay += random.uniform(0, jitter)
    return delay


def _default_should_retry(exc: BaseException) -> bool:
    if isinstance(exc, TransientHTTPError):
        return True
    if isinstance(exc, aiohttp.ClientResponseError):
        return exc.status in RETRYABLE_STATUSES
    return isinstance(exc, RETRYABLE_EXCEPTIONS)


async def retry_async(
    op: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    should_retry: Callable[[BaseException], bool] = _default_should_retry,
    base: float = 2.0,
    cap: float = 30.0,
    jitter: float = 0.0,
    label: str = "",
) -> T:
    """Run ``await op()`` up to ``attempts`` times with exponential back-off."""
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return await op()
        except Exception as exc:  # noqa: BLE001 — filtered by should_retry
            last_exc = exc
            if attempt >= attempts or not should_retry(exc):
                raise
            delay = backoff_delay(attempt, base=base, cap=cap, jitter=jitter)
            logger.warning("%s: %s — retry %d/%d in %.1fs",
                           label or "HTTP", exc, attempt, attempts, delay)
            await asyncio.sleep(delay)
    raise last_exc  # type: ignore[misc]  # pragma: no cover — loop always returns/raises


def retry_sync(
    op: Callable[[], T],
    *,
    attempts: int = 3,
    should_retry: Callable[[BaseException], bool] = _default_should_retry,
    base: float = 2.0,
    cap: float = 30.0,
    jitter: float = 0.0,
    label: str = "",
) -> T:
    """Blocking twin of :func:`retry_async`."""
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return op()
        except Exception as exc:  # noqa: BLE001 — filtered by should_retry
            last_exc = exc
            if attempt >= attempts or not should_retry(exc):
                raise
            delay = backoff_delay(attempt, base=base, cap=cap, jitter=jitter)
            logger.warning("%s: %s — retry %d/%d in %.1fs",
                           label or "HTTP", exc, attempt, attempts, delay)
            time.sleep(delay)
    raise last_exc  # type: ignore[misc]  # pragma: no cover


async def get_text(
    session: aiohttp.ClientSession,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    timeout: float = 30,
    use_ssl_context: bool = True,
    quiet: bool = False,
) -> Optional[str]:
    """GET ``url`` and return the body as text, or ``None`` on any failure.

    Non-200 responses and exceptions are logged (at ``debug`` level when
    ``quiet`` is set — for probes where a 404 is expected).
    """
    try:
        async with session.get(
            url,
            params=params or None,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            ssl=SSL_CONTEXT if use_ssl_context else None,
        ) as resp:
            if resp.status == 200:
                return await resp.text()
            logger.log(logging.DEBUG if quiet else logging.WARNING,
                       "HTTP %s — %s", resp.status, url)
    except Exception as exc:  # noqa: BLE001
        logger.log(logging.DEBUG if quiet else logging.ERROR,
                   "Ошибка загрузки страницы [%s]: %s", url, exc)
    return None


def make_aiohttp_session(**kwargs) -> aiohttp.ClientSession:
    """``aiohttp.ClientSession`` with the certifi SSL context (needed on macOS)."""
    connector = aiohttp.TCPConnector(ssl=SSL_CONTEXT)
    return aiohttp.ClientSession(connector=connector, **kwargs)
