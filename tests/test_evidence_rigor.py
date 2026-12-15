# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
import math
from unittest.mock import MagicMock,Mock

import pandas as pd
import pytest
from langchain_core.messages import AIMessage,ToolMessage
from pydantic import ValidationError

from tradingagents.agents.utils.evidence import receipt,collect_sources,review_evidence,guard_decision
from tradingagents.agents.schemas import TraderProposal,PortfolioDecision,TargetArithmetic
from tradingagents.dataflows.config import config_scope

DATE='2026-10-12'
CSV='Date,Open,High,Low,Close,Volume\n2026-10-09,10,12,9,11,100\n'

def sources():return receipt('get_stock_data',CSV,{'symbol':'600519','end_date':DATE})

def state():return {'company_of_interest':'600519','trade_date':DATE,'asset_type':'stock','messages':[],'evidence_sources':sources()}

def test_only_actual_tool_messages_are_receipts():
    data=state();data['messages']=[AIMessage(content='EPS 500, target 900: analyst says so')]
    assert collect_sources(data)=={}
    data['messages'] += [AIMessage(content='',tool_calls=[{'name':'get_stock_data','args':{'symbol':'600519','end_date':DATE},'id':'call'}]),ToolMessage(content=CSV,tool_call_id='call',name='get_stock_data')]
    records=collect_sources(data)
    assert list(records.values())[0]['arguments']['symbol']=='600519'
    assert list(records.values())[0]['content']==CSV


def test_duplicate_source_receipts_are_not_new_evidence():
    assert {**sources(),**sources()}==sources()


def test_credential_redaction_before_storing(monkeypatch):
    monkeypatch.setenv('EXAMPLE_API_KEY','private-test-key-1234')
    value=receipt('get_news','https://example.com/?token=xyz&ok=1 private-test-key-1234')
    content=next(iter(value.values()))['content']
    assert 'private-test-key-1234' not in content and 'xyz' not in content


def test_dated_valid_prices_pass_minimum_source_check():
    review,_=review_evidence(state())
    assert review['can_support_execution']
    assert review['price_points'][0]['close']==11


@pytest.mark.parametrize('text',[CSV.replace('11,100','inf,100'),CSV.replace('2026-10-09','2026-10-13'),CSV.replace('2026-10-09','2025-10-09'),CSV.replace('10,12,9','10,8,9')])
def test_bad_prices_do_not_validate_execution(text):
    data=state();data['evidence_sources']=receipt('get_stock_data',text,{'symbol':'600519','end_date':DATE})
    assert not review_evidence(data)[0]['can_support_execution']


def test_wrong_stock_source_is_not_laundered_into_current_company():
    data=state();data['evidence_sources']=receipt('get_stock_data',CSV,{'symbol':'000001','end_date':DATE})
    review,records=review_evidence(data)
    assert not review['can_support_execution']
    assert next(iter(records.values()))['status']=='out_of_scope'


def test_future_query_metadata_is_rejected_even_if_csv_contains_old_rows():
    data=state();data['evidence_sources']=receipt('get_stock_data',CSV,{'symbol':'600519','end_date':'2027-01-01'})
    assert not review_evidence(data)[0]['can_support_execution']


def test_source_symbol_aliases_are_equivalent():
    data=state();data['evidence_sources']=receipt('get_stock_data',CSV,{'symbol':'600519.SH','end_date':DATE})
    assert review_evidence(data)[0]['can_support_execution']


def test_price_disagreement_blocks_execution():
    data=state();data['evidence_sources'].update(receipt('get_stock_data',CSV.replace('12,9,11','25,9,22'),{'symbol':'600519','end_date':DATE}))
    review,_=review_evidence(data)
    assert not review['can_support_execution'] and any('冲突' in gap for gap in review['critical_gaps'])


def test_missing_fundamental_source_is_not_resolved_by_model_report():
    data=state();data['fundamentals_report']='Excellent finances, EPS 50'
    assert not review_evidence(data)[0]['can_support_execution']


def test_prefetched_statements_survive_without_tool_messages():
    data=state();data['fundamentals_source_data']='### get_income_statement\n营业收入 100\n\n### get_cashflow\nDATA_UNAVAILABLE: failed'
    records=collect_sources(data)
    assert {entry['status'] for entry in records.values()}=={'received','failed'}
    assert all(entry['arguments']['ticker']=='600519' for entry in records.values())


def test_insufficient_evidence_hold_is_not_neutral_view():
    data=state();data['evidence_sources']={};data['evidence_review']=review_evidence(data)[0]
    result=guard_decision('**Rating**: Buy\nTarget 900',data,'Portfolio Manager')
    assert '**Rating**: Hold' in result and 'INSUFFICIENT_EVIDENCE' in result
    assert '900' not in result and '不代表中性' in result


def test_unstructured_decision_not_treated_as_validated_trade():
    data=state();data['evidence_review']=review_evidence(data)[0]
    assert '**Rating**: Hold' in guard_decision('UNVALIDATED_DECISION **Rating**: Buy',data,'Portfolio Manager')


