# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Redis-based caching layer for TradingAgents.

Caches:
- Stock price data (TTL: 1 day)
- Technical indicators (TTL: 1 day)
- LLM analysis results (TTL: 7 days)
- News sentiment data (TTL: 1 hour)
"""

import hashlib
import json
import os
from datetime import timedelta
from typing import Any, Optional

try:
    import redis
    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False

logger = None

def get_logger():
    global logger
    if logger is None:
        import logging
        logger = logging.getLogger(__name__)
    return logger


class CacheConfig:
    """Cache configuration."""

    # Redis connection
    HOST = os.getenv("REDIS_HOST", "localhost")
    PORT = int(os.getenv("REDIS_PORT", 6379))
    DB = int(os.getenv("REDIS_DB", 0))
    PASSWORD = os.getenv("REDIS_PASSWORD", None)

    # TTL values
    STOCK_DATA_TTL = timedelta(days=1)          # Stock prices
    INDICATORS_TTL = timedelta(days=1)          # Technical indicators
    FUNDAMENTALS_TTL = timedelta(days=7)         # Fundamental data
    NEWS_TTL = timedelta(hours=1)               # News and sentiment
    LLM_ANALYSIS_TTL = timedelta(days=7)        # LLM analysis results
    SOCIAL_TTL = timedelta(hours=2)             # Social media sentiment

    # Cache prefix
    PREFIX = "tradingagents:"


class CacheKey:
    """Generate consistent cache keys."""

    @staticmethod
    def stock_data(ticker: str, start_date: str, end_date: str) -> str:
        """Key for stock price data."""
        key_str = f"stock_data:{ticker}:{start_date}:{end_date}"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def technical_indicators(ticker: str, indicators: list) -> str:
        """Key for technical indicators."""
        indicators_str = ",".join(sorted(indicators))
        key_str = f"indicators:{ticker}:{indicators_str}"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def fundamentals(ticker: str) -> str:
        """Key for fundamental data."""
        key_str = f"fundamentals:{ticker}"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def news(ticker: str, limit: int) -> str:
        """Key for news data."""
        key_str = f"news:{ticker}:limit{limit}"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def llm_analysis(
        ticker: str,
        analysis_type: str,
        prompt_hash: str,
        model: str
    ) -> str:
        """Key for LLM analysis results."""
        key_str = f"llm:{ticker}:{analysis_type}:{model}:{prompt_hash}"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def social_sentiment(ticker: str, source: str, days: int) -> str:
        """Key for social sentiment data."""
        key_str = f"social:{ticker}:{source}:{days}d"
        return f"{CacheConfig.PREFIX}{key_str}"

    @staticmethod
    def hash_prompt(prompt: str) -> str:
        """Create a hash of a prompt for caching."""
        return hashlib.md5(prompt.encode()).hexdigest()[:12]


class CacheManager:
    """Manages caching operations with Redis."""

    def __init__(self, config: Optional[CacheConfig] = None):
        """Initialize cache manager."""
        self.config = config or CacheConfig()
        self.client = None
        self.enabled = False

        if REDIS_AVAILABLE:
            self._connect()

    def _connect(self) -> bool:
        """Connect to Redis server."""
        try:
            self.client = redis.Redis(
                host=self.config.HOST,
                port=self.config.PORT,
                db=self.config.DB,
                password=self.config.PASSWORD,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5
            )
            # Test connection
            self.client.ping()
            self.enabled = True
            get_logger().info(f"Cache enabled: Redis at {self.config.HOST}:{self.config.PORT}")
            return True
        except Exception as e:
            get_logger().warning(f"Redis connection failed: {e}. Caching disabled.")
            self.enabled = False
            return False

    def get(self, key: str) -> Optional[Any]:
        """Get value from cache."""
        if not self.enabled:
            return None

        try:
            value = self.client.get(key)
            if value is not None:
                return json.loads(value)
            return None
        except Exception as e:
            get_logger().warning(f"Cache get failed for {key}: {e}")
            return None

    def set(
        self,
        key: str,
        value: Any,
        ttl: Optional[timedelta] = None
    ) -> bool:
        """Set value in cache."""
        if not self.enabled or self.client is None:
            return False

        try:
            serialized = json.dumps(value, default=str)
            ttl_seconds = int(ttl.total_seconds()) if ttl else None
            self.client.set(key, serialized, ex=ttl_seconds)
            return True
        except Exception as e:
            get_logger().warning(f"Cache set failed for {key}: {e}")
            return False

    def delete(self, key: str) -> bool:
        """Delete key from cache."""
        if not self.enabled:
            return False

        try:
            self.client.delete(key)
            return True
        except Exception as e:
            get_logger().warning(f"Cache delete failed for {key}: {e}")
            return False

    def delete_pattern(self, pattern: str) -> int:
        """Delete keys matching pattern."""
        if not self.enabled:
            return 0

        try:
            keys = self.client.keys(f"{CacheConfig.PREFIX}{pattern}")
            if keys:
                return self.client.delete(*keys)
            return 0
        except Exception as e:
            get_logger().warning(f"Cache delete_pattern failed for {pattern}: {e}")
            return 0

    def clear_all(self) -> bool:
        """Clear all TradingAgents cache keys."""
        if not self.enabled:
            return False

        try:
            pattern = f"{CacheConfig.PREFIX}*"
            keys = self.client.keys(pattern)
            if keys:
                self.client.delete(*keys)
                get_logger().info(f"Cleared {len(keys)} cache entries")
                return True
            return False
        except Exception as e:
            get_logger().warning(f"Cache clear failed: {e}")
            return False

    def get_stats(self) -> dict:
        """Get cache statistics."""
        if not self.enabled:
            return {"enabled": False}

        try:
            info = self.client.info()
            pattern = f"{CacheConfig.PREFIX}*"
            keys = self.client.keys(pattern)
            return {
                "enabled": True,
                "host": self.config.HOST,
                "port": self.config.PORT,
                "db": self.config.DB,
                "total_keys": len(keys),
                "memory_used": info.get("used_memory_human", "N/A"),
                "hit_rate": info.get("keyspace_hits", 0) / max(
                    info.get("keyspace_hits", 0) + info.get("keyspace_misses", 1), 1
                )
            }
        except Exception as e:
            get_logger().warning(f"Cache stats failed: {e}")
            return {"enabled": True, "error": str(e)}


# Global cache instance
_global_cache: Optional[CacheManager] = None


def get_cache() -> CacheManager:
    """Get or create the global cache instance."""
    global _global_cache
    if _global_cache is None:
        _global_cache = CacheManager()
    return _global_cache


def clear_cache() -> bool:
    """Clear all cached data."""
    return get_cache().clear_all()


def get_cache_stats() -> dict:
    """Get cache statistics."""
    return get_cache().get_stats()