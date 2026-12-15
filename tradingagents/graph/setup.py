# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
# TradingAgents/graph/setup.py

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from tradingagents.agents import (
    create_aggressive_debator,
    create_bear_researcher,
    create_bull_researcher,
    create_catalyst_analyst,
    create_competitive_analyst,
    create_compliance_analyst,
    create_conservative_debator,
    create_financial_modeler,
    create_fundamentals_analyst,
    create_market_analyst,
    create_msg_delete,
    create_neutral_debator,
    create_news_analyst,
    create_portfolio_manager,
    create_research_manager,
    create_sentiment_analyst,
    create_trader,
    create_valuation_analyst,
)
from tradingagents.agents.utils.agent_states import AgentState

from .analyst_execution import CORE_ANALYSTS, build_analyst_batches, build_analyst_execution_plan
from .parallel_analysts import build_isolated_analyst, skip_completed_report
from .conditional_logic import ConditionalLogic
from .control import guard_node

# Every target a shared conditional router can return. Each edge driven by the
# router maps all of them, so a fall-through return (e.g. under prompt/i18n/
# refactor drift in the speaker labels) can never hit a missing path_map entry
# and crash LangGraph mid-run (#1088).
DEBATE_PATH_MAP = {
    "Bull Researcher": "Bull Researcher",
    "Bear Researcher": "Bear Researcher",
    "Research Manager": "Research Manager",
}
RISK_ANALYSIS_PATH_MAP = {
    "Aggressive Analyst": "Aggressive Analyst",
    "Conservative Analyst": "Conservative Analyst",
    "Neutral Analyst": "Neutral Analyst",
    "Portfolio Manager": "Portfolio Manager",
}


