# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Verify finished work survives pause, browser disconnect and process restart."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from tradingagents.agents.utils.agent_states import AgentState
from tradingagents.agents.utils.analyst_invocation import invoke_analyst
from tradingagents.dataflows.config import config_scope
from tradingagents.graph.analyst_execution import ANALYST_NODE_SPECS
from tradingagents.graph.checkpointer import get_checkpointer
from tradingagents.graph.control import RunPaused
from tradingagents.graph.parallel_analysts import build_isolated_analyst
from tradingagents.graph.propagation import Propagator
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.utils.llm_cache import cached_llm_invoke, clear_llm_cache
from tradingagents.utils.performance import RunMetrics
from web.run_manager import RunManager, RunStore


@pytest.fixture(autouse=True)
def fresh_cache():
    clear_llm_cache()


def state():
    return Propagator().create_initial_state('AAPL', '2026-10-09')


class ToolLoopModel(BaseChatModel):
    calls: int = 0
    @property
    def _llm_type(self):
        return 'test-tool-loop'
    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=tools)
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        if kwargs.get('tools'):
            message = AIMessage(content='collecting', tool_calls=[{
                'name': 'evidence', 'args': {}, 'id': f'call-{self.calls}'}])
        else:
            assert isinstance(messages[-1], HumanMessage)
            assert 'final analysis report' in messages[-1].content
            message = AIMessage(content='Final report based on collected evidence.')
        return ChatResult(generations=[ChatGeneration(message=message)])


def loop_workflow(model, fetch):
    prompt = ChatPromptTemplate.from_messages([('system', 'Use verified sources.'),
                                              MessagesPlaceholder('messages')])
    @tool
    def evidence() -> str:
        """Get evidence."""
        return fetch()
    def analyst(state):
        result = invoke_analyst(prompt, model, [evidence], state, 'market')
        return {'messages': [result], 'market_report': '' if result.tool_calls else result.content}
    runner, _ = build_isolated_analyst(ANALYST_NODE_SPECS['market'], analyst,
                                     ToolNode([evidence]), ConditionalLogic())
    workflow = StateGraph(AgentState)
    workflow.add_node('market', runner)
    workflow.add_edge(START, 'market')
    workflow.add_edge('market', END)
    return workflow


def instance(workflow, tmp_path):
    graph = object.__new__(TradingAgentsGraph)
    graph.config = {'checkpoint_enabled': True, 'data_cache_dir': str(tmp_path),
                    'max_debate_rounds': 1, 'max_risk_discuss_rounds': 1}
    graph.workflow = workflow
    graph.graph = workflow.compile()
    graph.selected_analysts = ('market',)
    graph.propagator = Propagator()
    graph._checkpointer_ctx = None
    graph.metrics = RunMetrics()
    graph.stop_event = Event()
    return graph


def test_limit_executes_three_tools_then_finishes_report(tmp_path):
    calls = []
    model = ToolLoopModel()
    graph = instance(loop_workflow(model, lambda: calls.append(1) or 'data'), tmp_path)
    args = graph.prepare_stream('AAPL', '2026-10-09')
    try:
        result = list(graph.stream(state(), **args))[-1]
    finally:
        graph.close_stream()
    assert model.calls == 4
    assert len(calls) == 3
    assert result['market_report'].startswith('Final report')


def test_pause_after_tool_and_resume_new_graph_preserves_tool_result(tmp_path):
    calls = []
    model = ToolLoopModel()
    holder = []
    def fetch():
        calls.append(1)
        if len(calls) == 1:
            holder[0].stop_event.set()
        return 'data'
    workflow = loop_workflow(model, fetch)
    graph = instance(workflow, tmp_path)
    holder.append(graph)
    args = graph.prepare_stream('AAPL', '2026-10-09')
    try:
        with pytest.raises(RunPaused):
            list(graph.stream(state(), **args))
    finally:
        graph.close_stream()
    assert len(calls) == 1
    # Rebuild workflow and open a new SQLite connection, like a server restart.
    resumed = instance(loop_workflow(model, fetch), tmp_path)
    holder[0] = resumed
    args = resumed.prepare_stream('AAPL', '2026-10-09')
    try:
        result = list(resumed.stream(state(), **args))[-1]
    finally:
        resumed.close_stream()
    assert result['market_report'].startswith('Final report')
    assert len(calls) == 3  # Not 4: the first finished request was not repeated.
    assert model.calls == 4


