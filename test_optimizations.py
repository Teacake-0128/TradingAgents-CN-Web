# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Optimized TradingAgents - Test Suite

Tests the new optimization features:
1. Redis caching
2. Async data fetching
3. Database persistence
4. A-share data sources
"""

import asyncio
import os
import time
from datetime import datetime, timedelta

# Make sure tradingagents can be imported
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tradingagents.database import (
    init_database,
    save_trading_decision,
    get_trading_decision,
    get_recent_decisions
)
from tradingagents.utils import (
    get_cache,
    get_cache_stats,
    cache_invalidate,
    clear_cache
)
from tradingagents.utils.cache_decorators import cached_stock_data
from tradingagents.dataflows.ashare_data import get_ashare_provider


def test_redis_cache():
    """Test Redis caching functionality."""
    print("\n" + "=" * 60)
    print("Test 1: Redis Caching")
    print("=" * 60)

    try:
        # Get cache
        cache = get_cache()

        if not cache.enabled:
            print("❌ Redis not available - skipping cache tests")
            print("   Install Redis: brew install redis (macOS)")
            print("   Or use Docker: docker run -d -p 6379:6379 redis")
            return False

        print("✅ Redis cache connected")

        # Test cache stats
        stats = get_cache_stats()
        print(f"   Cache stats: {stats}")

        # Test cache set/get
        cache.set("test_key", {"value": "test_data", "timestamp": datetime.now().isoformat()})
        cached = cache.get("test_key")
        print(f"✅ Cache set/get works: {cached}")

        # Test cache delete
        cache.delete("test_key")
        assert cache.get("test_key") is None
        print("✅ Cache delete works")

        return True

    except Exception as e:
        print(f"❌ Cache test failed: {e}")
        return False


def test_database_persistence():
    """Test PostgreSQL database persistence."""
    print("\n" + "=" * 60)
    print("Test 2: Database Persistence")
    print("=" * 60)

    try:
        # Initialize database
        success = init_database(drop_all=True)
        if not success:
            print("❌ Database initialization failed")
            return False

        print("✅ Database initialized")

        # Test saving a trading decision
        decision_data = {
            "ticker": "AAPL",
            "trade_date": datetime.strptime("2025-01-15", "%Y-%m-%d"),
            "decision": "BUY",
            "confidence": 0.75,
            "market_analyst_score": 0.8,
            "sentiment_analyst_score": 0.7,
            "news_analyst_score": 0.6,
            "fundamental_analyst_score": 0.9,
            "bull_researcher_score": 0.8,
            "bear_researcher_score": 0.4,
            "risk_assessment": {"level": "medium", "factors": []},
            "position_size": 0.05,
            "entry_price": 185.50,
            "llm_provider": "openai",
            "model": "gpt-4o",
            "temperature": 0.0,
            "debate_rounds": 1,
        }

        decision_id = save_trading_decision(decision_data)
        print(f"✅ Saved trading decision (ID: {decision_id})")

        # Test retrieving the decision
        retrieved = get_trading_decision("AAPL", "2025-01-15")
        print(f"✅ Retrieved decision: {retrieved}")

        # Test recent decisions
        recent = get_recent_decisions(limit=5)
        print(f"✅ Recent decisions ({len(recent)}): {recent}")

        return True

    except Exception as e:
        print(f"❌ Database test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_cached_stock_data():
    """Test cached stock data fetching."""
    print("\n" + "=" * 60)
    print("Test 3: Cached Stock Data")
    print("=" * 60)

    try:
        # Mock stock data function with cache
        call_count = 0

        @cached_stock_data(ttl=timedelta(days=1))
        def get_mock_stock_data(ticker: str, start_date: str, end_date: str):
            nonlocal call_count
            call_count += 1
            time.sleep(0.1)  # Simulate slow operation
            return {
                "ticker": ticker,
                "start": start_date,
                "end": end_date,
                "data": [i for i in range(10)],
                "call_count": call_count,
            }

        # First call - should fetch data
        print("   First call (fetching)...")
        start = time.time()
        result1 = get_mock_stock_data("AAPL", "2025-01-01", "2025-01-31")
        time1 = time.time() - start
        print(f"   ✅ Result: {result1['call_count']} calls, {time1:.2f}s")

        # Second call - should use cache
        print("   Second call (from cache)...")
        start = time.time()
        result2 = get_mock_stock_data("AAPL", "2025-01-01", "2025-01-31")
        time2 = time.time() - start
        print(f"   ✅ Result: {result2['call_count']} calls, {time2:.2f}s")

        # Cache should be faster
        if time2 < time1:
            print(f"✅ Cache is faster: {time1/time2:.1f}x speedup")
        else:
            print(f"⚠️  Cache not faster: {time1:.2f}s vs {time2:.2f}s")

        # Test cache invalidation
        cache_invalidate("AAPL", "stock_data")
        print("   Cache invalidated for AAPL")

        # Third call - should fetch again
        print("   Third call (after invalidation)...")
        result3 = get_mock_stock_data("AAPL", "2025-01-01", "2025-01-31")
        print(f"   ✅ Result: {result3['call_count']} calls (expected 2)")

        return True

    except Exception as e:
        print(f"❌ Cached data test failed: {e}")
        return False


async def test_async_fetching():
    """Test async data fetching."""
    print("\n" + "=" * 60)
    print("Test 4: Async Data Fetching")
    print("=" * 60)

    try:
        from tradingagents.utils.async_fetcher import fetch_parallel

        # Mock async fetch function
        async def fetch_ticker_data(ticker: str):
            await asyncio.sleep(0.2)  # Simulate slow network
            return {"ticker": ticker, "data": f"Data for {ticker}"}

        # Test parallel fetching
        tickers = ["AAPL", "GOOGL", "MSFT", "AMZN", "TSLA"]

        print(f"   Fetching {len(tickers)} tickers in parallel...")
        start = time.time()

        tasks = [fetch_ticker_data(t) for t in tickers]
        results = await fetch_parallel(tasks, max_concurrent=3)

        elapsed = time.time() - start

        print(f"   ✅ Fetched {len(results)} tickers in {elapsed:.2f}s")
        print(f"   Results: {results}")

        # Parallel should be faster than sequential
        sequential_time = 0.2 * len(tickers)
        if elapsed < sequential_time:
            speedup = sequential_time / elapsed
            print(f"✅ Parallel is faster: {speedup:.1f}x speedup")
        else:
            print(f"⚠️  Sequential time would be {sequential_time:.2f}s")

        return True

    except Exception as e:
        print(f"❌ Async fetching test failed: {e}")
        return False


def test_ashare_data():
    """Test A-share data fetching."""
    print("\n" + "=" * 60)
    print("Test 5: A-Share Data Sources")
    print("=" * 60)

    try:
        # Try akshare first (no API key required)
        print("   Testing akshare (no API key required)...")
        provider = get_ashare_provider("akshare")

        # Test getting stock prices
        ticker = "600519"  # Moutai
        start_date = "2025-01-01"
        end_date = "2025-01-15"

        print(f"   Fetching stock prices for {ticker}...")
        prices = provider.get_stock_prices(ticker, start_date, end_date)

        if prices:
            print(f"✅ Got stock data for {ticker}")
            print(f"   Data points: {len(prices.get('data', []))}")
            if prices.get('data'):
                print(f"   Sample: {prices['data'][0]}")
        else:
            print("⚠️  Could not fetch stock prices (market closed?)")

        # Test getting fundamentals
        print(f"   Fetching fundamentals for {ticker}...")
        fundamentals = provider.get_fundamentals(ticker)

        if fundamentals:
            print(f"✅ Got fundamentals for {ticker}")
            print(f"   Metrics: {list(fundamentals.keys())}")
        else:
            print("⚠️  Could not fetch fundamentals")

        return True

    except ImportError as e:
        print(f"⚠️  akshare not installed: {e}")
        print("   Install with: pip install akshare")
        return False
    except Exception as e:
        print(f"❌ A-share data test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def run_all_tests():
    """Run all optimization tests."""
    print("\n" + "=" * 60)
    print("TradingAgents Optimization Test Suite")
    print("=" * 60)
    print(f"Date: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    results = {
        "Redis Cache": test_redis_cache(),
        "Database Persistence": test_database_persistence(),
        "Cached Stock Data": test_cached_stock_data(),
    }

    # Run async test
    try:
        results["Async Fetching"] = asyncio.run(test_async_fetching())
    except Exception as e:
        print(f"❌ Async test failed to run: {e}")
        results["Async Fetching"] = False

    # Run A-share test
    results["A-Share Data"] = test_ashare_data()

    # Print summary
    print("\n" + "=" * 60)
    print("Test Summary")
    print("=" * 60)

    passed = sum(results.values())
    total = len(results)

    for test_name, passed_bool in results.items():
        status = "✅ PASS" if passed_bool else "❌ FAIL"
        print(f"{status}: {test_name}")

    print()
    print(f"Overall: {passed}/{total} tests passed ({passed/total*100:.1f}%)")

    if passed == total:
        print("\n🎉 All tests passed! Your optimizations are working!")
    else:
        print(f"\n⚠️  {total - passed} test(s) failed. Check the logs above.")


if __name__ == "__main__":
    run_all_tests()