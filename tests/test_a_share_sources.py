# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Validate actual data semantics and fallback, without external network calls."""
import json
import subprocess
from unittest.mock import Mock

import pandas as pd
import pytest

from tradingagents.dataflows import a_share_vendor as a, interface, ths_vendor
from tradingagents.dataflows.config import config_scope
from tradingagents.dataflows.symbol_utils import normalize_symbol, NoMarketDataError
from tradingagents.graph.control import RunPaused
from tradingagents.utils.request_cache import request_cache_scope


@pytest.mark.parametrize('symbol,expected', [('600519.SH',('600519','sh')),('sh600519',('600519','sh')),('000001',('000001','sz')),('300436.SZ',('300436','sz')),('920002',('920002','bj')),('BJ920002',('920002','bj'))])
def test_exchange_aliases(symbol, expected):
    assert a.resolve_a_share(symbol) == expected


@pytest.mark.parametrize('symbol,expected',[('sh600519','600519.SS'),('600519.SH','600519.SS'),('bj920002','920002.BJ')])
def test_yahoo_fallback_aliases(symbol, expected):
    assert normalize_symbol(symbol) == expected


def frame():
    return pd.DataFrame([['2026-10-09',10,12,9,11,200]],columns=['Date','Open','High','Low','Close','Volume'])


def test_tencent_volume_is_shares(monkeypatch):
    monkeypatch.setattr(a,'_request',lambda *args,**kwargs: {'data':{'sh600519':{'day':[['2026-10-09','10','11','12','9','2']]}}})
    result=a._tencent_prices('600519','2026-10-01','2026-10-11')
    assert result.iloc[0]['Volume'] == 200
    assert result.attrs['adjustment'] == 'none'


def test_bad_primary_falls_back_independently(monkeypatch):
    monkeypatch.setattr(a,'_sina_prices',Mock(side_effect=ValueError('changed schema')))
    replacement=Mock(return_value=frame());monkeypatch.setattr(a,'_tencent_prices',replacement)
    assert len(a.load_a_share_ohlcv('600519','2026-10-01','2026-10-11')) == 1
    replacement.assert_called_once()


def test_pause_must_not_be_swallowed_by_fallback(monkeypatch):
    monkeypatch.setattr(a,'_sina_prices',Mock(side_effect=RunPaused()))
    backup=Mock();monkeypatch.setattr(a,'_tencent_prices',backup)
    with pytest.raises(RunPaused):a.load_a_share_ohlcv('600519','2026-10-01','2026-10-11')
    backup.assert_not_called()


@pytest.mark.parametrize('column,value',[('High',1),('Open',float('inf')),('Volume',-1),('Date','2026-10-12')])
def test_reject_invalid_or_future_prices(column,value):
    rows=frame()
    if column != 'Date':rows[column]=rows[column].astype(float)
    rows.loc[0,column]=value
    with pytest.raises(NoMarketDataError):a._validate_prices(rows,'600519','2026-10-01','2026-10-11','mock')


def test_statement_disclosure_cutoff(monkeypatch):
    def report(published):return {'publish_date':published,'data':[{'item_title':'资产总计','item_value':'100'}]}
    payload={'result':{'data':{'report_list':{'20260630':report('20260815'),'20260331':report('20260430'),'20251231':{'data':[]}}}}}
    monkeypatch.setattr(a,'_request',lambda *args,**kwargs:payload)
    result=a._sina_statement('600519','2026-08-01','balance')
    assert [r['period'] for r in result] == ['2026-03-31']


def test_eastmoney_ignored_stock_filter_is_rejected(monkeypatch):
    monkeypatch.setattr(a,'_request',lambda *args,**kwargs:{'success':True,'result':{'data':[{'SECURITY_CODE':'000001','REPORT_DATE':'2026-06-30','NOTICE_DATE':'2026-08-01','TOTAL_ASSETS':100}]}})
    with pytest.raises(NoMarketDataError):a._eastmoney_statement('600519','2026-10-11','balance')


def test_news_fallback_is_labeled_announcement(monkeypatch):
    monkeypatch.setattr(a,'_sina_news',lambda *args:[])
    monkeypatch.setattr(a,'_announcements',lambda *args:[{'date':'2026-10-10','title':'回购公告','url':'https://example.com','source':'东方财富','kind':'公告线索（不是新闻全文）'}])
    result=a.get_a_share_news('600519','2026-10-01','2026-10-11')
    assert '公告线索' in result


def test_auto_routes_a_shares_and_us_separately(monkeypatch):
    china=Mock(return_value='China');us=Mock(return_value='US')
    monkeypatch.setitem(interface.VENDOR_METHODS,'get_stock_data',{'a_share':china,'yfinance':us})
    with config_scope({'data_vendors':{'core_stock_apis':'auto'}}):
        assert interface.route_to_vendor('get_stock_data','600519','2026-10-01','2026-10-11')=='China'
        assert interface.route_to_vendor('get_stock_data','AAPL','2026-10-01','2026-10-11')=='US'
    assert china.call_count == us.call_count == 1


