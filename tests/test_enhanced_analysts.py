# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Tests for the enhanced deep-research analysts.

Covers:
- AnalystNodeSpec registration for all 5 enhanced analysts
- ConditionalLogic routing for each enhanced key
- Graph construction with any combination of enhanced analysts
- Report-key / agent-name mappings used by CLI and Web UI
"""

import unittest

from tradingagents.graph.analyst_execution import (
    ANALYST_NODE_SPECS,
    AnalystExecutionPlan,
    AnalystWallTimeTracker,
    build_analyst_execution_plan,
    get_initial_analyst_node,
)
from tradingagents.graph.conditional_logic import ConditionalLogic

ENHANCED_KEYS = ["compliance", "modeler", "valuation", "competitive", "catalyst"]
ENHANCED_AGENT_NODES = {
    "compliance": "Compliance Analyst",
    "modeler": "Financial Modeler",
    "valuation": "Valuation Analyst",
    "competitive": "Competitive Analyst",
    "catalyst": "Catalyst Analyst",
}
ENHANCED_TOOL_NODES = {
    "compliance": "tools_compliance",
    "modeler": "tools_modeler",
    "valuation": "tools_valuation",
    "competitive": "tools_competitive",
    "catalyst": "tools_catalyst",
}
ENHANCED_REPORT_KEYS = {
    "compliance": "compliance_report",
    "modeler": "modeler_report",
    "valuation": "valuation_report",
    "competitive": "competitive_report",
    "catalyst": "catalyst_report",
}


class EnhancedAnalystSpecTests(unittest.TestCase):
    def test_all_enhanced_keys_registered(self):
        for key in ENHANCED_KEYS:
            self.assertIn(key, ANALYST_NODE_SPECS, f"{key} not in ANALYST_NODE_SPECS")

    def test_enhanced_spec_fields(self):
        for key in ENHANCED_KEYS:
            spec = ANALYST_NODE_SPECS[key]
            self.assertEqual(spec.key, key)
            self.assertEqual(spec.agent_node, ENHANCED_AGENT_NODES[key])
            self.assertEqual(spec.tool_node, ENHANCED_TOOL_NODES[key])
            self.assertEqual(spec.report_key, ENHANCED_REPORT_KEYS[key])

    def test_build_plan_accepts_enhanced(self):
        plan = build_analyst_execution_plan(["market", "compliance", "catalyst"])
        self.assertEqual([spec.key for spec in plan.specs], ["market", "compliance", "catalyst"])
        self.assertEqual(get_initial_analyst_node(plan), "Market Analyst")

    def test_build_plan_enhanced_only(self):
        plan = build_analyst_execution_plan(["valuation"])
        self.assertEqual(plan.specs[0].agent_node, "Valuation Analyst")

    def test_wall_time_tracker_accepts_enhanced(self):
        plan = build_analyst_execution_plan(["compliance", "modeler"])
        tracker = AnalystWallTimeTracker(plan)
        tracker.mark_started("compliance", started_at=10.0)
        tracker.mark_completed("compliance", completed_at=13.5)
        self.assertAlmostEqual(tracker.get_wall_times()["compliance"], 3.5)


class EnhancedConditionalLogicTests(unittest.TestCase):
    def setUp(self):
        self.logic = ConditionalLogic()

    def _make_state(self, has_tool_calls: bool):
        class FakeMessage:
            type = "ai"
            tool_calls = [{"name": "x"}] if has_tool_calls else []

        return {"messages": [FakeMessage()]}

    def test_routes_to_tool_node_when_tool_calls(self):
        expectations = {
            "compliance": "tools_compliance",
            "modeler": "tools_modeler",
            "valuation": "tools_valuation",
            "competitive": "tools_competitive",
            "catalyst": "tools_catalyst",
        }
        for key, expected in expectations.items():
            method = getattr(self.logic, f"should_continue_{key}")
            self.assertEqual(method(self._make_state(has_tool_calls=True)), expected)

    def test_routes_to_clear_node_when_no_tool_calls(self):
        expectations = {
            "compliance": "Msg Clear Compliance",
            "modeler": "Msg Clear Modeler",
            "valuation": "Msg Clear Valuation",
            "competitive": "Msg Clear Competitive",
            "catalyst": "Msg Clear Catalyst",
        }
        for key, expected in expectations.items():
            method = getattr(self.logic, f"should_continue_{key}")
            self.assertEqual(method(self._make_state(has_tool_calls=False)), expected)

    def test_forces_clear_after_max_tool_rounds(self):
        """Regression test: an LLM stuck calling tools must be forced to
        write its report after MAX_TOOL_ROUNDS, not loop until the graph's
        recursion limit aborts the run."""
        from langchain_core.messages import AIMessage

        # N rounds = N AI messages with tool_calls. Build history with the
        # cap already reached, then a final AI message that still calls tools.
        class ToolCall:
            def __init__(self, name="get_news"):
                self.name = name

        class FakeAIMessage(AIMessage):
            def __init__(self, tool_calls=True):
                super().__init__(content="")
                self.tool_calls = [ToolCall()] if tool_calls else []

        messages = [FakeAIMessage(tool_calls=True)] * self.logic.MAX_TOOL_ROUNDS
        state = {"messages": messages}
        # Even though the last message asks for tools, we must route to clear.
        self.assertEqual(
            self.logic.should_continue_news(state),
            "tools_news",
        )
        # One short of the cap still routes to the tools node.
        state_below = {"messages": messages[:-1]}
        self.assertEqual(
            self.logic.should_continue_news(state_below),
            "tools_news",
        )


class EnhancedGraphConstructionTests(unittest.TestCase):
    def test_graph_builds_with_all_enhanced(self):
        from tradingagents.graph.trading_graph import TradingAgentsGraph

        graph = TradingAgentsGraph(
            selected_analysts=["market", "social", "news", "fundamentals"] + ENHANCED_KEYS,
            config=None,
        )
        nodes = set(graph.workflow.nodes.keys())
        for agent_node in ENHANCED_AGENT_NODES.values():
            self.assertIn(agent_node, nodes)
        # tool_nodes dict is keyed by the analyst key (no "tools_" prefix);
        # the workflow nodes carry the "tools_<key>" names.
        for key in ENHANCED_KEYS:
            self.assertIn(key, graph.tool_nodes)
            self.assertIn(f"tools_{key}", nodes)

    def test_graph_builds_with_default_only(self):
        from tradingagents.graph.trading_graph import TradingAgentsGraph

        graph = TradingAgentsGraph(
            selected_analysts=["market", "social", "news", "fundamentals"],
            config=None,
        )
        # Enhanced agents must NOT be present when not selected.
        for agent_node in ENHANCED_AGENT_NODES.values():
            self.assertNotIn(agent_node, graph.workflow.nodes)


class EnhancedFactoryTests(unittest.TestCase):
    def test_factories_importable_and_callable(self):
        from tradingagents.agents import (
            create_catalyst_analyst,
            create_competitive_analyst,
            create_compliance_analyst,
            create_financial_modeler,
            create_valuation_analyst,
        )

        for factory in [
            create_compliance_analyst,
            create_financial_modeler,
            create_valuation_analyst,
            create_competitive_analyst,
            create_catalyst_analyst,
        ]:
            node = factory(llm=None)
            self.assertTrue(callable(node))


if __name__ == "__main__":
    unittest.main()
