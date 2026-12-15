# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""TradingAgents — Multi-Agent LLM Financial Trading Framework.

This module provides the programmatic entry point for the TradingAgents pipeline.
For the full interactive CLI experience, use ``python -m cli.main`` or the
``tradingagents`` console command.
"""

import argparse
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph

logger = logging.getLogger(__name__)


def build_config(**overrides) -> dict:
    """Merge CLI overrides into the default configuration."""
    cfg = DEFAULT_CONFIG.copy()
    for key, value in overrides.items():
        if value is not None:
            cfg[key] = value
    return cfg


def run_analysis(
    ticker: str,
    trade_date: str,
    *,
    config: dict | None = None,
    selected_analysts: tuple[str, ...] = ("market", "social", "news", "fundamentals"),
    debug: bool = False,
) -> tuple[dict, str]:
    """Run the full TradingAgents pipeline for a single ticker on a given date.

    Args:
        ticker: The stock/crypto ticker symbol (e.g. ``"NVDA"``, ``"BTC-USD"``).
        trade_date: Analysis date in ``YYYY-MM-DD`` format.
        config: Optional configuration dict. Falls back to ``DEFAULT_CONFIG``.
        selected_analysts: Which analyst types to include.
        debug: Stream intermediate node output when ``True``.

    Returns:
        A ``(final_state, decision_signal)`` tuple.  The state dict contains
        every section's report and can be passed to :func:`save_reports`.
    """
    cfg = config or DEFAULT_CONFIG
    graph = TradingAgentsGraph(
        selected_analysts=list(selected_analysts),
        debug=debug,
        config=cfg,
    )

    final_state, decision = graph.propagate(ticker, trade_date)
    return final_state, decision


def run_and_save(
    ticker: str,
    trade_date: str,
    *,
    config: dict | None = None,
    selected_analysts: tuple[str, ...] = ("market", "social", "news", "fundamentals"),
    save_path: str | Path | None = None,
    debug: bool = False,
) -> tuple[dict, str, Path]:
    """Run analysis and persist the markdown report tree.

    Returns a ``(final_state, decision_signal, report_path)`` tuple.
    """
    cfg = config or DEFAULT_CONFIG
    graph = TradingAgentsGraph(
        selected_analysts=list(selected_analysts),
        debug=debug,
        config=cfg,
    )

    final_state, decision = graph.propagate(ticker, trade_date)
    report_path = graph.save_reports(final_state, ticker, save_path=save_path)
    return final_state, decision, report_path


def main(argv: list[str] | None = None):
    """Thin CLI wrapper for headless / cron usage.

    Usage::

        python main.py NVDA 2024-05-10
        python main.py NVDA 2024-05-10 --analysts market,fundamentals
        python main.py AAPL 2025-01-15 --debug --save-reports

    Set ``TRADINGAGENTS_LLM_PROVIDER`` and related env vars to configure the
    LLM without editing code (see ``.env.example``).
    """
    parser = argparse.ArgumentParser(
        description="TradingAgents — programmatic analysis entry point",
    )
    parser.add_argument("ticker", help="Ticker symbol to analyze")
    parser.add_argument("trade_date", help="Analysis date (YYYY-MM-DD)")
    parser.add_argument(
        "--analysts",
        default="market,social,news,fundamentals",
        help="Comma-separated analyst types (market,social,news,fundamentals)",
    )
    parser.add_argument(
        "--save-reports",
        action="store_true",
        help="Write the markdown report tree to disk",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Stream per-node output during graph execution",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable DEBUG-level logging",
    )

    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    selected = tuple(a.strip() for a in args.analysts.split(","))
    cfg = DEFAULT_CONFIG.copy()

    try:
        if args.save_reports:
            final_state, decision, report_path = run_and_save(
                args.ticker,
                args.trade_date,
                config=cfg,
                selected_analysts=selected,
                debug=args.debug,
            )
            print(f"Decision: {decision}")
            print(f"Reports saved to: {report_path}")
        else:
            final_state, decision = run_analysis(
                args.ticker,
                args.trade_date,
                config=cfg,
                selected_analysts=selected,
                debug=args.debug,
            )
            print(f"Decision: {decision}")
    except Exception:
        logger.exception("Analysis failed for %s on %s", args.ticker, args.trade_date)
        sys.exit(1)


if __name__ == "__main__":
    main()
