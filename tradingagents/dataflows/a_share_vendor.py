# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Keyless A-share data with validated schemas, provenance and ordered fallback.

Public Sina/Tencent/Eastmoney endpoints are independent sources, not aliases
for Yahoo. Prices are unadjusted on every source; volume is normalized to
shares. Statements must have a disclosure date on or before the analysis day.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from html import unescape
import json
import logging
import math
import re
from urllib.parse import urlparse

import pandas as pd
import requests

from . import a_share_checks as checks
from .config import get_config
from .errors import NoMarketDataError
from .symbol_utils import detect_a_share_market
from tradingagents.utils.request_cache import cached_request

logger = logging.getLogger(__name__)
_HEADERS = {'User-Agent':'Mozilla/5.0', 'Referer':'https://finance.sina.com.cn/'}
_REPORT_NAMES = {'balance':'RPT_DMSK_FN_BALANCE','income':'RPT_DMSK_FN_INCOME','cashflow':'RPT_DMSK_FN_CASHFLOW'}
_SINA_REPORTS = {'balance':'fzb','income':'lrb','cashflow':'llb'}
_TITLES = {'balance':'资产负债表','income':'利润表','cashflow':'现金流量表'}
_FIELDS = {
 'TOTAL_PARENT_EQUITY':'归属于母公司股东权益合计','TOTAL_ASSETS':'资产总计','TOTAL_LIABILITIES':'负债合计','TOTAL_EQUITY':'所有者权益合计',
 'TOTAL_CURRENT_ASSETS':'流动资产合计','TOTAL_CURRENT_LIAB':'流动负债合计',
 'MONETARYFUNDS':'货币资金','ACCOUNTS_RECE':'应收账款','INVENTORY':'存货','FIXED_ASSET':'固定资产',
 'TOTAL_OPERATE_INCOME':'营业总收入','OPERATE_INCOME':'营业收入','TOTAL_OPERATE_COST':'营业总成本',
 'OPERATE_COST':'营业成本','OPERATE_PROFIT':'营业利润','TOTAL_PROFIT':'利润总额',
 'NETPROFIT':'净利润','PARENT_NETPROFIT':'归属于母公司股东的净利润',
 'BASIC_EPS':'基本每股收益','DILUTED_EPS':'稀释每股收益',
 'NETCASH_OPERATE':'经营活动产生的现金流量净额','NETCASH_INVEST':'投资活动产生的现金流量净额',
 'NETCASH_FINANCE':'筹资活动产生的现金流量净额','CCE_ADD':'现金及现金等价物净增加额',
 'END_CCE':'期末现金及现金等价物余额',
}
_PRIORITY = tuple(_FIELDS.values()) + ('资产总计','负债合计','归属于母公司所有者权益合计','归属于母公司所有者的净利润','归属于母公司股东的净利润','经营活动现金流入小计','销售商品、提供劳务收到的现金','购建固定资产、无形资产和其他长期资产支付的现金')


def resolve_a_share(symbol: str) -> tuple[str, str]:
    market = detect_a_share_market(symbol)
    code = re.sub(r'\.(?:SS|SH|SZ|BJ)$', '', symbol.strip().upper())
    code = re.sub(r'^(?:SH|SZ|BJ)', '', code)
    if market not in {'SSE','SZSE','BJ'} or not re.fullmatch(r'\d{6}', code):
        raise ValueError(f'Not a supported A-share symbol: {symbol!r}')
    return code, {'SSE':'sh','SZSE':'sz','BJ':'bj'}[market]


def _date(value) -> pd.Timestamp | None:
    if value is None or str(value).strip() in {'','None','nan','NaT'}:
        return None
    text = str(value).strip()
    try:
        stamp = pd.to_datetime(text, format='%Y%m%d') if re.fullmatch(r'\d{8}', text) else pd.Timestamp(text)
        if stamp.tzinfo is not None:
            stamp = stamp.tz_convert('Asia/Shanghai').tz_localize(None)
        return stamp if not pd.isna(stamp) else None
    except (ValueError, TypeError):
        return None


