# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
import pytest

@pytest.fixture
def web(monkeypatch,tmp_path):
    import web.app as module
    monkeypatch.setitem(module.app.config,'RUNS_DATA_DIR',str(tmp_path))
    return module

def test_completed_pagination_not_starved_by_active_runs(web):
    manager=web.get_run_manager()
    for i in range(75):
        r=manager.create({'ticker':f'A{i}','analysis_date':'2026-10-13'})
        manager.store.update(r['run_id'],status='completed' if i<25 else 'paused',report_sections={'market_report':'保存正文'},execution_config={'api_key':'never-export'})
    client=web.app.test_client()
    first=client.get('/api/completed-runs').json;second=client.get('/api/completed-runs?page=2').json
    assert first['total']==25 and len(first['runs'])==20 and first['has_more']
    assert len(second['runs'])==5 and not second['has_more']
    assert len({r['run_id'] for r in first['runs']+second['runs']})==25
    assert 'never-export' not in str(first) and 'config' not in first['runs'][0]
    assert len(client.get('/api/runs').json['runs'])==50
    assert all(r['status']!='completed' for r in client.get('/api/runs').json['runs'])
    response=client.get('/api/runs/'+first['runs'][0]['run_id']+'/report')
    assert response.status_code==200 and '完整报告' in response.get_data(as_text=True)

@pytest.mark.parametrize('query',['page=0','page=-1','page=x','per_page=0','per_page=101','page=1.2','page='+('9'*5000)])
def test_invalid_history_pagination(web,query):
    assert web.app.test_client().get('/api/completed-runs?'+query).status_code==400

def test_empty_history_and_visible_entry(web):
    client=web.app.test_client();assert client.get('/api/completed-runs').json['total']==0
    html=client.get('/').get_data(as_text=True)
    assert '查看已完成分析与导出PDF' in html and 'id="tab-history"' in html
