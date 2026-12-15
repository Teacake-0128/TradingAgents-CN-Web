# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Async data fetching module for TradingAgents.

Provides high-performance async data fetching with parallel requests.
"""

import asyncio
import logging
from datetime import datetime
from typing import Any, Coroutine, Dict, List, Optional, Set

try:
    import aiohttp
    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False

logger = logging.getLogger(__name__)


class AsyncDataFetcher:
    """High-performance async data fetcher."""

    def __init__(self, max_concurrent: int = 10, timeout: float = 30.0):
        """Initialize async fetcher.

        Args:
            max_concurrent: Maximum number of concurrent requests.
            timeout: Timeout for each request in seconds.
        """
        self.max_concurrent = max_concurrent
        self.timeout = timeout
        self.session: Optional[aiohttp.ClientSession] = None
        self.semaphore: Optional[asyncio.Semaphore] = None

    async def __aenter__(self):
        """Enter context manager."""
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Exit context manager."""
        await self.close()

    async def start(self):
        """Start the async session."""
        if not AIOHTTP_AVAILABLE:
            raise ImportError("aiohttp is required for async fetching. Install with: pip install aiohttp")

        if self.session is None:
            timeout = aiohttp.ClientTimeout(total=self.timeout)
            connector = aiohttp.TCPConnector(limit=self.max_concurrent)
            self.session = aiohttp.ClientSession(timeout=timeout, connector=connector)
            self.semaphore = asyncio.Semaphore(self.max_concurrent)
            logger.info(f"AsyncDataFetcher started: max_concurrent={self.max_concurrent}")

    async def close(self):
        """Close the async session."""
        if self.session and not self.session.closed:
            await self.session.close()
            self.session = None
            self.semaphore = None
            logger.info("AsyncDataFetcher closed")

    async def fetch_json(self, url: str, headers: Optional[Dict] = None) -> Optional[Dict]:
        """Fetch JSON data from URL.

        Args:
            url: URL to fetch.
            headers: Optional HTTP headers.

        Returns:
            JSON data or None if failed.
        """
        if self.session is None:
            await self.start()

        try:
            async with self.semaphore:
                async with self.session.get(url, headers=headers) as response:
                    if response.status == 200:
                        return await response.json()
                    else:
                        logger.warning(f"HTTP {response.status} for {url}")
                        return None
        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
            return None

    async def fetch_text(self, url: str, headers: Optional[Dict] = None) -> Optional[str]:
        """Fetch text data from URL.

        Args:
            url: URL to fetch.
            headers: Optional HTTP headers.

        Returns:
            Text data or None if failed.
        """
        if self.session is None:
            await self.start()

        try:
            async with self.semaphore:
                async with self.session.get(url, headers=headers) as response:
                    if response.status == 200:
                        return await response.text()
                    else:
                        logger.warning(f"HTTP {response.status} for {url}")
                        return None
        except Exception as e:
            logger.error(f"Error fetching {url}: {e}")
            return None

    async def fetch_multiple(
        self,
        tasks: List[Coroutine[Any, Any, Any]]
    ) -> List[Any]:
        """Fetch multiple URLs in parallel.

        Args:
            tasks: List of coroutine tasks to execute.

        Returns:
            List of results in the same order as tasks.
        """
        if not tasks:
            return []

        if self.session is None:
            await self.start()

        results = await asyncio.gather(*tasks, return_exceptions=True)
        return results


