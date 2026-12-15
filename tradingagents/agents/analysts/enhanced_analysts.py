# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Enhanced analysts — deep-research nodes beyond the core four.

These analysts mirror the structure of the classic analysts (market /
social / news / fundamentals) but target the sections of a sell-side
deep-dive report that the core team does not produce:

- Compliance Analyst   — due-diligence scan (negative news, litigation,
                         regulatory exposure) via Surf web tools
- Financial Modeler    — 3-year P&L forecast with bull/base/bear scenarios
- Valuation Analyst    — DCF + rNPV + SOTP target-price estimate
- Competitive Analyst  — competitive landscape / moat matrix
- Catalyst Analyst     — forward event calendar (data readouts, filings,
                         approvals, patent expiries)

Each factory returns a LangGraph node function with the same signature
as the classic analysts (state -> dict with messages + report key).
"""

from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from tradingagents.agents.utils.agent_utils import (
    get_instrument_context_from_state,
    get_language_instruction,
)
from tradingagents.agents.utils.analyst_invocation import invoke_analyst
from tradingagents.agents.utils.evidence import collect_sources

try:
    from tradingagents.agents.utils.surf_tools import (
        surf_company_scan,
        surf_fetch_page,
        surf_news,
        surf_stock_price,
    )
    SURF_TOOLS = [surf_company_scan, surf_fetch_page, surf_news, surf_stock_price]
except ImportError:  # pragma: no cover - surf_tools is optional
    SURF_TOOLS = []


def _build_enhanced_node(
    llm,
    *,
    tools: list,
    system_message: str,
    report_key: str,
    tool_hint: str,
):
    """Shared node factory: analyst prompt -> llm.bind_tools -> node.

    Args:
        llm: The LLM to bind.
        tools: LangChain tool list exposed to the LLM.
        system_message: Role description for the analyst.
        report_key: AgentState key the produced report is stored under.
        tool_hint: Sentence describing available tools, appended to prompt.
    """

    def node(state):
        current_date = state["trade_date"]
        instrument_context = get_instrument_context_from_state(state)

        prior = ""
        if report_key in {"modeler_report", "valuation_report"}:
            if state.get("fundamentals_report"):
                prior += "\nPrior fundamental interpretation (not primary evidence):\n" + state["fundamentals_report"]
            if report_key == "valuation_report" and state.get("modeler_report"):
                prior += "\nPrior forecast scenarios (assumptions, not facts):\n" + state["modeler_report"]
        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " Use the provided tools to progress towards answering the question."
                    " If you are unable to fully answer, that's OK; another assistant with different tools"
                    " will help where you left off. Execute what you can to make progress."
                    " If you or any other assistant has the FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** or deliverable,"
                    " prefix your response with FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** so the team knows to stop."
                    " You have access to the following tools: {tool_names}."
                    " Today's date is {current_date}; treat it as 'now' for all analysis and tool-call date ranges. {instrument_context}\n"
                    "{system_message}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )
        prompt = prompt.partial(system_message=system_message + prior)
        prompt = prompt.partial(tool_names=", ".join(t.name for t in tools))
        prompt = prompt.partial(current_date=current_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        result = invoke_analyst(
            prompt, llm, tools, state, report_key,
        )

        # Keep whatever text the LLM produced, even when it also emitted
        # tool_calls on the final round (the graph may force the analyst to
        # wrap up at MAX_TOOL_ROUNDS — an empty report would otherwise be
        # lost entirely downstream).
        report = "" if getattr(result, "tool_calls", None) else (result.content or "")

        return {
            "messages": [result],
            report_key: report,
            "evidence_sources": collect_sources(state),
        }

    return node


def create_compliance_analyst(llm):
    """合规核查分析师 — 尽职调查负面扫描。

    Uses Surf web tools to hunt for negative news, litigation, regulatory
    action, and compliance red flags, then writes a clean due-diligence
    summary for the risk team.
    """
    tools = SURF_TOOLS
    system_message = (
        "You are a compliance and due-diligence analyst. Your job is to scan for "
        "negative signals about the company: lawsuits, regulatory penalties, "
        "fraud allegations, product-safety issues, insider-selling red flags, "
        "delisting risk, and management controversies. "
        f"Use the available tools to gather evidence: {', '.join(t.name for t in tools)}. "
        "If a tool returns '<surf: ...>' it means the source was unreachable — note that "
        "as a limitation rather than claiming a clean bill of health. "
        "Write a structured due-diligence report with sections: "
        "**1) 负面新闻扫描** **2) 诉讼与处罚** **3) 监管风险** **4) 治理与内幕交易信号** "
        "**5) 合规结论** (无重大风险 / 存在需关注事项 / 高风险, 附证据). "
        + get_language_instruction()
    )
    return _build_enhanced_node(
        llm,
        tools=tools,
        system_message=system_message,
        report_key="compliance_report",
        tool_hint=", ".join(t.name for t in tools),
    )


def create_financial_modeler(llm):
    """财务建模分析师 — 三年盈利预测 + 敏感性分析。"""
    from tradingagents.agents.utils.agent_utils import (
        get_balance_sheet,
        get_cashflow,
        get_fundamentals,
        get_income_statement,
    )

    tools = [get_fundamentals, get_income_statement, get_balance_sheet, get_cashflow]
    system_message = (
        "You are a sell-side financial modeler. Build a 3-year financial forecast "
        "(revenue, gross margin, operating expenses, net profit, EPS) for the company, "
        "anchored in the actual historical statements you fetch. "
        "Provide THREE scenarios: 悲观 (bear), 中性 (base), 乐观 (bull) — each with its "
        "own revenue growth, margin, and EPS trajectory. End with a markdown table "
        "summarizing the three scenarios for each forecast year. "
        "Use the available tools: `get_fundamentals`, `get_income_statement`, "
        "`get_balance_sheet`, `get_cashflow`. State every key assumption explicitly. "
        + get_language_instruction()
    )
    return _build_enhanced_node(
        llm,
        tools=tools,
        system_message=system_message,
        report_key="modeler_report",
        tool_hint=", ".join(t.name for t in tools),
    )


def create_valuation_analyst(llm):
    """估值分析师 — DCF / rNPV / SOTP 目标价区间。"""
    from tradingagents.agents.utils.agent_utils import (
        get_fundamentals,
        get_indicators,
        get_stock_data, get_cashflow, get_income_statement, get_balance_sheet,
    )

    from tradingagents.agents.utils.valuation_math import valuation_math
    tools = [get_fundamentals, get_stock_data, get_indicators, get_cashflow, get_income_statement, get_balance_sheet, valuation_math]
    system_message = (
        "You are a valuation analyst. Estimate a target price range for the company "
        "using a combination of methods appropriate to its stage: DCF for mature cash "
        "flows, rNPV (risk-adjusted net present value) for clinical/development-stage "
        "pipelines, and SOTP (sum-of-the-parts) when the company has multiple businesses. "
        "Use valuation_math for PE/PB, ROE and equity DCF scenarios. Cite inputs separately; never substitute operating cash flow for FCFE or treat tool inputs as verified. Omit unsupported calculations. Fetch fundamentals, price history, and indicators with the tools to ground your "
        "numbers. Only produce DCF when cash-flow, discount-rate and share-count inputs are available; do not invent peer multiples or pipeline probabilities. If inputs are missing, provide a qualitative assessment and list the gaps instead of a target price. Present: **1) 估值方法选择与理由** **2) 关键假设** **3) 各方法估值结果表** "
        "**4) 目标价区间与当前价对比 (潜在涨跌幅)**. "
        + get_language_instruction()
    )
    return _build_enhanced_node(
        llm,
        tools=tools,
        system_message=system_message,
        report_key="valuation_report",
        tool_hint=", ".join(t.name for t in tools),
    )


def create_competitive_analyst(llm):
    """竞争格局分析师 — 竞品矩阵与护城河。"""
    tools = SURF_TOOLS
    system_message = (
        "You are a competitive-intelligence analyst. Identify the company's main "
        "competitors, their products/pipelines, relative progress, and strengths/weaknesses. "
        "Produce a competitive matrix: 公司 / 产品管线 / 临床进度 / 技术路径 / 差异化优势 / 威胁等级. "
        "Then assess the company's moat: 技术壁垒, 渠道壁垒, 成本优势, 转换成本, 政策壁垒. "
        "Conclude with where the company wins and where it is exposed. "
        f"Use the available tools to gather evidence: {', '.join(t.name for t in tools)}. "
        + get_language_instruction()
    )
    return _build_enhanced_node(
        llm,
        tools=tools,
        system_message=system_message,
        report_key="competitive_report",
        tool_hint=", ".join(t.name for t in tools),
    )


def create_catalyst_analyst(llm):
    """催化剂分析师 — 未来事件日历。"""
    tools = SURF_TOOLS
    system_message = (
        "You are a catalyst analyst. Build a forward-looking event calendar for the "
        "company over the next 12-24 months: clinical data readouts, FDA/regulatory "
        "submissions, approval dates, earnings dates, product launches, patent expiries, "
        "and known macro/policy events that could move the stock. "
        "For each catalyst give: 预计时间 / 事件 / 潜在影响方向与幅度 / 对交易决策的含义. "
        "Mark the ones with the highest expected impact. "
        f"Use the available tools to gather evidence: {', '.join(t.name for t in tools)}. "
        "If a date is uncertain, say so instead of inventing one. "
        + get_language_instruction()
    )
    return _build_enhanced_node(
        llm,
        tools=tools,
        system_message=system_message,
        report_key="catalyst_report",
        tool_hint=", ".join(t.name for t in tools),
    )
