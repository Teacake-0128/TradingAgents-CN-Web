# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""同花顺 (TongHuaShun / Hithink) data vendor via thsdk + akshare.

Primary backend: **thsdk** — optional native TCP SDK, isolated with a hard
deadline. Availability depends on guest/account access. Independent public
Sina/Tencent/Eastmoney sources supply bounded fallbacks for daily data.

Data categories:
- **实时新闻** — 同花顺 7×24 快讯, 比 Yahoo Finance 更快更本地化
- **概念/行业板块** — 排名、成分股
- **问财 NLP** — 自然语言查询 ("涨停", "市盈率<20")
- **K线/行情** — A股/港股/美股/期货/外汇
- **市场数据** — 个股基本面快照

Auth: thsdk 游客模式无需配置, 自动连接。如需稳定服务可设:
  ``THS_USERNAME`` / ``THS_PASSWORD`` / ``THS_MAC`` 环境变量.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from .errors import VendorNotConfiguredError

logger = logging.getLogger(__name__)

# ── Top-N bounds ──────────────────────────────────────────────────────────────

_TOP_N = 15  # max boards / news items returned per call

# ── THS code helpers ──────────────────────────────────────────────────────────

# THS uses 4-char market prefix + 6-digit code for A-shares.
_MARKET_PREFIX = {
    "SSE": "USHA",   # 上海
    "SZSE": "USZA",  # 深圳
    "BJ": "USTM",    # 北交所
}


def _to_ths_code(ticker: str) -> str | None:
    """Convert a user-facing A-share ticker to a THS ``USHA600519`` code.

    Returns None when the ticker doesn't look like an A-share.
    """
    from .symbol_utils import detect_a_share_market

    market = detect_a_share_market(ticker)
    code = re.sub(r"\.(SS|SZ|SH|BJ)$", "", ticker.strip().upper())
    code = re.sub(r"^(SH|SZ|BJ)", "", code)
    if not market or not re.fullmatch(r"\d{6}", code):
        return None
    prefix = _MARKET_PREFIX.get(market, "USHA")
    return f"{prefix}{code}"


# Native SDK access is exclusively through the bounded process bridge.

