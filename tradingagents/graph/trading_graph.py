# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
# TradingAgents/graph/trading_graph.py

import json
import logging
import os
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yfinance as yf
from langgraph.prebuilt import ToolNode
from tradingagents.agents.utils.valuation_math import valuation_math

# Import the abstract tool methods from agent_utils
from tradingagents.agents.utils.agent_utils import (
    build_instrument_context,
    get_balance_sheet,
    get_cashflow,
    get_fundamentals,
    get_global_news,
    get_income_statement,
    get_indicators,
    get_insider_transactions,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
    get_stock_data,
    get_verified_market_snapshot,
    resolve_instrument_identity,
)
from tradingagents.agents.utils.ths_tools import (
    get_ths_kline,
    get_ths_wencai,
    get_ths_market_pulse,
    get_ths_news,
    get_ths_financial_summary,
)
try:
    from tradingagents.agents.utils.surf_tools import (
        surf_company_scan,
        surf_fetch_page,
        surf_news,
        surf_stock_price,
    )
    _SURF_TOOL_NODES = [
        surf_company_scan,
        surf_fetch_page,
        surf_news,
        surf_stock_price,
    ]
except ImportError:  # pragma: no cover - surf tools are optional
    _SURF_TOOL_NODES = []
from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.dataflows.config import config_scope, set_config
from tradingagents.utils.request_cache import request_cache_scope
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.llm_clients import create_llm_client
from tradingagents.reporting import write_report_tree

from .checkpointer import checkpoint_step, clear_checkpoint, get_checkpointer, thread_id
from .conditional_logic import ConditionalLogic
from .control import control_scope
from tradingagents.utils.performance import RunMetrics, metric_scope, timed_operation
from .propagation import Propagator
from .reflection import Reflector
from .setup import GraphSetup
from .signal_processing import SignalProcessor

logger = logging.getLogger(__name__)


def _coerce_max_retries(value):
    """Validate an ``llm_max_retries`` value to a non-negative int.

    Accepts an int or a numeric string (env vars arrive as strings). Rejects
    booleans and negatives loudly so a misconfiguration fails at startup rather
    than silently disabling retries.
    """
    if isinstance(value, bool):
        raise ValueError(f"llm_max_retries must be an integer, not a boolean: {value!r}")
    try:
        n = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"llm_max_retries must be an integer, got {value!r}") from exc
    if n < 0:
        raise ValueError(f"llm_max_retries must be >= 0, got {n}")
    return n