def _cutoff(day: str) -> pd.Timestamp:
    return pd.Timestamp(datetime.strptime(day, '%Y-%m-%d')) + pd.Timedelta(days=1)


def _text(value) -> str:
    return re.sub(r'<[^>]*>', '', unescape(str(value or ''))).strip()


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def _request(url, params=None, *, json_response=True, encoding=None):
    from tradingagents.graph.control import check_pause
    check_pause()
    timeout = float(get_config().get('a_share_timeout_seconds', 8))
    if not 0 < timeout <= 60:
        raise ValueError('a_share_timeout_seconds must be between 0 and 60')
    def fetch():
        headers = dict(_HEADERS)
        host = urlparse(url).hostname or ''
        if not host.endswith('sina.com.cn'):
            headers['Referer'] = 'https://' + host + '/'
        response = requests.get(url, params=params, headers=headers, timeout=timeout)
        response.raise_for_status()
        if encoding:
            response.encoding = encoding
        return response.json() if json_response else response.text
    key = ('a-share-response', url, json.dumps(params or {}, sort_keys=True, ensure_ascii=False),json_response,encoding)
    return cached_request(key, fetch) if get_config().get('cache_enabled', True) else fetch()


def _sources(category, default):
    configured = get_config().get('a_share_sources', {}).get(category, default)
    sources = [part.strip() for part in configured.split(',')] if isinstance(configured,str) else list(configured)
    if not sources or any(source not in default for source in sources):
        raise ValueError(f'Invalid A-share {category} sources: {sources}')
    return sources


def _fallback(category, implementations, *args):
    from tradingagents.graph.control import RunPaused
    failures=[]
    for source in _sources(category, tuple(implementations)):
        try:
            return implementations[source](*args)
        except RunPaused:
            raise
        except Exception as exc:
            failures.append(f'{source}: {type(exc).__name__}')
            logger.warning('A-share %s source %s failed: %s',category,source,type(exc).__name__)
    raise RuntimeError(f'A-share {category} unavailable ({"; ".join(failures)})')


def _validate_prices(frame, symbol, start_date, end_date, source):
    columns=['Date','Open','High','Low','Close','Volume']
    if not set(columns).issubset(frame.columns):
        raise ValueError(f'{source} response is missing OHLCV fields')
    frame=frame[columns].copy()
    frame['Date']=pd.to_datetime(frame['Date'],errors='coerce')
    if getattr(frame['Date'].dt,'tz',None) is not None:
        frame['Date']=frame['Date'].dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    for column in columns[1:]:frame[column]=pd.to_numeric(frame[column],errors='coerce')
    frame=frame.dropna(subset=columns)
    frame=frame[(frame['Date']>=pd.Timestamp(start_date)) & (frame['Date']<_cutoff(end_date))]
    finite=frame[columns[1:]].apply(lambda series: series.map(math.isfinite)).all(axis=1)
    valid=finite & (frame[['Open','High','Low','Close']]>0).all(axis=1) & (frame['Volume']>=0)
    valid &= (frame['High']>=frame[['Open','Close','Low']].max(axis=1)) & (frame['Low']<=frame[['Open','Close','High']].min(axis=1))
    frame=frame[valid].drop_duplicates('Date',keep='last').sort_values('Date').reset_index(drop=True)
    if frame.empty:raise NoMarketDataError(symbol,detail=f'{source}: no valid rows within {start_date}..{end_date}')
    from .stockstats_utils import _assert_ohlcv_not_stale
    _assert_ohlcv_not_stale(frame,end_date,symbol)
    frame.attrs.update(source=source,adjustment='none',volume_unit='shares')
    return frame


