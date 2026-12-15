# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""News-tone proxy based on configured news and optional A-share enrichment.

This is a model interpretation of news text, not a representative measure of
investor sentiment. Raw source receipts are retained with the generated report.
"""

from datetime import date, datetime, timedelta

from langchain_core.messages import AIMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from tradingagents.agents.schemas import SentimentReport, render_sentiment_report
from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
    get_news,
)
from tradingagents.agents.utils.structured import (
    bind_structured,
    invoke_structured_or_freetext,
)
from tradingagents.agents.utils.ths_tools import (
    get_ths_financial_summary,
    get_ths_market_pulse,
    get_ths_news,
)
from tradingagents.dataflows.symbol_utils import detect_a_share_market
from tradingagents.agents.utils.evidence import POLICY, collect_sources, receipt
from tradingagents.dataflows.config import get_config

# ── Data window helper ─────────────────────────────────────────────────────────


def _seven_days_back(trade_date: str) -> str:
    return (datetime.strptime(trade_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")


# ── Sentiment Analyst factory ───────────────────────────────────────────────────


def create_sentiment_analyst(llm):
    """Create a sentiment analyst node for the trading graph.

    Pre-fetches **news articles only** (from Alpha Vantage NEWS_SENTIMENT or
    Yahoo Finance, depending on vendor config), injects them into the prompt,
    and produces a news-tone interpretation via structured output.
    """
    structured_llm = bind_structured(llm, SentimentReport, "Sentiment Analyst")

    def sentiment_analyst_node(state):
        ticker = state["company_of_interest"]
        end_date = state["trade_date"]
        start_date = _seven_days_back(end_date)
        instrument_context = get_instrument_context_from_state(state)
        is_a_share = detect_a_share_market(ticker) is not None

        # Pre-fetch news from the configured vendor (Alpha Vantage / Yahoo Finance).
        news_block = get_news.func(ticker, start_date, end_date)

        received_news = receipt("sentiment_news_prefetch", news_block, {"ticker":ticker,"start_date":start_date,"end_date":end_date})
        if all(entry["status"] != "received" for entry in received_news.values()):
            report = "## 新闻语气代理：无法评估\n\n未收到可用资讯；不输出情绪分数，也不将缺失数据解释为中性。\n" + news_block
            return {"messages": [AIMessage(content=report)], "sentiment_report": report,
                    "evidence_sources": received_news}

        # For A-shares, also pre-fetch 同花顺 data blocks for direct injection.
        ths_block = ""
        if is_a_share and end_date == date.today().isoformat() and get_config().get("ths_enrichment_enabled", False):
            ths_block = _prefetch_ths_sentiment(ticker)

        system_message = _build_system_message(
            ticker=ticker,
            start_date=start_date,
            end_date=end_date,
            news_block=news_block,
            ths_block=ths_block,
        )

        sentiment_sources = dict(received_news)
        if ths_block:
            sentiment_sources.update(receipt("sentiment_ths_prefetch",ths_block,{"ticker":ticker,"curr_date":end_date}))
        system_message += "\nSource receipt IDs (tool output, not independent verification):\n" + "\n".join(key+": "+entry["method"] for key,entry in sentiment_sources.items())

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " If you or any other assistant has the FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** or deliverable,"
                    " prefix your response with FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** so the team knows to stop."
                    " Today's date is {current_date}; treat it as 'now' for all analysis and tool-call date ranges. {instrument_context}"
                    "\n{system_message}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        prompt = prompt.partial(system_message=system_message)
        prompt = prompt.partial(current_date=end_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        formatted_messages = prompt.format_messages(messages=state["messages"])

        report_text = invoke_structured_or_freetext(
            structured_llm,
            llm,
            formatted_messages,
            render_sentiment_report,
            "Sentiment Analyst",
        )

        return {
            "messages": [AIMessage(content=report_text)],
            "sentiment_report": report_text,
            "evidence_sources": {**collect_sources(state), **sentiment_sources},
        }

    return sentiment_analyst_node


def _build_system_message(
    *,
    ticker: str,
    start_date: str,
    end_date: str,
    news_block: str,
    ths_block: str = "",
) -> str:
    """Assemble the sentiment-analyst system message using news data only.

    When *ths_block* is non-empty (A-share stocks), it is injected as an
    additional pre-fetched data source alongside the news articles.
    """
    ths_section = ""
    if ths_block:
        ths_section = f"""

