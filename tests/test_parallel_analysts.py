# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Exercise real LangGraph concurrency, tool isolation, joins and SQLite resume."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier, Lock
from time import sleep
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from tradingagents.agents.utils.agent_states import AgentState
from tradingagents.dataflows.config import config_scope, get_config
from tradingagents.graph.analyst_execution import (
    ANALYST_NODE_SPECS, build_analyst_batches, build_analyst_execution_plan,
    get_analyst_statuses,
)
from tradingagents.graph.checkpointer import get_checkpointer
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.parallel_analysts import build_isolated_analyst
from tradingagents.graph.propagation import Propagator
from tradingagents.graph.setup import GraphSetup
from tradingagents.utils.request_cache import cached_request, request_cache_scope


FACTORIES = {
    'market': 'create_market_analyst', 'social': 'create_sentiment_analyst',
    'news': 'create_news_analyst', 'fundamentals': 'create_fundamentals_analyst',
    'valuation': 'create_valuation_analyst',
}


def build_workflow(monkeypatch, selected, *, parallel=True, workers=2,
                   delay=0, barrier=None, failure=None):
    calls = Counter()
    active = [0, 0]
    lock = Lock()
    def factory(key):
        def node(state):
            with lock:
                calls[key] += 1
                active[0] += 1
                active[1] = max(active)
            try:
                if barrier is not None:
                    barrier.wait(timeout=3)
                sleep(delay)
                if failure and key == failure[0] and failure[1]:
                    raise RuntimeError('simulated provider failure')
                if key == 'valuation':
                    assert state['market_report'] and state['news_report']
                return {'messages': [AIMessage(content=key)],
                        ANALYST_NODE_SPECS[key].report_key: f'{key} report'}
            finally:
                with lock:
                    active[0] -= 1
        return lambda llm: node
    for key in selected:
        monkeypatch.setattr('tradingagents.graph.setup.' + FACTORIES[key], factory(key))
    def bull(state):
        calls['bull'] += 1
        for key in selected:
            assert state[ANALYST_NODE_SPECS[key].report_key] == f'{key} report'
        return {'investment_debate_state': {'count': 2, 'latest_speaker': 'Bull'}}
    monkeypatch.setattr('tradingagents.graph.setup.create_bull_researcher', lambda llm: bull)
    monkeypatch.setattr('tradingagents.graph.setup.create_bear_researcher', lambda llm: lambda s: {})
    monkeypatch.setattr('tradingagents.graph.setup.create_research_manager', lambda llm: lambda s: {'investment_plan': 'plan'})
    monkeypatch.setattr('tradingagents.graph.setup.create_trader', lambda llm: lambda s: {'trader_investment_plan': 'proposal'})
    monkeypatch.setattr('tradingagents.graph.setup.create_aggressive_debator', lambda llm: lambda s: {'risk_debate_state': {'count': 3}})
    monkeypatch.setattr('tradingagents.graph.setup.create_neutral_debator', lambda llm: lambda s: {})
    monkeypatch.setattr('tradingagents.graph.setup.create_conservative_debator', lambda llm: lambda s: {})
    monkeypatch.setattr('tradingagents.graph.setup.create_portfolio_manager', lambda llm: lambda s: {
        'final_trade_decision': '**Rating**: Hold',
        'risk_debate_state': {**s['risk_debate_state'], 'judge_decision': '**Rating**: Hold'},
    })
    setup = GraphSetup(None, None, {key: ToolNode([]) for key in selected}, ConditionalLogic())
    return setup.setup_graph(selected, parallel, workers), calls, active


def initial():
    return Propagator().create_initial_state('AAPL', '2026-10-09', instrument_context='Apple Inc.')


def test_parallel_overlap_and_join(monkeypatch):
    workflow, calls, active = build_workflow(monkeypatch, ['market', 'news'], barrier=Barrier(2))
    result = workflow.compile().invoke(initial())
    assert active[1] == 2  # A barrier cannot pass if the agents run sequentially.
    assert calls['bull'] == 1
    assert result['final_trade_decision'] == '**Rating**: Hold'
    assert set(result['analyst_wall_times']) == {'market', 'news'}


@pytest.mark.parametrize('parallel', [True, False])
def test_bounded_concurrency_and_enhanced_dependencies(monkeypatch, parallel):
    selected = ['market', 'news', 'social', 'fundamentals', 'valuation']
    workflow, calls, active = build_workflow(monkeypatch, selected, parallel=parallel, delay=.02)
    result = workflow.compile().invoke(initial())
    assert active[1] == (2 if parallel else 1)
    assert calls['bull'] == 1
    assert result['valuation_report'] == 'valuation report'