def _sina_prices(symbol,start,end):
    code,prefix=resolve_a_share(symbol)
    rows=_request('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData',{'symbol':prefix+code,'scale':240,'ma':'no','datalen':2000})
    if not isinstance(rows,list):raise ValueError('Sina OHLCV is not a list')
    frame=pd.DataFrame(rows).rename(columns={'day':'Date','open':'Open','high':'High','low':'Low','close':'Close','volume':'Volume'})
    return _validate_prices(frame,symbol,start,end,'新浪财经')


def _tencent_prices(symbol,start,end):
    code,prefix=resolve_a_share(symbol);native=prefix+code;rows=[]
    first=datetime.strptime(start,'%Y-%m-%d');last=datetime.strptime(end,'%Y-%m-%d')
    if last<first or (last-first).days>365*12:raise ValueError('Invalid or excessive price date range')
    for year in range(first.year,last.year+1):
        data=_request('https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get',{'param':f'{native},day,{year}-01-01,{year+1}-12-31,640,'})
        bucket=data.get('data',{}).get(native,{})
        raw=bucket.get('day')
        if raw is None:raise ValueError('Tencent has no unadjusted day series')
        rows.extend(row[:6] for row in raw if isinstance(row,list) and len(row)>=6)
    frame=pd.DataFrame(rows,columns=['Date','Open','Close','High','Low','Volume'])
    # This endpoint reports lots (100 shares), unlike Sina's share count.
    frame['Volume']=pd.to_numeric(frame['Volume'],errors='coerce')*100
    return _validate_prices(frame,symbol,start,end,'腾讯证券')


def _paired(category, implementations, args, peer_args=None):
    """Fetch each configured feed at most once. Never retry a failed primary here."""
    from tradingagents.graph.control import RunPaused
    results = []
    for source in dict.fromkeys(_sources(category, tuple(implementations))):
        try:
            call_args = peer_args if results and peer_args else args
            results.append(implementations[source](*call_args))
        except RunPaused:
            raise
        except Exception as exc:
            logger.warning('A-share %s source %s failed: %s', category, source, type(exc).__name__)
    if not results:
        raise RuntimeError(f'A-share {category} unavailable')
    return results[0], results[1] if len(results) > 1 else None


def load_a_share_ohlcv(symbol,start_date,end_date):
    datetime.strptime(start_date,'%Y-%m-%d');datetime.strptime(end_date,'%Y-%m-%d')
    if start_date>end_date:raise ValueError('start_date must be on or before end_date')
    recent = (datetime.strptime(end_date, '%Y-%m-%d') - timedelta(days=15)).date().isoformat()
    frame, peer = _paired('prices', {'sina': _sina_prices, 'tencent': _tencent_prices},
                          (symbol, start_date, end_date), (symbol, max(start_date, recent), end_date))
    frame.attrs['cross_check'] = checks.price_check(frame, peer)
    return frame


def get_a_share_stock_data(symbol,start_date,end_date):
    frame=load_a_share_ohlcv(symbol,start_date,end_date)
    return (f'# A股行情 {symbol} / {start_date} 至 {end_date}\n# 来源: {frame.attrs["source"]}\n'
            f'# {frame.attrs.get("cross_check", "")}\n# {checks.risk_metrics(frame)}\n'
            '# 价格: 不复权（未校正分红除权）；成交量单位: 股\n'+frame.to_csv(index=False))


def get_a_share_indicators(symbol,indicator,curr_date,look_back_days):
    from stockstats import wrap
    if not 1<=int(look_back_days)<=365:raise ValueError('look_back_days must be 1..365')
    start=(datetime.strptime(curr_date,'%Y-%m-%d')-timedelta(days=max(500,int(look_back_days)+365))).strftime('%Y-%m-%d')
    frame=load_a_share_ohlcv(symbol,start,curr_date)
    stock=wrap(frame.copy().set_index('Date'))
    values=stock[indicator]
    earliest=pd.Timestamp(curr_date)-pd.Timedelta(days=int(look_back_days))
    selected=values[values.index>=earliest].tail(120)
    if selected.dropna().empty:raise NoMarketDataError(symbol,detail=f'no usable {indicator} values')
    return (f'## {symbol} {indicator}\n来源: {frame.attrs["source"]}；价格不复权；仅使用 {curr_date} 及以前数据\n'
            +frame.attrs.get('cross_check', '')+'\n'
            +'\n'.join(f'{pd.Timestamp(day).date()}: {value:.6g}' for day,value in selected.items() if pd.notna(value)))


