# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
Surf Tool — 网络数据冲浪采集工具

从各类财经网站实时采集股票、新闻、公告等数据。
支持多源并发采集、自动重试、智能解析。
"""

import hashlib
import json
import logging
import random
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

logger = logging.getLogger(__name__)

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

try:
    from bs4 import BeautifulSoup
    BEAUTIFULSOUP_AVAILABLE = True
except ImportError:
    BEAUTIFULSOUP_AVAILABLE = False


class SurfConfig:
    """Surf 工具配置"""
    
    DEFAULT_HEADERS = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    
    TIMEOUT = 15
    MAX_RETRIES = 3
    RETRY_DELAY = 1.0
    CONCURRENT_LIMIT = 5
    
    # 热门财经数据源
    SOURCES = {
        # 美股
        "yahoo_finance": "https://finance.yahoo.com/quote/{ticker}",
        "finviz": "https://finviz.com/quote.ashx?t={ticker}",
        "marketwatch": "https://www.marketwatch.com/investing/stock/{ticker}",
        "seeking_alpha": "https://seekingalpha.com/symbol/{ticker}",
        
        # A股
        "eastmoney": "https://quote.eastmoney.com/{ticker}.html",
        "xueqiu": "https://xueqiu.com/S/{ticker}",
        "sina_finance": "https://vip.stock.finance.sina.com.cn/quotes_service/"
                       "api/json_v2.php/Market_Center.getHQNodeData?"
                       "num=1&sort=changepercent&asc=0&node={ticker}",
        "tencent_finance":
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
            "param={ticker},day,,,60,qfq",
        
        # 新闻
        "google_news": "https://news.google.com/search?q={query}&hl=zh-CN&gl=CN",
        "baidu_news": "https://news.baidu.com/ns?word={query}&pn=0&rn=10",
        "reuters": "https://www.reuters.com/search/news?blob={query}",
        
        # 宏觀/指数
        "investing": "https://www.investing.com/search/services/search?q={query}",
        "bloomberg": "https://www.bloomberg.com/search?query={query}",
    }


class SurfResult:
    """冲浪采集结果"""
    
    def __init__(self, source: str, url: str, status: str = "success"):
        self.source = source
        self.url = url
        self.status = status
        self.data: Dict[str, Any] = {}
        self.raw_text: Optional[str] = None
        self.error: Optional[str] = None
        self.cached = False
        self._fetched_at: float = time.time()

    @property
    def fetched_at(self) -> datetime:
        return datetime.fromtimestamp(self._fetched_at)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "url": self.url,
            "status": self.status,
            "data": self.data,
            "error": self.error,
            "cached": self.cached,
            "fetched_at": self.fetched_at.isoformat(),
        }


class SurfTool:
    """Surf 数据冲浪采集工具"""
    
    def __init__(self, cache_ttl: int = 300, enable_cache: bool = True):
        """
        Args:
            cache_ttl: 缓存存活秒数 (默认 5 分钟)
            enable_cache: 是否启用内存缓存
        """
        self.config = SurfConfig()
        self.session = self._create_session()
        self.cache_ttl = cache_ttl
        self.enable_cache = enable_cache
        self._cache: Dict[str, Tuple[SurfResult, float]] = {}
        
        if not REQUESTS_AVAILABLE:
            logger.warning("requests 未安装，Surf 工具将无法工作。pip install requests")
    
    def _create_session(self) -> Optional[requests.Session]:
        if not REQUESTS_AVAILABLE:
            return None
        session = requests.Session()
        session.headers.update(self.config.DEFAULT_HEADERS)
        session.verify = True
        return session
    
    def _cache_key(self, url: str) -> str:
        return hashlib.md5(url.encode()).hexdigest()
    
    def _get_from_cache(self, url: str) -> Optional[SurfResult]:
        if not self.enable_cache:
            return None
        key = self._cache_key(url)
        if key in self._cache:
            result, ts = self._cache[key]
            if (time.time() - ts) < self.cache_ttl:
                result.cached = True
                return result
            else:
                del self._cache[key]
        return None
    
    def _set_cache(self, url: str, result: SurfResult):
        if not self.enable_cache:
            return
        key = self._cache_key(url)
        self._cache[key] = (result, time.time())
    
    def clear_cache(self):
        """清空缓存"""
        self._cache.clear()
    
    def fetch(self, url: str, source: str = "web", max_retries: int | None = None) -> SurfResult:
        from tradingagents.dataflows.config import get_config
        from tradingagents.graph.control import RunPaused, check_pause
        check_pause()
        cached = self._get_from_cache(url)
        if cached:
            return cached
        result = SurfResult(source=source, url=url)
        if not self.session:
            result.status = "error"
            result.error = "requests 未安装"
            return result
        attempts = max(1, self.config.MAX_RETRIES if max_retries is None else max_retries)
        budget = max(.1, float(get_config().get("request_budget_seconds", 20.0)))
        deadline = time.monotonic() + budget
        for attempt in range(attempts):
            check_pause()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result.error = "请求超过重试时间预算"
                break
            delay = 0
            try:
                response = self.session.get(
                    url, timeout=min(self.config.TIMEOUT, remaining),
                    headers=self.config.DEFAULT_HEADERS,
                )
                if response.status_code == 200:
                    result.raw_text = response.text
                    result.status = "success"
                    self._set_cache(url, result)
                    return result
                result.error = f"HTTP {response.status_code}"
                if response.status_code == 403:
                    break
                if response.status_code == 429:
                    delay = self.config.RETRY_DELAY * (attempt + 1) * 2
            except RunPaused:
                raise
            except (requests.ConnectionError, requests.Timeout) as exc:
                result.error = type(exc).__name__
                delay = self.config.RETRY_DELAY * (attempt + 1)
            except Exception as exc:
                result.error = f"{type(exc).__name__}: {exc}"
                break
            if attempt + 1 < attempts and delay:
                remaining = deadline - time.monotonic()
                if remaining <= delay:
                    break
                time.sleep(delay)
        result.status = "error"
        if not result.error:
            result.error = "数据源暂不可用"
        return result

    def parse_html(self, html: str, parser: str = "html.parser") -> Optional[Any]:
        """解析 HTML

        Args:
            html: HTML 文本
            parser: 解析器 (html.parser / lxml / html5lib)

        Returns:
            BeautifulSoup 对象或 None
        """
        if not BEAUTIFULSOUP_AVAILABLE:
            logger.warning("BeautifulSoup 未安装，无法解析 HTML")
            return None
        try:
            # RSS/XML feeds (Google News) emit an XMLParsedAsHTMLWarning with
            # the default parser; silence it — html.parser handles RSS fine.
            import warnings
            from bs4 import XMLParsedAsHTMLWarning
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
                return BeautifulSoup(html, parser)
        except Exception as e:
            logger.error(f"HTML 解析失败: {e}")
            return None
    
    def extract_text(self, html: str) -> str:
        """从 HTML 提取纯文本"""
        soup = self.parse_html(html)
        if soup is None:
            return html
        for tag in soup(["script", "style", "nav", "footer", "header"]):
            tag.decompose()
        return soup.get_text(separator="\n", strip=True)
    
    def extract_tables(self, html: str) -> List[List[str]]:
        """从 HTML 提取表格数据"""
        soup = self.parse_html(html)
        if soup is None:
            return []
        tables = []
        for table in soup.find_all("table"):
            rows = []
            for row in table.find_all("tr"):
                cells = [cell.get_text(strip=True) for cell in row.find_all(["td", "th"])]
                if cells:
                    rows.append(cells)
            if rows:
                tables.append(rows)
        return tables
    
    def search_text(self, html: str, pattern: str) -> List[str]:
        """在 HTML 中搜索匹配的文本"""
        text = self.extract_text(html)
        return re.findall(pattern, text, re.IGNORECASE)
    
    # --- preset data collection methods ---
    
    def fetch_stock_price(self, ticker: str, market: str = "us") -> SurfResult:
        """采集股票实时价格
        
        Args:
            ticker: 股票代码
            market: 市场 (us / cn)
        
        Returns:
            SurfResult
        """
        if market == "cn":
            # 东方财富 (首选, 数据更本地化)
            url = f"https://push2.eastmoney.com/api/qt/stock/get?"
            params = {
                "secid": f"1.{ticker}" if ticker.startswith("6") else f"0.{ticker}",
                "fields": "f43,f44,f45,f46,f47,f48,f50,f57,f58,f170,f171",
                "invt": "2",
            }
            url += urlencode(params)
            # 东财通常被网络/反爬限制: 只试 1 次, 失败立刻回退 yfinance,
            # 避免每次调用都卡 3 次重试。
            result = self.fetch(url, source="eastmoney", max_retries=1)
            if result.status == "success" and result.raw_text:
                try:
                    data = json.loads(result.raw_text)
                    if data.get("data"):
                        d = data["data"]
                        result.data = {
                            "ticker": ticker,
                            "price": d.get("f43", 0) / 100,
                            "high": d.get("f44", 0) / 100,
                            "low": d.get("f45", 0) / 100,
                            "open": d.get("f46", 0) / 100,
                            "volume": d.get("f47", 0),
                            "amount": d.get("f48", 0),
                            "change_pct": d.get("f170", 0) / 100,
                            "change": d.get("f171", 0) / 100,
                            "market_cap": d.get("f20", 0),
                            "pe": d.get("f9", 0),
                            "timestamp": datetime.now().isoformat(),
                        }
                        return result
                except (json.JSONDecodeError, KeyError, TypeError) as e:
                    logger.warning(f"解析东方财富数据失败: {e}")

            # 东方财富不可达 (geo/anti-bot 限制) -> 回退到 Yahoo Finance,
            # A 股在 Yahoo 用 300436.SZ / 600519.SS 后缀格式。
            yahoo_ticker = ticker.strip().upper()
            import re as _re
            if _re.fullmatch(r"\d{6}", yahoo_ticker):
                yahoo_ticker = f"{yahoo_ticker}.SZ" if yahoo_ticker.startswith(("0", "3")) else f"{yahoo_ticker}.SS"
            logger.info(f"东方财富不可达，回退到 Yahoo Finance 获取 {yahoo_ticker}")
            return self._fetch_yahoo_price(yahoo_ticker)
        else:
            # Yahoo Finance (无需 key)
            return self._fetch_yahoo_price(ticker)

    def _fetch_yahoo_price(self, ticker: str) -> SurfResult:
        """通过 Yahoo Finance 获取实时价格。

        Prefers the yfinance library (handles cookie/crumb session auth);
        falls back to the raw chart endpoint for exotic tickers.
        """
        result = SurfResult(source="yahoo_finance", url=f"yahoo:{ticker}")
        try:
            import yfinance as yf
            fast_info = yf.Ticker(ticker).fast_info
            price = getattr(fast_info, "last_price", None) or fast_info.get("lastPrice")
            if price is not None:
                result.status = "success"
                result.data = {
                    "ticker": ticker,
                    "price": float(price),
                    "previous_close": fast_info.get("previousClose"),
                    "currency": fast_info.get("currency"),
                    "exchange": fast_info.get("exchangeName"),
                    "timestamp": datetime.now().isoformat(),
                }
                return result
        except Exception as exc:
            logger.debug(f"yfinance fast_info failed for {ticker}: {exc}")

        # Fallback: raw chart endpoint (may 429; surf fetch retries briefly).
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
        params = {"interval": "1d", "range": "1d"}
        url += "?" + urlencode(params)
        result = self.fetch(url, source="yahoo_finance", max_retries=1)
        if result.status == "success" and result.raw_text:
            try:
                data = json.loads(result.raw_text)
                chart = data.get("chart", {}).get("result", [{}])[0]
                meta = chart.get("meta", {})
                result.data = {
                    "ticker": ticker,
                    "price": meta.get("regularMarketPrice"),
                    "previous_close": meta.get("previousClose"),
                    "currency": meta.get("currency"),
                    "exchange": meta.get("exchangeName"),
                    "timestamp": datetime.now().isoformat(),
                }
            except (json.JSONDecodeError, IndexError, KeyError) as e:
                logger.warning(f"解析 Yahoo 数据失败: {e}")
        return result
    
    def fetch_news(self, query: str, limit: int = 10) -> List[SurfResult]:
        """采集新闻
        
        Args:
            query: 搜索关键词 (股票代码或公司名)
            limit: 最多返回条数
        
        Returns:
            SurfResult 列表
        """
        results = []
        
        # Google 新闻
        url = f"https://news.google.com/rss/search?q={query}&hl=zh-CN&gl=CN"
        result = self.fetch(url, source="google_news")
        if result.status == "success" and result.raw_text:
            soup = self.parse_html(result.raw_text)
            if soup:
                items = soup.find_all("item")[:limit]
                articles = []
                for item in items:
                    articles.append({
                        "title": item.find("title").get_text()
                                 if item.find("title") else "",
                        "link": item.find("link").get_text()
                                if item.find("link") else "",
                        "pub_date": item.find("pubdate").get_text()
                                    if item.find("pubdate") else "",
                        "description": item.find("description").get_text()[:500]
                                       if item.find("description") else "",
                    })
                result.data = {"query": query, "articles": articles, "count": len(articles)}
                results.append(result)
        
        return results
    
    def fetch_financials(self, ticker: str) -> SurfResult:
        """采集公司财务数据
        
        Args:
            ticker: 股票代码
        
        Returns:
            SurfResult
        """
        # 使用 Yahoo Finance 的财务报表 API
        base = "https://query2.finance.yahoo.com/ws/fundamentals-timeseries"
        url = f"{base}/v1/finance/timeseries/{ticker}"
        params = {
            "symbol": ticker,
            "padTimeSeries": "false",
            "type": "totalRevenue,netIncome,operatingIncome,ebitda,freeCashFlow,"
                    "earningsPerShare,bookValuePerShare,dilutedEPS",
            "period1": "1092940800",
            "period2": str(int(time.time())),
        }
        url += "?" + urlencode(params)
        result = self.fetch(url, source="yahoo_finance")
        if result.status == "success" and result.raw_text:
            try:
                data = json.loads(result.raw_text)
                series = data.get("timeseries", {}).get("result", [])
                result.data = {"ticker": ticker, "series": series}
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"解析财务数据失败: {e}")
        return result
    
    def batch_fetch(self, urls: List[Tuple[str, str]]) -> List[SurfResult]:
        """批量采集多个 URL
        
        Args:
            urls: [(url, source), ...] 列表
        
        Returns:
            SurfResult 列表
        """
        results = []
        for url, source in urls:
            result = self.fetch(url, source)
            results.append(result)
            # 轻微延迟，避免触发反爬
            time.sleep(0.3)
        return results
    
    def search_multi_source(self, query: str, ticker: str) -> Dict[str, Any]:
        """多源综合搜索
        
        同时从多个数据源搜索信息，返回聚合结果
        
        Args:
            query: 搜索关键词
            ticker: 股票代码
        
        Returns:
            聚合后的数据字典
        """
        aggregated = {
            "ticker": ticker,
            "query": query,
            "price": {},
            "news": [],
            "sources": [],
            "fetched_at": datetime.now().isoformat(),
        }
        
        # 并行采集 (顺序执行 + 超短缓存，演示用)
        
        # 1. 股票价格 — 仅当 ticker 看起来像股票代码时查询，避免把
        #    中文查询词 (如 "广生堂 违规 处罚 监管") 拼进股价 API 导致 429。
        if re.fullmatch(r"[A-Za-z0-9.\-^=]{1,20}", ticker or ""):
            price = self.fetch_stock_price(ticker, market="us")
            if price.data:
                aggregated["price"] = price.data
                aggregated["sources"].append(price.source)
        
        # 2. 新闻
        news = self.fetch_news(query, limit=5)
        for n in news:
            if n.data and n.data.get("articles"):
                aggregated["news"].extend(n.data["articles"])
            aggregated["sources"].append(n.source)
        
        # 3. 公司信息 (Wikipedia)
        wiki_url = f"https://en.wikipedia.org/w/api.php?"
        wiki_params = {
            "action": "query",
            "format": "json",
            "titles": query,
            "prop": "extracts",
            "exintro": "true",
            "explaintext": "true",
        }
        wiki_url += urlencode(wiki_params)
        wiki_result = self.fetch(wiki_url, source="wikipedia")
        if wiki_result.status == "success" and wiki_result.raw_text:
            try:
                wiki_data = json.loads(wiki_result.raw_text)
                pages = wiki_data.get("query", {}).get("pages", {})
                for page_id, page in pages.items():
                    if page_id != "-1":
                        aggregated["company_summary"] = page.get("extract", "")
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning(f"解析 Wikipedia 失败: {e}")
        
        return aggregated


# --- convenience factory functions ---

_surf_instance: Optional[SurfTool] = None

def get_surf(enable_cache: bool = True) -> SurfTool:
    """获取全局 Surf 实例 (单例)"""
    global _surf_instance
    if _surf_instance is None:
        _surf_instance = SurfTool(enable_cache=enable_cache)
    return _surf_instance

def surf_fetch(url: str, source: str = "web") -> SurfResult:
    """便捷的单次抓取函数"""
    return get_surf().fetch(url, source)

def surf_stock_price(ticker: str, market: str = "us") -> Dict[str, Any]:
    """便捷的股价采集函数"""
    return get_surf().fetch_stock_price(ticker, market).data

def surf_news(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """便捷的新闻采集函数"""
    results = get_surf().fetch_news(query, limit)
    articles = []
    for r in results:
        if r.data and r.data.get("articles"):
            articles.extend(r.data["articles"])
    return articles

def surf_search(query: str, ticker: str) -> Dict[str, Any]:
    """便捷的多源搜索函数"""
    return get_surf().search_multi_source(query, ticker)