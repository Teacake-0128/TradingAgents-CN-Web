# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Exercise A-share reports through real tools and prefetch, with native HTTP fixtures."""
from datetime import datetime
from threading import Lock

import pytest

from tradingagents.agents.utils import fundamental_data_tools as tools
from tradingagents.agents.utils.analyst_invocation import prefetch_fundamentals
from tradingagents.dataflows import a_share_vendor as native, interface
from tradingagents.dataflows.config import config_scope
from tradingagents.utils.request_cache import request_cache_scope

CASES = [
    ('get_balance_sheet', native.get_a_share_balance_sheet, 'balance', '资产负债表'),
    ('get_cashflow', native.get_a_share_cashflow, 'cashflow', '现金流量表'),
    ('get_income_statement', native.get_a_share_income_statement, 'income', '利润表'),
]
PERIODS = [
    ('20260930','2026-10-20'),  # Not disclosed at the explicit analysis date.
    ('20260630','2026-08-15'),
    ('20260331','2026-04-30'),
    ('20251231','2026-03-20'),
    ('20250630','2025-08-15'),
    ('20241231','2025-03-20'),
    ('20231231','2024-03-20'),
]


@pytest.fixture
def sina(monkeypatch):
    calls, lock = [], Lock()
    def request(url, params=None, **kwargs):
        assert 'CompanyFinanceService.getFinanceReport2022' in url
        with lock:
            calls.append(params['source'])
        report_list = {period: {'publish_date': published, 'rCurrency':'CNY', 'data':[
            {'item_title':'资产总计','item_value':'1000'},
            {'item_title':'营业总收入','item_value':'200'},
            {'item_title':'经营活动产生的现金流量净额','item_value':'80'},
        ]} for period,published in PERIODS}
        return {'result':{'data':{'report_list':report_list}}}
    monkeypatch.setattr(native, '_request', request)
    monkeypatch.setattr(native,'get_a_share_quote',lambda symbol:{
        'company_name':'fixture issuer','exchange':'SSE','quote_date':'20261013','pe_ttm':20,'pb':3})
    return calls


def settings(**kwargs):
    return {'cache_enabled':False,'data_vendors':{'fundamental_data':'auto'},
            'a_share_sources':{'statements':'sina'},**kwargs}


def report_dates(text):
    return text.split('| 项目 | ',1)[1].splitlines()[0]


@pytest.mark.parametrize('name,legacy,kind,title', CASES)
@pytest.mark.parametrize('freq', ['quarterly','annual'])
def test_real_tool_invocation_respects_frequency_and_disclosure(sina, name, legacy, kind, title, freq):
    with config_scope(settings()):
        text = getattr(tools,name).invoke({'ticker':'600519','freq':freq,'curr_date':'2026-10-13'})
    assert title in text and f'报表频率: {freq}' in text
    assert '2026-09-30' not in report_dates(text)
    assert '2025-12-31' in report_dates(text) and '2024-12-31' in report_dates(text)
    if freq == 'annual':
        assert '2026-06-30' not in report_dates(text) and '2026-03-31' not in report_dates(text)
        assert '仅年度报表' in text
    else:
        assert '2026-06-30' in report_dates(text) and '2025-06-30' in report_dates(text)
        assert '年初至报告期末累计值' in text and '不能当成单季或 TTM' in text
    assert native._SINA_REPORTS[kind] in sina


@pytest.mark.parametrize('name,legacy,kind,title', CASES)
def test_default_frequency_and_omitted_date_use_historical_run(sina,name,legacy,kind,title):
    with config_scope(settings(analysis_date='2026-03-01')):
        default = getattr(tools,name).invoke({'ticker':'600519'})
        explicit_none = getattr(tools,name).invoke({'ticker':'600519','curr_date':None})
        routed_keywords = interface.route_to_vendor(name,ticker='600519',freq='quarterly',curr_date='2026-03-01')
    assert default == explicit_none == routed_keywords
    assert 'quarterly' in default
    assert '2025-12-31' not in report_dates(default)  # Annual report not yet disclosed.
    assert '2025-06-30' in report_dates(default)