def get_a_share_quote(symbol):
    code,prefix=resolve_a_share(symbol)
    raw=_request('https://qt.gtimg.cn/q='+prefix+code,json_response=False,encoding='gbk')
    match=re.search(r'="([^"\n]+)"',raw)
    if not match:raise ValueError('Tencent quote format invalid')
    fields=match.group(1).split('~')
    if len(fields)<47 or fields[2]!=code or not _text(fields[1]) or _number(fields[3]) is None or _number(fields[3])<=0:raise ValueError('Tencent quote identifies a different stock')
    return {'company_name':_text(fields[1]),'exchange':{'sh':'SSE','sz':'SZSE','bj':'BSE'}[prefix],
            'quote_type':'EQUITY','currency':'CNY','source':'腾讯证券',
            'quote_date':fields[30][:8],'price':_number(fields[3]),'pe_ttm':_number(fields[39]),'pb':_number(fields[46])}


def _comparison_periods(reports):
    """Keep recent periods plus same-period prior year and two annual anchors."""
    if not reports:return []
    ordered=sorted(reports,key=lambda item:item['period'],reverse=True)
    wanted={item['period'] for item in ordered[:3]}
    last=pd.Timestamp(ordered[0]['period'])
    wanted.add((last-pd.DateOffset(years=1)).strftime('%Y-%m-%d'))
    annual=[item['period'] for item in ordered if item['period'].endswith('-12-31')]
    wanted.update(annual[:2])
    return [item for item in ordered if item['period'] in wanted][:6]


def _sina_statement(symbol,curr_date,kind,freq='quarterly'):
    code,prefix=resolve_a_share(symbol)
    payload=_request('https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022',{'paperCode':prefix+code,'source':_SINA_REPORTS[kind],'type':'0','page':'1','num':'1000'})
    reports=payload.get('result',{}).get('data',{}).get('report_list',{})
    if not isinstance(reports,dict):raise ValueError('Sina financial schema changed')
    output=[];cutoff=_cutoff(curr_date)
    for report_day,report in sorted(reports.items(),reverse=True):
        period=_date(report_day);published=_date(report.get('publish_date'))
        updated=report.get('update_time')
        if period is None or published is None or period>=cutoff or published>=cutoff:continue
        if freq == 'annual' and (period.month, period.day) != (12, 31):continue
        if report.get('rCurrency') not in (None, '', 'CNY', '人民币', 'RMB'):continue
        if updated and pd.Timestamp(updated,unit='s',tz='UTC').tz_convert('Asia/Shanghai').tz_localize(None)>=cutoff:continue
        values={_text(item.get('item_title')):_number(item.get('item_value')) for item in report.get('data',[]) if _number(item.get('item_value')) is not None}
        required = {'balance': ('资产总计',), 'income': ('营业总收入','营业收入'), 'cashflow': ('经营活动产生的现金流量净额',)}[kind]
        if not any(field in values for field in required):continue
        output.append({'period':period.strftime('%Y-%m-%d'),'published':published.strftime('%Y-%m-%d'),
                       'currency':report.get('rCurrency') or 'CNY','values':values,'source':'新浪财经 / 定期报告'})

    if not output:raise NoMarketDataError(symbol,detail='no Sina statements with known disclosure dates at or before analysis date')
    return _comparison_periods(output)