class TradingAgentsGraph:
    """Main class that orchestrates the trading agents framework."""

    def __init__(
        self,
        selected_analysts=("market", "social", "news", "fundamentals"),
        debug=False,
        config: dict[str, Any] = None,
        callbacks: list | None = None,
    ):
        """Initialize the trading agents graph and components.

        Args:
            selected_analysts: List of analyst types to include
            debug: Whether to run in debug mode
            config: Configuration dictionary. If None, uses default config
            callbacks: Optional list of callback handlers (e.g., for tracking LLM/tool stats)
        """
        self.debug = debug
        self.config = deepcopy(config or DEFAULT_CONFIG)
        self.callbacks = callbacks or []
        self.metrics = RunMetrics()

        # Update the interface's config
        set_config(self.config)

        # Create necessary directories
        os.makedirs(self.config["data_cache_dir"], exist_ok=True)
        os.makedirs(self.config["results_dir"], exist_ok=True)

        # Initialize LLMs with provider-specific thinking configuration
        llm_kwargs = self._get_provider_kwargs()

        # Add callbacks to kwargs if provided (passed to LLM constructor)
        if self.callbacks:
            llm_kwargs["callbacks"] = self.callbacks

        deep_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["deep_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )
        quick_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["quick_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )

        self.deep_thinking_llm = deep_client.get_llm()
        self.quick_thinking_llm = quick_client.get_llm()

        self.memory_log = TradingMemoryLog(self.config)

        # Create tool nodes
        self.tool_nodes = self._create_tool_nodes()

        # Initialize components
        self.conditional_logic = ConditionalLogic(
            max_debate_rounds=self.config["max_debate_rounds"],
            max_risk_discuss_rounds=self.config["max_risk_discuss_rounds"],
        )
        self.graph_setup = GraphSetup(
            self.quick_thinking_llm,
            self.deep_thinking_llm,
            self.tool_nodes,
            self.conditional_logic,
        )

        self.propagator = Propagator(
            max_recur_limit=self.config.get("max_recur_limit", 100),
        )
        self.reflector = Reflector(self.quick_thinking_llm)
        self.signal_processor = SignalProcessor(self.quick_thinking_llm)

        # State tracking
        self.curr_state = None
        self.ticker = None
        self.log_states_dict = {}  # date to full state dict

        # Graph-shape-affecting run choices, kept for the checkpoint signature.
        self.selected_analysts = tuple(selected_analysts)

        # Set up the graph: keep the workflow for recompilation with a checkpointer.
        with config_scope(self.config):
            self.workflow = self.graph_setup.setup_graph(
                self.selected_analysts,
                parallel_analysts=self.config.get("parallel_analysts", False),
                analyst_workers=self.config.get("analyst_workers", 2),
                prefetch_fundamentals=self.config.get("prefetch_fundamentals", True),
            )
        self.graph = self.workflow.compile()
        self._checkpointer_ctx = None

    @contextmanager
    def checkpoint_scope(self, initial_state, kwargs):
        owned = False
        if (self.config.get("checkpoint_enabled") and initial_state
                and not getattr(self.graph, "checkpointer", None)):
            original_config = kwargs.get("config", {})
            args = self.prepare_stream(
                initial_state["company_of_interest"], initial_state["trade_date"],
                asset_type=initial_state.get("asset_type", "stock"),
                callbacks=original_config.get("callbacks"),
            )
            combined = {**args["config"], **original_config}
            combined["configurable"] = {
                **args["config"].get("configurable", {}),
                **original_config.get("configurable", {}),
            }
            kwargs = {**kwargs, "config": combined}
            owned = True
        try:
            yield kwargs
        finally:
            if owned:
                self.close_stream()

    def _resume_input(self, initial_state, config):
        if getattr(self.graph, "checkpointer", None) and config:
            snapshot = self.graph.get_state(config)
            if snapshot.next:
                return None
        return initial_state

    def _remember_market_context(self, state):
        if state:
            self._analysis_ticker = state.get("company_of_interest", "")
            self._analysis_date = state.get("trade_date", "")

    def _data_config(self):
        return {**self.config,
                "analysis_ticker": getattr(self, "_analysis_ticker", ""),
                "analysis_date": getattr(self, "_analysis_date", "")}

    def stream(self, initial_state, **kwargs):
        """Persist by default; merge private progress into the public UI stream."""
        self._remember_market_context(initial_state)
        with self.checkpoint_scope(initial_state, kwargs) as options:
            initial_state = self._resume_input(initial_state, options.get("config"))
            with config_scope(self._data_config()), request_cache_scope(), control_scope(getattr(self, "stop_event", None)), metric_scope(getattr(self, "metrics", None)):
                if getattr(self.graph, "checkpointer", None):
                    options.setdefault("durability", "sync")
                if options.get("stream_mode", "values") != "values":
                    yield from self.graph.stream(initial_state, **options)
                    return
                current = {}
                options = {**options, "stream_mode": ["values", "custom"]}
                for mode, update in self.graph.stream(initial_state, **options):
                    if mode == "values":
                        current = update
                        yield current
                    elif mode == "custom" and "_analyst_key" in update:
                        current = {**current, **{
                            key: value for key, value in update.items()
                            if key not in {"_analyst_key", "messages", "analyst_wall_times"}
                        }}
                        if "analyst_wall_times" in update:
                            current["analyst_wall_times"] = {
                                **current.get("analyst_wall_times", {}),
                                **update["analyst_wall_times"],
                            }
                        yield {**current, "messages": update.get("messages", [])}

    def invoke(self, initial_state, **kwargs):
        self._remember_market_context(initial_state)
        with self.checkpoint_scope(initial_state, kwargs) as options:
            initial_state = self._resume_input(initial_state, options.get("config"))
            with config_scope(self._data_config()), request_cache_scope(), control_scope(getattr(self, "stop_event", None)), metric_scope(getattr(self, "metrics", None)):
                if getattr(self.graph, "checkpointer", None):
                    options.setdefault("durability", "sync")
                return self.graph.invoke(initial_state, **options)

    def _get_provider_kwargs(self) -> dict[str, Any]:
        """Get provider-specific kwargs for LLM client creation."""
        kwargs = {}
        provider = self.config.get("llm_provider", "").lower()

        if provider == "google":
            thinking_level = self.config.get("google_thinking_level")
            if thinking_level:
                kwargs["thinking_level"] = thinking_level

        elif provider in {"openai", "chatgpt"}:
            reasoning_effort = self.config.get("openai_reasoning_effort")
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort

        elif provider == "anthropic":
            effort = self.config.get("anthropic_effort")
            if effort:
                kwargs["effort"] = effort

        timeout = self.config.get("llm_timeout_seconds")
        if timeout is not None and provider != "bedrock":
            timeout = float(timeout)
            if timeout <= 0:
                raise ValueError("llm_timeout_seconds must be positive")
            kwargs["timeout"] = timeout

        # Sampling temperature is cross-provider: forward it whenever set.
        # float() here so a value coming from a TRADINGAGENTS_TEMPERATURE env
        # string ("0.2") works the same as a programmatic float.
        temperature = self.config.get("temperature")
        if temperature is not None and temperature != "":
            kwargs["temperature"] = float(temperature)

        # SDK retry budget is cross-provider. Forward it only when explicitly set
        # so each provider keeps its own default (usually 2) otherwise (#1091).
        max_retries = self.config.get("llm_max_retries")
        if max_retries is not None and max_retries != "":
            kwargs["max_retries"] = _coerce_max_retries(max_retries)

        return kwargs

    def _create_tool_nodes(self) -> dict[str, ToolNode]:
        """Create tool nodes for different data sources using abstract methods."""
        return {
            "market": ToolNode(
                [
                    # Core stock data tools
                    get_stock_data,
                    # Technical indicators
                    get_indicators,
                    # Deterministic verification snapshot (bound to the analyst
                    # LLM and required by its prompt; must be executable here or
                    # the call fails and the model reports it "unavailable").
                    get_verified_market_snapshot,
                ]
            ),
            "social": ToolNode(
                [
                    # News tools for social media analysis
                    get_news,
                ]
            ),
            "news": ToolNode(
                [
                    # News and insider information
                    get_news,
                    get_global_news,
                    get_insider_transactions,
                    get_macro_indicators,
                    get_prediction_markets,
                    # A-share 同花顺 tools (noop for non-A-share tickers)
                    get_ths_kline,
                    get_ths_wencai,
                    get_ths_market_pulse,
                    get_ths_news,
                    get_ths_financial_summary,
                ]
                # Surf web tools: fallback news search for A-shares (yfinance
                # returns no ticker news for .SZ/.SS) + due-diligence scan.
                + _SURF_TOOL_NODES
            ),
            "fundamentals": ToolNode(
                [
                    # Fundamental analysis tools
                    get_fundamentals,
                    get_balance_sheet,
                    get_cashflow,
                    get_income_statement,
                ]
            ),
            # ── Enhanced deep-research tool nodes (opt-in analysts) ──
            "compliance": ToolNode(
                [
                    get_news,
                    get_global_news,
                    get_insider_transactions,
                ]
                + _SURF_TOOL_NODES
            ),
            "modeler": ToolNode(
                [
                    get_fundamentals,
                    get_income_statement,
                    get_balance_sheet,
                    get_cashflow,
                ]
            ),
            "valuation": ToolNode(
                [
                    get_cashflow, get_income_statement, get_balance_sheet, valuation_math,
                    get_stock_data,
                    get_indicators,
                    get_fundamentals,
                ]
            ),
            "competitive": ToolNode(
                [
                    get_news,
                    get_global_news,
                ]
                + _SURF_TOOL_NODES
            ),
            "catalyst": ToolNode(
                [
                    get_news,
                    get_global_news,
                ]
                + _SURF_TOOL_NODES
            ),
        }

    def _resolve_benchmark(self, ticker: str) -> str:
        """Pick the benchmark ticker for alpha calculation against ``ticker``.

        ``config["benchmark_ticker"]`` overrides everything when set; otherwise
        the suffix map matches the ticker's exchange suffix (e.g. ``.T`` for
        Tokyo). US-listed tickers without a dotted suffix fall through to the
        empty-suffix entry (SPY by default). Unrecognised suffixes (including
        US tickers with dots like ``BRK.B``) also fall back to the empty-suffix
        entry, which is the right default because the alpha calculation works
        in USD.
        """
        explicit = self.config.get("benchmark_ticker")
        if explicit:
            return explicit
        benchmark_map = self.config.get("benchmark_map", {})
        from tradingagents.dataflows.symbol_utils import normalize_symbol
        ticker_upper = normalize_symbol(ticker).upper()
        for suffix, benchmark in benchmark_map.items():
            if suffix and ticker_upper.endswith(suffix.upper()):
                return benchmark
        if ticker_upper.endswith(".BJ"):
            return benchmark_map.get(".BJ", benchmark_map.get(".SS", "000001.SS"))
        return benchmark_map.get("", "SPY")

    def _fetch_returns(
        self, ticker: str, trade_date: str, holding_days: int = 5,
        benchmark: str = "SPY",
    ) -> tuple[float | None, float | None, int | None]:
        """Fetch raw and alpha return for ticker over holding_days from trade_date.

        ``benchmark`` is the index used as the alpha baseline (resolved by the
        caller via ``_resolve_benchmark``). Returns ``(raw_return, alpha_return,
        actual_holding_days)`` or ``(None, None, None)`` if price data is
        unavailable (too recent, delisted, or network error).
        """
        from tradingagents.dataflows.symbol_utils import normalize_symbol

        try:
            start = datetime.strptime(trade_date, "%Y-%m-%d")
            end = start + timedelta(days=max(30,holding_days * 4))  # buffer for weekends/holidays
            end_str = end.strftime("%Y-%m-%d")

            # Normalize so the realized-return lookup hits the same instrument
            # the analysis priced (e.g. XAUUSD -> GC=F) (#984). The benchmark is
            # already a canonical Yahoo symbol from ``_resolve_benchmark``.
            stock = yf.Ticker(normalize_symbol(ticker)).history(start=trade_date, end=end_str)
            bench = yf.Ticker(benchmark).history(start=trade_date, end=end_str)

            import pandas as pd
            import math
            if holding_days < 1 or not isinstance(stock.index, pd.DatetimeIndex) or not isinstance(bench.index, pd.DatetimeIndex):
                return None, None, None
            def dated(frame):
                values = pd.to_numeric(frame["Close"], errors="coerce")
                dates = frame.index.tz_localize(None).normalize() if frame.index.tz is not None else frame.index.normalize()
                series = pd.Series(values.to_numpy(), index=dates)
                return series[~series.index.duplicated(keep="last")].sort_index()
            aligned = pd.concat([dated(stock).rename("stock"),dated(bench).rename("benchmark")],axis=1,join="inner").dropna()
            aligned = aligned[(aligned.index >= pd.Timestamp(trade_date)) & (aligned.index <= pd.Timestamp.now(tz="Asia/Shanghai").tz_localize(None).normalize())]
            if len(aligned) < holding_days + 1:
                return None, None, None
            values = aligned.iloc[[0,holding_days]]
            if not values.map(lambda value: math.isfinite(value) and value > 0).all().all():
                return None, None, None
            raw = float(values.iloc[1]["stock"] / values.iloc[0]["stock"] - 1)
            excess = float(raw - (values.iloc[1]["benchmark"] / values.iloc[0]["benchmark"] - 1))
            return raw, excess, holding_days
        except Exception as e:
            logger.warning(
                "Could not resolve outcome for %s on %s vs %s (will retry next run): %s",
                ticker, trade_date, benchmark, e,
            )
            return None, None, None

    def _resolve_pending_entries(self, ticker: str) -> None:
        """Resolve pending log entries for ticker at the start of a new run.

        Fetches returns for each same-ticker pending entry, generates reflections,
        then writes all updates in a single atomic batch write to avoid redundant I/O.
        Skips entries whose price data is not yet available (too recent or delisted).

        Trade-off: only same-ticker entries are resolved per run.  Entries for
        other tickers accumulate until that ticker is run again.
        """
        pending = [e for e in self.memory_log.get_pending_entries() if e["ticker"] == ticker]
        if not pending:
            return

        config = getattr(self, "config", {})
        limit = config.get("reflection_batch_limit", 3) if isinstance(config, dict) else 3
        pending = pending[:max(0, int(limit))]
        benchmark = self._resolve_benchmark(ticker)
        updates = []
        for entry in pending:
            raw, alpha, days = self._fetch_returns(
                ticker, entry["date"], benchmark=benchmark,
            )
            if raw is None:
                continue  # price not available yet — try again next run
            reflection = self.reflector.reflect_on_final_decision(
                final_decision=entry.get("decision", ""),
                raw_return=raw,
                alpha_return=alpha,
                benchmark_name=benchmark,
            )
            updates.append({
                "ticker": ticker,
                "trade_date": entry["date"],
                "raw_return": raw,
                "alpha_return": alpha,
                "holding_days": days,
                "reflection": reflection,
            })

        if updates:
            self.memory_log.batch_update_with_outcomes(updates)

    def schedule_reflection(self, ticker):
        # One background refresh per memory file; bounded work, no delay to UI.
        from threading import Thread
        from tradingagents.agents.utils.memory import schedule_memory_refresh
        if not hasattr(self, "reflector") or not hasattr(self, "memory_log"):
            return
        def refresh():
            try:
                with config_scope(self.config), metric_scope(getattr(self, "metrics", None)):
                    self._resolve_pending_entries(ticker)
            except Exception as exc:
                logger.warning("Deferred reflection postponed: %s", exc)
        schedule_memory_refresh(self.memory_log, refresh)

    def resolve_instrument_context(self, ticker: str, asset_type: str = "stock") -> str:
        """Resolve ticker identity once and return the full instrument context.

        Deterministic yfinance lookup (cached, fail-open) injected into a
        context string so every agent anchors to the real company instead of
        hallucinating one from the price chart (#814). Both the propagate()
        path and the CLI call this so the resolved identity reaches the whole
        graph regardless of entry point.
        """
        identity = resolve_instrument_identity(ticker)
        return build_instrument_context(ticker, asset_type, identity)

    def _run_signature(self, asset_type: str) -> str:
        """Graph-shape inputs that must invalidate a checkpoint if changed.

        Keyed into the checkpoint thread ID so a resume under a different analyst
        selection, debate/risk depth, or asset mode starts fresh instead of
        silently continuing the previous graph (#1089).
        """
        settings_keys = [
            "llm_provider", "backend_url", "quick_think_llm", "deep_think_llm",
            "output_language", "temperature", "openai_reasoning_effort",
            "anthropic_effort", "google_thinking_level", "prefetch_fundamentals",
            "data_vendors", "tool_vendors",
        ]
        # Retain the signature of saved runs that explicitly use legacy vendors.
        # New domestic-source choices must invalidate a checkpoint when changed.
        choices = list(self.config.get("data_vendors", {}).values()) + list(self.config.get("tool_vendors", {}).values())
        if any(part.strip() in {"auto", "a_share"} for choice in choices for part in str(choice).split(",")):
            settings_keys += ["a_share_sources", "a_share_timeout_seconds", "ths_enrichment_enabled"]
        return "|".join([
            "analysts=" + ",".join(self.selected_analysts),
            f"debate={self.config['max_debate_rounds']}",
            f"risk={self.config['max_risk_discuss_rounds']}",
            f"asset={asset_type}",
            f"parallel={self.config.get('parallel_analysts', False)}",
            f"workers={self.config.get('analyst_workers', 2)}",
            "version=2",
            "settings=" + json.dumps({key: self.config.get(key) for key in settings_keys}, sort_keys=True, default=str),
        ])

    def prepare_stream(
        self,
        company_name: str,
        trade_date: str,
        asset_type: str = "stock",
        callbacks: list | None = None,
    ) -> dict:
        """Prep the graph for streaming (used by the web console).

        When ``checkpoint_enabled`` is set, compiles the workflow with a
        per-ticker SqliteSaver (so a crashed run resumes from the last
        successful node) and injects the deterministic ``thread_id`` into the
        stream args. The caller must invoke :meth:`close_stream` in a
        ``finally`` block to release the checkpointer connection.

        Returns the ``**kwargs`` for ``graph.stream(init_state, **args)``.
        """
        self._analysis_ticker = company_name
        self._analysis_date = trade_date
        if self.config.get("checkpoint_enabled"):
            self._checkpointer_ctx = get_checkpointer(
                self.config["data_cache_dir"], company_name
            )
            saver = self._checkpointer_ctx.__enter__()
            self.graph = self.workflow.compile(checkpointer=saver)

            step = checkpoint_step(
                self.config["data_cache_dir"], company_name, str(trade_date),
                self._run_signature(asset_type),
            )
            if step is not None:
                logger.info(
                    "Resuming from step %d for %s on %s", step, company_name, trade_date
                )
            else:
                logger.info("Starting fresh for %s on %s", company_name, trade_date)

        args = self.propagator.get_graph_args(callbacks=callbacks)
        if self.config.get("checkpoint_enabled"):
            tid = thread_id(
                company_name, str(trade_date), self._run_signature(asset_type)
            )
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = tid
        return args

    def close_stream(self) -> None:
        """Release the checkpointer connection opened by :meth:`prepare_stream`."""
        if self._checkpointer_ctx is not None:
            self._checkpointer_ctx.__exit__(None, None, None)
            self._checkpointer_ctx = None
            self.graph = self.workflow.compile()

    def propagate(self, company_name, trade_date, asset_type: str = "stock"):
        """Run the trading agents graph for a company on a specific date.

        ``asset_type`` selects between the stock pipeline (default) and the
        crypto pipeline (``"crypto"``) shipped in #567 — the CLI auto-detects
        from the ticker; programmatic callers pass it explicitly. When
        ``checkpoint_enabled`` is set in config, the graph is recompiled with
        a per-ticker SqliteSaver so a crashed run can resume from the last
        successful node on a subsequent invocation with the same ticker+date.
        """
        self.ticker = company_name

        # Resolve any pending memory-log entries for this ticker before the pipeline runs.
        # Existing lessons are used now; refresh old outcomes after completion.

        # Recompile with a checkpointer if the user opted in.
        if self.config.get("checkpoint_enabled"):
            self._checkpointer_ctx = get_checkpointer(
                self.config["data_cache_dir"], company_name
            )
            saver = self._checkpointer_ctx.__enter__()
            self.graph = self.workflow.compile(checkpointer=saver)

            step = checkpoint_step(
                self.config["data_cache_dir"], company_name, str(trade_date),
                self._run_signature(asset_type),
            )
            if step is not None:
                logger.info(
                    "Resuming from step %d for %s on %s", step, company_name, trade_date
                )
            else:
                logger.info("Starting fresh for %s on %s", company_name, trade_date)

        try:
            return self._run_graph(company_name, trade_date, asset_type=asset_type)
        finally:
            if self._checkpointer_ctx is not None:
                self._checkpointer_ctx.__exit__(None, None, None)
                self._checkpointer_ctx = None
                self.graph = self.workflow.compile()

    def save_reports(self, final_state, ticker, save_path=None) -> Path:
        """Write the markdown report tree for a completed run, like the CLI does.

        Programmatic callers get the same on-disk reports the CLI produces. Pass
        an explicit ``save_path`` or let it default under ``results_dir``.
        """
        if save_path is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            save_path = (
                Path(self.config["results_dir"])
                / "reports"
                / f"{safe_ticker_component(ticker)}_{stamp}"
            )
        return write_report_tree(final_state, ticker, save_path)

    def _run_graph(self, company_name, trade_date, asset_type: str = "stock"):
        """Execute the graph and write the resulting state to disk and memory log."""
        # Initialize state — inject memory log context for PM and the
        # deterministically resolved instrument identity for all agents.
        past_context = self.memory_log.get_past_context(company_name, as_of=trade_date)
        instrument_context = self.resolve_instrument_context(company_name, asset_type)
        init_agent_state = self.propagator.create_initial_state(
            company_name,
            trade_date,
            asset_type=asset_type,
            past_context=past_context,
            instrument_context=instrument_context,
        )
        args = self.propagator.get_graph_args()

        # Inject thread_id so same ticker+date+graph-shape resumes; a different
        # date or graph shape starts fresh (#1089).
        if self.config.get("checkpoint_enabled"):
            tid = thread_id(company_name, str(trade_date), self._run_signature(asset_type))
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = tid

        if self.debug:
            trace = []
            last_printed = None
            for chunk in self.stream(init_agent_state, **args):
                if chunk["messages"]:
                    msg = chunk["messages"][-1]
                    # Nodes after the trader don't append to messages, so the
                    # same trailing message repeats across chunks. Print it only
                    # when it changes (#1027); the trace/state merge is unchanged.
                    signature = (type(msg).__name__, getattr(msg, "content", None))
                    if signature != last_printed:
                        msg.pretty_print()
                        last_printed = signature
                    trace.append(chunk)
            # Streamed chunks are per-node deltas. Merge them so the returned
            # state matches what graph.invoke() yields in the non-debug path.
            final_state = {}
            for chunk in trace:
                final_state.update(chunk)
        else:
            final_state = self.invoke(init_agent_state, **args)

        # Store current state for reflection.
        self.curr_state = final_state

        # Log state to disk.
        self._log_state(trade_date, final_state)

        # Store decision for deferred reflection on the next same-ticker run.
        self.memory_log.store_decision(
            ticker=company_name,
            trade_date=trade_date,
            final_trade_decision=final_state["final_trade_decision"],
        )

        # Clear checkpoint on successful completion to avoid stale state.
        if self.config.get("checkpoint_enabled"):
            clear_checkpoint(
                self.config["data_cache_dir"], company_name, str(trade_date),
                self._run_signature(asset_type),
            )

        self.schedule_reflection(company_name)
        return final_state, self.process_signal(final_state["final_trade_decision"])

    def _log_state(self, trade_date, final_state):
        """Log the final state to a JSON file."""
        self.log_states_dict[str(trade_date)] = {
            "company_of_interest": final_state["company_of_interest"],
            "trade_date": final_state["trade_date"],
            "market_report": final_state["market_report"],
            "sentiment_report": final_state["sentiment_report"],
            "news_report": final_state["news_report"],
            "fundamentals_report": final_state["fundamentals_report"],
            "investment_debate_state": {
                "bull_history": final_state["investment_debate_state"]["bull_history"],
                "bear_history": final_state["investment_debate_state"]["bear_history"],
                "history": final_state["investment_debate_state"]["history"],
                "current_response": final_state["investment_debate_state"][
                    "current_response"
                ],
                "latest_speaker": final_state["investment_debate_state"].get("latest_speaker", ""),
                "judge_decision": final_state["investment_debate_state"][
                    "judge_decision"
                ],
            },
            "trader_investment_decision": final_state["trader_investment_plan"],
            "risk_debate_state": {
                "aggressive_history": final_state["risk_debate_state"]["aggressive_history"],
                "conservative_history": final_state["risk_debate_state"]["conservative_history"],
                "neutral_history": final_state["risk_debate_state"]["neutral_history"],
                "history": final_state["risk_debate_state"]["history"],
                "latest_speaker": final_state["risk_debate_state"].get("latest_speaker", ""),
                "judge_decision": final_state["risk_debate_state"]["judge_decision"],
            },
            "investment_plan": final_state["investment_plan"],
            "final_trade_decision": final_state["final_trade_decision"],
        }

        # Save to file. Reject ticker values that would escape the
        # results directory when joined as a path component.
        safe_ticker = safe_ticker_component(self.ticker)
        directory = Path(self.config["results_dir"]) / safe_ticker / "TradingAgentsStrategy_logs"
        directory.mkdir(parents=True, exist_ok=True)

        log_path = directory / f"full_states_log_{trade_date}.json"
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(self.log_states_dict[str(trade_date)], f, indent=4)

    def process_signal(self, full_signal):
        """Process a signal to extract the core decision."""
        return self.signal_processor.process_signal(full_signal)
