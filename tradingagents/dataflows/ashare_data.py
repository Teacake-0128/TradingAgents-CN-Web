# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
A-Share data providers for TradingAgents.

Supports:
- akshare: Free, no API key required
- tushare: Requires free token from tushare.pro
"""

import logging
import pandas as pd
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class AShareDataError(Exception):
    """A-Share data fetcher error."""
    pass


class AShareDataProvider:
    """Base class for A-share data providers."""

    def __init__(self, vendor: str = "akshare"):
        """Initialize A-share data provider.

        Args:
            vendor: Data vendor (akshare or tushare).
        """
        self.vendor = vendor
        self.client = None

        if vendor == "akshare":
            self._init_akshare()
        elif vendor == "tushare":
            self._init_tushare()
        else:
            raise ValueError(f"Unsupported vendor: {vendor}")

    def _init_akshare(self):
        """Initialize akshare client."""
        try:
            import akshare as ak
            self.client = ak
            logger.info("A-share provider initialized: akshare")
        except ImportError:
            raise ImportError(
                "akshare not installed. Install with: pip install akshare"
            )

    def _init_tushare(self):
        """Initialize tushare client."""
        try:
            import tushare as ts
            token = self._get_tushare_token()
            if not token:
                raise ValueError("TUSHARE_TOKEN not set in environment")
            ts.set_token(token)
            self.client = ts.pro_api()
            logger.info("A-share provider initialized: tushare")
        except ImportError:
            raise ImportError(
                "tushare not installed. Install with: pip install tushare"
            )

    @staticmethod
    def _get_tushare_token() -> Optional[str]:
        """Get tushare token from environment."""
        import os
        return os.getenv("TUSHARE_TOKEN") or os.getenv("tushare_token")

    def get_stock_prices(
        self,
        ticker: str,
        start_date: str,
        end_date: str
    ) -> Optional[Dict[str, Any]]:
        """Get stock price data.

        Args:
            ticker: Stock code (e.g., "600519" for Moutai, "000001" for Ping An).
            start_date: Start date (YYYY-MM-DD).
            end_date: End date (YYYY-MM-DD).

        Returns:
            Dictionary with OHLCV data.
        """
        if self.vendor == "akshare":
            return self._get_stock_prices_akshare(ticker, start_date, end_date)
        elif self.vendor == "tushare":
            return self._get_stock_prices_tushare(ticker, start_date, end_date)

    def _get_stock_prices_akshare(
        self,
        ticker: str,
        start_date: str,
        end_date: str
    ) -> Optional[Dict[str, Any]]:
        """Get stock prices using akshare."""
        try:
            # Format ticker for akshare
            # Shanghai stocks start with 6, Shenzhen with 0 or 3
            if ticker.startswith("6"):
                symbol = f"{ticker}.SH"
            else:
                symbol = f"{ticker}.SZ"

            data = self.client.stock_zh_a_hist(
                symbol=re.sub(r"\.(SH|SZ|SS|BJ)$", "", ticker.upper()),
                period="daily",
                start_date=start_date.replace("-", ""),
                end_date=end_date.replace("-", ""),
                adjust="qfq"  # Forward adjusted
            )

            if data is None or data.empty:
                return None

            # Convert to dictionary format
            result = {
                "ticker": ticker,
                "data": []
            }

            for _, row in data.iterrows():
                result["data"].append({
                    "date": pd.Timestamp(row["日期"]).strftime("%Y-%m-%d"),
                    "open": float(row["开盘"]),
                    "high": float(row["最高"]),
                    "low": float(row["最低"]),
                    "close": float(row["收盘"]),
                    "volume": int(row["成交量"]),
                    "amount": float(row["成交额"]),
                })

            return result

        except Exception as e:
            logger.error(f"Error fetching stock prices (akshare): {e}")
            return None

    def _get_stock_prices_tushare(
        self,
        ticker: str,
        start_date: str,
        end_date: str
    ) -> Optional[Dict[str, Any]]:
        """Get stock prices using tushare."""
        try:
            # Get daily data
            df = self.client.daily(
                ts_code=ticker.upper(),
                start_date=start_date.replace("-", ""),
                end_date=end_date.replace("-", "")
            )

            if df is None or df.empty:
                return None

            result = {
                "ticker": ticker,
                "data": []
            }

            for _, row in df.iterrows():
                result["data"].append({
                    "date": row["trade_date"],
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["vol"]),
                    "amount": float(row["amount"]),
                })

            return result

        except Exception as e:
            logger.error(f"Error fetching stock prices (tushare): {e}")
            return None

    def get_fundamentals(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Get fundamental data for a stock.

        Args:
            ticker: Stock code.

        Returns:
            Dictionary with fundamental metrics.
        """
        if self.vendor == "akshare":
            return self._get_fundamentals_akshare(ticker)
        elif self.vendor == "tushare":
            return self._get_fundamentals_tushare(ticker)

    def _get_fundamentals_akshare(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Get fundamentals using akshare."""
        try:
            result = {}

            # Get basic information
            stock_info = self.client.stock_individual_info_em(symbol=ticker)
            if stock_info is not None:
                for _, row in stock_info.iterrows():
                    result[row["item"]] = row["value"]

            # Get financial indicators
            indicators = self.client.stock_financial_analysis_indicator(symbol=ticker)
            if indicators is not None and not indicators.empty:
                latest = indicators.iloc[-1]
                result.update({
                    "roe": float(latest.get("净资产收益率", 0)),
                    "roa": float(latest.get("总资产净利率", 0)),
                    "gross_margin": float(latest.get("销售毛利率", 0)),
                    "net_margin": float(latest.get("销售净利率", 0)),
                    "debt_ratio": float(latest.get("资产负债率", 0)),
                    "current_ratio": float(latest.get("流动比率", 0)),
                    "quick_ratio": float(latest.get("速动比率", 0)),
                })

            # Get valuation data
            valuation = self.client.stock_a_indicator_lg(symbol=ticker)
            if valuation is not None and not valuation.empty:
                latest = valuation.iloc[-1]
                result.update({
                    "pe": float(latest.get("pe", 0)),
                    "pb": float(latest.get("pb", 0)),
                    "ps": float(latest.get("ps", 0)),
                    "market_cap": float(latest.get("total_mv", 0)),
                })

            return result if result else None

        except Exception as e:
            logger.error(f"Error fetching fundamentals (akshare): {e}")
            return None

    def _get_fundamentals_tushare(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Get fundamentals using tushare."""
        try:
            result = {}

            # Get basic information
            basic_info = self.client.stock_basic(ts_code=ticker.upper())
            if basic_info is not None and not basic_info.empty:
                info = basic_info.iloc[0]
                result.update({
                    "name": info["name"],
                    "industry": info["industry"],
                    "list_date": info["list_date"],
                })

            # Get daily basic indicators (PE, PB, etc.)
            df_basic = self.client.daily_basic(
                ts_code=ticker.upper(),
                trade_date=datetime.now().strftime("%Y%m%d")
            )
            if df_basic is not None and not df_basic.empty:
                basic = df_basic.iloc[0]
                result.update({
                    "pe": float(basic.get("pe", 0)),
                    "pe_ttm": float(basic.get("pe_ttm", 0)),
                    "pb": float(basic.get("pb", 0)),
                    "ps": float(basic.get("ps", 0)),
                    "ps_ttm": float(basic.get("ps_ttm", 0)),
                    "total_mv": float(basic.get("total_mv", 0)),
                    "circ_mv": float(basic.get("circ_mv", 0)),
                })

            return result if result else None

        except Exception as e:
            logger.error(f"Error fetching fundamentals (tushare): {e}")
            return None

    def get_news(self, ticker: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Get news for a stock.

        Args:
            ticker: Stock code.
            limit: Maximum number of news items.

        Returns:
            List of news dictionaries.
        """
        if self.vendor == "akshare":
            return self._get_news_akshare(ticker, limit)
        elif self.vendor == "tushare":
            return self._get_news_tushare(ticker, limit)

    def _get_news_akshare(self, ticker: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Get news using akshare."""
        try:
            # Get stock news
            news_df = self.client.stock_news_em(symbol=ticker)
            if news_df is None or news_df.empty:
                return []

            news_list = []
            for _, row in news_df.head(limit).iterrows():
                news_list.append({
                    "title": row.get("新闻标题", ""),
                    "content": row.get("新闻内容", ""),
                    "publish_time": row.get("发布时间", ""),
                    "source": row.get("文章来源", ""),
                    "url": row.get("新闻链接", ""),
                })

            return news_list

        except Exception as e:
            logger.error(f"Error fetching news (akshare): {e}")
            return []

    def _get_news_tushare(self, ticker: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Get news using tushare."""
        try:
            # Get news
            news_df = self.client.news(
                src="sina",
                start_date=datetime.now().strftime("%Y-%m-%d"),
                end_date=datetime.now().strftime("%Y-%m-%d")
            )

            if news_df is None or news_df.empty:
                return []

            news_list = []
            for _, row in news_df.head(limit).iterrows():
                news_list.append({
                    "title": row.get("title", ""),
                    "content": row.get("content", ""),
                    "datetime": row.get("datetime", ""),
                    "source": "tushare",
                })

            return news_list

        except Exception as e:
            logger.error(f"Error fetching news (tushare): {e}")
            return []

    def get_market_index(self, index_code: str = "000001") -> Optional[Dict[str, Any]]:
        """Get market index data.

        Args:
            index_code: Index code (default: 000001 for SSE Composite).

        Returns:
            Dictionary with index data.
        """
        if self.vendor == "akshare":
            return self._get_market_index_akshare(index_code)
        elif self.vendor == "tushare":
            return self._get_market_index_tushare(index_code)

    def _get_market_index_akshare(self, index_code: str = "000001") -> Optional[Dict[str, Any]]:
        """Get market index using akshare."""
        try:
            # Get SSE Composite Index
            index_data = self.client.index_zh_a_hist(
                symbol=index_code,
                period="daily",
                start_date="20200101",
                end_date=datetime.now().strftime("%Y%m%d")
            )

            if index_data is None or index_data.empty:
                return None

            latest = index_data.iloc[-1]
            return {
                "index_code": index_code,
                "date": latest["日期"].strftime("%Y-%m-%d"),
                "close": float(latest["收盘"]),
                "change": float(latest["涨跌幅"]),
                "volume": int(latest["成交量"]),
                "amount": float(latest["成交额"]),
            }

        except Exception as e:
            logger.error(f"Error fetching market index (akshare): {e}")
            return None

    def _get_market_index_tushare(self, index_code: str = "000001") -> Optional[Dict[str, Any]]:
        """Get market index using tushare."""
        try:
            # Get index daily data
            df = self.client.index_daily(
                ts_code=f"{index_code}.SH",
                start_date="20200101",
                end_date=datetime.now().strftime("%Y%m%d")
            )

            if df is None or df.empty:
                return None

            latest = df.iloc[-1]
            return {
                "index_code": index_code,
                "date": latest["trade_date"],
                "close": float(latest["close"]),
                "change": float(latest["pct_chg"]),
                "volume": float(latest["vol"]),
                "amount": float(latest["amount"]),
            }

        except Exception as e:
            logger.error(f"Error fetching market index (tushare): {e}")
            return None


def get_ashare_provider(vendor: str = "akshare") -> AShareDataProvider:
    """Factory function to get A-share data provider.

    Args:
        vendor: Data vendor (akshare or tushare).

    Returns:
        AShareDataProvider instance.
    """
    return AShareDataProvider(vendor)