def _eastmoney_statement(symbol,curr_date,kind,freq='quarterly'):
    code,prefix=resolve_a_share(symbol);suffix={'sh':'SH','sz':'SZ','bj':'BJ'}[prefix]
    payload=_request('https://datacenter-web.eastmoney.com/api/data/v1/get',{'reportName':_REPORT_NAMES[kind],'columns':'ALL',
        'filter':f'(SECUCODE="{code}.{suffix}")(REPORT_DATE<=\'{curr_date}\')(NOTICE_DATE<=\'{curr_date}\')',
        'pageSize':40 if freq == 'annual' else 10,'pageNumber':1,'sortColumns':'REPORT_DATE','sortTypes':-1,'source':'WEB','client':'WEB'})
    rows=(payload.get('result') or {}).get('data') or [];output=[];cutoff=_cutoff(curr_date)
    if not payload.get('success') or not isinstance(rows,list):raise ValueError('Eastmoney financial schema changed')
    for row in rows:
        if row.get('CURRENCY') not in (None, '', 'CNY', '人民币', 'RMB'):continue
        # Guard against a ignored filter or cross-stock response.
        if str(row.get('SECURITY_CODE','')).zfill(6)!=code:continue
        period=_date(row.get('REPORT_DATE'));published=_date(row.get('NOTICE_DATE'));updated=_date(row.get('UPDATE_DATE'))
        if period is None or published is None or period>=cutoff or published>=cutoff or (updated is not None and updated>=cutoff):continue
        if freq == 'annual' and (period.month, period.day) != (12, 31):continue
        values={_FIELDS.get(key,key):_number(value) for key,value in row.items() if _number(value) is not None and key not in {'SECURITY_CODE','REPORT_TYPE','REPORT_DATE_NAME','IS_NEW'}}
        required = {'balance': ('资产总计',), 'income': ('营业总收入','营业收入'), 'cashflow': ('经营活动产生的现金流量净额',)}[kind]
        if not any(field in values for field in required):continue
        output.append({'period':period.strftime('%Y-%m-%d'),'published':published.strftime('%Y-%m-%d'),'currency':'CNY','values':values,'source':'东方财富 / 定期报告'})

    if not output:raise NoMarketDataError(symbol,detail='no Eastmoney statements disclosed by analysis date')
    return _comparison_periods(output)