def test_tool_conversations_do_not_cross_agents():
    @tool
    def echo(label: str) -> str:
        """Echo analyst identity."""
        return label
    workflow = StateGraph(AgentState)
    for key in ['market', 'news']:
        spec = ANALYST_NODE_SPECS[key]
        def make_node(key, report_key):
            def node(state):
                messages = state['messages']
                assert all(not isinstance(m, ToolMessage) or m.content == key for m in messages)
                if isinstance(messages[-1], HumanMessage):
                    return {'messages': [AIMessage(content='', tool_calls=[{
                        'name': 'echo', 'args': {'label': key}, 'id': key,
                    }])]}
                assert isinstance(messages[-1], ToolMessage)
                from tradingagents.agents.utils.evidence import collect_sources
                return {'messages': [AIMessage(content=f'{key} done')], report_key: f'{key} done', 'evidence_sources':collect_sources(state)}
            return node
        run, _ = build_isolated_analyst(spec, make_node(key, spec.report_key), ToolNode([echo]), ConditionalLogic())
        workflow.add_node(key, run)
        workflow.add_edge(START, key)
    workflow.add_node('join', lambda state: {})
    workflow.add_edge(['market', 'news'], 'join')
    workflow.add_edge('join', END)
    result = workflow.compile().invoke(initial())
    assert result['market_report'] == 'market done'
    assert result['news_report'] == 'news done'
    assert {record['content'] for record in result['evidence_sources'].values()}=={'market','news'}
    assert len(result['messages']) == 1  # No tool message leaks into shared history.


def test_parallel_resume_reuses_successful_branch(monkeypatch, tmp_path):
    failure = ['news', True]
    workflow, calls, _ = build_workflow(monkeypatch, ['market', 'news'], failure=failure)
    with get_checkpointer(tmp_path, 'AAPL') as saver:
        graph = workflow.compile(checkpointer=saver)
        config = {'configurable': {'thread_id': 'parallel-resume'}}
        with pytest.raises(RuntimeError, match='simulated provider failure'):
            graph.invoke(initial(), config=config)
        completed = calls['market']
        failure[1] = False
        result = graph.invoke(None, config=config)
    assert completed == 1
    assert calls['market'] == 1  # Successful sibling was saved as a pending write.
    assert calls['bull'] == 1
    assert result['news_report'] == 'news report'


def test_batches_and_ui_match_selected_order():
    plan = build_analyst_execution_plan(['market', 'news', 'valuation', 'social'])
    assert [[s.key for s in batch] for batch in build_analyst_batches(plan, True, 2)] == [
        ['market', 'news'], ['valuation'], ['social']]
    assert get_analyst_statuses(plan, {}, True, 2) == {
        'market': 'in_progress', 'news': 'in_progress', 'valuation': 'pending', 'social': 'pending'}
    statuses = get_analyst_statuses(plan, {'market_report': 'm', 'news_report': 'n'}, True, 2)
    assert statuses['valuation'] == 'in_progress' and statuses['social'] == 'pending'


@pytest.mark.parametrize('workers', [0, 5, True, '2'])
def test_invalid_worker_count_rejected(workers):
    with pytest.raises(ValueError):
        build_analyst_batches(build_analyst_execution_plan(['market']), True, workers)


def test_duplicate_analysts_rejected():
    with pytest.raises(ValueError, match='duplicate'):
        build_analyst_execution_plan(['market', 'market'])


def test_duplicate_requests_share_inflight_work():
    count = [0]
    def fetch():
        count[0] += 1
        sleep(.03)
        return 'fresh data'
    with request_cache_scope(), ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(copy_context().run, cached_request, 'same-key', fetch) for _ in range(4)]
        assert [f.result() for f in futures] == ['fresh data'] * 4
        assert count[0] == 1
    with request_cache_scope():
        assert cached_request('same-key', fetch) == 'fresh data'
    assert count[0] == 2  # The next analysis always fetches fresh data.


def test_failed_and_unavailable_data_are_retried():
    calls = [0]
    def fetch():
        calls[0] += 1
        if calls[0] == 1:
            raise ValueError('offline')
        return 'usable data'
    with request_cache_scope():
        with pytest.raises(ValueError):
            cached_request('key', fetch)
        assert cached_request('key', fetch) == 'usable data'
        assert cached_request('key', fetch) == 'usable data'
        assert cached_request('missing', lambda: 'NO_DATA_AVAILABLE') == 'NO_DATA_AVAILABLE'
        assert cached_request('missing', lambda: 'now available') == 'now available'
    assert calls[0] == 2


def test_config_scope_reaches_graph_workers_and_restores(monkeypatch):
    baseline = get_config()
    workflow = StateGraph(AgentState)
    workflow.add_node('check', lambda s: {'market_report': get_config()['output_language']})
    workflow.add_edge(START, 'check')
    workflow.add_edge('check', END)
    with config_scope({'output_language': 'Chinese'}):
        assert workflow.compile().invoke(initial())['market_report'] == 'Chinese'
        with config_scope({'output_language': 'Japanese'}):
            assert get_config()['output_language'] == 'Japanese'
        assert get_config()['output_language'] == 'Chinese'
    assert get_config() == baseline


