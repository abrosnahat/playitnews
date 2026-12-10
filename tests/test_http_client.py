import asyncio

import pytest

from http_client import TransientHTTPError, retry_async, retry_sync


def test_retry_sync_retries_transient_then_succeeds(monkeypatch):
    monkeypatch.setattr("http_client.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def op():
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientHTTPError(503)
        return "ok"

    assert retry_sync(op, attempts=5) == "ok"
    assert calls["n"] == 3


def test_retry_sync_does_not_retry_non_transient(monkeypatch):
    monkeypatch.setattr("http_client.time.sleep", lambda _s: None)
    calls = {"n": 0}

    def op():
        calls["n"] += 1
        raise ValueError("permanent")

    with pytest.raises(ValueError):
        retry_sync(op, attempts=5)
    assert calls["n"] == 1


def test_retry_sync_gives_up_after_attempts(monkeypatch):
    monkeypatch.setattr("http_client.time.sleep", lambda _s: None)
    with pytest.raises(TransientHTTPError):
        retry_sync(lambda: (_ for _ in ()).throw(TransientHTTPError(502)), attempts=2)


def test_retry_async_custom_should_retry(monkeypatch):
    async def _no_sleep(_s):
        return None

    monkeypatch.setattr("http_client.asyncio.sleep", _no_sleep)
    calls = {"n": 0}

    async def op():
        calls["n"] += 1
        if calls["n"] == 1:
            raise KeyError("flaky")
        return 42

    result = asyncio.run(retry_async(op, attempts=3, should_retry=lambda e: isinstance(e, KeyError)))
    assert result == 42
    assert calls["n"] == 2