## Additional data — 同花顺 A 股市场数据 (pre-fetched)

<start_of_ths>
{ths_block}
<end_of_ths>
"""

    return f"""You are a financial market sentiment analyst. Your task is to produce a comprehensive sentiment report for {ticker} covering the period from {start_date} to {end_date}, drawing on news articles from legitimate financial news outlets that have already been collected for you.{ths_section}
{POLICY}

## Data source

### Financial news articles — past 7 days
These are the actual outputs of the configured news source. They may be headlines, summaries, or explicitly labeled announcements. They are not a sampled social-media dataset; do not claim representative investor sentiment or assume all returned items are verified journalism.

<start_of_news>
{news_block}
<end_of_news>

## How to analyze this data (best practices)

1. **Assess the overall sentiment tone of the news coverage.** Only count distinctly identified retrieved items, deduplicate syndicated copies of the same event, and disclose the denominator. Any sentiment score is a subjective rubric, not a statistical estimate or calibrated probability. A single very bearish article from a major outlet can outweigh several mildly positive ones — pay attention to article prominence and source credibility.

2. **Identify recurring narrative themes.** What topics keep appearing across multiple articles? That's the dominant narrative driving current market sentiment for this ticker. Examples: earnings surprises, product launches, regulatory actions, M&A speculation, competitive threats, management changes, macroeconomic headwinds/tailwinds.

3. **Distinguish between hard news and commentary.** A factual report ("Company X reported Q2 revenue of $Y billion, beating estimates by Z%") carries more weight than an opinion piece ("Why Company X is overvalued"). Both are inputs, but weight them differently.

4. **Look for sentiment shifts over the 7-day window.** Did sentiment start positive and turn negative mid-week? That trajectory is more informative than a flat average.

5. **Identify concrete catalysts and risks** that appear across the news — upcoming earnings announcements, product launches, regulatory decisions, competitive developments, macro events (Fed decisions, policy changes, trade developments).

6. **Be honest about data limits.** If the news fetch returned few articles, or the coverage is dominated by a single event, flag this in the `confidence` field. Missing or thin coverage is a data limitation and does not establish a wait-and-see posture or a neutral market. If no usable items were retrieved, use low confidence and explicitly say direction cannot be assessed.

7. **Cross-reference with what you know about the macro environment.** If news about this ticker is positive but the broader macro backdrop is deteriorating (rising rates, slowing growth), that tension should be noted.

8. **Sentiment is a snapshot, not a prediction.** Frame your conclusions as a signal for the trader to weigh alongside fundamentals and technicals, not as a price call.

## Output fields

Fill the following fields:

- **overall_band**: Exactly one of Bullish / Mildly Bullish / Neutral / Mixed / Mildly Bearish / Bearish. Use Mixed when positive and negative signals are roughly balanced; Neutral only when there is genuinely no directional signal in the news.
- **overall_score**: A number from 0 (maximally bearish) to 10 (maximally bullish); 5 is neutral. Keep it consistent with overall_band.
- **confidence**: low / medium / high, based on data quality, article count, and source diversity.
- **narrative**: Detailed breakdown of the news coverage — key themes, article-by-article sentiment tally, identified catalysts and risks, any notable sentiment shifts during the period, and a markdown summary table of key sentiment signals (direction, news source/headline, supporting evidence).

{get_language_instruction()}"""


def _prefetch_ths_sentiment(ticker: str) -> str:
    """Pre-fetch 同花顺 data for the sentiment analyst's prompt."""
    blocks = []
    try:
        pulse = get_ths_market_pulse.invoke({})
        if pulse and "不可用" not in str(pulse) and "请检查" not in str(pulse):
            blocks.append(pulse)
    except Exception:
        pass
    try:
        fin = get_ths_financial_summary.invoke({"ticker": ticker})
        if fin and "不可用" not in str(fin):
            blocks.append(fin)
    except Exception:
        pass
    return "\n\n".join(blocks) if blocks else ""


# ── Backwards-compatibility shim ────────────────────────────────────────────────


def create_social_media_analyst(llm):
    """Deprecated alias for :func:`create_sentiment_analyst`.

    .. deprecated::
        Import :func:`create_sentiment_analyst` directly instead.
    """
    import warnings
    warnings.warn(
        "create_social_media_analyst is deprecated and will be removed in a "
        "future version. Use create_sentiment_analyst instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    return create_sentiment_analyst(llm)
