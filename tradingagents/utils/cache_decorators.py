# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Cache decorators for TradingAgents tools.

Provides decorators to add caching to any function with minimal code changes.
"""

import functools
import inspect
from datetime import timedelta
from typing import Any, Callable, Optional, TypeVar

from .cache import CacheKey, CacheManager, CacheConfig, get_cache

F = TypeVar('F', bound=Callable[..., Any])


def cached(
    key_func: Optional[Callable[..., str]] = None,
    ttl: Optional[timedelta] = None,
    enabled: bool = True
) -> Callable[[F], F]:
    """
    Decorator to cache function results.

    Args:
        key_func: Function to generate cache key from arguments.
                  If None, uses function name and arguments.
        ttl: Time to live for cached value. If None, uses function's default TTL.
        enabled: Enable/disable caching.

    Example:
        @cached(ttl=timedelta(hours=1))
        def fetch_news(ticker: str, limit: int = 10):
            # Expensive operation
            return get_news(ticker, limit)
    """
    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            # Check if caching is enabled
            if not enabled:
                return func(*args, **kwargs)

            cache = get_cache()
            if not cache.enabled:
                return func(*args, **kwargs)

            # Generate cache key
            if key_func:
                cache_key = key_func(*args, **kwargs)
            else:
                cache_key = _default_key(func.__name__, args, kwargs)

            # Try to get from cache
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value

            # Cache miss - call function
            result = func(*args, **kwargs)

            # Cache the result
            cache.set(cache_key, result, ttl=ttl)

            return result

        return wrapper  # type: ignore

    return decorator


def cached_llm(
    analysis_type: str,
    ttl: Optional[timedelta] = None
) -> Callable[[F], F]:
    """
    Decorator specifically for caching LLM analysis results.

    Uses prompt hash to avoid re-running expensive LLM calls for identical prompts.

    Args:
        analysis_type: Type of analysis (e.g., "fundamental", "sentiment").
        ttl: Time to live for cached result.

    Example:
        @cached_llm("fundamental", ttl=timedelta(days=7))
        def analyze_fundamentals(ticker: str, company_data: dict):
            return llm.invoke(prompt)
    """
    if ttl is None:
        ttl = CacheConfig.LLM_ANALYSIS_TTL

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            cache = get_cache()
            if not cache.enabled:
                return func(*args, **kwargs)

            # Extract ticker and prompt from arguments
            sig = inspect.signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()

            ticker = bound_args.arguments.get('ticker', 'unknown')
            prompt = bound_args.arguments.get('prompt', '')

            # Get model from kwargs or config
            model = bound_args.arguments.get('model', 'default')

            # Generate cache key
            prompt_hash = CacheKey.hash_prompt(str(prompt))
            cache_key = CacheKey.llm_analysis(ticker, analysis_type, prompt_hash, model)

            # Try to get from cache
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value

            # Cache miss - call function
            result = func(*args, **kwargs)

            # Cache the result
            cache.set(cache_key, result, ttl=ttl)

            return result

        return wrapper  # type: ignore

    return decorator


def cached_stock_data(
    ttl: Optional[timedelta] = None
) -> Callable[[F], F]:
    """
    Decorator for caching stock price data.

    Args:
        ttl: Time to live for cached data.

    Example:
        @cached_stock_data()
        def get_stock_prices(ticker: str, start_date: str, end_date: str):
            return yf.download(ticker, start=start_date, end=end_date)
    """
    if ttl is None:
        ttl = CacheConfig.STOCK_DATA_TTL

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            cache = get_cache()
            if not cache.enabled:
                return func(*args, **kwargs)

            # Extract arguments
            sig = inspect.signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()

            ticker = bound_args.arguments.get('ticker', 'unknown')
            start_date = bound_args.arguments.get('start_date', 'unknown')
            end_date = bound_args.arguments.get('end_date', 'unknown')

            # Generate cache key
            cache_key = CacheKey.stock_data(ticker, start_date, end_date)

            # Try to get from cache
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value

            # Cache miss - call function
            result = func(*args, **kwargs)

            # Cache the result
            cache.set(cache_key, result, ttl=ttl)

            return result

        return wrapper  # type: ignore

    return decorator


def cached_news(
    ttl: Optional[timedelta] = None
) -> Callable[[F], F]:
    """
    Decorator for caching news data.

    Args:
        ttl: Time to live for cached news.

    Example:
        @cached_news()
        def fetch_news(ticker: str, limit: int = 20):
            return news_api.get_news(ticker, limit=limit)
    """
    if ttl is None:
        ttl = CacheConfig.NEWS_TTL

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            cache = get_cache()
            if not cache.enabled:
                return func(*args, **kwargs)

            # Extract arguments
            sig = inspect.signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()

            ticker = bound_args.arguments.get('ticker', 'unknown')
            limit = bound_args.arguments.get('limit', 10)

            # Generate cache key
            cache_key = CacheKey.news(ticker, limit)

            # Try to get from cache
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value

            # Cache miss - call function
            result = func(*args, **kwargs)

            # Cache the result
            cache.set(cache_key, result, ttl=ttl)

            return result

        return wrapper  # type: ignore

    return decorator


def cached_fundamentals(
    ttl: Optional[timedelta] = None
) -> Callable[[F], F]:
    """
    Decorator for caching fundamental data.

    Args:
        ttl: Time to live for cached fundamental data.

    Example:
        @cached_fundamentals()
        def get_fundamentals(ticker: str):
            return fundamentals_api.get_data(ticker)
    """
    if ttl is None:
        ttl = CacheConfig.FUNDAMENTALS_TTL

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args, **kwargs) -> Any:
            cache = get_cache()
            if not cache.enabled:
                return func(*args, **kwargs)

            # Extract ticker
            sig = inspect.signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()

            ticker = bound_args.arguments.get('ticker', 'unknown')

            # Generate cache key
            cache_key = CacheKey.fundamentals(ticker)

            # Try to get from cache
            cached_value = cache.get(cache_key)
            if cached_value is not None:
                return cached_value

            # Cache miss - call function
            result = func(*args, **kwargs)

            # Cache the result
            cache.set(cache_key, result, ttl=ttl)

            return result

        return wrapper  # type: ignore

    return decorator


def cache_invalidate(ticker: str, cache_type: str = "all") -> int:
    """
    Invalidate cache for a specific ticker and type.

    Args:
        ticker: Stock ticker symbol.
        cache_type: Type of cache to invalidate (all, news, fundamentals, stock_data).

    Returns:
        Number of keys deleted.

    Example:
        # Invalidate all cache for AAPL
        cache_invalidate("AAPL", "all")

        # Invalidate only news for AAPL
        cache_invalidate("AAPL", "news")
    """
    cache = get_cache()
    if not cache.enabled:
        return 0

    patterns = {
        "all": f"*:{ticker}:*",
        "news": f"news:{ticker}:*",
        "fundamentals": f"fundamentals:{ticker}",
        "stock_data": f"stock_data:{ticker}:*",
        "indicators": f"indicators:{ticker}:*",
        "llm": f"llm:{ticker}:*",
        "social": f"social:{ticker}:*"
    }

    pattern = patterns.get(cache_type, patterns["all"])
    return cache.delete_pattern(pattern)


def _default_key(func_name: str, args: tuple, kwargs: dict) -> str:
    """Generate default cache key from function arguments."""
    # Create a hash of the arguments
    args_str = str(args) + str(sorted(kwargs.items()))
    import hashlib
    args_hash = hashlib.md5(args_str.encode()).hexdigest()[:16]
    return f"{CacheConfig.PREFIX}{func_name}:{args_hash}"