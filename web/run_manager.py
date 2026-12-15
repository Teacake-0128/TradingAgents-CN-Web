# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Durable run metadata and browser-independent local analysis workers."""
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
from threading import Condition, Event, RLock, Thread
import uuid
import os
import tempfile
import sqlite3

TERMINAL = {'completed', 'paused', 'failed', 'interrupted'}
RUN_ID = re.compile(r'(?:[a-f0-9]{32}|legacy_[a-f0-9]{16})\Z')
PUBLIC_KEYS = {
    'ticker', 'analysis_date', 'analysts', 'llm_provider', 'quick_model', 'deep_model',
    'research_depth', 'output_language', 'checkpoint_enabled', 'parallel_analysts',
    'analyst_workers',
}

EXECUTION_KEYS = {
    'llm_provider', 'backend_url', 'quick_think_llm', 'deep_think_llm', 'output_language',
    'temperature', 'google_thinking_level', 'openai_reasoning_effort', 'anthropic_effort',
    'prefetch_fundamentals', 'parallel_analysts', 'analyst_workers',
    'data_vendors', 'tool_vendors', 'a_share_sources', 'a_share_timeout_seconds', 'ths_enrichment_enabled', 'max_debate_rounds', 'max_risk_discuss_rounds',
    'max_recur_limit', 'news_article_limit', 'global_news_article_limit',
    'global_news_lookback_days', 'global_news_queries', 'llm_timeout_seconds',
    'llm_max_retries', 'request_budget_seconds', 'checkpoint_enabled',
}


def now():
    return datetime.now(timezone.utc).isoformat()


