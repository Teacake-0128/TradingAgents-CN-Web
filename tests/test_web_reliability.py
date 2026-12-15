# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Ownership, validation, and archive regressions; all runs use local fake workers."""
import json
from threading import Event

import pytest

from web.run_manager import RunManager


def test_competing_manager_cannot_change_owner_config_status_or_events(tmp_path):
    owner = RunManager(tmp_path)
    run_id = owner.create({'ticker': 'AAPL'})['run_id']
    started, release = Event(), Event()
    def work(stop):
        started.set()
        release.wait(3)
        owner.store.update(run_id, status='paused')
        owner.emit(run_id, 'done', {})
    owner.start(run_id, work, prepare=lambda: owner.store.update(run_id, execution_config={'deep_think_llm':'original'}))
    assert started.wait(1)
    competitor = RunManager(tmp_path)
    before = owner.store.load(run_id)
    try:
        with pytest.raises(RuntimeError):
            competitor.start(run_id, lambda stop: pytest.fail('competing target ran'),
                             prepare=lambda: competitor.store.update(run_id, config={'ticker':'MSFT'}))
        assert owner.store.load(run_id) == before
        assert competitor.events == {}
        assert competitor.workers == {}
        with pytest.raises(RuntimeError):
            competitor.pause(run_id)
    finally:
        release.set()
        owner.workers[run_id].join(2)


def test_duplicate_start_reuses_owner_without_preparing_again(tmp_path):
    manager = RunManager(tmp_path)
    run_id = manager.create({'ticker':'AAPL'})['run_id']
    release = Event()
    manager.start(run_id, lambda stop: release.wait(2))
    try:
        assert manager.start(run_id, lambda stop: None, prepare=lambda: pytest.fail('duplicate mutated config')) is False
    finally:
        release.set()
        manager.workers[run_id].join(2)


def test_resume_events_remain_visible_after_previous_cursor(tmp_path):
    manager = RunManager(tmp_path)
    run_id = manager.create({'ticker':'AAPL'})['run_id']
    def finish(stop):
        manager.store.update(run_id, status='paused')
        manager.emit(run_id, 'paused', {})
        manager.emit(run_id, 'done', {})
    manager.start(run_id, finish)
    manager.workers[run_id].join(2)
    cursor = manager.sequences[run_id]
    manager.start(run_id, finish)
    manager.workers[run_id].join(2)
    payload = ''.join(manager.stream(run_id, after=cursor))
    assert 'event: run' in payload and 'event: paused' in payload
    assert manager.sequences[run_id] > cursor


@pytest.fixture
def web(monkeypatch, tmp_path):
    import web.app as module
    monkeypatch.setitem(module.app.config, 'RUNS_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(module, 'TradingAgentsGraph', lambda *a, **kw: pytest.fail('invalid request created graph'))
    return module


@pytest.mark.parametrize('payload', [None, [], 123, {'ticker':12}, {'ticker':''},
    {'analysis_date':20261009}, {'analysis_date':'2026-2-01'}, {'analysis_date':'2999-01-01'},
    {'analysis_date':'invalid'}, {'llm_provider':12}, {'quick_model':False},
    {'analysts':[]}, {'analysts':'news'}, {'analysts':['news','unknown']}, {'analysts':[[]]},
    {'research_depth':True}, {'research_depth':2.5}, {'research_depth':'3'}, {'research_depth':0},
    {'checkpoint_enabled':'false'}, {'parallel_analysts':1}, {'analyst_workers':False}])
def test_bad_input_is_json_400_before_run_creation(web, payload):
    client = web.app.test_client()
    response = client.post('/api/analyze', data=json.dumps(payload), content_type='application/json')
    assert response.status_code == 400
    assert response.is_json and response.get_json()['error']
    assert not web.get_run_manager().store.list()


def test_malformed_json_is_json_400(web):
    response = web.app.test_client().post('/api/analyze', data='{', content_type='application/json')
    assert response.status_code == 400 and response.is_json


def test_analyze_competing_owner_is_409_without_config_mutation(web, tmp_path):
    owner = RunManager(tmp_path)
    config={'ticker':'AAPL', 'analysis_date':'2026-10-09','analysts':['market']}
    run_id=owner.create(config)['run_id']
    release=Event()
    owner.start(run_id, lambda stop: release.wait(3))
    try:
        before=owner.store.load(run_id)
        response=web.app.test_client().post('/api/analyze',json={'resume_run_id':run_id})
        assert response.status_code == 409 and response.is_json
        assert owner.store.load(run_id) == before
    finally:
        release.set()
        owner.workers[run_id].join(2)


@pytest.mark.parametrize('status,terminal', [('paused','paused'),('failed','error'),('interrupted','interrupted'),('completed','complete')])
def test_archive_restores_status_without_fabricating_team_completion(web, status, terminal):
    manager=web.get_run_manager()
    run_id=manager.create({'ticker':'AAPL','analysis_date':'2026-10-09','analysts':['market','news']})['run_id']
    manager.store.update(run_id,status=status,error='saved failure',report_sections={
        'market_report':'verified market report','investment_plan':'discussion fragment',
        'final_trade_decision':'risk discussion fragment'})
    payload=web.app.test_client().get(f'/api/runs/{run_id}/events').get_data(as_text=True)
    events=[(block.splitlines()[0][7:], json.loads(block.splitlines()[1][6:])) for block in payload.strip().split('\n\n')]
    agents=next(data['agents'] for event,data in events if event=='init')
    statuses={agent['agent']:agent['status'] for agent in agents}
    assert statuses['Market Analyst']=='completed'
    assert statuses['News Analyst']==('completed' if status=='completed' else 'pending')
    for name in ['Bull Researcher','Research Manager','Portfolio Manager']:
        assert statuses[name]==('completed' if status=='completed' else 'pending')
    assert terminal in [event for event,data in events]
    if status=='failed':
        assert 'paused' not in [event for event,data in events]


def test_archive_preserves_explicit_agent_progress(web):
    manager=web.get_run_manager()
    run_id=manager.create({'ticker':'AAPL','analysis_date':'2026-10-09','analysts':['market']})['run_id']
    manager.store.update(run_id,status='paused',agent_status={'Research Manager':'completed','Portfolio Manager':'in_progress'})
    payload=web.app.test_client().get(f'/api/runs/{run_id}/events').get_data(as_text=True)
    assert '"agent": "Research Manager", "team": "Research Team", "status": "completed"' in payload
    assert '"agent": "Portfolio Manager", "team": "Portfolio Management", "status": "paused"' in payload
