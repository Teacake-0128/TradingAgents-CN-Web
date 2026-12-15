# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""通达信 (TDX) 数据 vendor via tdxquant.

通达信是 A 股市场最广泛使用的行情终端之一, 其 Python SDK (tdxquant) 提供:
- K线数据 (日/周/月/分钟)
- 板块/行业分类
- 基本面财务数据
- 选股公式调用 (MACD, KDJ, 自定义公式等)

⚠️ 前置条件: 需要 **通达信金融终端** 在本地运行, tdxquant 通过 HTTP
连接本地终端的 ``tqcenter`` 服务获取数据。未运行终端时所有调用优雅降级。

安装: ``pip install tdxquant``
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence

from .errors import VendorNotConfiguredError

logger = logging.getLogger(__name__)

_TOP_N = 15

# ── Lazy client ───────────────────────────────────────────────────────────────

_tdx_client = None
_tdx_available: bool | None = None  # None = not yet probed


def _get_tdx():
    """Return a TdxAPI client, or raise VendorNotConfiguredError.

    Probes the connection on first call and caches the result — if the
    通达信 terminal is not running, all subsequent calls return the
    placeholder without retrying the network.
    """
    global _tdx_client, _tdx_available

    if _tdx_available is False:
        raise VendorNotConfiguredError("通达信终端未运行 — 跳过通达信数据")

    if _tdx_client is not None:
        return _tdx_client

    try:
        from tdxquant import TdxAPI
        base_url = os.getenv("TDX_BASE_URL", "http://127.0.0.1:17709")
        from .config import get_config
        _tdx_client = TdxAPI(base_url=base_url, timeout=min(30,max(1,float(get_config().get("a_share_timeout_seconds",8)))))
        # Quick probe
        health = _tdx_client.health()
        if health.get("status") != "ok":
            raise RuntimeError("通达信终端健康检查未通过")
        _tdx_available = True
        return _tdx_client
    except ImportError:
        _tdx_available = False
        raise VendorNotConfiguredError(
            "tdxquant is not installed. Run: pip install tdxquant"
        ) from None
    except Exception as exc:
        _tdx_available = False
        _tdx_client = None
        raise VendorNotConfiguredError(
            f"通达信终端连接失败 (请确认终端已启动且 tqcenter 运行中): {exc}"
        ) from exc


def _safe_tdx_call(fn, *args, **kwargs):
    """Call a tdxquant method; return data or placeholder string."""
    try:
        tdx = _get_tdx()
        return fn(tdx, *args, **kwargs)
    except VendorNotConfiguredError:
        return "<通达信终端未运行 — 请启动通达信金融终端以获取此数据>"
    except Exception as exc:
        logger.warning("TDX call failed (%s): %s", getattr(fn, "__name__", fn), exc)
        return f"<通达信数据不可用: {type(exc).__name__}>"


def _to_tdx_code(ticker: str) -> str:
    """Convert to 通达信 format: ``600519.SH``."""
    from .symbol_utils import detect_a_share_market
    t = ticker.strip().upper()
    market = detect_a_share_market(t)
    code = re.sub(r"\.(SS|SZ|SH|BJ)$", "", t)
    code = re.sub(r"^(SH|SZ|BJ)", "", code)
    if market:
        return f"{code}." + {"SSE": "SH", "SZSE": "SZ", "BJ": "BJ"}[market]
    # 港股: 00700 → 00700.HK (tdx format)
    if re.fullmatch(r"\d{5}", code):
        return f"{code}.HK"
    return t


# ── Public API ────────────────────────────────────────────────────────────────