class RunStore:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / 'runs'
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()

    def path(self, run_id):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValueError('无效的任务编号')
        return self.root / f'{run_id}.json'

    def load(self, run_id):
        try:
            return json.loads(self.path(run_id).read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None

    def save(self, record):
        target = self.path(record['run_id'])
        with tempfile.NamedTemporaryFile(mode='w', dir=self.root, encoding='utf-8', delete=False) as handle:
            temporary = handle.name
            json.dump(record, handle, ensure_ascii=False)
        try:
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return record

    def update(self, run_id, **fields):
        with self.lock:
            record = self.load(run_id)
            if record is None:
                raise KeyError(run_id)
            record.update(fields, updated_at=now())
            return self.save(record)

    def create(self, config, run_id=None, **extra):
        run_id = run_id or uuid.uuid4().hex
        return self.save({
            'run_id': run_id, 'config': {key: value for key, value in config.items() if key in PUBLIC_KEYS},
            'status': 'interrupted', 'created_at': now(), 'updated_at': now(), **extra,
        })

    def list(self):
        result = []
        for path in self.root.glob('*.json'):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                if RUN_ID.fullmatch(record.get('run_id', '')):
                    result.append(record)
            except (ValueError, OSError):
                continue
        return sorted(result, key=lambda record: record.get('updated_at', ''), reverse=True)

    @contextmanager
    def lease(self, run_id):
        path = self.path(run_id).with_suffix('.lock')
        with path.open('a') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('这个分析正在运行，请连接现有任务。') from exc
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


class RunManager:
    def __init__(self, data_dir):
        self.store = RunStore(data_dir)
        self.data_dir = Path(data_dir)
        self.condition = Condition(RLock())
        self.workers = {}
        self.events = {}
        self.stop_events = {}
        self.closed = set()
        self.sequences = {}
        # A running label with no worker in this process represents a restart.
        for record in self.store.list():
            if record['status'] in {'running', 'pausing'}:
                try:
                    with self.store.lease(record['run_id']):
                        self.store.update(record['run_id'], status='interrupted')
                except RuntimeError:
                    pass  # Another server process still owns the worker.

    def create(self, config):
        public = {key: value for key, value in config.items() if key in PUBLIC_KEYS}
        with self.condition:
            for record in self.store.list():
                if record['status'] != 'completed' and record.get('config') == public:
                    return record
            return self.store.create(public)

    def discard(self, run_id):
        """Remove only the selected run's state, including imported legacy threads."""
        from tradingagents.graph.checkpointer import _db_path
        with self.condition, self.store.lease(run_id), self.store.lock:
            record = self.store.load(run_id)
            if not record:
                raise KeyError(run_id)
            if record['status'] not in {'paused', 'interrupted', 'failed'}:
                raise RuntimeError('只能删除已暂停或中断的研究。')
            ticker = record['config']['ticker']
            def threads(r):
                return {tid for tid in (r.get('checkpoint_thread_id'), r.get('source_thread_id')) if tid}
            owned = threads(record)
            for other in self.store.list():
                if other['run_id'] == run_id or other['status'] == 'completed':
                    continue
                if owned & threads(other) or (other['config']['ticker'].upper() == ticker.upper()
                        and other['status'] in ('running', 'pausing')):
                    raise RuntimeError('其他研究正在使用该标的或断点，请稍后重试。')
            targets = {}
            for symbol, tid in [(ticker, record.get('checkpoint_thread_id')),
                                (record.get('source_ticker') or ticker, record.get('source_thread_id'))]:
                if tid:
                    targets.setdefault(_db_path(self.data_dir, symbol), set()).add(tid)
            for db, tids in targets.items():
                if not db.exists():
                    continue
                conn = sqlite3.connect(str(db), timeout=2)
                try:
                    with conn:
                        for table in ('writes', 'checkpoints'):
                            conn.executemany(f'DELETE FROM {table} WHERE thread_id = ?', [(tid,) for tid in tids])
                finally:
                    conn.close()
            self.store.path(run_id).unlink()
            for cache in (self.events, self.stop_events, self.workers, self.sequences):
                cache.pop(run_id, None)
            self.closed.discard(run_id)
            self.condition.notify_all()

    def discover_legacy(self):
        with self.condition:
            self._discover_legacy()

    def _discover_legacy(self):
        from tradingagents.graph.checkpointer import discover_unfinished_checkpoints
        existing = self.store.list()
        owned = {record.get('checkpoint_thread_id') for record in existing}
        for entry in discover_unfinished_checkpoints(self.data_dir):
            run_id = entry.pop('run_id')
            config = entry.pop('config')
            if self.store.load(run_id) is None and entry['source_thread_id'] not in owned:
                self.store.create(config, run_id=run_id, **entry)

    def emit(self, run_id, name, data):
        with self.condition:
            sequence = self.sequences.get(run_id, 0) + 1
            self.sequences[run_id] = sequence
            payload = f'id: {sequence}\nevent: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
            self.events.setdefault(run_id, deque(maxlen=10000)).append((sequence, payload))
            if name == 'done':
                self.closed.add(run_id)
            self.condition.notify_all()

    def start(self, run_id, target, prepare=None):
        """Acquire ownership before changing metadata or returning an SSE response."""
        with self.condition:
            current = self.store.load(run_id)
            if not current or current['status'] == 'completed':
                raise RuntimeError('研究已删除或已完成，请刷新列表。')
            previous = self.workers.get(run_id)
            if previous and previous.is_alive():
                if run_id not in self.closed:
                    return False
                raise RuntimeError('任务正在完成存档，请稍后继续。')
            lease = self.store.lease(run_id)
            lease.__enter__()  # A competing owner raises synchronously; never mutate its run.
            try:
                if prepare:
                    prepare()
                self.store.update(run_id, status='running', error=None)
                self.events[run_id] = deque(maxlen=10000)
                # Keep cursors monotonic across pause/resume in this manager lifecycle.
                self.closed.discard(run_id)
                event = self.stop_events[run_id] = Event()
                def worker():
                    try:
                        self.emit(run_id, 'run', {'run_id': run_id, 'status': 'running'})
                        target(event)
                    except Exception as exc:
                        self.store.update(run_id, status='failed', error=str(exc))
                        self.emit(run_id, 'error', {'message': str(exc), 'run_id': run_id})
                        self.emit(run_id, 'done', {})
                    finally:
                        lease.__exit__(None, None, None)
                thread = Thread(target=worker, daemon=True, name=f'analysis-{run_id[:8]}')
                self.workers[run_id] = thread
                thread.start()
            except BaseException:
                lease.__exit__(None, None, None)
                raise
            return True

    def pause(self, run_id):
        with self.condition:
            record = self.store.load(run_id)
            if record is None:
                raise KeyError(run_id)
            worker = self.workers.get(run_id)
            if worker is not None and worker.is_alive() and run_id not in self.closed:
                self.stop_events[run_id].set()
                return self.store.update(run_id, status='pausing')
            if record['status'] in {'running', 'pausing'}:
                raise RuntimeError('任务由另一服务进程运行，无法在此暂停。')
            return record

    def stream(self, run_id, after=0):
        while True:
            with self.condition:
                available = [(seq, payload) for seq, payload in self.events.get(run_id, ()) if seq > after]
                closed = run_id in self.closed
                if not available and not closed:
                    self.condition.wait(timeout=15)
                    available = [(seq, payload) for seq, payload in self.events.get(run_id, ()) if seq > after]
                    closed = run_id in self.closed
            for sequence, payload in available:
                after = sequence
                yield payload
            if closed:
                return
            if not available:
                record = self.store.load(run_id)
                if not record or (record['status'] in TERMINAL and run_id not in self.workers):
                    yield 'event: done\ndata: {}\n\n'
                    return
                yield 'event: ping\ndata: {}\n\n'

    def public_record(self, record):
        return {key: record.get(key) for key in (
            'run_id', 'config', 'status', 'created_at', 'updated_at', 'error',
            'legacy', 'completed_reports', 'performance',
        )}
