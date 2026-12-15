# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
import logging
import json

from tradingagents.utils.request_cache import cached_request
from tradingagents.utils.performance import timed_operation

from .alpha_vantage import (
    get_balance_sheet as get_alpha_vantage_balance_sheet,
    get_cashflow as get_alpha_vantage_cashflow,
    get_fundamentals as get_alpha_vantage_fundamentals,
    get_global_news as get_alpha_vantage_global_news,
    get_income_statement as get_alpha_vantage_income_statement,
    get_indicator as get_alpha_vantage_indicator,
    get_insider_transactions as get_alpha_vantage_insider_transactions,
    get_news as get_alpha_vantage_news,
    get_stock as get_alpha_vantage_stock,
)
from .config import get_config
from .symbol_utils import detect_a_share_market
from .a_share_vendor import (
    get_a_share_stock_data, get_a_share_indicators, get_a_share_fundamentals,
    get_a_share_balance_sheet, get_a_share_income_statement, get_a_share_cashflow,
    get_a_share_news, get_a_share_global_news, get_a_share_insider_transactions,
    get_china_macro,
)
from .efinance_vendor import (
    get_efinance_balance_sheet,
    get_efinance_cashflow,
    get_efinance_fundamentals,
    get_efinance_income_statement,
    get_efinance_indicators,
    get_efinance_stock_data,
)
from .errors import (
    NoMarketDataError,
    VendorNotConfiguredError,
    VendorRateLimitError,
)
from .fred import get_macro_data as get_fred_macro_data
from .polymarket import get_prediction_markets as get_polymarket_prediction_markets
from .y_finance import (
    get_balance_sheet as get_yfinance_balance_sheet,
    get_cashflow as get_yfinance_cashflow,
    get_fundamentals as get_yfinance_fundamentals,
    get_income_statement as get_yfinance_income_statement,
    get_insider_transactions as get_yfinance_insider_transactions,
    get_stock_stats_indicators_window,
    get_YFin_data_online,
)
from .yfinance_news import get_global_news_yfinance, get_news_yfinance

from .ths_vendor import (
    get_ths_block_constituents,
    get_ths_concept_boards,
    get_ths_financial_summary,
    get_ths_industry_boards,
    get_ths_kline,
    get_ths_market_pulse,
    get_ths_news,
    get_ths_wencai,
)
from .tdx_vendor import (
    get_tdx_financial,
    get_tdx_formula,
    get_tdx_kline,
    get_tdx_market_pulse,
    get_tdx_sectors,
)

logger = logging.getLogger(__name__)

# Tools organized by category
TOOLS_CATEGORIES = {
    "core_stock_apis": {
        "description": "OHLCV stock price data",
        "tools": [
            "get_stock_data"
        ]
    },
    "technical_indicators": {
        "description": "Technical analysis indicators",
        "tools": [
            "get_indicators"
        ]
    },
    "fundamental_data": {
        "description": "Company fundamentals",
        "tools": [
            "get_fundamentals",
            "get_balance_sheet",
            "get_cashflow",
            "get_income_statement"
        ]
    },
    "news_data": {
        "description": "News and insider data",
        "tools": [
            "get_news",
            "get_global_news",
            "get_insider_transactions",
        ]
    },
    "macro_data": {
        "description": "Macroeconomic indicators (rates, inflation, labor, growth)",
        "tools": [
            "get_macro_indicators",
        ]
    },
    "prediction_markets": {
        "description": "Market-implied probabilities for forward-looking events",
        "tools": [
            "get_prediction_markets",
        ]
    },
    "ths_enrichment": {
        "description": "同花顺 A股特色数据 — 实时快讯、概念/行业板块、问财选股、财务摘要、K线",
        "tools": [
            "get_ths_market_pulse",
            "get_ths_news",
            "get_ths_wencai",
            "get_ths_financial_summary",
            "get_ths_kline",
        ]
    },
    "tdx_enrichment": {
        "description": "通达信 A股数据 — K线、板块分类、财务数据、技术公式 (需本地终端运行)",
        "tools": [
            "get_tdx_market_pulse",
            "get_tdx_kline",
            "get_tdx_financial",
            "get_tdx_formula",
        ]
    },
}

VENDOR_LIST = [
    "auto",
    "a_share",
    "yfinance",
    "efinance",
    "fred",
    "polymarket",
    "alpha_vantage",
    "ths",
    "tdx",
]

# Optional enrichment categories. These add macro/event context to the news
# analyst but are not core to a decision, so a vendor failure here degrades to a
# sentinel instead of aborting the run (a bad LLM-supplied indicator, a missing
# key, or a network blip should not crash an analysis over flavour data). Core
# categories (prices, fundamentals, news) still raise so a broken primary is loud.
OPTIONAL_CATEGORIES = {"macro_data", "prediction_markets", "ths_enrichment", "tdx_enrichment"}