def _statement_request(curr_date, freq):
    """An omitted date uses the run's as-of date before today's date."""
    if freq not in {'annual', 'quarterly'}:
        raise ValueError('报表频率必须为 annual 或 quarterly')
    day = curr_date if curr_date is not None else get_config().get('analysis_date')
    if day is None:
        day = pd.Timestamp.now(tz='Asia/Shanghai').strftime('%Y-%m-%d')
    if not isinstance(day, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        raise ValueError('报表分析日期必须为 YYYY-MM-DD')
    _cutoff(day)  # Reject invalid dates instead of silently replacing the as-of date.
    return day


def _statements(symbol,curr_date,kind,freq='quarterly'):
    day = _statement_request(curr_date, freq)
    rows, peer = _paired('statements', {'sina': _sina_statement, 'eastmoney': _eastmoney_statement},
                         (symbol, day, kind, freq))
    check = checks.statement_check(kind, rows, peer)
    return [dict(rows[0], cross_check=check), *rows[1:]]


def _render_statements(symbol,kind,reports,freq='quarterly'):
    fields=[]
    for key in _PRIORITY:
        if key not in fields and any(key in report['values'] for report in reports):fields.append(key)
    for report in reports:
        for key in report['values']:
            if key not in fields and len(fields)<32:fields.append(key)
    frequency = 'annual（仅年度报表，利润/现金流为全年累计值）' if freq == 'annual' else 'quarterly（季度披露，保留同期同比及年度对照）'
    lines=[f'## {symbol} {_TITLES[kind]}',f'报表频率: {frequency}',f'来源: {reports[0]["source"]}；币种 CNY；金额单位为元，每股指标为元/股。',
           '仅列出分析日之前已披露的报表；供应商可能包含后来重述版本，不等同于完整历史版本档案。',
           '利润/现金流通常为年初至报告期末累计值，不能当成单季或 TTM；同比必须比较相同期间，资产负债表是期末时点值。',
           '| 项目 | '+' | '.join(report['period'] for report in reports)+' |',
           '| --- | '+' | '.join('---:' for _ in reports)+' |',
           '| 披露日期 | '+' | '.join(report['published'] for report in reports)+' |']
    check = reports[0].get('cross_check', '')
    metrics = '' if check.startswith('核对冲突') else checks.financial_metrics(kind, reports)
    lines[3:3] = [line for line in (check, metrics) if line]
    for field in fields:
        values=['N/A' if report['values'].get(field) is None else f'{report["values"][field]:.6f}'.rstrip('0').rstrip('.') for report in reports]
        lines.append('| '+field.replace('|','/')+' | '+' | '.join(values)+' |')
    return '\n'.join(lines)


def get_a_share_balance_sheet(symbol, curr_date=None, *, freq='quarterly'):
    """Keep the native (symbol, as-of-date) API; the router adapts tool arguments."""
    return _render_statements(symbol, 'balance', _statements(symbol, curr_date, 'balance', freq), freq)


def get_a_share_income_statement(symbol, curr_date=None, *, freq='quarterly'):
    return _render_statements(symbol, 'income', _statements(symbol, curr_date, 'income', freq), freq)


def get_a_share_cashflow(symbol, curr_date=None, *, freq='quarterly'):
    return _render_statements(symbol, 'cashflow', _statements(symbol, curr_date, 'cashflow', freq), freq)


def get_a_share_fundamentals(symbol,curr_date):
    lines=[f'## {symbol} A股基本面（截至 {curr_date}）']
    try:
        quote=get_a_share_quote(symbol)
        lines.append(f'公司: {quote["company_name"]} / {quote["exchange"]} / CNY')
        quote_date=_date(quote['quote_date'])
        if quote_date is not None and quote_date<_cutoff(curr_date) and (_cutoff(curr_date)-quote_date).days<=14:
            lines.append(f'估值快照日期: {quote_date.date()}；PE(TTM): {quote["pe_ttm"] if quote["pe_ttm"] is not None else "N/A"}；PB: {quote["pb"] if quote["pb"] is not None else "N/A"}；来源: 腾讯证券')
        else:lines.append('历史估值快照不可用；未使用分析日之后的估值。')
    except Exception as exc:
        from tradingagents.graph.control import RunPaused
        if isinstance(exc,RunPaused):raise
        logger.warning('A-share quote identity unavailable: %s',type(exc).__name__)
    reports=_statements(symbol,curr_date,'income')
    lines.append(_render_statements(symbol,'income',reports))
    return '\n\n'.join(lines)


def _sina_news(symbol,start,end,limit):
    code,prefix=resolve_a_share(symbol)
    page=_request(f'https://vip.stock.finance.sina.com.cn/corp/go.php/vCB_AllNewsStock/symbol/{prefix}{code}.phtml',json_response=False,encoding='gb18030')
    section=re.search(r'<div[^>]*class=["\']datelist["\'][^>]*>(.*?)</div>',page,re.S|re.I)
    if section is None:raise ValueError('Sina stock-news schema changed')
    rows=[]
    cleaned=unescape(section.group(1)).replace('\xa0',' ')
    pattern=r'(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s*<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>'
    for day,clock,url,title in re.findall(pattern,cleaned,re.S|re.I):
        if pd.Timestamp(start)<=pd.Timestamp(day+' '+clock)<_cutoff(end) and urlparse(url).scheme in {'http','https'}:
            rows.append({'date':day+' '+clock,'title':_text(title),'url':url,'source':'新浪财经 / 个股资讯','kind':'新闻标题'})
        if len(rows)>=limit:break
    return rows


def _announcements(symbol,start,end,limit):
    code,_=resolve_a_share(symbol)
    payload=_request('https://np-anotice-stock.eastmoney.com/api/security/ann',{'sr':-1,'page_size':min(100,max(20,limit)),'page_index':1,'ann_type':'A','stock_list':code,'f_node':0,'s_node':0})
    data=payload.get('data') or {}
    if not isinstance(data.get('list'),list):raise ValueError('Announcement schema changed')
    rows=[]
    for item in data['list']:
        if not any(str(entry.get('stock_code'))==code for entry in item.get('codes',[])):continue
        published=_date(item.get('notice_date'))
        if published is None or not pd.Timestamp(start)<=published<_cutoff(end):continue
        rows.append({'date':published.isoformat(),'title':_text(item.get('title')),'url':'https://data.eastmoney.com/notices/detail/'+code+'/'+str(item.get('art_code'))+'.html','source':'东方财富 / 上市公司公告','kind':'公告线索（不是新闻全文）'})
        if len(rows)>=limit:break
    return rows


def _news_table(symbol,start,end,rows):
    lines=[f'## {symbol} 资讯 / {start} 至 {end}', '以下为来源中的标题与链接；未抓取文章正文，不应把标题推断当作已核实事实。']
    for row in rows:lines.append(f'### {row["title"]}\n时间: {row["date"]}；来源: {row["source"]}；类型: {row["kind"]}\n链接: {row["url"]}\n')
    return '\n'.join(lines)


def get_a_share_news(ticker,start_date,end_date):
    datetime.strptime(start_date,'%Y-%m-%d');_cutoff(end_date)
    if start_date>end_date:raise ValueError('Invalid news window')
    limit=min(50,max(1,int(get_config().get('news_article_limit',20))))
    from tradingagents.graph.control import RunPaused
    failures=[]
    for source in _sources('news',('sina','eastmoney_announcements')):
        try:
            rows={'sina':_sina_news,'eastmoney_announcements':_announcements}[source](ticker,start_date,end_date,limit)
            if rows:return _news_table(ticker,start_date,end_date,rows)
        except RunPaused:raise
        except Exception as exc:failures.append(f'{source}: {type(exc).__name__}')
    return f'NO_NEWS_AVAILABLE: {ticker} 在 {start_date} 至 {end_date} 没有检索到可验证日期的资讯。公共源仅提供最近页面，无法保证任意历史区间完整覆盖。'+ (' 接口错误: '+', '.join(failures) if failures else '')


def _global_sina(curr_date,look_back_days,limit):
    payload=_request('https://zhibo.sina.com.cn/api/zhibo/feed',{'page':1,'page_size':100,'zhibo_id':152,'tag_id':0,'dire':'f','dpc':1,'pagesize':100,'type':1})
    raw=payload.get('result',{}).get('data',{}).get('feed',{}).get('list')
    if not isinstance(raw,list):raise ValueError('Sina macro-news schema changed')
    return [{'date':item.get('create_time'),'title':_text(item.get('rich_text')),'url':'https://finance.sina.com.cn/7x24/','source':'新浪财经 7×24','kind':'财经快讯'} for item in raw]


def _global_ths(curr_date,look_back_days,limit):
    payload=_request('https://news.10jqka.com.cn/tapp/news/push/stock',{'page':1,'tag':'','track':'website'})
    raw=(payload.get('data') or {}).get('list')
    if not isinstance(raw,list):raise ValueError('THS HTTP news schema changed')
    output=[]
    for item in raw:
        stamp=_number(item.get('rtime'))
        if stamp is None:continue
        day=pd.Timestamp(stamp,unit='s',tz='UTC').tz_convert('Asia/Shanghai').isoformat()
        output.append({'date':day,'title':_text(item.get('title'))+' '+_text(item.get('digest')),
                       'url':item.get('url',''),'source':'同花顺财经公开快讯','kind':'财经快讯'})
    return output


def get_a_share_global_news(curr_date,look_back_days=None,limit=None):
    config=get_config();days=int(look_back_days or config.get('global_news_lookback_days',7));count=min(50,max(1,int(limit or config.get('global_news_article_limit',10))))
    if not 1<=days<=365:raise ValueError('look_back_days must be 1..365')
    start=_cutoff(curr_date)-pd.Timedelta(days=days+1)
    from tradingagents.graph.control import RunPaused
    failures=[]
    for source in _sources('global_news',('sina','ths_http')):
        try:
            raw={'sina':_global_sina,'ths_http':_global_ths}[source](curr_date,days,count)
            rows=[row for row in raw if _date(row['date']) is not None and start<=_date(row['date'])<_cutoff(curr_date)][:count]
            if rows:return _news_table('国内财经源快讯',start.strftime('%Y-%m-%d'),curr_date,rows)
        except RunPaused:raise
        except Exception as exc:failures.append(f'{source}: {type(exc).__name__}')
    return 'NO_NEWS_AVAILABLE: 未检索到分析日期范围内的国内财经快讯。实时新闻源不能保证历史档案覆盖。'+ (' 接口错误: '+', '.join(failures) if failures else '')


def get_a_share_insider_transactions(ticker):
    config=get_config();end=config.get('analysis_date') or datetime.now().strftime('%Y-%m-%d');start=(datetime.strptime(end,'%Y-%m-%d')-timedelta(days=180)).strftime('%Y-%m-%d')
    rows=_announcements(ticker,start,end,100)
    selected=[row for row in rows if any(word in row['title'] for word in ('增持','减持','权益变动'))]
    if not selected:return f'NO_DISCLOSURE_FOUND: {ticker} 最近公告页面中未检索到股东增减持公告。不是完整逐笔内部人交易数据库。'
    return '股东增减持公告线索（不是美股式逐笔内部人交易数据）\n'+_news_table(ticker,start,end,selected[:20])


def get_china_macro(indicator,curr_date,look_back_days=None):
    if indicator not in {'china_lpr','china_lpr_1y','china_lpr_5y'}:raise ValueError('Supported China indicators: china_lpr, china_lpr_1y, china_lpr_5y')
    payload=_request('https://datacenter-web.eastmoney.com/api/data/v1/get',{'reportName':'RPTA_WEB_RATE','columns':'ALL','pageNumber':1,'pageSize':200,'sortColumns':'TRADE_DATE','sortTypes':-1,'source':'WEB','client':'WEB'})
    raw=(payload.get('result') or {}).get('data')
    if not isinstance(raw,list):raise ValueError('LPR schema changed')
    start=_cutoff(curr_date)-pd.Timedelta(days=int(look_back_days or 365)+1)
    rows=[row for row in raw if _date(row.get('TRADE_DATE')) is not None and start<=_date(row['TRADE_DATE'])<_cutoff(curr_date)]
    if not rows:return 'NO_DATA_AVAILABLE: 请求区间内没有 LPR 数据'
    fields=['LPR1Y','LPR5Y'] if indicator=='china_lpr' else ['LPR1Y' if indicator.endswith('1y') else 'LPR5Y']
    rows=[row for row in rows if all(_number(row.get(field)) is not None and 0 < _number(row[field]) < 30 for field in fields)]
    if not rows:raise ValueError('LPR response has no valid numeric rates')
    lines=['## 中国贷款市场报价利率 LPR（单位: %）','来源: 东方财富 / LPR 公布数据；按公布日期过滤。','| 日期 | '+' | '.join(fields)+' |','| --- | '+' | '.join('---:' for _ in fields)+' |']
    for row in rows[:40]:lines.append('| '+str(row['TRADE_DATE'])[:10]+' | '+' | '.join(str(row.get(field,'N/A')) for field in fields)+' |')
    return '\n'.join(lines)