class BatchDataFetcher:
    """Batch data fetcher for multiple tickers."""

    def __init__(self, max_concurrent: int = 10):
        """Initialize batch fetcher.

        Args:
            max_concurrent: Maximum number of concurrent requests.
        """
        self.max_concurrent = max_concurrent
        self.fetcher = AsyncDataFetcher(max_concurrent=max_concurrent)

    async def __aenter__(self):
        """Enter context manager."""
        await self.fetcher.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Exit context manager."""
        await self.fetcher.close()

    async def fetch_stock_prices_batch(
        self,
        tickers: List[str],
        start_date: str,
        end_date: str
    ) -> Dict[str, Any]:
        """Fetch stock prices for multiple tickers in parallel.

        Args:
            tickers: List of ticker symbols.
            start_date: Start date (YYYY-MM-DD).
            end_date: End date (YYYY-MM-DD).

        Returns:
            Dictionary mapping ticker to price data.
        """
        if not AIOHTTP_AVAILABLE:
            # Fallback to synchronous fetching
            return await self._fallback_stock_prices(tickers, start_date, end_date)

        tasks = [
            self._fetch_single_stock(ticker, start_date, end_date)
            for ticker in tickers
        ]

        results = await self.fetcher.fetch_multiple(tasks)

        return {
            ticker: result
            for ticker, result in zip(tickers, results)
            if result and not isinstance(result, Exception)
        }

    async def _fetch_single_stock(
        self,
        ticker: str,
        start_date: str,
        end_date: str
    ) -> Optional[Dict]:
        """Fetch single stock data.

        This is a placeholder - implement based on your data source.
        """
        # Placeholder implementation
        # You would implement this based on your actual data source API
        url = f"https://api.example.com/stock/{ticker}?start={start_date}&end={end_date}"
        return await self.fetcher.fetch_json(url)

    async def _fallback_stock_prices(
        self,
        tickers: List[str],
        start_date: str,
        end_date: str
    ) -> Dict[str, Any]:
        """Fallback synchronous stock price fetching."""
        logger.info("Using synchronous fallback for stock data")
        results = {}

        # Import yfinance inside the function to avoid unnecessary imports
        try:
            import yfinance as yf

            for ticker in tickers:
                try:
                    stock = yf.Ticker(ticker)
                    data = stock.history(start=start_date, end=end_date)
                    results[ticker] = data.to_dict()
                except Exception as e:
                    logger.error(f"Error fetching {ticker}: {e}")
                    results[ticker] = None
        except ImportError:
            logger.error("yfinance not available for fallback")
            return {}

        return results

    async def fetch_news_batch(
        self,
        tickers: List[str],
        limit: int = 20
    ) -> Dict[str, List[Dict]]:
        """Fetch news for multiple tickers in parallel.

        Args:
            tickers: List of ticker symbols.
            limit: Number of news articles per ticker.

        Returns:
            Dictionary mapping ticker to news list.
        """
        tasks = [
            self._fetch_single_news(ticker, limit)
            for ticker in tickers
        ]

        results = await self.fetcher.fetch_multiple(tasks)

        return {
            ticker: result if result and not isinstance(result, Exception) else []
            for ticker, result in zip(tickers, results)
        }

    async def _fetch_single_news(
        self,
        ticker: str,
        limit: int
    ) -> Optional[List[Dict]]:
        """Fetch single ticker news.

        This is a placeholder - implement based on your data source.
        """
        # Placeholder implementation
        url = f"https://api.example.com/news/{ticker}?limit={limit}"
        result = await self.fetcher.fetch_json(url)
        return result.get('articles', []) if result else []

    async def fetch_fundamentals_batch(
        self,
        tickers: List[str]
    ) -> Dict[str, Dict]:
        """Fetch fundamentals for multiple tickers in parallel.

        Args:
            tickers: List of ticker symbols.

        Returns:
            Dictionary mapping ticker to fundamental data.
        """
        tasks = [
            self._fetch_single_fundamentals(ticker)
            for ticker in tickers
        ]

        results = await self.fetcher.fetch_multiple(tasks)

        return {
            ticker: result if result and not isinstance(result, Exception) else {}
            for ticker, result in zip(tickers, results)
        }

    async def _fetch_single_fundamentals(self, ticker: str) -> Optional[Dict]:
        """Fetch single ticker fundamentals.

        This is a placeholder - implement based on your data source.
        """
        # Placeholder implementation
        url = f"https://api.example.com/fundamentals/{ticker}"
        return await self.fetcher.fetch_json(url)


async def fetch_parallel(
    tasks: List[Coroutine[Any, Any, Any]],
    max_concurrent: int = 10
) -> List[Any]:
    """Execute multiple coroutines in parallel with concurrency control.

    Args:
        tasks: List of coroutines to execute.
        max_concurrent: Maximum number of concurrent tasks.

    Returns:
        List of results in the same order as tasks.

    Example:
        async def fetch_ticker(ticker):
            return await get_stock_data(ticker)

        tickers = ["AAPL", "GOOGL", "MSFT"]
        results = await fetch_parallel([fetch_ticker(t) for t in tickers])
    """
    semaphore = asyncio.Semaphore(max_concurrent)

    async def limited_execute(task):
        async with semaphore:
            return await task

    return await asyncio.gather(*[limited_execute(task) for task in tasks])


def run_async(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run a coroutine from synchronous code.

    Args:
        coro: Coroutine to execute.

    Returns:
        Result of the coroutine.

    Example:
        result = run_async(fetch_stock_prices("AAPL", "2024-01-01", "2024-01-31"))
    """
    try:
        # Python 3.7+
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # If there's already a running loop, create a new one
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(asyncio.run, coro)
                return future.result()
        else:
            return loop.run_until_complete(coro)
    except RuntimeError:
        # Python 3.10+
        return asyncio.run(coro)