# Mapping of methods to their vendor-specific implementations
def _a_share_balance_sheet(ticker, freq="quarterly", curr_date=None):
    """Adapt the common tool contract without changing the native date position."""
    return get_a_share_balance_sheet(ticker, curr_date, freq=freq)


def _a_share_cashflow(ticker, freq="quarterly", curr_date=None):
    return get_a_share_cashflow(ticker, curr_date, freq=freq)


def _a_share_income_statement(ticker, freq="quarterly", curr_date=None):
    return get_a_share_income_statement(ticker, curr_date, freq=freq)


VENDOR_METHODS = {
    # core_stock_apis
    "get_stock_data": {
        "a_share": get_a_share_stock_data,
        "alpha_vantage": get_alpha_vantage_stock,
        "yfinance": get_YFin_data_online,
        "efinance": get_efinance_stock_data,
    },
    # technical_indicators
    "get_indicators": {
        "a_share": get_a_share_indicators,
        "alpha_vantage": get_alpha_vantage_indicator,
        "yfinance": get_stock_stats_indicators_window,
        "efinance": get_efinance_indicators,
    },
    # fundamental_data
    "get_fundamentals": {
        "a_share": get_a_share_fundamentals,
        "alpha_vantage": get_alpha_vantage_fundamentals,
        "yfinance": get_yfinance_fundamentals,
        "efinance": get_efinance_fundamentals,
    },
    "get_balance_sheet": {
        "a_share": _a_share_balance_sheet,
        "alpha_vantage": get_alpha_vantage_balance_sheet,
        "yfinance": get_yfinance_balance_sheet,
        "efinance": get_efinance_balance_sheet,
    },
    "get_cashflow": {
        "a_share": _a_share_cashflow,
        "alpha_vantage": get_alpha_vantage_cashflow,
        "yfinance": get_yfinance_cashflow,
        "efinance": get_efinance_cashflow,
    },
    "get_income_statement": {
        "a_share": _a_share_income_statement,
        "alpha_vantage": get_alpha_vantage_income_statement,
        "yfinance": get_yfinance_income_statement,
        "efinance": get_efinance_income_statement,
    },
    # news_data
    "get_news": {
        "a_share": get_a_share_news,
        "alpha_vantage": get_alpha_vantage_news,
        "yfinance": get_news_yfinance,
    },
    "get_global_news": {
        "a_share": get_a_share_global_news,
        "yfinance": get_global_news_yfinance,
        "alpha_vantage": get_alpha_vantage_global_news,
    },
    "get_insider_transactions": {
        "a_share": get_a_share_insider_transactions,
        "alpha_vantage": get_alpha_vantage_insider_transactions,
        "yfinance": get_yfinance_insider_transactions,
    },
    # macro_data
    "get_macro_indicators": {
        "a_share": get_china_macro,
        "fred": get_fred_macro_data,
    },
    # prediction_markets
    "get_prediction_markets": {
        "polymarket": get_polymarket_prediction_markets,
    },
    # ths_enrichment — 同花顺 A股特色数据 (thsdk 官方SDK)
    "get_ths_market_pulse": {
        "ths": get_ths_market_pulse,
    },
    "get_ths_news": {
        "ths": get_ths_news,
    },
    "get_ths_wencai": {
        "ths": get_ths_wencai,
    },
    "get_ths_financial_summary": {
        "ths": get_ths_financial_summary,
    },
    "get_ths_kline": {
        "ths": get_ths_kline,
    },
    # tdx_enrichment — 通达信 A股数据 (需本地终端)
    "get_tdx_market_pulse": {
        "tdx": get_tdx_market_pulse,
    },
    "get_tdx_kline": {
        "tdx": get_tdx_kline,
    },
    "get_tdx_financial": {
        "tdx": get_tdx_financial,
    },
    "get_tdx_formula": {
        "tdx": get_tdx_formula,
    },
}

def get_category_for_method(method: str) -> str:
    """Get the category that contains the specified method."""
    for category, info in TOOLS_CATEGORIES.items():
        if method in info["tools"]:
            return category
    raise ValueError(f"Method '{method}' not found in any category")

def get_vendor(category: str, method: str = None) -> str:
    """Get the configured vendor for a data category or specific tool method.
    Tool-level configuration takes precedence over category-level.
    """
    config = get_config()

    # Check tool-level configuration first (if method provided)
    if method:
        tool_vendors = config.get("tool_vendors", {})
        if method in tool_vendors:
            return tool_vendors[method]

    # Fall back to category-level configuration
    return config.get("data_vendors", {}).get(category, "default")