def _safe_ths_call(method, *args, **kwargs):
    """Isolate the native SDK so failed TCP calls have a hard deadline."""
    import json
    import subprocess
    import sys
    from datetime import datetime
    from io import StringIO
    from pathlib import Path
    import pandas as pd
    from .config import get_config
    from .sdk_bridge import ALLOWED_METHODS
    from tradingagents.graph.control import check_pause
    from tradingagents.utils.request_cache import cached_request
    check_pause()
    if method not in ALLOWED_METHODS:
        return "<同花顺数据不可用: 不支持的 SDK 方法>"
    def encode(value):
        return {"datetime": value.isoformat()} if isinstance(value, datetime) else value
    request = json.dumps({"method": method, "args": [encode(v) for v in args],
                          "kwargs": {k: encode(v) for k, v in kwargs.items()}}, ensure_ascii=False)
    timeout = min(30, max(1, float(get_config().get("a_share_timeout_seconds", 8))))
    def fetch():
        try:
            process = subprocess.run(
                [sys.executable, "-m", "tradingagents.dataflows.sdk_bridge"],
                input=request, capture_output=True, text=True, timeout=timeout,
                cwd=Path(__file__).resolve().parents[2],
            )
            lines = [line[11:] for line in process.stdout.splitlines() if line.startswith("SDK_RESULT ")]
            return json.loads(lines[-1]) if lines else {"ok": False, "error": "ProcessError"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Timeout"}
    payload = cached_request(("ths-sdk", request), fetch)
    check_pause()
    if not payload.get("ok"):
        return f"<同花顺数据不可用: {payload.get('error', 'SDKError')}>"
    try:
        frame = pd.read_json(StringIO(payload["frame"]), orient="split")
        return frame if not frame.empty else "<同花顺数据不可用: 空响应>"
    except (ValueError, KeyError):
        return "<同花顺数据不可用: 响应格式变化>"


# ── Public API ────────────────────────────────────────────────────────────────


def get_ths_news(top_n: int = _TOP_N) -> str:
    """同花顺 7×24 实时快讯 — A股市场最快新闻源。

    Returns formatted markdown, one headline per line with timestamp + summary.
    """
    df = _safe_ths_call("news")
    if isinstance(df, str):
        # Fallback to akshare global news
        return _ths_fallback_news(top_n)

    try:
        lines = [
            f"## 同花顺 7×24 快讯 (最新 {min(len(df), top_n)} 条)",
            "",
        ]
        for _, row in df.head(top_n).iterrows():
            title = str(row.get("Title", "")).strip()
            props = str(row.get("Properties", ""))
            # Extract summary from Properties field
            summ = ""
            for part in props.split("\n"):
                if part.startswith("summ="):
                    summ = part[5:].strip()
                    break
            source = ""
            for part in props.split("\n"):
                if part.startswith("source="):
                    source = part[7:].strip()
                    break

            line = f"- **{title}**"
            if summ:
                line += f" — {summ[:200]}"
            if source:
                line += f"  *(来源: {source})*"
            lines.append(line)

        return "\n".join(lines)
    except Exception as exc:
        return f"<同花顺新闻解析失败: {exc}>"


def _ths_fallback_news(top_n: int) -> str:
    """HTTP news fallback with validated dates and bounded requests."""
    from datetime import datetime
    from .config import get_config
    from .a_share_vendor import get_a_share_global_news
    end = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
    return get_a_share_global_news(end, 7, top_n)


def get_ths_concept_boards(top_n: int = _TOP_N) -> str:
    """同花顺概念板块列表（含代码）。

    Returns a formatted markdown table of concept board names and codes.
    For live ranking with % change / fund flow, use ``get_ths_market_pulse``.
    """
    df = _safe_ths_call("ths_concept")
    if isinstance(df, str):
        return df

    try:
        lines = [
            f"## 同花顺概念板块 (共 {len(df)} 个，显示前 {min(len(df), top_n)} 个)",
            "",
            "| 序号 | 概念名称 | THS代码 |",
            "| --- | --- | --- |",
        ]
        for i, (_, row) in enumerate(df.head(top_n).iterrows(), 1):
            name = row.get("名称", row.get("name", "?"))
            code = row.get("代码", row.get("code", "?"))
            lines.append(f"| {i} | {name} | {code} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<同花顺概念板块解析失败: {exc}>"


def get_ths_industry_boards(top_n: int = _TOP_N) -> str:
    """同花顺行业板块列表（含代码）."""
    df = _safe_ths_call("ths_industry")
    if isinstance(df, str):
        return df

    try:
        lines = [
            f"## 同花顺行业板块 (共 {len(df)} 个，显示前 {min(len(df), top_n)} 个)",
            "",
            "| 序号 | 行业名称 | THS代码 |",
            "| --- | --- | --- |",
        ]
        for i, (_, row) in enumerate(df.head(top_n).iterrows(), 1):
            name = row.get("名称", row.get("name", "?"))
            code = row.get("代码", row.get("code", "?"))
            lines.append(f"| {i} | {name} | {code} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<同花顺行业板块解析失败: {exc}>"


def get_ths_block_constituents(block_code: str, top_n: int = 30) -> str:
    """获取同花顺板块的成分股列表。

    Args:
        block_code: 板块代码, 如 ``URFI885580`` (足球概念).
        top_n: 最大返回数量.
    """
    df = _safe_ths_call("block_constituents", block_code)
    if isinstance(df, str):
        return df

    try:
        lines = [
            f"## 板块 {block_code} 成分股 (前 {min(len(df), top_n)} 只)",
            "",
            "| 序号 | 代码 | 名称 |",
            "| --- | --- | --- |",
        ]
        for i, (_, row) in enumerate(df.head(top_n).iterrows(), 1):
            code = row.get("Code", row.get("code", "?"))
            name = row.get("Name", row.get("name", "?"))
            lines.append(f"| {i} | {code} | {name} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<成分股解析失败: {exc}>"


def get_ths_wencai(condition: str, top_n: int = 20) -> str:
    """同花顺问财 — 自然语言选股。

    Args:
        condition: 自然语言条件, 如 "市盈率小于20且市净率小于2",
                   "涨停", "连续5日上涨", "医药行业市值前10".
        top_n: 最大返回数量.
    """
    df = _safe_ths_call("wencai_nlp", condition)
    if isinstance(df, str):
        # A failed natural-language query must stay unavailable.
        return _ths_fallback_wencai(condition, top_n)

    try:
        lines = [
            f"## 问财选股: {condition} (前 {min(len(df), top_n)} 只)",
            "",
        ]
        # wencai returns columns like: code, name, price, change_pct, ...
        cols = list(df.columns)
        header = "| " + " | ".join(cols[:8]) + " |"
        sep = "| " + " | ".join(["---"] * min(len(cols), 8)) + " |"
        lines.extend([header, sep])
        for _, row in df.head(top_n).iterrows():
            vals = " | ".join(str(row.get(c, "")) for c in cols[:8])
            lines.append(f"| {vals} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<问财查询失败: {exc}>"


def get_ths_market_pulse() -> str:
    """一站式 A 股市场脉搏: 实时快讯 + 概念板块 + 行业板块速览。

    Designed for direct prompt injection into the News Analyst / Sentiment
    Analyst when analysing A-share stocks. Returns a compact markdown block.
    """
    parts = ["# 同花顺 A 股市场脉搏\n"]

    # 1. Real-time news (most time-sensitive).
    try:
        news = get_ths_news(8)
        if "不可用" not in str(news):
            parts.append(news)
    except Exception as exc:
        logger.warning("THS news in market_pulse failed: %s", exc)
        parts.append(f"> ⚠️ 同花顺快讯暂不可用 ({exc})")

    # 2. Concept + industry board quick-look (top 5 each, compact).
    try:
        concept_df = _safe_ths_call("ths_concept")
        industry_df = _safe_ths_call("ths_industry")

        if not isinstance(concept_df, str) and not isinstance(industry_df, str):
            lines = ["## 概念板块 Top 5", ""]
            for _, row in concept_df.head(5).iterrows():
                name = row.get("名称", "?")
                lines.append(f"- {name}")
            lines.append("")
            lines.append("## 行业板块 Top 5")
            for _, row in industry_df.head(5).iterrows():
                name = row.get("名称", "?")
                lines.append(f"- {name}")
            parts.append("\n".join(lines))
        else:
            parts.append("> ⚠️ 板块数据暂不可用")
    except Exception as exc:
        logger.warning("THS boards in market_pulse failed: %s", exc)

    if len(parts) == 1:
        return "<同花顺市场数据不可用 — 请检查网络或 thsdk 连接>"

    parts.append(
        "\n> 数据来源: 同花顺 Hithink via thsdk — "
        "实时快讯 + 概念/行业板块, 反映 A 股市场当前情绪和热点方向。"
    )
    return "\n\n".join(parts)


def get_ths_financial_summary(ticker: str) -> str:
    """同花顺个股基本面快照。

    Uses thsdk ``market_data_cn`` with common query keys: 总市值, PE, PB,
    净利润, 营收, ROE, 股息率, etc. Falls back to independent domestic sources when unavailable.

    Args:
        ticker: A-share code (e.g. "600519" or "600519.SH").
    """
    ths_code = _to_ths_code(ticker)
    if ths_code is None:
        return f"<{ticker} 不是A股代码，跳过同花顺财务摘要>"

    # Query keys for a quick fundamental snapshot.
    query_keys = [
        "最新价", "涨跌幅", "总市值", "流通市值", "市盈率", "市净率",
        "净利润", "营业收入", "净资产收益率", "毛利率", "资产负债率",
        "股息率", "每股收益", "每股净资产", "所属行业", "主营业务",
    ]

    try:
        df = _safe_ths_call("market_data_cn", ths_code, ",".join(query_keys))
        if not isinstance(df, str) and any(key in df.columns and df[key].notna().any() for key in query_keys):
            lines = [
                f"## 同花顺基本面快照 — {ticker}",
                "",
                "| 指标 | 数值 |",
                "| --- | --- |",
            ]
            for key in query_keys:
                val = df.iloc[0].get(key, "N/A") if key in df.columns else "N/A"
                if val is None or str(val).strip().upper() in ("NONE", ""):
                    val = "N/A"
                lines.append(f"| {key} | {val} |")
            return "\n".join(lines)
    except Exception as exc:
        logger.warning("THS market_data_cn failed for %s: %s", ticker, exc)

    # Fallback: akshare
    return _ths_fallback_financial(ticker)


def _ths_fallback_financial(ticker: str) -> str:
    """Independent statements when the optional THS snapshot fails."""
    from datetime import datetime
    from .config import get_config
    from .a_share_vendor import get_a_share_fundamentals
    from tradingagents.graph.control import RunPaused
    try:
        end = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
        return get_a_share_fundamentals(ticker, end)
    except RunPaused:
        raise
    except Exception as exc:
        return f"<基本面数据不可用: {type(exc).__name__}>"


def get_ths_kline(ticker: str, days: int = 60) -> str:
    """获取同花顺 K 线数据（日线，前复权）。

    Args:
        ticker: A-share code (e.g. "600519", "600519.SH").
        days: 最近多少个交易日.
    """
    from datetime import datetime, timedelta

    ths_code = _to_ths_code(ticker)
    if ths_code is None:
        return f"<{ticker} 不是A股代码>"

    from .config import get_config
    end_day = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
    end = datetime.strptime(end_day, "%Y-%m-%d") + timedelta(days=1)
    start = end - timedelta(days=max(30, min(int(days), 500) * 2))

    df = _safe_ths_call(
        "klines", ths_code, start, end, adjust="forward", interval="day"
    )
    if isinstance(df, str):
        # Independent validated daily-data fallback
        return _ths_fallback_kline(ticker, days)

    try:
        import pandas as pd
        df = df.rename(columns={column: str(column).lower() for column in df.columns})
        df = df.rename(columns={"datetime": "time", "vol": "volume"})
        if not {"open", "high", "low", "close", "volume"}.issubset(df.columns) or not ({"time", "date"} & set(df.columns)):
            return _ths_fallback_kline(ticker, days)
        date_column = "time" if "time" in df.columns else "date"
        dates = pd.to_datetime(df[date_column], errors="coerce")
        df = df[(dates >= pd.Timestamp(start)) & (dates < pd.Timestamp(end))]
        numeric = df[["open", "high", "low", "close", "volume"]].apply(pd.to_numeric, errors="coerce")
        if df.empty or numeric.isna().any().any() or (numeric[["open", "high", "low", "close"]] <= 0).any().any():
            return _ths_fallback_kline(ticker, days)
        lines = [
            f"## 同花顺 K 线 — {ticker} (前复权，最近 {min(len(df), days)} 个交易日)",
            "",
            "成交量为 SDK 原始口径，单位未验证，不能直接与股数混用。",
            "| 日期 | 开盘 | 最高 | 最低 | 收盘 | 成交量 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for _, row in df.tail(days).iterrows():
            date = str(row.get("time", row.get("date", "?")))[:10]
            o = row.get("open", "?")
            h = row.get("high", "?")
            l = row.get("low", "?")
            c = row.get("close", "?")
            v = row.get("volume", "?")
            lines.append(f"| {date} | {o} | {h} | {l} | {c} | {v} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<K线解析失败: {exc}>"


# ── Independent fallbacks ─────────────────────────────────────────────────────────


def _ths_fallback_kline(ticker: str, days: int = 60) -> str:
    """Independent public price sources when the optional THS SDK fails."""
    from datetime import datetime, timedelta
    from .config import get_config
    from .a_share_vendor import load_a_share_ohlcv
    try:
        end = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
        start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=max(30,min(int(days),500)*2))).strftime("%Y-%m-%d")
        frame = load_a_share_ohlcv(ticker,start,end).tail(max(1,min(int(days),500)))
        return (f"## {ticker} 日线 / 同花顺不可用时的独立备用源\n来源: {frame.attrs.get('source')}；价格不复权；成交量单位: 股。\n"
                + frame.to_csv(index=False))
    except Exception as exc:
        from tradingagents.graph.control import RunPaused
        if isinstance(exc,RunPaused):raise
        return f"<K线数据不可用: {type(exc).__name__}>"


def _ths_fallback_wencai(condition: str, top_n: int = 20) -> str:
    """Do not substitute an unrelated market table for a failed query."""
    return f"<问财查询不可用: {condition}。同花顺 SDK 未返回有效查询结果。>"
