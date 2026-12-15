# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""同花顺 & 通达信 (THS + TDX) 数据工具 — A 股市场专属。

通过 vendor router 暴露 thsdk (同花顺 SDK) 和 tdxquant (通达信 SDK)
的数据给 Agent 调用。所有工具均为可选 enrichment — 失败时返回占位提示
而不是中断分析。
"""

from typing import Annotated

from langchain_core.tools import tool

from tradingagents.dataflows.interface import route_to_vendor


# ── 同花顺 (THS) 工具 ─────────────────────────────────────────────────────────


@tool
def get_ths_market_pulse() -> str:
    """获取同花顺 A 股市场脉搏: 实时快讯 + 概念板块 + 行业板块列表。

    适用于分析 A 股时快速了解市场热点方向。无需参数。

    Returns:
        str: Markdown 格式的市场脉搏报告。
    """
    return route_to_vendor("get_ths_market_pulse")


@tool
def get_ths_news() -> str:
    """获取同花顺 7×24 实时快讯 — A 股市场最快新闻源。

    覆盖 A 股、港股、美股、宏观政策、行业动态。比 Yahoo Finance 新闻
    更符合 A 股投资者的阅读习惯和关注点。

    Returns:
        str: Markdown 格式的最新快讯列表。
    """
    return route_to_vendor("get_ths_news")


@tool
def get_ths_wencai(
    condition: Annotated[str, "自然语言选股条件, 如'市盈率小于20且市净率小于2'、'涨停'、'医药行业市值前10'"],
) -> str:
    """同花顺问财 AI 选股 — 用自然语言查询符合条件的股票。

    Args:
        condition: 选股条件, 支持中文自然语言。

    Returns:
        str: Markdown 表格, 列出符合条件的股票。
    """
    return route_to_vendor("get_ths_wencai", condition)


@tool
def get_ths_financial_summary(
    ticker: Annotated[str, "A股6位代码, 如 600519.SH 或 000001.SZ"],
) -> str:
    """获取同花顺个股基本面快照: 最新价、PE、PB、ROE、净利润、毛利率等。

    当分析 A 股时补充财务指标。优先使用 thsdk TCP 连接, 失败时
    自动使用带超时和日期校验的国内公开备用源。

    Args:
        ticker: A股代码。

    Returns:
        str: Markdown 格式的财务摘要。
    """
    return route_to_vendor("get_ths_financial_summary", ticker)


@tool
def get_ths_kline(
    ticker: Annotated[str, "A股代码, 如 600519.SH"],
    days: Annotated[int | None, "最近交易日数, 默认60"] = 60,
) -> str:
    """获取同花顺日线 K 线数据 (前复权)。

    Args:
        ticker: A股代码。
        days: 最近多少个交易日 (默认 60)。

    Returns:
        str: Markdown 表格形式的 K 线数据。
    """
    return route_to_vendor("get_ths_kline", ticker, days or 60)


# ── 通达信 (TDX) 工具 ─────────────────────────────────────────────────────────


@tool
def get_tdx_market_pulse() -> str:
    """获取通达信板块分类和市场结构数据。 ⚠️ 需要本地通达信终端运行。

    Returns:
        str: Markdown 格式的板块列表，或终端未运行时的降级提示。
    """
    return route_to_vendor("get_tdx_market_pulse")


@tool
def get_tdx_kline(
    ticker: Annotated[str, "股票代码, 如 600519.SH"],
    period: Annotated[str | None, "周期: 1d(日)/1w(周)/1mon(月)/1h(时)/5m(分), 默认 1d"] = "1d",
    count: Annotated[int | None, "K线根数, 默认60"] = 60,
) -> str:
    """获取通达信 K 线数据。 ⚠️ 需要本地通达信终端运行。

    Args:
        ticker: A股代码 (如 600519.SH)。
        period: K线周期。
        count: 返回根数。

    Returns:
        str: Markdown 表格。
    """
    return route_to_vendor("get_tdx_kline", ticker, period or "1d", count or 60)


@tool
def get_tdx_financial(
    ticker: Annotated[str, "股票代码, 如 600519.SH"],
) -> str:
    """获取通达信个股财务数据。 ⚠️ 需要本地通达信终端运行。

    Args:
        ticker: A股代码。

    Returns:
        str: Markdown 格式的财务数据。
    """
    return route_to_vendor("get_tdx_financial", ticker)


@tool
def get_tdx_formula(
    formula_name: Annotated[str, "公式名称, 如 MACD, KDJ, RSI, UPN(连续上涨)"],
    ticker: Annotated[str, "股票代码, 如 600519.SH"],
) -> str:
    """调用通达信技术指标 / 选股公式。 ⚠️ 需要本地通达信终端运行。

    Args:
        formula_name: 公式名称。
        ticker: 股票代码。

    Returns:
        str: Markdown 表格。
    """
    return route_to_vendor("get_tdx_formula", formula_name, ticker)