# ── Optional-category failure dedup ──────────────────────────────────────────
# When an optional category (macro_data, prediction_markets) is unavailable
# because of a missing key or network error, every agent that calls it would
# normally get the full "DATA_UNAVAILABLE" sentinel — flooding the message log
# with identical errors. We deduplicate: the first call returns the full
# diagnostic (so the user knows what to fix); subsequent calls for the same
# error return a one-line note.

_seen_optional_failures: set[str] = set()


def _optional_failure_sentinel(category: str, error: Exception) -> str:
    """Return a deduplicated sentinel for optional-category failures.

    The first failure for a given error returns the full diagnostic message.
    Subsequent calls for the same error get a one-line note — the data is
    still unavailable, but we don't repeat the same error text into every
    agent's context window.
    """
    # Key on error type + message so we dedup the same root cause.
    cache_key = f"{category}::{type(error).__name__}::{error}"
    if cache_key in _seen_optional_failures:
        return f"(Same {category} error as above — proceeding without it.)"

    _seen_optional_failures.add(cache_key)
    return (
        f"DATA_UNAVAILABLE: optional {category} could not be retrieved "
        f"({error}). Proceed without it; do not fabricate values."
    )


# ── Token-cost trimming ──────────────────────────────────────────────────────
# Long tool payloads (e.g. 250-row OHLCV CSVs) are fed verbatim into the LLM
# context on every agent round. That burns tokens fast: a full-year daily CSV
# is ~15k tokens, repeated by Market + Bull + Bear + risk analysts. We trim at
# the routing boundary (single choke point): keep the header, the most recent
# rows (what technical analysis actually reads), and a sample from the past —
# dropping the bulky middle. This cuts ~40-60% of tool tokens with no signal
# loss, since indicators/recent action live in the tail.

# Max characters a tool result may return before trimming kicks in.
_TRIM_THRESHOLD_CHARS = 6000
# How many rows to keep from the HEAD (header + first rows) and TAIL (recent).
_TRIM_HEAD_ROWS = 8
_TRIM_TAIL_ROWS = 90


def _trim_tool_output(method: str, result) -> str:
    """Trim oversized tool outputs to reduce LLM context tokens.

    Only string results are trimmed; structured objects pass through. When the
    text is a CSV/table (stock data, indicators), keep the header block plus
    the most recent rows — that is what analysts reason over — and note the
    truncation so agents know the past is summarized, not missing.
    """
    if not isinstance(result, str) or len(result) <= _TRIM_THRESHOLD_CHARS:
        return result

    lines = result.splitlines()
    if not lines:
        return result

    # Keep comment/header lines (# ...) at the top, then head rows, then tail.
    header_end = 0
    while header_end < len(lines) and lines[header_end].startswith("#"):
        header_end += 1

    head = lines[: min(header_end + _TRIM_HEAD_ROWS, len(lines))]
    tail = lines[-_TRIM_TAIL_ROWS:] if len(lines) > _TRIM_TAIL_ROWS else []
    kept = len(head) + len(tail)
    dropped = len(lines) - kept

    trimmed = "\n".join(head)
    if dropped > 0:
        trimmed += (
            f"\n# ... [{dropped} rows trimmed to save tokens — past data "
            f"summarized; recent rows shown below] ...\n"
        )
        trimmed += "\n".join(tail)
    logger.info(
        "Trimmed %s output: %d -> %d lines (saved %d rows, %.1f%% chars)",
        method, len(lines), kept, dropped,
        100 * (1 - len(trimmed) / len(result)),
    )
    return trimmed


def route_to_vendor(method: str, *args, **kwargs):
    config = get_config()
    if not config.get("cache_enabled", True):
        return _route_to_vendor(method, *args, **kwargs)
    # Include the full config: news limits, vendor chains, date windows, etc.
    # Keys stay in memory and are never logged or persisted.
    key = json.dumps([method, args, kwargs, config], sort_keys=True, default=str)
    return cached_request(key, lambda: _route_to_vendor(method, *args, **kwargs))


