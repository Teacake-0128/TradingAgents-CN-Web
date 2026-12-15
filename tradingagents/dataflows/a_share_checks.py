# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Checks on normalized unadjusted quotes and disclosed CNY statements."""
import math

import pandas as pd

PARENT = '归母净利润'
CFO = '经营活动产生的现金流量净额'
FIELDS = {'income': ('营业总收入', '营业收入', PARENT, '营业利润'),
          'balance': ('资产总计', '负债合计', '归母权益'),
          'cashflow': (CFO, '投资活动产生的现金流量净额', '筹资活动产生的现金流量净额')}


def values(row):
    data = dict(row['values'])
    for key, aliases in {
        PARENT: ('归属于母公司股东的净利润', '归属于母公司所有者的净利润'),
        '归母权益': ('归属于母公司股东权益合计', '归属于母公司所有者权益合计'),
    }.items():
        for name in aliases:
            if name in data:
                data[key] = data[name]
                break
    return data


def price_check(frame, other):
    last = frame.iloc[-1]
    day = pd.Timestamp(last.Date).date()
    title = f'{day} 不复权行情 {frame.attrs.get("source", "主源")}'
    if other is None:
        return f'核对受限：{title}，仅一个可用来源。'
    peer = other.iloc[-1]
    title += ' / ' + other.attrs['source']
    if pd.Timestamp(peer.Date).date() != day:
        return f'核对冲突：{title}，最新交易日不同（另一源 {pd.Timestamp(peer.Date).date()}）。'
    diff = []
    for key in ('Open', 'High', 'Low', 'Close', 'Volume'):
        a, b = float(last[key]), float(peer[key])
        # The second feed rounds volume to whole lots.
        tol = 100 if key == 'Volume' else .0005
        if abs(a-b) > tol:
            diff.append(f'{key} {a:,} / {b:,}')
    if diff:
        return f'核对冲突：{title}，' + '，'.join(diff)
    return f'核对通过：{title}，开高低收一致，收盘 {last.Close:.3f} 元，成交量差不超过 100 股。'


def risk_metrics(frame):
    if frame.attrs.get('cross_check', '').startswith('核对冲突'):
        return '计算受限：行情冲突，暂不提供风险统计。'
    sample = frame.tail(61)
    if len(sample) < 21:
        return '计算受限：不足 21 个交易日，略去风险统计。'
    prices = sample.Close.astype(float)
    returns = prices.pct_change(fill_method=None).dropna()
    drawdown = (prices / prices.cummax() - 1).min()
    volatility = returns.std(ddof=1) * math.sqrt(252)
    return (f'程序计算：{pd.Timestamp(sample.Date.iloc[0]).date()} 至 {pd.Timestamp(sample.Date.iloc[-1]).date()}'
            f'，{len(returns)} 期不复权日收益，最大回撤 {drawdown:.2%}（收盘价相对此前峰值），'
            f'年化波动率 {volatility:.2%}（样本标准差 × √252）。分红除权可能造成跳变。')


def statement_check(kind, rows, other):
    head = rows[0]
    title = f'{head["period"]} {FIELDS[kind][0]}等（元） {head["source"]}'
    if not other:
        return f'核对受限：{title}，仅一个可用来源。'
    title += ' / ' + other[0]['source']
    if head['period'] != other[0]['period']:
        return f'核对冲突：{title}，最新披露报告期不同（另一源 {other[0]["period"]}）。'
    peers = {r['period']: values(r) for r in other}
    checked, diff, missing = [], [], []
    for row in rows:
        day = row['period']
        a, b = values(row), peers.get(day, {})
        keys = [k for k in FIELDS[kind] if k in a and k in b]
        if not keys:
            missing.append(day)
            continue
        if day == head['period']:
            checked = keys
        for key in keys:
            if not math.isclose(a[key], b[key], abs_tol=.01, rel_tol=1e-8):
                diff.append(f'{day} {key} {a[key]:,.2f} / {b[key]:,.2f}')
    if diff:
        return f'核对冲突：{title}，共 {len(diff)} 项差异，' + '，'.join(diff[:3])
    if missing:
        return f'核对受限：{title}，缺少可比数据 ' + '、'.join(missing)
    return f'核对通过：{title}，最近一期一致字段 ' + '、'.join(checked)


def financial_metrics(kind, rows):
    head = rows[0]
    date = head['period']
    prev = str(int(date[:4])-1) + date[4:]
    prior = next((values(r) for r in rows if r['period'] == prev), {})
    data = values(head)
    results = []
    if kind == 'balance':
        if data.get('资产总计', 0) > 0 and '负债合计' in data:
            results.append(f"资产负债率 {data['负债合计']/data['资产总计']:.2%}（负债合计 ÷ 资产总计）")
    else:
        keys = [CFO] if kind == 'cashflow' else [
            '营业总收入' if '营业总收入' in data else '营业收入', PARENT]
        for key in keys:
            if key not in data or key not in prior:
                continue
            if prior[key] > 0:
                results.append(f'{key}同比 {data[key]/prior[key]-1:+.2%}')
            else:
                results.append(f'{key}基期非正，仅列增减额 {data[key]-prior[key]:+,.2f} 元')
        if results:
            results.append(f'对比 {prev}，累计值同比 = 本期 ÷ 同期 − 1')
    return f'程序计算：{date} ' + '；'.join(results) if results else ''