class GraphSetup:
    """Handles the setup and configuration of the agent graph."""

    def __init__(
        self,
        quick_thinking_llm: Any,
        deep_thinking_llm: Any,
        tool_nodes: dict[str, ToolNode],
        conditional_logic: ConditionalLogic,
    ):
        """Initialize with required components."""
        self.quick_thinking_llm = quick_thinking_llm
        self.deep_thinking_llm = deep_thinking_llm
        self.tool_nodes = tool_nodes
        self.conditional_logic = conditional_logic

    def setup_graph(
        self, selected_analysts=("market", "social", "news", "fundamentals"),
        parallel_analysts=False, analyst_workers=2, prefetch_fundamentals=False,
    ):
        """Set up and compile the agent workflow graph.

        Args:
            selected_analysts (list): List of analyst types to include. Options are:
                - "market": Market analyst
                - "social": Social media analyst
                - "news": News analyst
                - "fundamentals": Fundamentals analyst
        """
        plan = build_analyst_execution_plan(selected_analysts)
        batches = build_analyst_batches(plan, parallel_analysts, analyst_workers)
        isolated = {spec.key for spec in plan.specs
                    if parallel_analysts and spec.key in CORE_ANALYSTS}
        self.analyst_subgraphs = {}

        analyst_factories = {
            "market": lambda: create_market_analyst(self.quick_thinking_llm),
            "social": lambda: create_sentiment_analyst(self.quick_thinking_llm),
            "news": lambda: create_news_analyst(self.quick_thinking_llm),
            "fundamentals": lambda: create_fundamentals_analyst(self.quick_thinking_llm),
            # Enhanced deep-research analysts (opt-in)
            "compliance": lambda: create_compliance_analyst(self.quick_thinking_llm),
            "modeler": lambda: create_financial_modeler(self.quick_thinking_llm),
            "valuation": lambda: create_valuation_analyst(self.quick_thinking_llm),
            "competitive": lambda: create_competitive_analyst(self.quick_thinking_llm),
            "catalyst": lambda: create_catalyst_analyst(self.quick_thinking_llm),
        }

        # Create researcher and manager nodes
        bull_researcher_node = create_bull_researcher(self.quick_thinking_llm)
        bear_researcher_node = create_bear_researcher(self.quick_thinking_llm)
        research_manager_node = create_research_manager(self.deep_thinking_llm)
        trader_node = create_trader(self.quick_thinking_llm)

        # Create risk analysis nodes
        aggressive_analyst = create_aggressive_debator(self.quick_thinking_llm)
        neutral_analyst = create_neutral_debator(self.quick_thinking_llm)
        conservative_analyst = create_conservative_debator(self.quick_thinking_llm)
        portfolio_manager_node = create_portfolio_manager(self.deep_thinking_llm)

        # Create workflow
        workflow = StateGraph(AgentState)

        # Add analyst nodes to the graph
        for spec in plan.specs:
            analyst = analyst_factories[spec.key]()
            if spec.key in isolated:
                analyst, subgraph = build_isolated_analyst(
                    spec, analyst, self.tool_nodes[spec.key], self.conditional_logic,
                    prefetch=prefetch_fundamentals,
                )
                self.analyst_subgraphs[spec.key] = subgraph
            if spec.key not in isolated:
                analyst = skip_completed_report(analyst, spec.report_key)
            workflow.add_node(spec.agent_node, guard_node(analyst))
            workflow.add_node(spec.clear_node, guard_node((lambda state: {})
                              if spec.key in isolated else create_msg_delete()))
            if spec.key not in isolated:
                workflow.add_node(spec.tool_node, guard_node(self.tool_nodes[spec.key]))

        def recover_stage(node, output_key=None, expected_node=None, router=None):
            def run(state):
                if output_key and state.get(output_key):
                    return {output_key: state[output_key]}
                if router and router(state) != expected_node:
                    return {}
                return node(state)
            return guard_node(run)

        # Add other nodes
        workflow.add_node("Bull Researcher", recover_stage(bull_researcher_node, expected_node="Bull Researcher",
                          router=self.conditional_logic.should_continue_debate))
        workflow.add_node("Bear Researcher", recover_stage(bear_researcher_node, expected_node="Bear Researcher",
                          router=self.conditional_logic.should_continue_debate))
        workflow.add_node("Research Manager", recover_stage(research_manager_node, output_key="investment_plan"))
        workflow.add_node("Trader", recover_stage(trader_node, output_key="trader_investment_plan"))
        workflow.add_node("Aggressive Analyst", recover_stage(aggressive_analyst, expected_node="Aggressive Analyst",
                          router=self.conditional_logic.should_continue_risk_analysis))
        workflow.add_node("Neutral Analyst", recover_stage(neutral_analyst, expected_node="Neutral Analyst",
                          router=self.conditional_logic.should_continue_risk_analysis))
        workflow.add_node("Conservative Analyst", recover_stage(conservative_analyst, expected_node="Conservative Analyst",
                          router=self.conditional_logic.should_continue_risk_analysis))
        workflow.add_node("Portfolio Manager", recover_stage(portfolio_manager_node, output_key="final_trade_decision"))

        def entry_node(spec):
            if prefetch_fundamentals and spec.key == "fundamentals" and spec.key not in isolated:
                return "Collect Fundamentals"
            return spec.agent_node
        if prefetch_fundamentals and "fundamentals" not in isolated and any(
            spec.key == "fundamentals" for spec in plan.specs
        ):
            from tradingagents.agents.utils.analyst_invocation import collect_fundamentals
            workflow.add_node("Collect Fundamentals", guard_node(collect_fundamentals))
            workflow.add_edge("Collect Fundamentals", "Fundamentals Analyst")

        # Each core analyst owns a private tool conversation. Join all members
        # of a batch before progressing, so research always sees every report.
        for batch_index, batch in enumerate(batches):
            for spec in batch:
                if batch_index == 0:
                    workflow.add_edge(START, entry_node(spec))
                else:
                    workflow.add_edge(
                        [previous.clear_node for previous in batches[batch_index - 1]],
                        entry_node(spec),
                    )
                if spec.key in isolated:
                    workflow.add_edge(spec.agent_node, spec.clear_node)
                    # Private subgraphs already clear their tool histories.
                else:
                    workflow.add_conditional_edges(
                        spec.agent_node,
                        getattr(self.conditional_logic, f"should_continue_{spec.key}"),
                        [spec.tool_node, spec.clear_node],
                    )
                    workflow.add_edge(spec.tool_node, spec.agent_node)
        workflow.add_edge([spec.clear_node for spec in batches[-1]], "Bull Researcher")

        # Both research-debate edges share the complete DEBATE_PATH_MAP (#1088).
        for debate_node in ("Bull Researcher", "Bear Researcher"):
            workflow.add_conditional_edges(
                debate_node,
                self.conditional_logic.should_continue_debate,
                DEBATE_PATH_MAP,
            )
        workflow.add_edge("Research Manager", "Trader")
        workflow.add_edge("Trader", "Aggressive Analyst")
        # All three risk edges share the complete RISK_ANALYSIS_PATH_MAP (#1088).
        for risk_node in ("Aggressive Analyst", "Conservative Analyst", "Neutral Analyst"):
            workflow.add_conditional_edges(
                risk_node,
                self.conditional_logic.should_continue_risk_analysis,
                RISK_ANALYSIS_PATH_MAP,
            )

        workflow.add_edge("Portfolio Manager", END)

        return workflow
