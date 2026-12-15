# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Utilities package for TradingAgents.
"""

from .cache import (
    CacheConfig,
    CacheKey,
    CacheManager,
    clear_cache,
    get_cache,
    get_cache_stats as _get_cache_stats_internal,
)

def get_cache_stats():
    """Get cache statistics with fallback."""
    try:
        return _get_cache_stats_internal()
    except:
        return {"enabled": False, "error": "Redis not available"}

from .cache_decorators import (
    cached,
    cached_fundamentals,
    cached_llm,
    cached_news,
    cached_stock_data,
    cache_invalidate
)

__all__ = [
    "CacheConfig",
    "CacheKey",
    "CacheManager",
    "clear_cache",
    "get_cache",
    "get_cache_stats",
    "cached",
    "cached_fundamentals",
    "cached_llm",
    "cached_news",
    "cached_stock_data",
    "cache_invalidate"
]