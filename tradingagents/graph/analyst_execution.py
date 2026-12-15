# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
from collections.abc import Iterable
from dataclasses import dataclass
from time import monotonic


@dataclass(frozen=True)
class AnalystNodeSpec:
    key: str
    agent_node: str
    clear_node: str
    tool_node: str
    report_key: str


@dataclass(frozen=True)
class AnalystExecutionPlan:
    specs: list[AnalystNodeSpec]


ANALYST_NODE_SPECS: dict[str, AnalystNodeSpec] = {
    "market": AnalystNodeSpec(
        key="market",
        agent_node="Market Analyst",
        clear_node="Msg Clear Market",
        tool_node="tools_market",
        report_key="market_report",
    ),
    "social": AnalystNodeSpec(
        # Wire key stays "social" for saved-config back-compat; the
        # user-facing label is "Sentiment Analyst" to match the rename
        # that landed in v0.2.5 (sentiment_analyst now ingests news +
        # StockTwits + Reddit, not just social media).
        key="social",
        agent_node="Sentiment Analyst",
        clear_node="Msg Clear Sentiment",
        tool_node="tools_social",
        report_key="sentiment_report",
    ),
    "news": AnalystNodeSpec(
        key="news",
        agent_node="News Analyst",
        clear_node="Msg Clear News",
        tool_node="tools_news",
        report_key="news_report",
    ),
    "fundamentals": AnalystNodeSpec(
        key="fundamentals",
        agent_node="Fundamentals Analyst",
        clear_node="Msg Clear Fundamentals",
        tool_node="tools_fundamentals",
        report_key="fundamentals_report",
    ),
    # ── Enhanced deep-research analysts (opt-in via selected_analysts) ──
    "compliance": AnalystNodeSpec(
        key="compliance",
        agent_node="Compliance Analyst",
        clear_node="Msg Clear Compliance",
        tool_node="tools_compliance",
        report_key="compliance_report",
    ),
    "modeler": AnalystNodeSpec(
        key="modeler",
        agent_node="Financial Modeler",
        clear_node="Msg Clear Modeler",
        tool_node="tools_modeler",
        report_key="modeler_report",
    ),
    "valuation": AnalystNodeSpec(
        key="valuation",
        agent_node="Valuation Analyst",
        clear_node="Msg Clear Valuation",
        tool_node="tools_valuation",
        report_key="valuation_report",
    ),
    "competitive": AnalystNodeSpec(
        key="competitive",
        agent_node="Competitive Analyst",
        clear_node="Msg Clear Competitive",
        tool_node="tools_competitive",
        report_key="competitive_report",
    ),
    "catalyst": AnalystNodeSpec(
        key="catalyst",
        agent_node="Catalyst Analyst",
        clear_node="Msg Clear Catalyst",
        tool_node="tools_catalyst",
        report_key="catalyst_report",
    ),
}


def build_analyst_execution_plan(
    selected_analysts: Iterable[str],
) -> AnalystExecutionPlan:
    specs: list[AnalystNodeSpec] = []
    seen = set()
    for analyst_key in selected_analysts:
        spec = ANALYST_NODE_SPECS.get(analyst_key)
        if spec is None:
            raise ValueError(f"unknown analyst key: {analyst_key}")
        if analyst_key in seen:
            raise ValueError(f"duplicate analyst key: {analyst_key}")
        seen.add(analyst_key)
        specs.append(spec)

    if not specs:
        raise ValueError("at least one analyst must be selected")

    return AnalystExecutionPlan(specs=specs)


CORE_ANALYSTS = frozenset(("market", "social", "news", "fundamentals"))


def build_analyst_batches(plan, parallel_analysts=False, workers=2):
    """Keep enhanced analysts and their dependencies in the selected order."""
    if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 4:
        raise ValueError("analyst_workers must be an integer between 1 and 4")
    batches = []
    for spec in plan.specs:
        if (parallel_analysts and spec.key in CORE_ANALYSTS and batches
                and batches[-1][0].key in CORE_ANALYSTS and len(batches[-1]) < workers):
            batches[-1].append(spec)
        else:
            batches.append([spec])
    return batches


def get_analyst_statuses(plan, reports, parallel_analysts=False, workers=2):
    statuses = {spec.key: "completed" if reports.get(spec.report_key) else "pending"
                for spec in plan.specs}
    for batch in build_analyst_batches(plan, parallel_analysts, workers):
        unfinished = [spec for spec in batch if statuses[spec.key] != "completed"]
        if unfinished:
            for spec in unfinished:
                statuses[spec.key] = "in_progress"
            break
    return statuses


def get_initial_analyst_node(plan: AnalystExecutionPlan) -> str:
    return plan.specs[0].agent_node


class AnalystWallTimeTracker:
    def __init__(self, plan: AnalystExecutionPlan):
        self.plan = plan
        self._started_at: dict[str, float] = {}
        self._wall_times: dict[str, float] = {}

    def mark_started(self, analyst_key: str, started_at: float | None = None) -> None:
        if analyst_key not in ANALYST_NODE_SPECS:
            raise ValueError(f"unknown analyst key: {analyst_key}")
        self._started_at.setdefault(analyst_key, monotonic() if started_at is None else started_at)

    def mark_completed(
        self,
        analyst_key: str,
        completed_at: float | None = None,
    ) -> None:
        if analyst_key not in ANALYST_NODE_SPECS:
            raise ValueError(f"unknown analyst key: {analyst_key}")
        if analyst_key in self._wall_times:
            return
        started_at = self._started_at.get(analyst_key)
        if started_at is None:
            return
        finished_at = monotonic() if completed_at is None else completed_at
        self._wall_times[analyst_key] = max(0.0, finished_at - started_at)

    def get_wall_times(self) -> dict[str, float]:
        return dict(self._wall_times)

    def format_summary(self) -> str:
        parts = []
        for spec in self.plan.specs:
            duration = self._wall_times.get(spec.key)
            if duration is not None:
                label = spec.agent_node.removesuffix(" Analyst")
                parts.append(f"{label} {duration:.2f}s")
        if not parts:
            return "Analyst wall time: pending"
        return "Analyst wall time: " + " | ".join(parts)


def sync_analyst_tracker_from_chunk(
    tracker: AnalystWallTimeTracker,
    chunk: dict[str, str],
    now: float | None = None,
) -> None:
    current_time = monotonic() if now is None else now
    measured = chunk.get("analyst_wall_times", {})
    for key, duration in measured.items():
        if key in ANALYST_NODE_SPECS:
            tracker._wall_times[key] = duration
    active_found = False

    for spec in tracker.plan.specs:
        has_report = bool(chunk.get(spec.report_key))

        if has_report:
            tracker.mark_started(spec.key, started_at=current_time)
            tracker.mark_completed(spec.key, completed_at=current_time)
            continue

        if not active_found:
            tracker.mark_started(spec.key, started_at=current_time)
            active_found = True
