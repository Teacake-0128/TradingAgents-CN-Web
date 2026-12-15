# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Canonical HTML report export, independent of model calls and client completion claims."""
import json
import re
import pytest

@pytest.fixture
def web(monkeypatch,tmp_path):
    import web.app as module
    monkeypatch.setitem(module.app.config,'RUNS_DATA_DIR',str(tmp_path))
    return module

@pytest.mark.parametrize('status',['running','pausing','paused','failed','interrupted','completed'])
def test_canonical_report_preserves_full_text_and_server_status(web,status):
    manager=web.get_run_manager()
    record=manager.create({'ticker':'600519','analysis_date':'2026-10-13'})
    tail='完整末尾不得丢失'
    report='中文原文。'*5000+tail+'\n\n<script>alert("unsafe")</script>'
    manager.store.update(record['run_id'],status=status,report_sections={'market_report':report},
                         execution_config={'api_key':'DO-NOT-EXPORT-THIS','backend_url':'private-value'})
    response=web.app.test_client().get(f'/api/runs/{record["run_id"]}/report?status=completed')
    assert response.status_code==200
    html=response.get_data(as_text=True)
    payload=json.loads(re.search(r'initializePrintReport\((.*?)\);',html,re.S).group(1))
    assert payload['sections']['market_report']==report
    assert 'DO-NOT-EXPORT-THIS' not in html and 'private-value' not in html
    assert payload['status']==status
    meta=re.search(r'<div class="print-meta">(.*?)</div>',html,re.S).group(1)
    assert ('完整报告' in meta)==(status=='completed')
    assert ('阶段报告' in meta)==(status!='completed')
    assert '<script>alert' not in html
    assert response.headers['Cache-Control']=='no-store'
    assert "img-src 'self' data:" in response.headers['Content-Security-Policy']

@pytest.mark.parametrize('run_id',['not-a-run','..','legacy_invalid','0'*32])
def test_bad_or_missing_run_cannot_export(web,run_id):
    response=web.app.test_client().get('/api/runs/'+run_id+'/report')
    assert response.status_code==404 and response.is_json

def test_empty_report_is_json_409(web):
    manager=web.get_run_manager();record=manager.create({'ticker':'AAPL'})
    response=web.app.test_client().get(f'/api/runs/{record["run_id"]}/report')
    assert response.status_code==409 and response.is_json

def test_both_views_use_same_report_renderer_and_css(web):
    homepage=web.app.test_client().get('/').get_data(as_text=True)
    assert '/static/workspace.css' in homepage and '/static/report.js' in homepage
    assert '导出PDF / 打印' in homepage and 'downloadReport()' in homepage and 'copyReport()' in homepage
