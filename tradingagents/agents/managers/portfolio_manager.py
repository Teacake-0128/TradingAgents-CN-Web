# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Portfolio Manager: synthesises the risk-analyst debate into the final decision.

Uses LangChain's ``with_structured_output`` so the LLM produces a typed
``PortfolioDecision`` directly, in a single call.  The result is rendered
back to markdown for storage in ``final_trade_decision`` so memory log,
CLI display, and saved reports continue to consume the same shape they do
today.  When a provider does not expose structured output, the agent falls
back gracefully to free-text generation.
"""

from __future__ import annotations

import math

from tradingagents.agents.utils.evidence import context as evidence_context, guard_decision, render_review, primary_context

from tradingagents.agents.schemas import PortfolioDecision, render_pm_decision
from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)
from tradingagents.agents.utils.structured import (
    bind_structured,
    invoke_structured_or_freetext,
)


def create_portfolio_manager(llm):
    structured_llm = bind_structured(llm, PortfolioDecision, "Portfolio Manager")

    def portfolio_manager_node(state) -> dict:
        instrument_context = get_instrument_context_from_state(state)

        history = state["risk_debate_state"]["history"]
        risk_debate_state = state["risk_debate_state"]
        research_plan = state["investment_plan"]
        trader_plan = state["trader_investment_plan"]

        past_context = state.get("past_context", "")
        if state.get("evidence_review"):
            from tradingagents.dataflows.as_of import historical_live_notice
            if historical_live_notice():past_context = ""
        lessons_line = (
            f"- Lessons from prior decisions and outcomes:\n{past_context}\n"
            if past_context
            else ""
        )

        prompt = f"""As the Portfolio Manager, synthesize the risk analysts' debate and deliver the final trading decision.

{instrument_context}

---

**Rating Scale** (use exactly one):
- **Buy**: Strong conviction to enter or add to position
- **Overweight**: Favorable outlook, gradually increase exposure
- **Hold**: Maintain current position, no action needed
- **Underweight**: Reduce exposure, take partial profits
- **Sell**: Exit position or avoid entry

**Context:**
- Research Manager's investment plan: **{research_plan}**
- Trader's transaction proposal: **{trader_plan}**
{lessons_line}
**Risk Analysts Debate History:**
{history}

---

Review the strongest counter-thesis and the conditions that would invalidate the conclusion. Distinguish facts from scenarios, use ranges when justified, and explicitly report uncertainty.
{evidence_context(state)}{primary_context(state)}{get_language_instruction()}"""

        target_notes = []
        def checked_render(decision):
            if state.get("evidence_review") is not None and decision.price_target is not None:
                ids = decision.price_target_source_ids
                sources = state.get("evidence_sources", {})
                eligible = {key for key, entry in sources.items() if entry.get("status") == "received" and entry.get("method") in {"get_fundamentals", "get_balance_sheet", "get_income_statement", "get_cashflow"}}
                calculation = decision.price_target_calculation
                arithmetic_ok = calculation is not None and math.isfinite(calculation.result()) and math.isclose(decision.price_target, calculation.result(), abs_tol=0.01, rel_tol=1e-6)
                if not decision.price_target_basis or not ids or not set(ids).issubset(eligible) or not arithmetic_ok:
                    target_notes.append("目标价缺少估值假设、有效财务引用或一致的算式，已撤下该数字；不影响保留有依据的定性分析。")
                    decision = decision.model_copy(update={"price_target": None})
            return render_pm_decision(decision)

        final_trade_decision = invoke_structured_or_freetext(
            structured_llm,
            llm,
            prompt,
            checked_render,
            "Portfolio Manager", require_validation=True,
        )
        was_fallback = "UNVALIDATED_DECISION" in final_trade_decision
        final_trade_decision = guard_decision(final_trade_decision, state, "Portfolio Manager")
        if target_notes:final_trade_decision += "\n\n" + "\n".join(target_notes)
        if state.get("evidence_review"):
            final_trade_decision += "\n\n" + render_review(state["evidence_review"], state.get("evidence_sources", {}))

        new_risk_debate_state = {
            "judge_decision": final_trade_decision,
            "history": risk_debate_state["history"],
            "aggressive_history": risk_debate_state["aggressive_history"],
            "conservative_history": risk_debate_state["conservative_history"],
            "neutral_history": risk_debate_state["neutral_history"],
            "latest_speaker": "Judge",
            "current_aggressive_response": risk_debate_state["current_aggressive_response"],
            "current_conservative_response": risk_debate_state["current_conservative_response"],
            "current_neutral_response": risk_debate_state["current_neutral_response"],
            "count": risk_debate_state["count"],
        }

        return {
            "risk_debate_state": new_risk_debate_state,
            "final_trade_decision": final_trade_decision,
            "decision_audit": {"target_notes": target_notes, "structured_fallback": was_fallback},
        }

    return portfolio_manager_node
