# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Surf web tools — LangChain tool wrappers around the Surf data collector.

Exposes the SurfTool (web surfing / data collection) to LLM agents as
callable tools. All tools degrade gracefully: on network failure or
rate limiting they return a short fallback note instead of raising, so
an agent run never aborts because a third-party site was unreachable.
"""

from typing import Annotated

from langchain_core.tools import tool


def _get_surf():
    """Lazy import to avoid a hard dependency when Surf is unused."""
    from tradingagents.dataflows.surf_tool import get_surf
    return get_surf()


@tool
def surf_stock_price(
    ticker: Annotated[str, "Ticker symbol, e.g. AAPL, 600519 or 600519.SH"],
    market: Annotated[str, "Market: 'us' for US stocks, 'cn' for A-shares"] = "us",
) -> str:
    """实时采集股票价格 — 支持美股和 A 股。

    Uses Yahoo Finance (US) or EastMoney (CN) public endpoints.
    Returns JSON-ish text with price, change, high/low etc.
    """
    from tradingagents.dataflows.as_of import historical_live_notice
    notice = historical_live_notice()
    if notice:return notice
    try:
        result = _get_surf().fetch_stock_price(ticker, market=market)
        if result.data:
            parts = [f"{k}={v}" for k, v in result.data.items()]
            return " | ".join(parts)
        return f"<surf: no price data for {ticker} ({market}) — market closed or ticker unknown>"
    except Exception as exc:
        return f"<surf: price fetch failed: {exc}>"


@tool
def surf_news(
    query: Annotated[str, "Search query, e.g. company name or ticker + topic"],
    limit: Annotated[int, "Max articles to return"] = 8,
) -> str:
    """搜索财经新闻 — Google News 聚合，返回标题+时间+摘要列表。"""
    from tradingagents.dataflows.as_of import historical_live_notice
    notice = historical_live_notice()
    if notice:return notice
    try:
        articles = _get_surf().fetch_news(query, limit=limit)
        items = []
        for result in articles:
            if result.data and result.data.get("articles"):
                items.extend(result.data["articles"])
        if not items:
            return f"<surf: no news found for '{query}'>"
        lines = []
        for a in items[:limit]:
            title = a.get("title", "")
            pub = a.get("pub_date", "")
            desc = (a.get("description") or "")[:160]
            lines.append(f"- [{pub}] {title}\n  {desc}")
        return "\n".join(lines)
    except Exception as exc:
        return f"<surf: news search failed: {exc}>"


@tool
def surf_company_scan(
    query: Annotated[
        str,
        "Company name or ticker for a compliance / due-diligence scan, e.g. '广生堂 300436'",
    ],
) -> str:
    """合规尽调扫描 — 搜索公司负面新闻、诉讼、处罚等公开信息。

    Aggregates search-engine results into a short briefing the agent can
    reason over. Best-effort: third-party sites may block automated access.
    """
    from tradingagents.dataflows.as_of import historical_live_notice
    notice = historical_live_notice()
    if notice:return notice
    try:
        surf = _get_surf()
        # 1. multi-source search
        agg = surf.search_multi_source(query, query)
        parts = []
        if agg.get("company_summary"):
            parts.append(f"**公司简介:** {agg['company_summary'][:500]}")
        if agg.get("news"):
            parts.append("**相关新闻:**")
            for n in agg["news"][:8]:
                parts.append(f"- {n.get('title', '')} ({n.get('pub_date', '')})")
        if not parts:
            return f"<surf: no company info found for '{query}'>"
        return "\n".join(parts)
    except Exception as exc:
        return f"<surf: company scan failed: {exc}>"


@tool
def surf_fetch_page(
    url: Annotated[str, "Full URL to fetch (e.g. a court/public-record page)"],
) -> str:
    """抓取指定网页的纯文本内容 — 用于查询公开记录页面。

    Returns the page text (scripts/styles stripped) or a fallback note.
    """
    from tradingagents.dataflows.as_of import historical_live_notice
    notice = historical_live_notice()
    if notice:return notice
    try:
        result = _get_surf().fetch(url, source="custom")
        if result.status == "success" and result.raw_text:
            text = _get_surf().extract_text(result.raw_text)
            return text[:4000] or "<surf: page has no extractable text>"
        return f"<surf: fetch failed ({result.status}): {result.error}>"
    except Exception as exc:
        return f"<surf: fetch failed: {exc}>"