@pytest.mark.parametrize('number',[-1,0,float('inf'),float('nan')])
def test_invalid_price_targets_rejected(number):
    with pytest.raises(ValidationError):PortfolioDecision(rating='Buy',executive_summary='x',investment_thesis='y',price_target=number)


def test_long_buy_stop_cannot_be_above_entry():
    with pytest.raises(ValidationError):TraderProposal(action='Buy',reasoning='x',entry_price=10,stop_loss=12)


def test_target_arithmetic_is_deterministic():
    assert TargetArithmetic(operation='multiply',left=5,right=20,input_units='CNY/share × multiple').result()==100
    assert TargetArithmetic(operation='divide',left=500,right=100,input_units='CNY ÷ shares').result()==5


def test_final_manager_suppresses_inconsistent_target_math():
    from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
    data=state();financial=receipt('get_income_statement','EPS 5',{'ticker':'600519','curr_date':DATE});data['evidence_sources'].update(financial)
    data['evidence_review']=review_evidence(data)[0]
    data.update(investment_plan='plan',trader_investment_plan='plan',risk_debate_state={'count':3,'history':'h','aggressive_history':'','conservative_history':'','neutral_history':'','current_aggressive_response':'','current_conservative_response':'','current_neutral_response':''})
    decision=PortfolioDecision(rating='Buy',executive_summary='x',investment_thesis='y',price_target=999,price_target_basis='EPS × assumed multiple',price_target_source_ids=list(financial),price_target_calculation={'operation':'multiply','left':5,'right':20,'input_units':'CNY/share × multiple'})
    llm=MagicMock();llm.with_structured_output.return_value.invoke.return_value=decision
    result=create_portfolio_manager(llm)(data)
    assert '**Price Target**' not in result['final_trade_decision']
    assert result['decision_audit']['target_notes']


def test_historical_live_tool_does_not_call_vendor(monkeypatch):
    from tradingagents.dataflows import interface
    implementation=Mock(return_value='current live probabilities')
    monkeypatch.setitem(interface.VENDOR_METHODS,'get_prediction_markets',{'polymarket':implementation})
    with config_scope({'analysis_date':'2000-01-01'}):result=interface.route_to_vendor('get_prediction_markets','China',5)
    assert 'NO_DATA_AVAILABLE' in result
    implementation.assert_not_called()


def test_historical_surf_query_does_not_fetch_current_pages(monkeypatch):
    from tradingagents.agents.utils import surf_tools
    implementation=Mock();monkeypatch.setattr(surf_tools,'_get_surf',implementation)
    with config_scope({'analysis_date':'2000-01-01'}):result=surf_tools.surf_news.func('600519')
    assert 'NO_DATA_AVAILABLE' in result
    implementation.assert_not_called()


def test_empty_news_does_not_generate_a_sentiment_score(monkeypatch):
    from tradingagents.agents.analysts import sentiment_analyst as module
    monkeypatch.setattr(module.get_news,'func',lambda *args:'NO_NEWS_AVAILABLE: none')
    llm=MagicMock();llm.with_structured_output.return_value=Mock()
    data=state();data['instrument_context']='Company 600519'
    result=module.create_sentiment_analyst(llm)(data)
    assert '无法评估' in result['sentiment_report']
    llm.with_structured_output.return_value.invoke.assert_not_called()


def test_comparison_periods_include_yoy_and_two_annuals():
    from tradingagents.dataflows.a_share_vendor import _comparison_periods
    periods=['2026-06-30','2026-03-31','2025-12-31','2025-09-30','2025-06-30','2025-03-31','2024-12-31']
    selected=_comparison_periods([{'period':period} for period in periods])
    assert [row['period'] for row in selected]==['2026-06-30','2026-03-31','2025-12-31','2025-06-30','2024-12-31']


def test_report_saves_evidence_and_enhanced_analysts(tmp_path):
    from tradingagents.reporting import write_report_tree
    data=state();data['evidence_review']=review_evidence(data)[0];data['modeler_report']='Assumed forecast';data['valuation_report']='Valuation scenario'
    output=write_report_tree(data,'600519',tmp_path)
    assert (tmp_path/'evidence_sources.json').exists()
    assert (tmp_path/'1_analysts'/'modeler.md').read_text()=='Assumed forecast'
    assert 'Analysis as of: '+DATE in output.read_text()
    assert '来源 ID' in output.read_text()


def test_a_share_benchmark_for_bare_codes():
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from tradingagents.default_config import DEFAULT_CONFIG
    graph=object.__new__(TradingAgentsGraph);graph.config=DEFAULT_CONFIG
    assert graph._resolve_benchmark('600519')=='000001.SS'
    assert graph._resolve_benchmark('000001')=='399001.SZ'
    assert graph._resolve_benchmark('920001.BJ')!='SPY'


