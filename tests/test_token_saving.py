# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Tests for token-saving features: tool-output trimming and LLM cache."""

import unittest

from tradingagents.dataflows.interface import (
    _TRIM_TAIL_ROWS,
    _trim_tool_output,
)
from tradingagents.utils.llm_cache import (
    cached_llm_invoke,
    clear_llm_cache,
    llm_cache_stats,
)


class FakeMessage:
    """Minimal LangChain-message stand-in for cache fingerprinting."""

    def __init__(self, type, content="", tool_calls=None):
        self.type = type
        self.content = content
        self.tool_calls = tool_calls or []


class FakeAIMessage(FakeMessage):
    def __init__(self, content="", tool_calls=None, additional_kwargs=None):
        super().__init__("ai", content, tool_calls)
        self.additional_kwargs = additional_kwargs or {}


class FakeToolCall:
    def __init__(self, name, args):
        self.name = name
        self.args = args


class CountingChain:
    """Chain that counts invocations and returns a fake AIMessage."""

    def __init__(self):
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return FakeAIMessage(
            content="analysis result",
            tool_calls=[FakeToolCall("get_indicators", {"symbol": "AAPL"})],
        )


class TrimOutputTests(unittest.TestCase):
    def test_short_output_untouched(self):
        result = "short"
        self.assertEqual(_trim_tool_output("get_stock_data", result), result)

    def test_long_csv_trimmed_keeps_head_and_tail(self):
        # Build a fake CSV with header lines + 300 data rows.
        lines = [
            "# Stock data for AAPL",
            "# Total records: 300",
            "Date,Open,High,Low,Close,Volume",
        ]
        lines += [f"2026-01-{i:02d},1,2,3,4,100" for i in range(1, 301)]
        raw = "\n".join(lines)

        trimmed = _trim_tool_output("get_stock_data", raw)
        self.assertLess(len(trimmed), len(raw))
        # Header kept
        self.assertIn("# Stock data for AAPL", trimmed)
        # Truncation note present
        self.assertIn("rows trimmed", trimmed)
        # Recent rows kept at the tail
        tail_rows = trimmed.splitlines()[-1]
        self.assertIn("2026-", tail_rows)
        # Tail length respected
        self.assertLessEqual(len(trimmed.splitlines()), 3 + 8 + _TRIM_TAIL_ROWS + 1)

    def test_non_string_passthrough(self):
        result = {"status": "ok"}
        self.assertEqual(_trim_tool_output("get_stock_data", result), result)


class LlmCacheTests(unittest.TestCase):
    def setUp(self):
        clear_llm_cache()

    def test_second_identical_call_hits_cache(self):
        chain = CountingChain()
        messages = [
            FakeMessage("human", "Analyze AAPL"),
            FakeMessage("ai", "", [FakeToolCall("get_stock_data", {"symbol": "AAPL"})]),
            FakeMessage("tool", "CSV data"),
        ]

        first = cached_llm_invoke(chain, messages, "deepseek:market")
        self.assertEqual(chain.calls, 1)
        self.assertEqual(first.content, "analysis result")

        # Identical input -> replay, no second LLM call.
        second = cached_llm_invoke(chain, messages, "deepseek:market")
        self.assertEqual(chain.calls, 1, "cache should prevent second LLM call")
        self.assertEqual(second.content, "analysis result")
        # Replayed tool_calls come back as dicts (langchain AIMessage shape).
        self.assertEqual(len(second.tool_calls), 1)
        self.assertEqual(second.tool_calls[0]["name"], "get_indicators")

    def test_different_input_misses_cache(self):
        chain = CountingChain()
        m1 = [FakeMessage("human", "Analyze AAPL")]
        m2 = [FakeMessage("human", "Analyze TSLA")]

        cached_llm_invoke(chain, m1, "deepseek:market")
        cached_llm_invoke(chain, m2, "deepseek:market")
        self.assertEqual(chain.calls, 2)

    def test_force_fresh_bypasses_cache(self):
        chain = CountingChain()
        messages = [FakeMessage("human", "Analyze AAPL")]

        cached_llm_invoke(chain, messages, "deepseek:market")
        cached_llm_invoke(chain, messages, "deepseek:market", force_fresh=True)
        self.assertEqual(chain.calls, 2)

    def test_stats_report_entries(self):
        chain = CountingChain()
        # ≥ _MIN_MESSAGES (2) so the cache path is actually taken.
        messages = [
            FakeMessage("human", "Analyze AAPL"),
            FakeMessage("tool", "CSV data"),
        ]
        cached_llm_invoke(chain, messages, "deepseek:market")
        stats = llm_cache_stats()
        self.assertGreaterEqual(stats["entries"], 1)
        self.assertGreater(stats["oldest_expires_in_s"], 0)


if __name__ == "__main__":
    unittest.main()