def test_graph_stream_scopes_cache(monkeypatch):
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    instance = object.__new__(TradingAgentsGraph)
    instance.config = {'output_language': 'Chinese'}
    calls = [0]
    def fetch():
        calls[0] += 1
        return 'data'
    workflow = StateGraph(AgentState)
    def node(state):
        assert get_config()['output_language'] == 'Chinese'
        cached_request('same', fetch)
        return {'market_report': cached_request('same', fetch)}
    workflow.add_node('test', node)
    workflow.add_edge(START, 'test')
    workflow.add_edge('test', END)
    instance.graph = workflow.compile()
    assert list(instance.stream(initial(), stream_mode='values'))[-1]['market_report'] == 'data'
    assert calls[0] == 1


def test_vendor_cache_respects_arguments_configuration_and_disable(monkeypatch):
    from tradingagents.dataflows import interface
    fetch = lambda *args, **kwargs: 'data'
    with patch.object(interface, '_route_to_vendor', side_effect=fetch) as vendor:
        with request_cache_scope():
            interface.route_to_vendor('get_news', 'AAPL', '2026-10-01', '2026-10-09')
            interface.route_to_vendor('get_news', 'AAPL', '2026-10-01', '2026-10-09')
            assert vendor.call_count == 1
            interface.route_to_vendor('get_news', 'AAPL', '2026-10-02', '2026-10-09')
            assert vendor.call_count == 2
            with config_scope({'news_article_limit': 3}):
                interface.route_to_vendor('get_news', 'AAPL', '2026-10-01', '2026-10-09')
            assert vendor.call_count == 3
            with config_scope({'cache_enabled': False}):
                interface.route_to_vendor('get_news', 'AAPL', '2026-10-01', '2026-10-09')
                interface.route_to_vendor('get_news', 'AAPL', '2026-10-01', '2026-10-09')
            assert vendor.call_count == 5


def test_parallel_mode_changes_checkpoint_signature():
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    g = object.__new__(TradingAgentsGraph)
    g.selected_analysts = ('market', 'news')
    g.config = {'max_debate_rounds': 1, 'max_risk_discuss_rounds': 1, 'parallel_analysts': False}
    sequential = g._run_signature('stock')
    g.config['parallel_analysts'] = True
    parallel = g._run_signature('stock')
    assert sequential != parallel
    g.config['analyst_workers'] = 4
    assert parallel != g._run_signature('stock')


def test_public_stream_resumes_failed_batch_without_restarting(monkeypatch, tmp_path):
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    failure = ['news', True]
    workflow, calls, _ = build_workflow(monkeypatch, ['market', 'news'], failure=failure)
    instance = object.__new__(TradingAgentsGraph)
    instance.config = {'parallel_analysts': True}
    with get_checkpointer(tmp_path, 'AAPL') as saver:
        instance.graph = workflow.compile(checkpointer=saver)
        kwargs = {'config': {'configurable': {'thread_id': 'public-resume'}}, 'stream_mode': 'values'}
        with pytest.raises(RuntimeError, match='simulated'):
            list(instance.stream(initial(), **kwargs))
        failure[1] = False
        result = list(instance.stream(initial(), **kwargs))[-1]
    assert calls['market'] == 1
    assert calls['bull'] == 1
    assert result['news_report'] == 'news report'


def test_ohlcv_reused_but_mutable_frames_are_independent():
    import pandas as pd
    from tradingagents.dataflows.stockstats_utils import load_ohlcv
    frame = pd.DataFrame({'Date': pd.to_datetime(['2026-10-09']), 'Close': [10.]})
    with patch('tradingagents.dataflows.stockstats_utils._load_ohlcv', return_value=frame) as fetch:
        with request_cache_scope():
            first = load_ohlcv('AAPL', '2026-10-09')
            first.loc[0, 'Close'] = 1000.
            second = load_ohlcv('AAPL', '2026-10-09')
            assert second.loc[0, 'Close'] == 10.
            assert fetch.call_count == 1
            load_ohlcv('AAPL', '2026-10-08')
            assert fetch.call_count == 2


def test_public_stream_forwards_private_messages_without_contaminating_state(monkeypatch):
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    workflow, _, _ = build_workflow(monkeypatch, ['market', 'news'])
    instance = object.__new__(TradingAgentsGraph)
    instance.config = {'parallel_analysts': True}
    instance.graph = workflow.compile()
    chunks = list(instance.stream(initial(), stream_mode='values'))
    contents = [m.content for chunk in chunks for m in chunk.get('messages', [])
                if isinstance(m, AIMessage)]
    assert 'market' in contents and 'news' in contents
    final = chunks[-1]
    assert len(final['messages']) == 1
    assert final['market_report'] == 'market report' and final['news_report'] == 'news report'