@pytest.mark.parametrize('name,legacy,kind,title', CASES)
def test_legacy_date_position_and_native_keywords_stay_compatible(sina,name,legacy,kind,title):
    with config_scope(settings(analysis_date='2026-03-01')):
        previous = legacy('600519','2026-10-13')
        keywords = legacy(symbol='600519',curr_date='2026-10-13')
        through_tool = getattr(tools,name).invoke({'ticker':'600519','curr_date':'2026-10-13'})
        annual = legacy(symbol='600519',curr_date='2026-10-13',freq='annual')
    assert previous == keywords == through_tool
    assert '2025-12-31' in report_dates(previous)  # Explicit date overrides scoped history.
    assert '2026-06-30' not in report_dates(annual)


@pytest.mark.parametrize('name,legacy,kind,title', CASES)
@pytest.mark.parametrize('bad', ['monthly','2026-10-13',''])
def test_invalid_frequency_never_becomes_as_of_date(sina,name,legacy,kind,title,bad):
    with config_scope(settings()):
        with pytest.raises(ValueError,match='频率'):
            getattr(tools,name).invoke({'ticker':'600519','freq':bad,'curr_date':'2026-10-13'})
    assert not sina


@pytest.mark.parametrize('day',['not-a-date','2026-02-30',''])
def test_invalid_run_date_does_not_fall_back_to_today(sina,day):
    with config_scope(settings(analysis_date=day)):
        with pytest.raises(ValueError):
            tools.get_balance_sheet.invoke({'ticker':'600519'})
    assert not sina


def test_only_unscoped_omitted_date_defaults_to_current_china_day():
    with config_scope(settings()):
        assert native._statement_request(None,'quarterly') == native.pd.Timestamp.now(tz='Asia/Shanghai').strftime('%Y-%m-%d')


def test_prefetch_all_four_real_tools_produce_source_data(sina):
    with config_scope(settings(analysis_date='2026-10-13')), request_cache_scope():
        text = prefetch_fundamentals('600519','2026-10-13')
    for name in ['get_fundamentals','get_balance_sheet','get_cashflow','get_income_statement']:
        assert f'### {name}\n' in text
    assert 'DATA_UNAVAILABLE' not in text and 'TypeError' not in text
    assert 'A股基本面' in text and '资产负债表' in text and '现金流量表' in text and '利润表' in text
    assert sina.count('lrb') == 2 and sina.count('fzb') == 1 and sina.count('llb') == 1
    assert '2026-09-30' not in text


@pytest.mark.parametrize('name,legacy,kind,title', CASES)
def test_eastmoney_backup_applies_annual_and_historical_cutoff(monkeypatch,name,legacy,kind,title):
    calls=[]
    field={'balance':'TOTAL_ASSETS','income':'TOTAL_OPERATE_INCOME','cashflow':'NETCASH_OPERATE'}[kind]
    def request(url,params,**kwargs):
        calls.append(params)
        return {'success':True,'result':{'data':[
            {'SECURITY_CODE':'600519','REPORT_DATE':datetime.strptime(period,'%Y%m%d').strftime('%Y-%m-%d'),
             'NOTICE_DATE':published,field:100} for period,published in PERIODS]}}
    monkeypatch.setattr(native,'_request',request)
    with config_scope(settings(a_share_sources={'statements':'eastmoney'})):
        text=getattr(tools,name).invoke({'ticker':'600519','freq':'annual','curr_date':'2026-10-13'})
    assert '东方财富' in text
    assert '2026-06-30' not in report_dates(text) and '2025-12-31' in report_dates(text)
    assert '2026-10-13' in calls[0]['filter'] and calls[0]['pageSize'] == 40
