# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Bound tool rounds, require report finalization and fingerprint actual prompts."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from langchain_core.messages import HumanMessage

from tradingagents.dataflows.config import get_config
from tradingagents.utils.llm_cache import cached_llm_invoke


def invoke_analyst(prompt, llm, tools, state, role):
    from tradingagents.graph.conditional_logic import ConditionalLogic
    rounds = sum(bool(getattr(m, "tool_calls", None)) for m in state["messages"])
    finalizing = rounds >= ConditionalLogic.MAX_TOOL_ROUNDS
    messages = prompt.format_messages(messages=state["messages"])
    from .evidence import POLICY, collect_sources
    sources = {**state.get("evidence_sources", {}), **collect_sources(state)}
    source_labels = "\n".join(f"{entry['id']}: {entry['method']} ({entry['status']})" for entry in sources.values())
    messages.append(HumanMessage(content=POLICY + "\nSource receipts available for citation (not independent fact verification):\n" + source_labels))
    if finalizing:
        messages.append(HumanMessage(content=(
            "Tool collection is complete. Write your final analysis report now using only "
            "the available evidence. Clearly state missing data and uncertainties. "
            "Do not request any further tools or invent unavailable figures."
        )))
    model = llm if finalizing else llm.bind_tools(tools)
    cfg = get_config()
    namespace = {key: cfg.get(key) for key in (
        "llm_provider", "backend_url", "temperature", "output_language",
        "openai_reasoning_effort", "anthropic_effort", "google_thinking_level",
    )}
    namespace["role"] = role
    namespace["finalizing"] = finalizing
    namespace["model"] = {
        key: str(getattr(llm, key, "")) for key in (
            "model_name", "model", "model_id", "deployment_name", "azure_deployment",
            "openai_api_base", "base_url", "azure_endpoint", "temperature",
            "max_tokens", "model_kwargs",
        )
    }
    result = cached_llm_invoke(model, messages, model_hint=str(role), cache_context=namespace)
    if finalizing and getattr(result, "tool_calls", None):
        raise RuntimeError(f"{role}: model did not finish the report after tool collection")
    if not getattr(result, "tool_calls", None) and not result.content:
        raise RuntimeError(f"{role}: model returned an empty report; the run can be resumed")
    return result


def prefetch_fundamentals(ticker, date):
    from tradingagents.agents.utils.fundamental_data_tools import (
        get_fundamentals, get_balance_sheet, get_cashflow, get_income_statement,
    )
    from tradingagents.utils.request_cache import cached_request
    def fetch():
        requests = [
            (get_fundamentals, {"ticker": ticker, "curr_date": date}),
            (get_balance_sheet, {"ticker": ticker, "curr_date": date}),
            (get_cashflow, {"ticker": ticker, "curr_date": date}),
            (get_income_statement, {"ticker": ticker, "curr_date": date}),
        ]
        def one(tool, arguments):
            from tradingagents.graph.control import check_pause
            check_pause()
            try:
                return f"### {tool.name}\n{tool.invoke(arguments)}"
            except Exception as exc:
                from tradingagents.graph.control import RunPaused
                if isinstance(exc, RunPaused):
                    raise
                return f"### {tool.name}\nDATA_UNAVAILABLE: {type(exc).__name__}: {exc}"
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(copy_context().run, one, tool, arguments)
                     for tool, arguments in requests]
            return "\n\n".join(task.result() for task in tasks)
    return cached_request(("fundamentals-prefetch", ticker, date), fetch)


def collect_fundamentals(state):
    if state.get("fundamentals_report") or state.get("fundamentals_source_data"):
        return {}
    return {"fundamentals_source_data": prefetch_fundamentals(
        state["company_of_interest"], state["trade_date"],
    )}