def test_auto_global_news_uses_analysis_stock(monkeypatch):
    china=Mock(return_value='China news');us=Mock()
    monkeypatch.setitem(interface.VENDOR_METHODS,'get_global_news',{'a_share':china,'yfinance':us})
    with config_scope({'analysis_ticker':'920002','data_vendors':{'news_data':'auto'}}):
        assert interface.route_to_vendor('get_global_news','2026-10-11')=='China news'
    us.assert_not_called()


def test_lpr_malformed_numeric_data_is_not_success(monkeypatch):
    monkeypatch.setattr(a,'_request',lambda *args,**kwargs:{'result':{'data':[{'TRADE_DATE':'2026-09-20'}]}})
    with pytest.raises(ValueError):a.get_china_macro('china_lpr','2026-10-11')


def test_native_sdk_timeout_is_contained(monkeypatch):
    process=Mock(side_effect=subprocess.TimeoutExpired('sdk',8))
    monkeypatch.setattr(subprocess,'run',process)
    with request_cache_scope():
        assert 'Timeout' in ths_vendor._safe_ths_call('news')
        assert 'Timeout' in ths_vendor._safe_ths_call('news')
    assert process.call_count == 1
    assert process.call_args.kwargs['timeout'] <= 30


def test_sdk_changed_kline_columns_trigger_real_fallback(monkeypatch):
    monkeypatch.setattr(ths_vendor,'_safe_ths_call',lambda *args,**kwargs:pd.DataFrame({'Unknown':[1]}))
    monkeypatch.setattr(ths_vendor,'_ths_fallback_kline',lambda *args:'real alternate prices')
    assert ths_vendor.get_ths_kline('600519') == 'real alternate prices'


def test_chart_api_valid_and_bounded_to_analysis_date(monkeypatch):
    from web.app import app
    rows=pd.concat([frame(),frame()],ignore_index=True);rows.loc[1,'Date']='2026-10-12'
    rows.attrs['source']='mock Sina'
    monkeypatch.setattr(a,'load_a_share_ohlcv',lambda *args:rows)
    response=app.test_client().get('/api/kline/600519?days=5&end_date=2026-10-11')
    assert response.status_code == 200
    assert response.json['source'] == 'mock Sina'
    assert response.json['volume_unit'] == 'shares'
    assert [c['date'] for c in response.json['candles']] == ['2026-10-09']


@pytest.mark.parametrize('query',['days=0','days=50000','end_date=oops'])
def test_chart_input_errors(query):
    from web.app import app
    assert app.test_client().get('/api/kline/600519?'+query).status_code==400


def test_chart_unavailable_is_not_fake_candles(monkeypatch):
    from web.app import app
    monkeypatch.setattr(a,'load_a_share_ohlcv',Mock(side_effect=ConnectionError()))
    response=app.test_client().get('/api/kline/600519?end_date=2026-10-11')
    assert response.status_code == 503
    assert response.json['candles'] == []


def test_saved_legacy_run_signature_survives_domestic_source_upgrade():
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    graph=object.__new__(TradingAgentsGraph)
    graph.selected_analysts=['market']
    graph.config={'max_debate_rounds':1,'max_risk_discuss_rounds':1,'data_vendors':{'core_stock_apis':'yfinance'},'tool_vendors':{}}
    keys=('llm_provider','backend_url','quick_think_llm','deep_think_llm','output_language','temperature','openai_reasoning_effort','anthropic_effort','google_thinking_level','prefetch_fundamentals','data_vendors','tool_vendors')
    original='|'.join(['analysts=market','debate=1','risk=1','asset=stock','parallel=False','workers=2','version=2','settings='+json.dumps({k:graph.config.get(k) for k in keys},sort_keys=True,default=str)])
    assert graph._run_signature('stock') == original
    graph.config.update(a_share_sources={'prices':'sina,tencent'},a_share_timeout_seconds=8,ths_enrichment_enabled=False)
    assert graph._run_signature('stock') == original


def test_changed_domestic_source_invalidates_only_new_auto_runs():
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    graph=object.__new__(TradingAgentsGraph)
    graph.selected_analysts=['market']
    graph.config={'max_debate_rounds':1,'max_risk_discuss_rounds':1,'data_vendors':{'core_stock_apis':'auto'},'tool_vendors':{},'a_share_sources':{'prices':'sina,tencent'}}
    original=graph._run_signature('stock')
    graph.config['a_share_sources']={'prices':'tencent'}
    assert graph._run_signature('stock') != original


def test_cross_site_referer_does_not_break_eastmoney_backup(monkeypatch):
    response=Mock();response.json.return_value={'success':True}
    get=Mock(return_value=response);monkeypatch.setattr(a.requests,'get',get)
    a._request('https://np-anotice-stock.eastmoney.com/api/security/ann')
    assert get.call_args.kwargs['headers']['Referer']=='https://np-anotice-stock.eastmoney.com/'
    assert get.call_args.kwargs['timeout'] <= 60
