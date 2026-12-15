# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Low-overhead per-run timing; store names and timings, never request payloads."""
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import perf_counter

_current = ContextVar('tradingagents_metrics', default=None)


class RunMetrics:
    def __init__(self):
        self.lock = Lock()
        self.calls = defaultdict(lambda: {'calls': 0, 'seconds': 0.0, 'errors': 0})
        self.hits = defaultdict(int)

    def record(self, kind, name, seconds, error=False):
        with self.lock:
            item = self.calls[(kind, name)]
            item['calls'] += 1
            item['seconds'] += seconds
            item['errors'] += int(error)

    def snapshot(self):
        with self.lock:
            calls = [{'kind': kind, 'name': name, **values}
                     for (kind, name), values in self.calls.items()]
            return {'operations': sorted(calls, key=lambda item: item['seconds'], reverse=True),
                    'cache_hits': dict(self.hits)}


@contextmanager
def metric_scope(metrics):
    token = _current.set(metrics)
    try:
        yield
    finally:
        _current.reset(token)


def cache_hit(kind):
    metrics = _current.get()
    if metrics:
        with metrics.lock:
            metrics.hits[kind] += 1


@contextmanager
def timed_operation(kind, name):
    started = perf_counter()
    failed = False
    try:
        yield
    except BaseException:
        failed = True
        raise
    finally:
        metrics = _current.get()
        if metrics:
            metrics.record(kind, name, perf_counter() - started, failed)
