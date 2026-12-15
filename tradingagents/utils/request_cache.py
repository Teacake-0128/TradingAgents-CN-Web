# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Deduplicate successful vendor requests within one analysis only."""

from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from .performance import cache_hit

_current_cache = ContextVar("tradingagents_request_cache", default=None)


@contextmanager
def request_cache_scope():
    token = _current_cache.set(({}, Lock()))
    try:
        yield
    finally:
        _current_cache.reset(token)


def cached_request(key, fetch):
    scoped = _current_cache.get()
    if scoped is None:
        return fetch()
    entries, lock = scoped
    with lock:
        future = entries.get(key)
        owner = future is None
        if owner:
            future = entries[key] = Future()
    if not owner:
        cache_hit("data")
        return future.result()
    try:
        result = fetch()
    except BaseException as exc:
        with lock:
            entries.pop(key, None)
        future.set_exception(exc)
        raise
    # Failures and empty responses must be retried, not cached as valid data.
    bad = result is None or (isinstance(result, str) and (
        not result.strip() or result.startswith(("NO_DATA_AVAILABLE", "OPTIONAL_DATA_UNAVAILABLE", "DATA_UNAVAILABLE", "<"))
    ))
    if bad:
        with lock:
            entries.pop(key, None)
    future.set_result(result)
    return result
