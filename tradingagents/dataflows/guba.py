# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
东方财富股吧 (EastMoney Guba) sentiment data fetcher.

Guba is the most popular A-share stock forum in China. Every stock has a
dedicated message board at ``guba.eastmoney.com/list,CODE.html`` with public
posts that include title, user, read count, and comment count — no API key
or authentication required.

This module extracts embedded JSON from the Guba HTML page and returns a
formatted plaintext block suitable for prompt injection, following the same
pattern as the StockTwits and Reddit fetchers.
"""

from __future__ import annotations

import json
import logging
import re
import http.client

import requests

from .symbol_utils import detect_a_share_market

logger = logging.getLogger(__name__)

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_GUBA_LIST_URL = "https://guba.eastmoney.com/list,{code}.html"
_HEADERS = {"User-Agent": _UA, "Referer": "https://guba.eastmoney.com"}


def _extract_guba_posts(html: str, limit: int = 30) -> list[dict]:
    """Extract post data from Guba HTML page.

    The page embeds post JSON in a ``re`` variable. We extract it with a regex
    that finds the JSON array, then parse it character by character to handle
    edge cases.
    """
    # Find the "re" JSON array — it starts with [{"post_id": and ends with }]
    # Use a more robust approach: find the pattern and extract
    match = re.search(r'"re":(\[.+?\])\s*,\s*"count"', html, re.DOTALL)
    if not match:
        logger.warning("Could not find Guba post JSON in HTML")
        return []

    raw = match.group(1)
    posts = []
    # Parse each post object individually to handle malformed JSON
    for obj_match in re.finditer(r'\{[^}]*"post_id":(\d+)[^}]*\}', raw):
        try:
            # Try to fix common issues and parse
            obj_str = obj_match.group(0)
            # Replace unescaped control characters
            obj_str = obj_str.replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t')
            obj = json.loads(obj_str)
            posts.append(obj)
        except json.JSONDecodeError:
            # Try a more lenient approach — extract fields with regex
            pid = re.search(r'"post_id":(\d+)', obj_str)
            title = re.search(r'"post_title":"([^"]*)"', obj_str)
            user = re.search(r'"user_nickname":"([^"]*)"', obj_str)
            click = re.search(r'"post_click_count":(\d+)', obj_str)
            reply = re.search(r'"post_comment_count":(\d+)', obj_str)
            if pid:
                posts.append({
                    "post_id": int(pid.group(1)),
                    "post_title": title.group(1)[:200] if title else "",
                    "user_nickname": user.group(1) if user else "?",
                    "post_click_count": int(click.group(1)) if click else 0,
                    "post_comment_count": int(reply.group(1)) if reply else 0,
                })

        if len(posts) >= limit:
            break

    return posts[:limit]


def fetch_guba_posts(ticker: str, limit: int = 30, timeout: float = 10.0) -> str:
    """Fetch recent posts from 东方财富股吧 for an A-share stock.

    Returns a formatted plaintext block, or a placeholder string if the
    fetch fails — callers never need to handle None or exceptions.
    """
    # Resolve to pure 6-digit code
    code = ticker.strip()
    for sfx in (".SS", ".SZ", ".SH"):
        if code.upper().endswith(sfx):
            code = code[: -len(sfx)]
    for pfx in ("SH", "SZ"):
        if code.upper().startswith(pfx):
            code = code[2:]

    # Verify it's actually an A-share
    if not re.fullmatch(r"\d{6}", code):
        return f"<not an A-share ticker: {ticker}>"

    url = _GUBA_LIST_URL.format(code=code)
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=timeout)
        resp.raise_for_status()
    except (requests.RequestException, http.client.HTTPException) as exc:
        logger.warning("Guba fetch failed for %s: %s", ticker, exc)
        return f"<东方财富股吧 不可用: {type(exc).__name__}>"

    posts = _extract_guba_posts(resp.text, limit=limit)
    if not posts:
        return f"<东方财富股吧 {code} 暂无帖子>"

    lines = []
    total_clicks = 0
    for i, p in enumerate(posts, 1):
        title = (p.get("post_title") or "").replace("\n", " ").strip()
        user = (p.get("user_nickname") or "?").strip()
        clicks = p.get("post_click_count", 0)
        replies = p.get("post_comment_count", 0)
        total_clicks += int(clicks) if clicks else 0
        lines.append(f"[#{i} · @{user} · 阅读:{clicks} · 回复:{replies}] {title}")

    summary = (
        f"东方财富股吧 {code} · "
        f"最新 {len(posts)} 条帖子 · "
        f"总阅读量: {total_clicks}"
    )
    return summary + "\n\n" + "\n".join(lines)


def fetch_guba_sentiment(ticker: str, limit: int = 50) -> str:
    """Fetch and attempt sentiment classification on Guba posts.

    Unlike StockTwits, Guba posts don't have user-labeled sentiment tags
    (Bullish/Bearish). Instead, we provide post volume, read counts, and
    keyword-based sentiment hints for the LLM to interpret.

    Returns a formatted plaintext block.
    """
    code = ticker.strip()
    for sfx in (".SS", ".SZ", ".SH"):
        if code.upper().endswith(sfx):
            code = code[: -len(sfx)]

    if not re.fullmatch(r"\d{6}", code):
        return f"<not an A-share ticker: {ticker}>"

    url = _GUBA_LIST_URL.format(code=code)
    try:
        resp = requests.get(url, headers=_HEADERS, timeout=10.0)
        resp.raise_for_status()
    except Exception as exc:
        return f"<东方财富股吧 不可用: {type(exc).__name__}>"

    posts = _extract_guba_posts(resp.text, limit=limit)
    if not posts:
        return f"<东方财富股吧 {code} 暂无帖子>"

    # Count bullish/bearish keywords for rough sentiment signal
    bullish_kw = ["涨", "涨停", "翻倍", "起飞", "利好", "买入", "抄底", "牛", "突破",
                  "看多", "加仓", "反弹", "主升浪", "暴涨", "妖股", "龙头", "起飞"]
    bearish_kw = ["跌", "跌停", "割肉", "利空", "卖出", "清仓", "熊", "暴跌", "崩盘",
                  "看空", "减仓", "跑路", "深套", "退市", "暴雷", "雷", "出货", "砸盘"]

    bull_count = 0
    bear_count = 0
    high_heat_posts = []

    for p in posts:
        title = (p.get("post_title") or "").lower()
        clicks = int(p.get("post_click_count", 0))
        replies = int(p.get("post_comment_count", 0))

        title_lower = title
        b = sum(1 for kw in bullish_kw if kw in title_lower)
        br = sum(1 for kw in bearish_kw if kw in title_lower)
        if b > br:
            bull_count += 1
        elif br > b:
            bear_count += 1

        # Highlight high-heat posts
        if clicks >= 5000 or replies >= 20:
            high_heat_posts.append(p)

    total = len(posts)
    neutral = total - bull_count - bear_count

    lines = []
    lines.append(f"东方财富股吧 {code} 情绪快报:")
    lines.append(f"  帖子总数: {total}")
    lines.append(f"  关键词看多: {bull_count} ({round(100*bull_count/max(total,1))}%)")
    lines.append(f"  关键词看空: {bear_count} ({round(100*bear_count/max(total,1))}%)")
    lines.append(f"  中性/其他: {neutral} ({round(100*neutral/max(total,1))}%)")
    lines.append("")

    if high_heat_posts:
        lines.append(f"🔥 热门帖子 (阅读≥5000 或 回复≥20, 共{len(high_heat_posts)}条):")
        for p in sorted(high_heat_posts, key=lambda x: int(x.get("post_click_count", 0)), reverse=True)[:10]:
            title = (p.get("post_title") or "").replace("\n", " ").strip()
            user = (p.get("user_nickname") or "?").strip()
            clicks = p.get("post_click_count", 0)
            replies = p.get("post_comment_count", 0)
            lines.append(f"  [@{user} · 阅读:{clicks} · 回复:{replies}] {title}")

    lines.append("")
    lines.append(f"最近 {min(20, total)} 条帖子:")
    for p in posts[:20]:
        title = (p.get("post_title") or "").replace("\n", " ").strip()[:80]
        user = (p.get("user_nickname") or "?").strip()
        lines.append(f"  @{user}: {title}")

    return "\n".join(lines)