def test_returns_align_dates_before_measuring_horizon(monkeypatch):
    from tradingagents.graph import trading_graph as module
    dates=pd.bdate_range('2026-01-05',periods=7)
    stock=pd.DataFrame({'Close':[100,110,120,130,140,150,160]},index=dates)
    benchmark=pd.DataFrame({'Close':[100,101,102,103,104,105]},index=dates.delete(1))
    monkeypatch.setattr(module.yf,'Ticker',lambda ticker:Mock(history=Mock(return_value=stock if ticker=='600519.SS' else benchmark)))
    raw,excess,days=module.TradingAgentsGraph._fetch_returns(None,'600519','2026-01-05',5,'INDEX')
    assert raw==pytest.approx(.6) and excess==pytest.approx(.55) and days==5


def test_full_observation_window_required(monkeypatch):
    from tradingagents.graph import trading_graph as module
    frame=pd.DataFrame({'Close':[100,105,110]},index=pd.bdate_range('2026-01-05',periods=3))
    monkeypatch.setattr(module.yf,'Ticker',lambda ticker:Mock(history=Mock(return_value=frame)))
    assert module.TradingAgentsGraph._fetch_returns(None,'600519','2026-01-05',5)==(None,None,None)


def test_insufficient_decisions_do_not_become_outcome_memories(tmp_path):
    from tradingagents.agents.utils.memory import TradingMemoryLog
    memory=TradingMemoryLog({'memory_log_path':str(tmp_path/'memory.md')})
    memory.store_decision('600519',DATE,'Rating: Hold INSUFFICIENT_EVIDENCE')
    assert memory.load_entries()==[]


def test_historical_analysis_excludes_undated_outcome_memory(tmp_path):
    from tradingagents.agents.utils.memory import TradingMemoryLog
    memory=TradingMemoryLog({'memory_log_path':str(tmp_path/'memory.md')})
    memory.store_decision('600519','2000-01-01','Rating: Buy')
    memory.update_with_outcome('600519','2000-01-01',.1,.05,5,'Known future outcome')
    assert memory.get_past_context('600519',as_of='2000-02-01')==''


def test_pause_does_not_trigger_a_second_model_call():
    from tradingagents.agents.utils.structured import invoke_structured_or_freetext
    from tradingagents.graph.control import RunPaused
    structured=Mock();structured.invoke.side_effect=RunPaused('paused');plain=Mock()
    with pytest.raises(RunPaused):invoke_structured_or_freetext(structured,plain,'prompt',str,'Trader',require_validation=True)
    plain.invoke.assert_not_called()


def test_pause_does_not_switch_to_another_data_vendor(monkeypatch):
    from tradingagents.dataflows import interface
    from tradingagents.graph.control import RunPaused
    first=Mock(side_effect=RunPaused('paused'));second=Mock(return_value=CSV)
    monkeypatch.setitem(interface.VENDOR_METHODS,'get_stock_data',{'yfinance':first,'alpha_vantage':second})
    with config_scope({'tool_vendors':{'get_stock_data':'yfinance,alpha_vantage'}}):
        with pytest.raises(RunPaused):interface.route_to_vendor('get_stock_data','600519','2026-01-01',DATE)
    second.assert_not_called()


@pytest.mark.parametrize('invented_id',[False,True])
def test_target_requires_real_financial_receipt_and_valid_math(invented_id):
    from tradingagents.agents.managers.portfolio_manager import create_portfolio_manager
    data=state();financial=receipt('get_income_statement','EPS 5',{'ticker':'600519','curr_date':DATE});data['evidence_sources'].update(financial)
    data['evidence_review']=review_evidence(data)[0]
    data.update(investment_plan='plan',trader_investment_plan='plan',risk_debate_state={'count':3,'history':'h','aggressive_history':'','conservative_history':'','neutral_history':'','current_aggressive_response':'','current_conservative_response':'','current_neutral_response':''})
    decision=PortfolioDecision(rating='Buy',executive_summary='x',investment_thesis='y',price_target=100,price_target_basis='EPS × assumed multiple',price_target_source_ids=['invented'] if invented_id else list(financial),price_target_calculation={'operation':'multiply','left':5,'right':20,'input_units':'CNY/share × multiple'})
    llm=MagicMock();llm.with_structured_output.return_value.invoke.return_value=decision
    result=create_portfolio_manager(llm)(data)
    assert ('**Price Target**' in result['final_trade_decision']) == (not invented_id)


def test_final_manager_gets_primary_financial_numbers_not_just_source_labels():
    from tradingagents.agents.utils.evidence import primary_context
    data=state();data['evidence_sources'].update(receipt('get_income_statement','Dated reported revenue: 100 CNY',{'ticker':'600519','curr_date':DATE}))
    text=primary_context(data)
    assert 'Dated reported revenue: 100 CNY' in text and 'get_income_statement' in text
    assert len(primary_context(data,budget=200))<1200
