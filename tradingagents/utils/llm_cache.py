# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""LLM response cache — reuse identical LLM calls instead of re-spending tokens.

When an analysis for the same ticker+date is re-run (crash resume, retry, or a
second look at the same name), the analyst prompts and tool results are
byte-identical, so the LLM's response would be too (modulo sampling). We cache
the response keyed on the full message history + model name, and replay it.

The cache lives in memory with a small TTL (process-local) so it never goes
stale across days; it is intentionally NOT persisted to disk/Redis — analyst
outputs must reflect fresh market data on new sessions.

Placement: call sites are the analyst nodes' ``chain.invoke(state["messages"])``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from .performance import cache_hit, timed_operation

logger = logging.getLogger(__name__)

# Process-local cache: key -> (expires_at, response_json).
_CACHE: dict[str, tuple[float, str]] = {}
_LOCK = threading.Lock()
# 10 minutes TTL — long enough to cover a crash-and-resume within a session,
# short enough that a fresh run next day always hits the live model.
_TTL_SECONDS = 600
_MAX_ENTRIES = 512
# Only cache when the message history is at least this long (a lone User
# message is cheap to call anyway and often precedes tool discovery).
_MIN_MESSAGES = 2


def _message_fingerprint(messages) -> str:
    """Deterministic fingerprint of a message list, ignoring ids/timestamps."""
    parts = []
    for message in messages:
        calls = []
        for call in getattr(message, "tool_calls", None) or []:
            calls.append({
                "name": call.get("name", "") if isinstance(call, dict) else call.name,
                "args": call.get("args", {}) if isinstance(call, dict) else call.args,
            })
        parts.append({
            "type": getattr(message, "type", type(message).__name__),
            "name": getattr(message, "name", None),
            "content": getattr(message, "content", ""),
            "tool_calls": calls,
            "reasoning_content": (getattr(message, "additional_kwargs", {}) or {}).get("reasoning_content"),
        })
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def cached_llm_invoke(chain, messages, model_hint: str = "", force_fresh: bool = False, cache_context=None):
    """Invoke ``chain`` on ``messages``, replaying the cached response when the
    exact same input was answered recently.

    Returns the SAME kind of object ``chain.invoke`` would (an AIMessage with
    content / tool_calls / additional_kwargs), reconstructed from the cache.

    Args:
        chain: a Runnable (e.g. ``prompt | llm.bind_tools(tools)``).
        messages: the message list passed to ``chain.invoke``.
        model_hint: provider/model tag included in the key so a provider switch
            never replays another provider's answer.
        force_fresh: bypass the cache (used when the caller knows data changed).
    """
    if not messages or len(messages) < _MIN_MESSAGES or force_fresh:
        with timed_operation("llm", model_hint or "analyst"):
            return chain.invoke(messages)

    context_hash = hashlib.sha256(json.dumps(cache_context, sort_keys=True, default=str).encode()).hexdigest()
    key = f"{model_hint}:{context_hash}:{_message_fingerprint(messages)}"
    now = time.time()

    with _LOCK:
        entry = _CACHE.get(key)
        if entry is None or entry[0] <= now:
            entry = None
        else:
            # Refresh insertion order (LRU-ish eviction).
            _CACHE.pop(key, None)
            _CACHE[key] = entry

    if entry is not None:
        cache_hit("llm")
        from langchain_core.messages import AIMessage

        payload = json.loads(entry[1])
        # langchain AIMessage requires tool_calls entries to carry an `id`;
        # synthesize stable ids from the (name, args) pair when absent.
        tcs = payload.get("tool_calls", [])
        tcs_ready = []
        for i, tc in enumerate(tcs):
            name = tc.get("name", "")
            args = tc.get("args", {}) or {}
            tcs_ready.append({
                "id": tc.get("id") or f"cache-{i}",
                "name": name,
                "args": args,
                "type": "tool_call",
            })
        msg = AIMessage(
            content=payload.get("content", ""),
            tool_calls=tcs_ready,
            additional_kwargs=payload.get("additional_kwargs", {}),
        )
        logger.info("LLM cache HIT (%d msgs) — replaying saved response", len(messages))
        return msg

    with timed_operation("llm", model_hint or "analyst"):
        result = chain.invoke(messages)
    if (not getattr(result, "content", None) and not getattr(result, "tool_calls", None)):
        return result
    if isinstance(cache_context, dict) and cache_context.get("finalizing") and getattr(result, "tool_calls", None):
        return result
    try:
        # Normalize tool_calls to plain dicts so json.dumps can serialize them.
        tcs = getattr(result, "tool_calls", None) or []
        tcs_normalized = []
        for tc in tcs:
            if isinstance(tc, dict):
                tcs_normalized.append({
                    "id": tc.get("id"),
                    "name": tc.get("name", ""),
                    "args": tc.get("args", {}) or {},
                })
            else:
                tcs_normalized.append({
                    "name": getattr(tc, "name", ""),
                    "args": getattr(tc, "args", None) or {},
                })
        payload = {
            "content": getattr(result, "content", ""),
            "tool_calls": tcs_normalized,
            "additional_kwargs": getattr(result, "additional_kwargs", {}) or {},
        }
        with _LOCK:
            if len(_CACHE) >= _MAX_ENTRIES:
                # Drop oldest entries (dict preserves insertion order).
                for old_key in list(_CACHE.keys())[: _MAX_ENTRIES // 4]:
                    _CACHE.pop(old_key, None)
            _CACHE[key] = (now + _TTL_SECONDS, json.dumps(payload, ensure_ascii=False))
    except Exception as exc:  # never let caching break the pipeline
        logger.debug("LLM cache write skipped: %s", exc)
    return result


def clear_llm_cache() -> int:
    """Drop all cached responses. Returns number of entries cleared."""
    with _LOCK:
        n = len(_CACHE)
        _CACHE.clear()
    return n


def llm_cache_stats() -> dict:
    """Current cache size and oldest entry age (for debugging)."""
    with _LOCK:
        n = len(_CACHE)
        oldest = min((exp for _, (exp, _) in _CACHE.items()), default=None)
    return {"entries": n, "oldest_expires_in_s": max(0, oldest - time.time()) if oldest else 0}