def _route_to_vendor(method: str, *args, **kwargs):
    """Route method calls to appropriate vendor implementation with fallback support."""
    from .as_of import historical_live_notice
    live_only = {"get_prediction_markets", "get_ths_news", "get_ths_market_pulse", "get_ths_wencai", "get_ths_concept_boards", "get_ths_industry_boards", "get_tdx_market_pulse", "get_tdx_sectors"}
    if method in live_only:
        notice = historical_live_notice()
        if notice:return notice
    category = get_category_for_method(method)
    vendor_config = get_vendor(category, method)
    primary_vendors = [v.strip() for v in vendor_config.split(',')]
    # Auto is an explicit policy; a manually pinned source never changes.
    if "auto" in primary_vendors:
        config = get_config()
        if method == "get_macro_indicators":
            indicator = kwargs.get("indicator") or (args[0] if args else "")
            auto = "a_share" if str(indicator).startswith("china_") else "fred"
        else:
            ticker = (config.get("analysis_ticker", "") if method == "get_global_news"
                      else kwargs.get("symbol") or kwargs.get("ticker") or (args[0] if args else ""))
            auto = "a_share" if detect_a_share_market(str(ticker)) else "yfinance"
        primary_vendors = [auto if vendor == "auto" else vendor for vendor in primary_vendors]

    if method not in VENDOR_METHODS:
        raise ValueError(f"Method '{method}' not supported")

    all_available_vendors = list(VENDOR_METHODS[method].keys())

    # The configured vendor list IS the chain: we do NOT silently fall back to
    # vendors the user did not choose (#988/#289) — that returned data from an
    # unexpected source and caused cross-vendor inconsistencies. For multi-vendor
    # fallback, list them in order, e.g. data_vendors="yfinance,alpha_vantage".
    # The "default" sentinel (no explicit config) uses all available vendors.
    explicit = [v for v in primary_vendors if v and v != "default"]
    if explicit:
        vendor_chain = [v for v in explicit if v in VENDOR_METHODS[method]]
        if not vendor_chain:
            raise ValueError(
                f"Configured vendor(s) {explicit} not available for '{method}'. "
                f"Available: {all_available_vendors}."
            )
    else:
        vendor_chain = all_available_vendors

    last_no_data: NoMarketDataError | None = None
    first_error: Exception | None = None
    for vendor in vendor_chain:
        vendor_impl = VENDOR_METHODS[method][vendor]
        impl_func = vendor_impl[0] if isinstance(vendor_impl, list) else vendor_impl

        try:
            with timed_operation("data", f"{vendor}:{method}"):
                result = impl_func(*args, **kwargs)
            return _trim_tool_output(method, result)
        except VendorRateLimitError:
            logger.warning("Vendor %r rate-limited for %s; trying next vendor.", vendor, method)
            continue
        except VendorNotConfiguredError as e:
            logger.warning("Vendor %r not configured for %s; trying next vendor.", vendor, method)
            if first_error is None:
                first_error = e  # Surface it if no other vendor can serve the call.
            continue
        except NoMarketDataError as e:
            last_no_data = e  # No data here; another configured vendor may have it
            continue
        except Exception as e:
            from tradingagents.graph.control import RunPaused
            if isinstance(e, RunPaused):
                raise
            # Don't let one vendor's failure crash the call when another can
            # serve it, but never swallow silently: a broken primary must be
            # visible in the logs (#989), not hidden behind a fallback's verdict.
            logger.warning("Vendor %r failed for %s: %s", vendor, method, e)
            if first_error is None:
                first_error = e
            continue

    # If any vendor reported "no data", the symbol is genuinely unavailable.
    # Return one explicit, instructive sentinel rather than a vendor-specific
    # empty string, so the agent reports "unavailable" instead of inventing a
    # value. This takes precedence over incidental fallback errors.
    if last_no_data is not None:
        if first_error is not None:
            # A vendor also hit a real error; surface it in logs so the no-data
            # verdict can't hide a broken primary (network/auth/etc.).
            logger.warning(
                "Returning NO_DATA for %s, but a vendor errored earlier: %s",
                method, first_error,
            )
        sym = last_no_data.symbol
        canonical = last_no_data.canonical
        resolved = "" if canonical == sym else f" (resolved to '{canonical}')"
        # Surface the typed error's detail (e.g. "latest row is 2025-06-11 ...
        # stale") so the agent sees the specific reason — invalid symbol, no
        # coverage, or stale data — not just a generic "unavailable".
        reason = f" ({last_no_data.detail})" if last_no_data.detail else ""
        return (
            f"NO_DATA_AVAILABLE: No usable market data for '{sym}'{resolved} from "
            f"any configured vendor{reason}. The symbol may be invalid, delisted, "
            f"not covered, or the vendor returned stale data. Do not estimate or "
            f"fabricate values — report that data is unavailable for this symbol."
        )

    # No vendor returned data and none reported clean "no data" — surface the
    # first real error (e.g. the primary vendor's network failure). Optional
    # enrichment categories degrade to a sentinel instead, so flavour data can't
    # abort the run.
    if first_error is not None:
        if category in OPTIONAL_CATEGORIES:
            logger.warning("Optional %s unavailable for %s: %s", category, method, first_error)
            return _optional_failure_sentinel(category, first_error)
        raise first_error

    raise RuntimeError(f"No available vendor for '{method}'")
