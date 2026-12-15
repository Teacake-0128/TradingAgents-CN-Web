# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
# TradingAgents/graph/conditional_logic.py

from tradingagents.agents.utils.agent_states import AgentState


class ConditionalLogic:
    """Handles conditional logic for determining graph flow."""

    # Max tool-call rounds per analyst before we force it to write its
    # report. Without this cap an LLM that keeps deciding to call tools
    # (e.g. re-trying a flaky vendor) loops forever until LangGraph's
    # recursion_limit aborts the whole run (#GRAPH_RECURSION_LIMIT).
    MAX_TOOL_ROUNDS = 3

    def __init__(self, max_debate_rounds=1, max_risk_discuss_rounds=1):
        """Initialize with configuration parameters."""
        self.max_debate_rounds = max_debate_rounds
        self.max_risk_discuss_rounds = max_risk_discuss_rounds

    # ── Shared helper ─────────────────────────────────────────────────────────

    def _should_continue(
        self,
        state: AgentState,
        tool_node: str,
        clear_node: str,
        max_rounds: int | None = None,
    ) -> str:
        """Execute up to the tool-round cap, then require a tool-free report.

        invoke_analyst disables tools on the next model call once the cap is
        reached. Only that completed report routes to the clear node.
        """
        messages = state["messages"]
        last_message = messages[-1]

        if not getattr(last_message, "tool_calls", None):
            return clear_node

        rounds = sum(
            1
            for m in messages
            if getattr(m, "tool_calls", None) and m.type == "ai"
        )
        cap = max_rounds if max_rounds is not None else self.MAX_TOOL_ROUNDS
        if rounds > cap:
            raise RuntimeError("Analyst requested tools after the final-report limit")
        return tool_node

    # ── Analyst routers ───────────────────────────────────────────────────────

    def should_continue_market(self, state: AgentState):
        """Determine if market analysis should continue."""
        return self._should_continue(state, "tools_market", "Msg Clear Market")

    def should_continue_social(self, state: AgentState):
        """Determine if sentiment-analyst tool round should continue.

        Method name keeps the legacy ``social`` suffix to match the
        ``AnalystType.SOCIAL = "social"`` wire value (saved-config
        back-compat); the returned ``clear_node`` label uses the v0.2.5
        rename so it matches the node registered by the execution plan.
        """
        return self._should_continue(state, "tools_social", "Msg Clear Sentiment")

    def should_continue_news(self, state: AgentState):
        """Determine if news analysis should continue."""
        return self._should_continue(state, "tools_news", "Msg Clear News")

    def should_continue_fundamentals(self, state: AgentState):
        """Determine if fundamentals analysis should continue."""
        return self._should_continue(state, "tools_fundamentals", "Msg Clear Fundamentals")

    def should_continue_compliance(self, state: AgentState):
        """Determine if compliance analysis should continue."""
        return self._should_continue(state, "tools_compliance", "Msg Clear Compliance")

    def should_continue_modeler(self, state: AgentState):
        """Determine if financial modeling should continue."""
        return self._should_continue(state, "tools_modeler", "Msg Clear Modeler")

    def should_continue_valuation(self, state: AgentState):
        """Determine if valuation analysis should continue."""
        return self._should_continue(state, "tools_valuation", "Msg Clear Valuation")

    def should_continue_competitive(self, state: AgentState):
        """Determine if competitive analysis should continue."""
        return self._should_continue(state, "tools_competitive", "Msg Clear Competitive")

    def should_continue_catalyst(self, state: AgentState):
        """Determine if catalyst analysis should continue."""
        return self._should_continue(state, "tools_catalyst", "Msg Clear Catalyst")

    def should_continue_debate(self, state: AgentState) -> str:
        """Determine if debate should continue.

        Uses the dedicated ``latest_speaker`` field (set explicitly by each
        researcher node) instead of matching string prefixes on the response
        text, which is fragile when the LLM output happens to contain the
        word "Bull" or "Bear" in an unrelated context.
        """

        if state.get("investment_plan"):
            return "Research Manager"
        if (
            state["investment_debate_state"]["count"] >= 2 * self.max_debate_rounds
        ):  # 3 rounds of back-and-forth between 2 agents
            return "Research Manager"
        latest_speaker = state["investment_debate_state"].get("latest_speaker", "")
        if latest_speaker == "Bull":
            return "Bear Researcher"
        return "Bull Researcher"

    def should_continue_risk_analysis(self, state: AgentState) -> str:
        """Determine if risk analysis should continue."""
        if state.get("final_trade_decision"):
            return "Portfolio Manager"
        if (
            state["risk_debate_state"]["count"] >= 3 * self.max_risk_discuss_rounds
        ):  # 3 rounds of back-and-forth between 3 agents
            return "Portfolio Manager"
        latest_speaker = state["risk_debate_state"].get("latest_speaker", "")
        if latest_speaker == "Aggressive":
            return "Conservative Analyst"
        if latest_speaker == "Conservative":
            return "Neutral Analyst"
        return "Aggressive Analyst"
