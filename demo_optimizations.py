# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Simple demo of TradingAgents optimizations.

This script demonstrates the key optimization features without requiring
external services (Redis/PostgreSQL).
"""

import time
from datetime import datetime, timedelta

print("\n" + "=" * 60)
print("🚀 TradingAgents 优化功能演示")
print("=" * 60)

# ============================================
# Feature 1: Cache Decorators
# ============================================
print("\n📦 功能 1: 缓存装饰器")

call_count = 0

from tradingagents.utils.cache_decorators import cached_stock_data

@cached_stock_data()
def fetch_stock_data(ticker, start_date, end_date):
    """模拟慢速数据获取"""
    global call_count
    call_count += 1
    time.sleep(0.2)  # 模拟网络延迟
    return {
        "ticker": ticker,
        "start": start_date,
        "end": end_date,
        "call_count": call_count,
    }

# 第一次调用
print("  首次调用（获取数据）...")
start = time.time()
data1 = fetch_stock_data("AAPL", "2025-01-01", "2025-01-31")
time1 = time.time() - start
print(f"    ✅ 完成: {data1['call_count']} 次调用, {time1:.2f}秒")

# 第二次调用（使用缓存）
print("  第二次调用（从缓存）...")
start = time.time()
data2 = fetch_stock_data("AAPL", "2025-01-01", "2025-01-31")
time2 = time.time() - start
print(f"    ✅ 完成: {data2['call_count']} 次调用, {time2:.2f}秒")

# 性能对比
if time2 < time1:
    speedup = time1 / time2
    print(f"    📊 缓存加速: {speedup:.1f}x")
else:
    print(f"    ⚠️  缓存未生效 (Redis 未运行)")

# ============================================
# Feature 2: Async Data Fetching
# ============================================
print("\n⚡ 功能 2: 异步数据获取")

import asyncio
from tradingagents.utils.async_fetcher import fetch_parallel

async def fetch_ticker_data(ticker):
    """模拟异步获取单个股票数据"""
    await asyncio.sleep(0.2)  # 模拟网络延迟
    return {"ticker": ticker, "data": f"Data for {ticker}"}

async def demo_async():
    """演示并行获取"""
    tickers = ["AAPL", "GOOGL", "MSFT", "AMZN", "TSLA"]
    print(f"  并行获取 {len(tickers)} 只股票...")

    start = time.time()
    tasks = [fetch_ticker_data(t) for t in tickers]
    results = await fetch_parallel(tasks, max_concurrent=3)
    elapsed = time.time() - start

    print(f"    ✅ 完成: {len(results)} 只股票, {elapsed:.2f}秒")

    # 性能对比
    sequential_time = 0.2 * len(tickers)
    speedup = sequential_time / elapsed
    print(f"    📊 并行加速: {speedup:.1f}x")

    return results

# 运行异步演示
asyncio.run(demo_async())

# ============================================
# Feature 3: Database Persistence
# ============================================
print("\n💾 功能 3: 数据库持久化")

from tradingagents.database import init_database, save_trading_decision, get_recent_decisions

# 初始化数据库
db_url = "sqlite:///tradingagents_demo.db"
print("  初始化数据库...")
init_database(db_url=db_url, drop_all=True)

# 保存交易决策
decision_data = {
    "ticker": "AAPL",
    "trade_date": datetime.strptime("2025-01-15", "%Y-%m-%d"),
    "decision": "BUY",
    "confidence": 0.75,
    "market_analyst_score": 0.8,
    "sentiment_analyst_score": 0.7,
    "fundamental_analyst_score": 0.9,
}

print("  保存交易决策...")
decision_id = save_trading_decision(decision_data)
print(f"    ✅ 已保存 (ID: {decision_id})")

# 查询最近决策
print("  查询最近决策...")
recent = get_recent_decisions(limit=5)
print(f"    ✅ 找到 {len(recent)} 条决策")
if recent:
    print(f"    最新: {recent[0]['ticker']} - {recent[0]['decision']} ({recent[0]['confidence']:.2%})")

# ============================================
# Summary
# ============================================
print("\n" + "=" * 60)
print("📊 演示总结")
print("=" * 60)
print("✅ 缓存装饰器: 可用")
print("✅ 异步数据获取: 可用")
print("✅ 数据库持久化: 可用 (SQLite)")
print("\n💡 提示: 要获得最佳性能，请启动 Redis 服务器")
print("   brew install redis && brew services start redis")
print("=" * 60)
print()