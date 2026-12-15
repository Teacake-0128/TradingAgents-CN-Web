# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
A-share market data vendor via Sina Finance (新浪财经) API.

No API key required. No rate limits for reasonable usage.
Covers Shanghai (60xxxx, 688xxx) and Shenzhen (00xxxx, 30xxxx).
Uses only ``requests`` — zero extra dependencies.
"""

import json
import re
from datetime import datetime, timedelta
from typing import Annotated
from threading import RLock
from functools import wraps

import pandas as pd
import requests

from .symbol_utils import detect_a_share_market

SINA_HEADERS = {"Referer": "https://finance.sina.com.cn"}


def _resolve_a_share(symbol: str) -> tuple[str, str]:
    """Resolve to (pure_6digit_code, sina_prefix).

    sina_prefix is ``sh`` for Shanghai or ``sz`` for Shenzhen.
    """
    s = symbol.strip().upper()
    # Strip known suffixes
    for sfx in (".SS", ".SZ", ".SH"):
        if s.endswith(sfx):
            s = s[: -len(sfx)]
    # Strip prefixes
    for pfx in ("SH", "SZ"):
        if s.startswith(pfx) and re.fullmatch(r"\d{6}", s[2:]):
            s = s[2:]

    market = detect_a_share_market(s)
    if market == "SSE":
        return s, "sh"
    elif market == "SZSE":
        return s, "sz"
    else:
        return s, "sh"  # guess Shanghai


def _fetch_sina_history(code: str, prefix: str, datalen: int = 1024) -> pd.DataFrame:
    """Fetch historical daily K-line data from Sina Finance.

    Returns a DataFrame with columns: Date, Open, High, Low, Close, Volume.
    """
    url = (
        f"https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData"
        f"?symbol={prefix}{code}&scale=240&ma=no&datalen={datalen}"
    )
    resp = requests.get(url, headers=SINA_HEADERS, timeout=15)
    resp.raise_for_status()
    rows = resp.json()
    if not rows or not isinstance(rows, list):
        raise ValueError(f"Empty or invalid response for {prefix}{code}")

    df = pd.DataFrame(rows)
    df = df.rename(columns={
        "day": "Date",
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "volume": "Volume",
    })
    for col in ["Open", "High", "Low", "Close"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    if "Volume" in df.columns:
        df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce").astype("int64")

    df["Date"] = pd.to_datetime(df["Date"])
    df = df.set_index("Date").sort_index()
    return df


def get_efinance_stock_data(
    symbol: Annotated[str, "ticker symbol of the A-share stock (e.g. 600963)"],
    start_date: Annotated[str, "Start date in yyyy-mm-dd format"],
    end_date: Annotated[str, "End date in yyyy-mm-dd format"],
) -> str:
    """Fetch A-share OHLCV data via Sina Finance (新浪财经)."""
    datetime.strptime(start_date, "%Y-%m-%d")
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")

    code, prefix = _resolve_a_share(symbol)
    display = f"{code}.{'SS' if prefix == 'sh' else 'SZ'}"

    try:
        df = _fetch_sina_history(code, prefix, datalen=1024)
    except Exception as e:
        from .errors import VendorRateLimitError
        raise VendorRateLimitError(f"Sina Finance failed for {code}: {e}") from e

    if df.empty:
        from .errors import NoMarketDataError
        raise NoMarketDataError(
            symbol=symbol, canonical=display,
            detail=f"no A-share data rows between {start_date} and {end_date}",
        )

    # Filter to the requested date range
    df = df[(df.index >= start_date) & (df.index <= end_date)]
    if df.empty:
        # Try wider range — the stock might have been suspended
        df = _fetch_sina_history(code, prefix, datalen=1024)
        df = df[(df.index >= start_date) & (df.index <= end_date)]

    if df.empty:
        from .errors import NoMarketDataError
        raise NoMarketDataError(
            symbol=symbol, canonical=display,
            detail=f"no rows in range {start_date} to {end_date} (stock may be suspended)",
        )

    # Round prices
    for col in ["Open", "High", "Low", "Close"]:
        if col in df.columns:
            df[col] = df[col].round(2)

    csv_string = df.to_csv()

    header = (
        f"# Stock data for {display} from {start_date} to {end_date}\n"
        f"# Total records: {len(df)}\n"
        f"# Data retrieved on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"# Source: 新浪财经 (Sina Finance)\n\n"
    )
    return header + csv_string


def get_efinance_indicators(
    symbol: Annotated[str, "ticker symbol of the A-share stock"],
    indicator: Annotated[str, "technical indicator to analyze"],
    curr_date: Annotated[str, "The current trading date, YYYY-mm-dd"],
    look_back_days: Annotated[int, "how many days to look back"],
) -> str:
    """Compute technical indicators for A-share stocks using Sina data + stockstats."""
    from stockstats import wrap as ss_wrap

    code, prefix = _resolve_a_share(symbol)
    dt = datetime.strptime(curr_date, "%Y-%m-%d")
    start = (dt - timedelta(days=look_back_days + 90)).strftime("%Y-%m-%d")

    try:
        raw = _fetch_sina_history(code, prefix, datalen=look_back_days + 150)
    except Exception as e:
        from .errors import VendorRateLimitError
        raise VendorRateLimitError(f"Sina Finance failed: {e}") from e

    if raw.empty:
        from .errors import NoMarketDataError
        raise NoMarketDataError(symbol=symbol, canonical=code, detail="no indicator data")

    # stockstats expects lowercase columns
    raw = raw.rename(columns={
        "Open": "open", "High": "high", "Low": "low",
        "Close": "close", "Volume": "volume",
    })

    # Wrap with stockstats to get indicator access
    df = ss_wrap(raw)

    # Build result string with indicator values for each date in range
    result_parts = []
    current = dt
    before = dt - timedelta(days=look_back_days)
    while current >= before:
        date_str = current.strftime("%Y-%m-%d")
        try:
            if date_str in df.index:
                val = df.loc[date_str, indicator]
                result_parts.append(f"{date_str}: {val}")
            else:
                result_parts.append(f"{date_str}: N/A (no trading data)")
        except KeyError:
            result_parts.append(f"{date_str}: N/A")
        current -= timedelta(days=1)

    ind_descriptions = {
        "rsi": "RSI: Measures momentum to flag overbought (>70) / oversold (<30) conditions.",
        "macd": "MACD: Momentum indicator via EMA differences. Crossovers signal trend changes.",
        "close_50_sma": "50 SMA: Medium-term trend direction and dynamic support/resistance.",
        "close_200_sma": "200 SMA: Long-term trend benchmark.",
        "close_10_ema": "10 EMA: Responsive short-term average for quick momentum shifts.",
        "boll": "Bollinger Middle: 20 SMA basis for Bollinger Bands.",
        "boll_ub": "Bollinger Upper Band: Potential overbought / breakout zone.",
        "boll_lb": "Bollinger Lower Band: Potential oversold zone.",
        "atr": "ATR: Average True Range — measures volatility for stop-loss placement.",
        "vwma": "VWMA: Volume-weighted moving average.",
        "mfi": "MFI: Money Flow Index — buying/selling pressure using price + volume.",
    }

    return (
        f"## {indicator} values from {before.strftime('%Y-%m-%d')} to {curr_date}:\n\n"
        + "\n".join(result_parts)
        + "\n\n"
        + ind_descriptions.get(indicator, f"Technical indicator: {indicator}")
    )


_BS_LOCK = RLock()

def _serialized_bs(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with _BS_LOCK:
            return fn(*args, **kwargs)
    return wrapped

def _bs_disclosed(frame, curr_date):
    if frame is None or frame.empty or "pubDate" not in frame.columns:
        return pd.DataFrame()
    dates = pd.to_datetime(frame["pubDate"], errors="coerce")
    return frame[dates <= pd.Timestamp(curr_date)]

def _eligible_quarters(curr_date):
    day = datetime.strptime(curr_date, "%Y-%m-%d")
    for year in range(day.year, day.year - 3, -1):
        yield year, [quarter for quarter in (4,3,2,1) if year < day.year or quarter <= (day.month-1)//3+1]

# ── Fundamental data via baostock ───────────────────────────────────────────

def _bs_login():
    import baostock as bs
    response = bs.login()
    if response.error_code != "0":
        raise RuntimeError("Baostock login failed")


def _bs_logout():
    import baostock as bs
    bs.logout()


def _bs_code(symbol: str) -> str:
    """Convert to baostock format: sh.600963 or sz.000001."""
    code, prefix = _resolve_a_share(symbol)
    return f"{prefix}.{code}"


@_serialized_bs
def get_efinance_fundamentals(
    symbol: Annotated[str, "ticker symbol of the A-share stock"],
    curr_date: Annotated[str, "Current date, YYYY-mm-dd"],
) -> str:
    """Fetch A-share fundamentals (PE, PB, ROE, etc.) via baostock."""
    import baostock as bs

    bs_code = _bs_code(symbol)
    year = curr_date[:4]

    try:
        _bs_login()

        # Query stock basics
        rs = bs.query_stock_basic(code=bs_code)
        basic_df = rs.get_data() if rs.error_code == '0' else None

        # Query performance data for the current year
        parts = []
        parts.append(f"# Fundamental data for {bs_code} as of {curr_date}")
        parts.append(f"# Source: baostock (免费A股基本面数据)\n")

        # Try multiple quarters
        for yr, quarters in _eligible_quarters(curr_date):
            for q in quarters:
                profit_rs = bs.query_profit_data(code=bs_code, year=yr, quarter=q)
                if profit_rs.error_code == '0':
                    profit_df = _bs_disclosed(profit_rs.get_data(), curr_date)
                    if not profit_df.empty:
                        parts.append(f"## 盈利能力指标（非完整利润表） ({yr}Q{q})")
                        parts.append(profit_df.to_string(index=False))
                        parts.append("")
                        break  # Get one most recent quarter
            else:
                continue
            break

        for yr, quarters in _eligible_quarters(curr_date):
            for q in quarters:
                balance_rs = bs.query_balance_data(code=bs_code, year=yr, quarter=q)
                if balance_rs.error_code == '0':
                    balance_df = _bs_disclosed(balance_rs.get_data(), curr_date)
                    if not balance_df.empty:
                        parts.append(f"## 资产负债指标（非完整资产负债表） ({yr}Q{q})")
                        parts.append(balance_df.to_string(index=False))
                        parts.append("")
                        break
            else:
                continue
            break

        # Stock basic info (PE, PB, etc.)
        if basic_df is not None and not basic_df.empty:
            parts.append("## 股票基本信息")
            parts.append(basic_df.to_string(index=False))
            parts.append("")

        if len(parts) <= 3:  # Only header lines, no real data
            _bs_logout()
            from .errors import NoMarketDataError
            raise NoMarketDataError(
                symbol=symbol, canonical=bs_code,
                detail="no fundamental data available from baostock",
            )

        _bs_logout()
        return "\n".join(parts)

    except Exception:
        try:
            _bs_logout()
        except Exception:
            pass
        raise


def get_efinance_balance_sheet(
    symbol: Annotated[str, "ticker symbol"],
    curr_date: Annotated[str, "Current date, YYYY-mm-dd"],
) -> str:
    return get_efinance_fundamentals(symbol, curr_date)


@_serialized_bs
def get_efinance_cashflow(
    symbol: Annotated[str, "ticker symbol"],
    curr_date: Annotated[str, "Current date, YYYY-mm-dd"],
) -> str:
    import baostock as bs

    bs_code = _bs_code(symbol)
    parts = []
    parts.append(f"# Cash flow data for {bs_code}")
    parts.append(f"# Source: baostock\n")

    try:
        _bs_login()
        for yr, quarters in _eligible_quarters(curr_date):
            for q in quarters:
                rs = bs.query_cash_flow_data(code=bs_code, year=yr, quarter=q)
                if rs.error_code == '0':
                    df = _bs_disclosed(rs.get_data(), curr_date)
                    if not df.empty:
                        parts.append(f"## 现金流量比率（非完整现金流量表） ({yr}Q{q})")
                        parts.append(df.to_string(index=False))
                        _bs_logout()
                        return "\n".join(parts)
        _bs_logout()
        from .errors import NoMarketDataError
        raise NoMarketDataError(symbol=symbol, canonical=bs_code, detail="no cashflow data")
    except Exception:
        try:
            _bs_logout()
        except Exception:
            pass
        raise


@_serialized_bs
def get_efinance_income_statement(
    symbol: Annotated[str, "ticker symbol"],
    curr_date: Annotated[str, "Current date, YYYY-mm-dd"],
) -> str:
    import baostock as bs

    bs_code = _bs_code(symbol)
    parts = []
    parts.append(f"# Income statement for {bs_code}")
    parts.append(f"# Source: baostock\n")

    try:
        _bs_login()
        for yr, quarters in _eligible_quarters(curr_date):
            for q in quarters:
                rs = bs.query_profit_data(code=bs_code, year=yr, quarter=q)
                if rs.error_code == '0':
                    df = _bs_disclosed(rs.get_data(), curr_date)
                    if not df.empty:
                        parts.append(f"## 盈利能力指标（非完整利润表） ({yr}Q{q})")
                        parts.append(df.to_string(index=False))
                        _bs_logout()
                        return "\n".join(parts)
        _bs_logout()
        from .errors import NoMarketDataError
        raise NoMarketDataError(symbol=symbol, canonical=bs_code, detail="no income data")
    except Exception:
        try:
            _bs_logout()
        except Exception:
            pass
        raise
