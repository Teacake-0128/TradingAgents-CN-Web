# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""LangGraph checkpoint support for resumable analysis runs.

Per-ticker SQLite databases so concurrent tickers don't contend.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from tradingagents.dataflows.utils import safe_ticker_component


def _db_path(data_dir: str | Path, ticker: str) -> Path:
    """Return the SQLite checkpoint DB path for a ticker."""
    # Reject ticker values that would escape the checkpoints directory.
    safe = safe_ticker_component(ticker).upper()
    p = Path(data_dir) / "checkpoints"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{safe}.db"


def thread_id(ticker: str, date: str, signature: str = "") -> str:
    """Deterministic thread ID for a ticker+date pair.

    ``signature`` folds in graph-shape-affecting run choices so a resume under a
    different graph can't reuse this checkpoint (#1089); omitting it keeps the
    legacy ID.
    """
    base = f"{ticker.upper()}:{date}"
    if signature:
        base = f"{base}:{signature}"
    return hashlib.sha256(base.encode()).hexdigest()[:16]


@contextmanager
def get_checkpointer(data_dir: str | Path, ticker: str) -> Generator[SqliteSaver, None, None]:
    """Context manager yielding a SqliteSaver backed by a per-ticker DB."""
    db = _db_path(data_dir, ticker)
    conn = sqlite3.connect(str(db), check_same_thread=False, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        saver = SqliteSaver(conn)
        saver.setup()
        yield saver
    finally:
        conn.close()


def has_checkpoint(data_dir: str | Path, ticker: str, date: str, signature: str = "") -> bool:
    """Check whether a resumable checkpoint exists for ticker+date."""
    return checkpoint_step(data_dir, ticker, date, signature) is not None


def checkpoint_step(data_dir: str | Path, ticker: str, date: str, signature: str = "") -> int | None:
    """Return the step number of the latest checkpoint, or None if none exists."""
    db = _db_path(data_dir, ticker)
    if not db.exists():
        return None
    tid = thread_id(ticker, date, signature)
    with get_checkpointer(data_dir, ticker) as saver:
        config = {"configurable": {"thread_id": tid}}
        cp = saver.get_tuple(config)
        if cp is None:
            return None
        return cp.metadata.get("step")


def load_checkpoint_state(
    data_dir: str | Path,
    ticker: str,
    date: str,
    signature: str = "",
) -> dict | None:
    """Return the channel values (agent state) of the latest checkpoint.

    Used by the web console to pre-fill already-completed analyst reports
    when resuming, so the UI shows completed statuses instead of leaving
    every agent stuck on "pending" (the resumed stream only emits chunks
    for nodes after the checkpoint — earlier reports never re-arrive).
    """
    db = _db_path(data_dir, ticker)
    if not db.exists():
        return None
    tid = thread_id(ticker, date, signature)
    with get_checkpointer(data_dir, ticker) as saver:
        config = {"configurable": {"thread_id": tid}}
        cp = saver.get_tuple(config)
        if cp is None:
            return None
        # SqliteSaver CheckpointTuple: checkpoint holds channel values under
        # "channel_values"; values may be a lazy mapping in newer langgraph.
        checkpoint = getattr(cp, "checkpoint", None) or {}
        channel_values = checkpoint.get("channel_values") or {}
        if not channel_values:
            values = getattr(cp, "values", None)
            if values is not None:
                channel_values = dict(values)
        return channel_values or None


def clear_all_checkpoints(data_dir: str | Path) -> int:
    """Remove all checkpoint DBs. Returns number of files deleted."""
    cp_dir = Path(data_dir) / "checkpoints"
    if not cp_dir.exists():
        return 0
    dbs = list(cp_dir.glob("*.db"))
    for db in dbs:
        db.unlink()
    return len(dbs)


def clear_checkpoint(data_dir: str | Path, ticker: str, date: str, signature: str = "") -> None:
    """Remove checkpoint for a specific ticker+date by deleting the thread's rows."""
    db = _db_path(data_dir, ticker)
    if not db.exists():
        return
    tid = thread_id(ticker, date, signature)
    conn = sqlite3.connect(str(db))
    try:
        for table in ("writes", "checkpoints"):
            conn.execute(f"DELETE FROM {table} WHERE thread_id = ?", (tid,))
        conn.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()


def load_checkpoint_by_thread(data_dir, ticker, tid):
    with get_checkpointer(data_dir, ticker) as saver:
        cp = saver.get_tuple({"configurable": {"thread_id": tid}})
        return dict(cp.checkpoint.get("channel_values", {})) if cp else None


def discover_unfinished_checkpoints(data_dir):
    """Read orphaned pre-upgrade checkpoints without assuming old model settings."""
    records = []
    folder = Path(data_dir) / "checkpoints"
    if not folder.exists():
        return records
    for db in folder.glob("*.db"):
        try:
            with sqlite3.connect(str(db), timeout=10) as conn:
                tids = conn.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints WHERE checkpoint_ns=''"
                ).fetchall()
                saver = SqliteSaver(conn)
                for (tid,) in tids:
                    cp = saver.get_tuple({"configurable": {"thread_id": tid}})
                    values = cp.checkpoint.get("channel_values", {})
                    ticker = values.get("company_of_interest")
                    date = values.get("trade_date")
                    if not ticker or not date or values.get("final_trade_decision"):
                        continue
                    completed = [key for key, value in values.items()
                                 if key.endswith("_report") and isinstance(value, str) and value]
                    records.append({
                        "run_id": "legacy_" + tid, "legacy": True,
                        "source_thread_id": tid, "source_ticker": db.stem,
                        "completed_reports": completed,
                        "config": {"ticker": ticker, "analysis_date": date,
                                   "checkpoint_enabled": True},
                    })
        except sqlite3.DatabaseError:
            continue
    return records
