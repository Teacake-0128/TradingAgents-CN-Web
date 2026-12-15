# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""News Analyst — global macro + ticker-specific news research.

For A-share stocks, 同花顺 (THS) market pulse, live headlines, and
financial snapshots are **pre-fetched and injected directly into the
system prompt** — the same pattern used by the Sentiment Analyst.  This
guarantees the LLM always has the data, regardless of whether it
chooses to call tools.  Interactive tools (wencai, kline, macro
indicators, prediction markets) remain available for deeper drill-down.
"""

from datetime import date

from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from tradingagents.agents.utils.agent_utils import (
    get_global_news,
    get_instrument_context_from_state,
    get_language_instruction,
    get_macro_indicators,
    get_news,
    get_prediction_markets,
)
from tradingagents.agents.utils.ths_tools import (
    get_ths_financial_summary,
    get_ths_kline,
    get_ths_market_pulse,
    get_ths_news,
    get_ths_wencai,
)
from tradingagents.dataflows.symbol_utils import detect_a_share_market
from tradingagents.dataflows.config import get_config
from tradingagents.agents.utils.analyst_invocation import invoke_analyst
from tradingagents.agents.utils.evidence import collect_sources


def create_news_analyst(llm):
    def news_analyst_node(state):
        current_date = state["trade_date"]
        ticker = state["company_of_interest"]
        asset_type = state.get("asset_type", "stock")
        asset_label = "company" if asset_type == "stock" else "asset"
        instrument_context = get_instrument_context_from_state(state)
        is_a_share = detect_a_share_market(ticker) is not None

        # ── Pre-fetch A-share enrichment data ─────────────────────────────
        # These are fetched NOW and injected as structured blocks — the LLM
        # always sees them, no tool-calling required.
        ths_blocks = ""
        if is_a_share and current_date == date.today().isoformat() and get_config().get("ths_enrichment_enabled", False):
            ths_blocks = _prefetch_ths_data(ticker)

        # ── Interactive tools (LLM can call for deeper analysis) ──────────
        tools = [
            get_news,
            get_global_news,
            get_macro_indicators,
            get_prediction_markets,
        ]
        # Surf web tools: fallback news search (esp. A-shares, where yfinance
        # returns no ticker news) + public-record pages for due diligence.
        try:
            from tradingagents.agents.utils.surf_tools import (
                surf_company_scan,
                surf_news,
            )
            tools.extend([surf_news, surf_company_scan])
            surf_tool_desc = (
                ", surf_news(query, limit) to search web news by keyword "
                "(e.g. '广生堂 300436' or 'NVIDIA AI chip') — use this when "
                "get_news returns nothing, which is common for A-share tickers, "
                "and surf_company_scan(query) for a company due-diligence scan"
            )
        except ImportError:  # pragma: no cover - surf tools are optional
            surf_tool_desc = ""
        ths_tool_desc = ""
        if is_a_share:
            tools.append(get_ths_kline)
            if current_date == date.today().isoformat():tools.append(get_ths_wencai)
            ths_tool_desc = (
                ", get_ths_wencai(condition) for AI-powered natural-language "
                "A-share stock screening (e.g. '医药行业市盈率<20'), "
                "get_ths_kline(ticker, days) for recent K-line data"
            )

        # ── System message ────────────────────────────────────────────────
        system_message = (
            f"You are a news researcher tasked with analyzing recent news and "
            f"trends over the past week. Please write a comprehensive report "
            f"of the current state of the world that is relevant for trading "
            f"and macroeconomics."
            f"\n\n{ths_blocks}"
            f"\n\nUse the available tools for additional data: "
            f"get_news(ticker, start_date, end_date) for {asset_label}-specific "
            f"news, get_global_news(curr_date, look_back_days, limit) for "
            f"broader macroeconomic news, get_macro_indicators(indicator, "
            f"curr_date, look_back_days) to ground macro commentary in actual "
            f"data from China LPR or FRED (e.g. 'china_lpr', 'china_lpr_1y', 'china_lpr_5y' for China LPR, or 'cpi', 'core_pce', 'unemployment' for US data, "
            f"'fed_funds_rate', '10y_treasury', 'yield_curve'), and "
            f"get_prediction_markets(topic, limit) for live market-implied "
            f"probabilities of forward-looking events (e.g. 'Fed rate cut', "
            f"'recession 2026', geopolitical or sector events){ths_tool_desc}"
            f"{surf_tool_desc}. "
            f"Provide specific, actionable insights with supporting evidence "
            f"to help traders make informed decisions."
            + """ Make sure to append a Markdown table at the end of the report to organize key points in the report, organized and easy to read."""
            + get_language_instruction()
        )

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " Use the provided tools to progress towards answering the question."
                    " If you are unable to fully answer, that's OK; another assistant with different tools"
                    " will help where you left off. Execute what you can to make progress."
                    " If you or any other assistant has the FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** or deliverable,"
                    " prefix your response with FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** so the team knows to stop."
                    " You have access to the following tools: {tool_names}."
                    " Today's date is {current_date}; treat it as 'now' for all analysis and tool-call date ranges. {instrument_context}\n"
                    "{system_message}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        prompt = prompt.partial(system_message=system_message)
        prompt = prompt.partial(tool_names=", ".join([tool.name for tool in tools]))
        prompt = prompt.partial(current_date=current_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        result = invoke_analyst(
            prompt, llm, tools, state, 'news',
        )

        # Keep whatever text the LLM produced, even when it also emitted
        # tool_calls on the final round (the graph may force the analyst to
        # wrap up at MAX_TOOL_ROUNDS — an empty report would otherwise be
        # lost entirely downstream).
        report = "" if getattr(result, "tool_calls", None) else (result.content or "")

        return {
            "messages": [result],
            "news_report": report,
            "evidence_sources": collect_sources(state),
        }

    return news_analyst_node


# ── Pre-fetch helpers ──────────────────────────────────────────────────────────


def _prefetch_ths_data(ticker: str) -> str:
    """Pre-fetch 同花顺 data blocks for direct prompt injection.

    Each call is wrapped so a single source failing doesn't block the rest.
    Returns a markdown string ready for insertion into the system prompt.
    """
    blocks = []

    # 1. Market pulse (news + concept/industry boards)
    try:
        pulse = get_ths_market_pulse.invoke({})
        if pulse and "不可用" not in str(pulse) and "请检查" not in str(pulse):
            blocks.append(pulse)
    except Exception:
        pass

    # 2. Financial summary for the specific ticker
    try:
        fin = get_ths_financial_summary.invoke({"ticker": ticker})
        if fin and "不可用" not in str(fin):
            blocks.append(fin)
    except Exception:
        pass

    # 3. Live headlines (in case market_pulse's own news call was thin)
    try:
        news = get_ths_news.invoke({})
        if news and "不可用" not in str(news) and len(str(news)) > 100:
            # Only append if market_pulse didn't already include news
            if not blocks or "同花顺 7×24" not in str(blocks[0]):
                blocks.append(news)
    except Exception:
        pass

    if not blocks:
        return ""

    return "\n\n".join(blocks)