def test_cache_separates_system_prompt_language_backend_and_model():
    class Model:
        calls = 0
        def invoke(self, messages):
            self.calls += 1
            return AIMessage(content=str(self.calls))
    model = Model()
    messages = [HumanMessage(content='AAPL'), ToolMessage(content='data', tool_call_id='1')]
    context = {'backend': 'https://one.invalid', 'model': 'one', 'language': 'Chinese'}
    cached_llm_invoke(model, messages, cache_context=context)
    cached_llm_invoke(model, messages, cache_context=context)
    assert model.calls == 1
    for key, value in [('backend', 'https://two.invalid'), ('model', 'two'), ('language', 'English')]:
        cached_llm_invoke(model, messages, cache_context={**context, key: value})
    assert model.calls == 4
    from langchain_core.messages import SystemMessage
    cached_llm_invoke(model, [SystemMessage(content='Changed instructions'), *messages], cache_context=context)
    assert model.calls == 5


def test_run_config_excludes_credentials_and_survives_restart(tmp_path):
    manager = RunManager(tmp_path)
    record = manager.create({'ticker': 'AAPL', 'analysis_date': '2026-10-09',
                             'api_key': 'do-not-store', 'OPENAI_API_KEY': 'secret'})
    manager.store.update(record['run_id'], status='running')
    restarted = RunManager(tmp_path)
    saved = restarted.store.load(record['run_id'])
    assert saved['status'] == 'interrupted'
    assert saved['config'] == {'ticker': 'AAPL', 'analysis_date': '2026-10-09'}
    assert 'secret' not in restarted.store.path(record['run_id']).read_text()


def test_manager_attaches_existing_worker_and_pauses(tmp_path):
    manager = RunManager(tmp_path)
    record = manager.create({'ticker': 'AAPL'})
    started = Event()
    def worker(stop):
        started.set()
        stop.wait(3)
        manager.store.update(record['run_id'], status='paused')
        manager.emit(record['run_id'], 'paused', {})
        manager.emit(record['run_id'], 'done', {})
    assert manager.start(record['run_id'], worker)
    assert started.wait(2)
    assert not manager.start(record['run_id'], worker)
    assert manager.create({'ticker': 'AAPL'})['run_id'] == record['run_id']
    manager.pause(record['run_id'])
    payload = ''.join(manager.stream(record['run_id']))
    assert 'event: paused' in payload and 'event: done' in payload
    assert manager.store.load(record['run_id'])['status'] == 'paused'


@pytest.mark.parametrize('run_id', ['../outside', 'x/../x', 'not-a-run', None])
def test_run_path_rejects_invalid_ids(tmp_path, run_id):
    with pytest.raises(ValueError):
        RunStore(tmp_path).path(run_id)


