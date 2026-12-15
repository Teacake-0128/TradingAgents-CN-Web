# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
import pandas as pd
import pytest

from tradingagents.agents.utils.evidence import guard_decision, receipt, review_evidence
from tradingagents.agents.utils.valuation_math import valuation_math
from tradingagents.dataflows import a_share_checks as checks, a_share_vendor as vendor
from tradingagents.dataflows.config import config_scope
from tradingagents.graph.control import RunPaused


def prices(close=10, volume=12345, day='2025-05-06'):
    df = pd.DataFrame([[pd.Timestamp(day),10,12,9,close,volume]],
                      columns=['Date','Open','High','Low','Close','Volume'])
    df.attrs['source'] = 'fixture'
    return df


@pytest.mark.parametrize('peer,blocked', [(prices(volume=12300),False), (prices(11),True),
                                           (prices(volume=13000),True), (prices(day='2025-05-05'),True)])
def test_market_to_guard(monkeypatch, peer, blocked):
    monkeypatch.setattr(vendor, '_sina_prices', lambda *args: prices())
    monkeypatch.setattr(vendor, '_tencent_prices', lambda *args: peer)
    with config_scope({'a_share_sources':{'prices':'sina,tencent'}}):
        text = vendor.get_a_share_stock_data('600963','2025-05-01','2025-05-06')
    sources = receipt('get_stock_data', text, {'ticker':'600963'})
    review, _ = review_evidence(dict(evidence_sources=sources, trade_date='2025-05-06',company_of_interest='600963'))
    assert review['price_points']
    assert review['can_support_execution'] is not blocked
    if blocked:
        assert 'Hold' in guard_decision('Buy', {'evidence_review':review}, 'Trader')


@pytest.mark.parametrize('error', [RunPaused, TimeoutError])
def test_peer_failure(monkeypatch, error):
    def fail(*args):
        raise error()
    monkeypatch.setattr(vendor, '_sina_prices', lambda *args: prices())
    monkeypatch.setattr(vendor, '_tencent_prices', fail)
    if error is RunPaused:
        with pytest.raises(error):
            vendor.get_a_share_stock_data('600963','2025-05-01','2025-05-06')
    else:
        assert '核对受限' in vendor.get_a_share_stock_data('600963','2025-05-01','2025-05-06')


def test_prior_year_conflict_and_negative_base():
    def row(year, amount):
        return dict(period=f'{year}-06-30', values={'营业总收入':amount}, source='test')
    a = [row(2025,120),row(2024,100)]
    assert '+20.00%' in checks.financial_metrics('income', a)
    b = [row(2025,120),row(2024,-10)]
    assert '核对冲突' in checks.statement_check('income', a, b)
    assert '基期非正' in checks.financial_metrics('income', b)
    assert '核对受限' in checks.statement_check('income', a, b[:1])


def test_risk():
    frame = pd.DataFrame({'Date':pd.date_range('2025-01-01',periods=21),'Close':[10]*20+[8]})
    assert '-20.00%' in checks.risk_metrics(frame)
    assert '计算受限' in checks.risk_metrics(frame.head(10))


def test_valuation_scenarios():
    args = dict(basis='fixture', price=20, eps_ttm=2, book_per_share=5, net_income=15,
                opening_equity=100, closing_equity=200, fcfe_per_share=1, growth=0,
                discount=.1, terminal_growth=0)
    result = valuation_math.invoke(args)
    for value in ('10.00 倍','4.00 倍','10.00%','每股 10.00','每股 11.11','每股 9.09'):
        assert value in result
    assert '未估值' in valuation_math.invoke(dict(args, terminal_growth=.1))
    assert 'PE' not in valuation_math.invoke(dict(args, eps_ttm=-1))