def get_tdx_kline(ticker: str, period: str = "1d", count: int = 60) -> str:
    """通达信 K 线数据。

    Args:
        ticker: 股票代码, 如 "600519.SH", "000001.SZ".
        period: 周期 — "1m", "5m", "15m", "30m", "1h", "1d", "1w", "1mon".
        count: 返回根数.
    """
    code = _to_tdx_code(ticker)
    from datetime import datetime, timedelta
    from .config import get_config
    end = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
    start = (datetime.strptime(end,"%Y-%m-%d")-timedelta(days=max(30,min(int(count),1250)*2))).strftime("%Y%m%d")

    result = _safe_tdx_call(
        lambda tdx: tdx.get_kline(
            code=code, freq={"1d":"daily","1w":"weekly","1mon":"monthly"}.get(period,period),
            adjust="none", start_date=start, end_date=end.replace("-",""),
        )
    )
    if isinstance(result, str):
        if period not in {"1d","day","daily"}:return result
        from .ths_vendor import _ths_fallback_kline
        return _ths_fallback_kline(ticker,count).replace("同花顺不可用", "通达信终端不可用")

    try:
        df = result
        if df is None or df.empty:
            return f"<通达信: {code} 无 K 线数据>"

        lines = [
            f"## 通达信 K 线 — {code} (周期: {period}, 最近 {min(len(df), count)} 根)",
            "",
            "| 日期 | 开盘 | 最高 | 最低 | 收盘 | 成交量 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for _, row in df.tail(min(len(df), count)).iterrows():
            date = str(row.get("datetime", row.get("date", row.get("time", "?"))))[:10]
            o = row.get("open", "?")
            h = row.get("high", "?")
            l = row.get("low", "?")
            c = row.get("close", "?")
            v = row.get("volume", "?")
            lines.append(f"| {date} | {o} | {h} | {l} | {c} | {v} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<通达信K线解析失败: {exc}>"


def get_tdx_sectors() -> str:
    """通达信板块/行业分类列表。

    Returns all available sector/industry classifications.
    """
    result = _safe_tdx_call(lambda tdx: tdx.get_sector_list())
    if isinstance(result, str):
        return result

    try:
        df = result
        if df is None or df.empty:
            return "<通达信板块列表为空>"

        lines = [
            f"## 通达信板块列表 (共 {len(df)} 个)",
            "",
        ]
        # Show sector names
        for _, row in df.head(_TOP_N * 2).iterrows():
            name = row.get("sector_name", row.get("name", "?"))
            code = row.get("sector_code", row.get("code", ""))
            lines.append(f"- {name} ({code})")
        if len(df) > _TOP_N * 2:
            lines.append(f"- ... (共 {len(df)} 个板块)")
        return "\n".join(lines)
    except Exception as exc:
        return f"<通达信板块解析失败: {exc}>"


def get_tdx_financial(ticker: str) -> str:
    """通达信个股基本面财务数据。

    Args:
        ticker: A股代码, 如 "600519.SH".
    """
    code = _to_tdx_code(ticker)

    from datetime import datetime
    from .config import get_config
    end = get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
    result = _safe_tdx_call(
        lambda tdx: tdx.get_financial([code], end_date=end.replace("-",""), report_type="announce_time")
    )
    if isinstance(result, str):
        from datetime import datetime
        from .config import get_config
        from .a_share_vendor import get_a_share_fundamentals
        try:
            day=get_config().get("analysis_date") or datetime.now().strftime("%Y-%m-%d")
            return "通达信终端不可用；以下为独立公共来源，非通达信数据。\n"+get_a_share_fundamentals(ticker,day)
        except Exception as exc:
            from tradingagents.graph.control import RunPaused
            if isinstance(exc,RunPaused):raise
            return result

    try:
        df = result
        if df is None or df.empty:
            return f"<通达信: {code} 无财务数据>"

        recent = df.iloc[-1] if len(df) > 0 else df.iloc[0]
        lines = [
            f"## 通达信财务数据 — {code}",
            "",
            "| 指标 | 数值 |",
            "| --- | --- |",
        ]
        for col in df.columns[:15]:
            val = recent.get(col, "N/A")
            if val is None or str(val).strip().upper() in ("NONE", ""):
                val = "N/A"
            lines.append(f"| {col} | {val} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<通达信财务解析失败: {exc}>"


def get_tdx_formula(formula_name: str, ticker: str) -> str:
    """调用通达信选股/技术指标公式。

    Args:
        formula_name: 公式名称, 如 "MACD", "KDJ", "RSI", "UPN" (连续上涨).
        ticker: 股票代码.
    """
    code = _to_tdx_code(ticker)

    result = _safe_tdx_call(
        lambda tdx: tdx.formula_xg(name=formula_name, code=code) if callable(getattr(tdx,"formula_xg",None)) else "<通达信公式不可用: 当前 tdxquant 版本未提供公式执行接口>"
    )
    if isinstance(result, str):
        return result

    try:
        df = result
        if df is None or df.empty:
            return f"<通达信公式 {formula_name}: {code} 无结果>"

        lines = [
            f"## 通达信公式 {formula_name} — {code}",
            "",
            f"结果: {len(df)} 条",
            "",
        ]
        # Show first few rows
        cols = list(df.columns)[:8]
        header = "| " + " | ".join(cols) + " |"
        sep = "| " + " | ".join(["---"] * len(cols)) + " |"
        lines.extend([header, sep])
        for _, row in df.head(5).iterrows():
            vals = " | ".join(str(row.get(c, "")) for c in cols)
            lines.append(f"| {vals} |")
        return "\n".join(lines)
    except Exception as exc:
        return f"<通达信公式结果解析失败: {exc}>"


def get_tdx_market_pulse() -> str:
    """通达信一站式市场脉搏: 板块列表 + 选股公式样例。

    因为通达信必须本地终端运行, 此函数比同花顺轻量 — 仅提供板块结构快照。
    当终端未运行时静默降级为空字符串。
    """
    parts = ["# 通达信市场数据\n"]

    sectors = _safe_tdx_call(lambda tdx: get_tdx_sectors())
    if isinstance(sectors, str) and "未运行" in str(sectors):
        return f"<{sectors}>"
    elif isinstance(sectors, str):
        parts.append(sectors)

    if len(parts) == 1:
        return "<通达信终端未运行, 跳过>"

    parts.append("\n> 数据来源: 通达信 TDX via tdxquant")
    return "\n\n".join(parts)
