# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Private analyst subgraphs: no concurrent writes to shared tool messages."""

from copy import deepcopy
from time import monotonic

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.config import get_stream_writer

from tradingagents.agents.utils.agent_states import AgentState
from .control import guard_node


def build_isolated_analyst(spec, analyst, tools, conditional_logic, prefetch=False):
    child = StateGraph(AgentState)
    child.add_node(spec.agent_node, guard_node(analyst))
    child.add_node(spec.tool_node, guard_node(tools))
    if prefetch and spec.key == "fundamentals":
        from tradingagents.agents.utils.analyst_invocation import collect_fundamentals
        child.add_node("Collect Fundamentals", guard_node(collect_fundamentals))
        child.add_edge(START, "Collect Fundamentals")
        child.add_edge("Collect Fundamentals", spec.agent_node)
    else:
        child.add_edge(START, spec.agent_node)
    router = getattr(conditional_logic, f"should_continue_{spec.key}")
    child.add_conditional_edges(spec.agent_node, router,
                               {spec.tool_node: spec.tool_node, spec.clear_node: END})
    child.add_edge(spec.tool_node, spec.agent_node)
    subgraph = child.compile()

    def run(state: AgentState, config: RunnableConfig):
        if state.get(spec.report_key):
            return {spec.report_key: state[spec.report_key]}
        started = monotonic()
        private_state = deepcopy(state)
        private_state["messages"] = [HumanMessage(content=(
            f"Analyze {state['company_of_interest']} as of {state['trade_date']}. "
            f"{state.get('instrument_context', '')}"
        ))]
        # Forward live messages separately; they never enter shared state.
        writer = get_stream_writer()
        report = ""
        sources = {}
        for updates in subgraph.stream(private_state, config=config, stream_mode="updates"):
            for update in updates.values():
                sources.update(update.get("evidence_sources", {}))
                if spec.report_key in update:
                    report = update[spec.report_key]
                if update.get("messages"):
                    writer({"_analyst_key": spec.key, "messages": update["messages"]})
        completed = {
            spec.report_key: report,
            "evidence_sources": sources,
            "analyst_wall_times": {spec.key: monotonic() - started},
        }
        writer({"_analyst_key": spec.key, **completed})
        return completed

    return run, subgraph


def skip_completed_report(node, report_key):
    def run(state: AgentState):
        if state.get(report_key):
            return {report_key: state[report_key]}
        return node(state)
    return run