def test_hard_process_restart_does_not_repeat_finished_node(tmp_path):
    script = tmp_path / 'restart.py'
    script.write_text('''
from pathlib import Path
import sys,time
from typing import TypedDict
from langgraph.graph import StateGraph,START,END
from tradingagents.graph.checkpointer import get_checkpointer
folder=Path(sys.argv[1]);mode=sys.argv[2]
class State(TypedDict):
    count:int
builder=StateGraph(State)
def a(state):
    with (folder/'calls.txt').open('a') as handle:handle.write('a\\n')
    return {'count':state['count']+1}
def b(state):
    if mode=='crash':
        (folder/'ready').write_text('ready')
        while True:time.sleep(.1)
    return {'count':state['count']+10}
builder.add_node('a',a);builder.add_node('b',b)
builder.add_edge(START,'a');builder.add_edge('a','b');builder.add_edge('b',END)
with get_checkpointer(folder,'AAPL') as saver:
    graph=builder.compile(checkpointer=saver)
    config={'configurable':{'thread_id':'hard-restart'}}
    result=graph.invoke({'count':0} if mode=='crash' else None,config=config,durability='sync')
    (folder/'result').write_text(str(result['count']))
''')
    environment = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])}
    process = subprocess.Popen([sys.executable, str(script), str(tmp_path), 'crash'], env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = monotonic() + 10
        while not (tmp_path / 'ready').exists() and monotonic() < deadline and process.poll() is None:
            sleep(.02)
        assert (tmp_path / 'ready').exists(), process.communicate(timeout=1)
        process.kill()
        process.wait(timeout=3)
        result = subprocess.run([sys.executable, str(script), str(tmp_path), 'resume'],
                                env=environment, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert (tmp_path / 'calls.txt').read_text() == 'a\n'
        assert (tmp_path / 'result').read_text() == '11'
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)


@pytest.fixture
def web_graph(monkeypatch, tmp_path):
    import web.app as web
    from tests.test_parallel_analysts import build_workflow
    monkeypatch.setitem(web.app.config, 'RUNS_DATA_DIR', str(tmp_path))
    workflow, calls, _ = build_workflow(monkeypatch, ['market', 'news'], delay=.06)
    def factory(selected, config, **kwargs):
        graph = instance(workflow, tmp_path)
        graph.config = config
        graph.selected_analysts = tuple(selected)
        graph.memory_log = SimpleNamespace(get_past_context=lambda ticker, **kwargs: '', store_decision=lambda **kwargs: None)
        graph.resolve_instrument_context = lambda *args: 'Apple Inc.'
        return graph
    monkeypatch.setattr(web, 'TradingAgentsGraph', factory)
    return web, calls


def test_web_pause_list_resume_and_settings_restore(web_graph):
    web, calls = web_graph
    manager = web.get_run_manager()
    with web.app.test_client() as client:
        response = client.post('/api/analyze', json={
            'ticker':'AAPL', 'analysis_date':'2026-10-09', 'analysts':['market','news'],
            'quick_model':'saved-quick', 'deep_model':'saved-deep', 'output_language':'Chinese',
        }, buffered=False)
        run_id = response.headers['X-Run-ID']
        pause = client.post(f'/api/runs/{run_id}/pause')
        assert pause.status_code == 200
        payload = response.get_data(as_text=True)
        assert 'event: paused' in payload
        assert manager.store.load(run_id)['status'] == 'paused'
        records = client.get('/api/runs').get_json()['runs']
        assert any(record['run_id'] == run_id for record in records)
        completed_before = dict(calls)
        resumed = client.post('/api/analyze', json={'resume_run_id':run_id,
                                                  'quick_model':'ignore-new-model'})
        resumed_payload = resumed.get_data(as_text=True)
        assert 'event: complete' in resumed_payload and 'event: error' not in resumed_payload
        assert manager.store.load(run_id)['config']['quick_model'] == 'saved-quick'
        assert calls['market'] == 1 and calls['news'] == 1
        assert manager.store.load(run_id)['status'] == 'completed'


def test_web_browser_disconnect_does_not_cancel_worker_and_can_reconnect(web_graph):
    web, calls = web_graph
    manager = web.get_run_manager()
    with web.app.test_client() as client:
        response = client.post('/api/analyze', json={
            'ticker':'AAPL', 'analysis_date':'2026-10-09', 'analysts':['market','news'],
        }, buffered=False)
        run_id = response.headers['X-Run-ID']
        response.close()  # The browser stopped reading; the backend still owns the job.
        reconnected = client.get(f'/api/runs/{run_id}/events')
        payload = reconnected.get_data(as_text=True)
        assert 'event: init' in payload and 'event: complete' in payload
        assert calls['market'] == 1 and calls['news'] == 1
        assert manager.store.load(run_id)['status'] == 'completed'


def test_legacy_run_discovery_and_report_migration(monkeypatch, tmp_path):
    from tests.test_parallel_analysts import build_workflow
    from tradingagents.graph.checkpointer import discover_unfinished_checkpoints
    import web.app as web
    monkeypatch.setitem(web.app.config, 'RUNS_DATA_DIR', str(tmp_path))
    # An old graph failed after already producing the two analyst reports.
    builder = StateGraph(AgentState)
    builder.add_node('old_analyst', lambda state: {'market_report':'market report', 'news_report':'news report'})
    def crash(state):
        raise RuntimeError('old server stopped')
    builder.add_node('old_next', crash)
    builder.add_edge(START, 'old_analyst'); builder.add_edge('old_analyst', 'old_next'); builder.add_edge('old_next', END)
    old_id = '1234567890abcdef'
    with get_checkpointer(tmp_path, 'AAPL') as saver:
        with pytest.raises(RuntimeError):
            builder.compile(checkpointer=saver).invoke(state(), config={'configurable':{'thread_id':old_id}})
    unfinished = discover_unfinished_checkpoints(tmp_path)
    assert unfinished[0]['run_id'] == 'legacy_' + old_id
    workflow, calls, _ = build_workflow(monkeypatch, ['market', 'news'])
    def factory(selected, config, **kwargs):
        graph = instance(workflow, tmp_path)
        graph.config = config; graph.selected_analysts = tuple(selected)
        graph.memory_log = SimpleNamespace(get_past_context=lambda ticker, **kwargs:'',store_decision=lambda **kwargs:None)
        graph.resolve_instrument_context = lambda *args:'Apple Inc.'
        return graph
    monkeypatch.setattr(web, 'TradingAgentsGraph', factory)
    with web.app.test_client() as client:
        records = client.get('/api/runs').get_json()['runs']
        assert records[0]['legacy'] is True
        result = client.post('/api/analyze', json={
            'resume_run_id':'legacy_' + old_id, 'analysts':['market','news']})
        payload = result.get_data(as_text=True)
    assert 'event: complete' in payload and 'event: error' not in payload
    assert calls['market'] == 0 and calls['news'] == 0
    assert calls['bull'] == 1


def test_network_budget_stops_retries_and_skips_last_sleep(monkeypatch):
    from tradingagents.dataflows.surf_tool import SurfTool
    import tradingagents.dataflows.surf_tool as surf
    clock = [0.0]
    monkeypatch.setattr(surf.time, 'monotonic', lambda:clock[0])
    waits = []
    def wait(seconds):
        clock[0] += seconds; waits.append(seconds)
    monkeypatch.setattr(surf.time, 'sleep', wait)
    client = SurfTool()
    timeouts = []
    def fetch(url, timeout, **kwargs):
        timeouts.append(timeout); clock[0] += timeout
        raise surf.requests.Timeout('offline')
    client.session = SimpleNamespace(get=fetch)
    with config_scope({'request_budget_seconds':2.0}):
        result = client.fetch('https://example.invalid', max_retries=3)
    assert result.status == 'error'
    assert sum(timeouts) <= 2.0
    assert waits == []


def test_prefetch_shares_data_and_preserves_missing_source_errors(monkeypatch):
    from tradingagents.agents.utils.analyst_invocation import prefetch_fundamentals
    from tradingagents.utils.request_cache import request_cache_scope
    import tradingagents.agents.utils.fundamental_data_tools as data
    counts = []
    for name in ['get_fundamentals','get_balance_sheet','get_cashflow','get_income_statement']:
        def make(name):
            def invoke(arguments):
                counts.append((name, arguments['curr_date']))
                if name == 'get_cashflow':
                    raise ValueError('source unavailable')
                return 'verified data'
            return SimpleNamespace(name=name, invoke=invoke)
        monkeypatch.setattr(data, name, make(name))
    with request_cache_scope():
        first = prefetch_fundamentals('AAPL','2026-10-09')
        second = prefetch_fundamentals('AAPL','2026-10-09')
    assert first == second
    assert len(counts) == 4
    assert 'DATA_UNAVAILABLE' in first
    assert all(date == '2026-10-09' for name,date in counts)


def test_fundamentals_prefetch_survives_model_failure_and_new_graph(monkeypatch, tmp_path):
    import tradingagents.agents.utils.fundamental_data_tools as data
    requests = []
    for name in ['get_fundamentals','get_balance_sheet','get_cashflow','get_income_statement']:
        def make(name):
            def invoke(arguments):
                requests.append(name)
                return 'source statements'
            return SimpleNamespace(name=name, invoke=invoke)
        monkeypatch.setattr(data, name, make(name))
    failing = [True]
    def build():
        def analyst(state):
            assert 'source statements' in state['fundamentals_source_data']
            if failing[0]:
                raise RuntimeError('model offline')
            return {'fundamentals_report':'completed report', 'messages':[AIMessage(content='completed report')]}
        run, _ = build_isolated_analyst(ANALYST_NODE_SPECS['fundamentals'], analyst,
                                       ToolNode([]), ConditionalLogic(), prefetch=True)
        builder = StateGraph(AgentState)
        builder.add_node('fundamentals', run)
        builder.add_edge(START,'fundamentals');builder.add_edge('fundamentals',END)
        return instance(builder, tmp_path)
    graph = build()
    args = graph.prepare_stream('AAPL','2026-10-09')
    try:
        with pytest.raises(RuntimeError, match='model offline'):
            list(graph.stream(state(), **args))
    finally:
        graph.close_stream()
    assert len(requests) == 4
    failing[0] = False
    graph = build()
    args = graph.prepare_stream('AAPL','2026-10-09')
    try:
        result = list(graph.stream(state(), **args))[-1]
    finally:
        graph.close_stream()
    assert result['fundamentals_report'] == 'completed report'
    assert len(requests) == 4


def test_public_stream_persists_without_manual_prepare(tmp_path):
    model = ToolLoopModel()
    holder = []
    completed = []
    def fetch():
        completed.append(1)
        if len(completed) == 1:
            holder[0].stop_event.set()
        return 'evidence'
    graph = instance(loop_workflow(model, fetch), tmp_path)
    holder.append(graph)
    with pytest.raises(RunPaused):
        list(graph.stream(state(), stream_mode='values'))
    assert graph._checkpointer_ctx is None
    graph = instance(loop_workflow(model, fetch), tmp_path)
    holder[0] = graph
    result = list(graph.stream(state(), stream_mode='values'))[-1]
    assert result['market_report'].startswith('Final report')
    assert len(completed) == 3
    assert graph._checkpointer_ctx is None


def test_completed_report_available_after_server_restart(web_graph):
    web, _ = web_graph
    manager = web.get_run_manager()
    record = manager.store.create({'ticker':'AAPL','analysis_date':'2026-10-09','analysts':['market']},
                                  status='completed', report_sections={'market_report':'saved full report'})
    with web.app.test_client() as client:
        assert client.get(f'/api/runs/{record["run_id"]}').get_json()['status'] == 'completed'
        payload = client.get(f'/api/runs/{record["run_id"]}/events').get_data(as_text=True)
    assert 'saved full report' in payload
    assert 'event: complete' in payload and 'event: done' in payload


def test_empty_model_output_is_not_replayed_forever():
    class Model:
        calls = 0
        def invoke(self, messages):
            self.calls += 1
            return AIMessage(content='' if self.calls == 1 else 'recovered report')
    model = Model()
    messages = [HumanMessage(content='AAPL'), ToolMessage(content='data', tool_call_id='1')]
    assert cached_llm_invoke(model, messages).content == ''
    assert cached_llm_invoke(model, messages).content == 'recovered report'
    assert model.calls == 2


def test_structured_network_failure_does_not_repeat_full_retry_cycle():
    from tradingagents.agents.utils.structured import invoke_structured_or_freetext
    class Unavailable(RuntimeError):
        status_code = 503
    structured = SimpleNamespace(invoke=lambda prompt: (_ for _ in ()).throw(Unavailable('offline')))
    calls = []
    plain = SimpleNamespace(invoke=lambda prompt: calls.append(1) or AIMessage(content='fallback'))
    with pytest.raises(Unavailable):
        invoke_structured_or_freetext(structured, plain, 'prompt', str, 'manager')
    assert calls == []