def test_failed_private_tool_loop_resumes_after_successful_tool(tmp_path):
    counters = Counter()
    fail = [True]
    @tool
    def fetch_evidence() -> str:
        """Fetch evidence."""
        counters['tool'] += 1
        return 'evidence'
    spec = ANALYST_NODE_SPECS['market']
    def analyst(state):
        if isinstance(state['messages'][-1], HumanMessage):
            counters['discovery'] += 1
            return {'messages': [AIMessage(content='', tool_calls=[{
                'name': 'fetch_evidence', 'args': {}, 'id': 'evidence'}])]}
        if fail[0]:
            raise RuntimeError('report unavailable')
        return {'messages': [AIMessage(content='done')], 'market_report': 'done'}
    run, _ = build_isolated_analyst(spec, analyst, ToolNode([fetch_evidence]), ConditionalLogic())
    workflow = StateGraph(AgentState)
    workflow.add_node('market', run)
    workflow.add_edge(START, 'market')
    workflow.add_edge('market', END)
    with get_checkpointer(tmp_path, 'AAPL') as saver:
        graph = workflow.compile(checkpointer=saver)
        config = {'configurable': {'thread_id': 'private-resume'}}
        with pytest.raises(RuntimeError, match='report unavailable'):
            graph.invoke(initial(), config=config)
        fail[0] = False
        result = graph.invoke(None, config=config)
    assert result['market_report'] == 'done'
    assert counters['tool'] == 1
    assert counters['discovery'] == 1


def test_web_sse_finishes_with_both_reports_and_live_messages(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import web.app as web
    monkeypatch.setitem(web.app.config, "RUNS_DATA_DIR", str(tmp_path))
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    workflow, _, _ = build_workflow(monkeypatch, ['market', 'news'], delay=.01)
    stored = []
    def graph_factory(selected, config, **kwargs):
        instance = object.__new__(TradingAgentsGraph)
        instance.config = config
        instance.workflow = workflow
        instance.graph = workflow.compile()
        instance.propagator = Propagator()
        instance._checkpointer_ctx = None
        instance.memory_log = SimpleNamespace(
            get_past_context=lambda ticker: '',
            store_decision=lambda **kwargs: stored.append(kwargs),
        )
        instance._resolve_pending_entries = lambda ticker: None
        instance.resolve_instrument_context = lambda ticker, asset_type: 'Apple Inc.'
        return instance
    monkeypatch.setattr(web, 'TradingAgentsGraph', graph_factory)
    with web.app.test_client() as client:
        response = client.post('/api/analyze', json={
            'ticker': 'AAPL', 'analysis_date': '2026-10-09',
            'analysts': ['market', 'news'], 'checkpoint_enabled': False,
        })
        payload = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'event: error' not in payload
    assert 'event: complete' in payload and 'event: done' in payload
    assert 'market report' in payload and 'news report' in payload
    assert '"content": "market"' in payload and '"content": "news"' in payload
    assert len(stored) == 1


def test_cli_reports_both_active_analysts():
    from cli.main import MessageBuffer, update_analyst_statuses
    buffer = MessageBuffer()
    buffer.init_for_analysis(['market', 'news'])
    update_analyst_statuses(buffer, {}, config={'parallel_analysts': True, 'analyst_workers': 2})
    assert buffer.agent_status['Market Analyst'] == 'in_progress'
    assert buffer.agent_status['News Analyst'] == 'in_progress'
    update_analyst_statuses(buffer, {'market_report': 'm', 'news_report': 'n'},
                            config={'parallel_analysts': True, 'analyst_workers': 2})
    assert buffer.agent_status['Market Analyst'] == 'completed'
    assert buffer.agent_status['News Analyst'] == 'completed'
    assert buffer.agent_status['Bull Researcher'] == 'in_progress'


def test_enhanced_analyst_cache_hint_uses_defined_report_key():
    from types import SimpleNamespace
    from langchain_core.runnables import RunnableLambda
    from tradingagents.agents.analysts.enhanced_analysts import _build_enhanced_node
    llm = SimpleNamespace(model_name='fake-model', bind_tools=lambda tools: RunnableLambda(
        lambda messages: AIMessage(content='valuation report')))
    node = _build_enhanced_node(llm, tools=[], system_message='Analyze.',
                                report_key='valuation_report', tool_hint='')
    state = initial()
    state['messages'] = [HumanMessage(content='Analyze Apple')]
    assert node(state)['valuation_report'] == 'valuation report'
