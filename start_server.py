# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
TradingAgents 服务器启动脚本

一键启动带 Surf 数据工具的 Web 服务器。

用法:
    python start_server.py                        # 开发模式 (debug)
    python start_server.py --prod                  # 生产模式
    python start_server.py --port 8080             # 自定义端口
    python start_server.py --host 127.0.0.1          # 监听所有 IP
    python start_server.py --surf-cache 600        # Surf 缓存 600 秒
    python start_server.py --no-surf               # 禁用 Surf 工具
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

# macOS 的 Python 经常缺系统证书，导致所有 HTTPS 请求 (LLM 服务商、行情 API)
# 报 CERTIFICATE_VERIFY_FAILED。用 certifi 的证书兜底，避免"无法连接服务商"。
if not os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass

_PROJECT_ROOT = Path(__file__).resolve().parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv

# 加载 .env
_env_path = _PROJECT_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path)


def parse_args():
    parser = argparse.ArgumentParser(
        description="TradingAgents Server — 带 Surf 数据工具的量化分析 Web 服务",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
    python start_server.py                       # 开发模式
    python start_server.py --prod --port 8080    # 生产模式 8080 端口
    python start_server.py --surf-cache 300      # Surf 缓存 5 分钟
    python start_server.py --no-surf              # 禁用 Surf
        """,
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="监听地址 (默认: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=5000,
                        help="监听端口 (默认: 5000)")
    parser.add_argument("--prod", action="store_true",
                        help="生产模式 (禁用 debug, 多进程)")
    parser.add_argument("--debug", action="store_true",
                        help="调试模式 (覆盖 --prod)")
    parser.add_argument("--no-surf", action="store_true",
                        help="禁用 Surf 数据工具")
    parser.add_argument("--surf-cache", type=int, default=300,
                        help="Surf 数据缓存秒数 (默认: 300)")
    parser.add_argument("--workers", type=int, default=1,
                        help="生产模式 worker 数 (默认: 1)")
    return parser.parse_args()


def setup_logging(debug: bool = False):
    level = logging.DEBUG if debug else logging.INFO
    fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    logging.basicConfig(level=level, format=fmt)


def banner():
    """打印启动横幅"""
    print(r"""
   ╔═══════════════════════════════════════════════╗
   ║      TradingAgents 量化分析服务器              ║
   ║      Multi-Agent LLM Financial Trading        ║
   ╚═══════════════════════════════════════════════╝
    """)


def check_dependencies() -> list:
    """检查依赖，返回缺失项列表"""
    missing = []
    deps = [
        ("flask", "Flask", "pip install flask"),
        ("requests", "requests", "pip install requests"),
    ]
    for import_name, display_name, install_cmd in deps:
        try:
            __import__(import_name)
        except ImportError:
            missing.append(f"{display_name} 未安装。{install_cmd}")
    return missing


def init_cache():
    """初始化 Redis 缓存（如果可用）"""
    try:
        from tradingagents.utils import get_cache
        cache = get_cache()
        if cache.enabled:
            stats = cache.get_stats()
            logging.getLogger(__name__).info(
                f"Redis 缓存已启用: {stats.get('host', '?')}:{stats.get('port', '?')}"
            )
            return True
        else:
            logging.getLogger(__name__).info("Redis 不可用，缓存已禁用 (无需担心，系统正常运行)")
            return False
    except Exception as e:
        logging.getLogger(__name__).info(f"缓存初始化跳过: {e}")
        return False


def init_surf(no_surf: bool, surf_cache: int):
    """初始化 Surf 数据冲浪工具"""
    if no_surf:
        logging.getLogger(__name__).info("Surf 工具已禁用 (--no-surf)")
        return None
    
    try:
        from tradingagents.dataflows.surf_tool import get_surf
        surf = get_surf(enable_cache=True)
        surf.cache_ttl = surf_cache
        logging.getLogger(__name__).info(
            f"🌊 Surf 数据工具已加载 (缓存 {surf_cache}s)"
        )
        return surf
    except Exception as e:
        logging.getLogger(__name__).warning(f"Surf 工具加载失败: {e}")
        return None


def patch_web_app_with_surf(surf):
    """将 Surf 工具注入 Web 应用"""
    if surf is None:
        return
    
    try:
        import web.app as web_app
        
        # 注入 Surf 工具实例
        web_app.surf = surf
        
        # 添加 Surf API 路由
        _add_surf_routes(web_app, surf)
        
        logging.getLogger(__name__).info("✅ Surf API 路由已注册到 Web 服务")
    except Exception as e:
        logging.getLogger(__name__).warning(f"注入 Surf 到 Web 应用失败: {e}")


def _add_surf_routes(app_module, surf_instance):
    """向 Flask 应用添加 Surf 数据 API 路由"""
    import json
    from flask import Response
    
    surf = surf_instance  # 闭包绑定
    
    @app_module.app.route("/api/surf/stock/<ticker>")
    def surf_stock(ticker: str):
        """获取股票实时数据"""
        try:
            data = surf.fetch_stock_price(ticker, market="us").data
            return {"status": "ok", "ticker": ticker, "data": data}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500
    
    @app_module.app.route("/api/surf/stock/<ticker>/cn")
    def surf_stock_cn(ticker: str):
        """获取 A 股实时数据"""
        try:
            data = surf.fetch_stock_price(ticker, market="cn").data
            return {"status": "ok", "ticker": ticker, "data": data}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500
    
    @app_module.app.route("/api/surf/news")
    def surf_news():
        """搜索新闻"""
        from flask import request
        query = request.args.get("q", "")
        limit = int(request.args.get("limit", 10))
        try:
            articles = surf.fetch_news(query, limit)
            items = []
            for r in articles:
                if r.data and r.data.get("articles"):
                    items.extend(r.data["articles"])
            return {"status": "ok", "query": query, "articles": items, "count": len(items)}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500
    
    @app_module.app.route("/api/surf/search")
    def surf_search():
        """多源综合搜索"""
        from flask import request
        query = request.args.get("q", "")
        ticker = request.args.get("ticker", query)
        try:
            result = surf.search_multi_source(query, ticker)
            return {"status": "ok", "data": result}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500
    
    @app_module.app.route("/api/surf/fetch")
    def surf_fetch():
        """自定义 URL 抓取"""
        from flask import request
        url = request.args.get("url", "")
        if not url:
            return {"status": "error", "error": "url 参数必填"}, 400
        try:
            result = surf.fetch(url)
            return {"status": result.status, "data": result.to_dict()}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500

    @app_module.app.route("/api/kline/<ticker>")
    def kline(ticker: str):
        """K线图数据 (OHLCV) — 供前端 ECharts 蜡烛图渲染。

        支持美股 (AAPL) 与 A 股 (300436 / 600519)：
        - 纯 6 位数字 -> 自动补 .SZ / .SS 后缀走 Yahoo
        - 其他 -> 原样传给 Yahoo
        """
        from flask import request
        import re as _re

        range_days = int(request.args.get("days", 250))
        period = request.args.get("period", "")  # 可选: 1mo/3mo/6mo/1y/2y/5y
        try:
            import yfinance as yf

            yt = ticker.strip().upper()
            if _re.fullmatch(r"\d{6}", yt):
                yt = f"{yt}.SZ" if yt.startswith(("0", "3")) else f"{yt}.SS"

            if period:
                hist = yf.Ticker(yt).history(period=period)
            else:
                hist = yf.Ticker(yt).history(period=f"{range_days}d")
            if hist is None or hist.empty:
                return {"status": "error", "error": f"无数据: {yt}"}, 404

            # 只保留最近 range_days 条，避免 payload 过大
            hist = hist.tail(range_days)
            candles = []
            for date, row in hist.iterrows():
                candles.append({
                    "date": date.strftime("%Y-%m-%d"),
                    "open": round(float(row["Open"]), 2),
                    "high": round(float(row["High"]), 2),
                    "low": round(float(row["Low"]), 2),
                    "close": round(float(row["Close"]), 2),
                    "volume": int(row["Volume"]),
                })
            return {
                "status": "ok",
                "ticker": ticker,
                "yahoo_ticker": yt,
                "currency": "CNY" if yt.endswith((".SZ", ".SS")) else "USD",
                "candles": candles,
                "count": len(candles),
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500
    
    @app_module.app.route("/api/surf/cache/clear", methods=["POST"])
    def surf_cache_clear():
        """清空 Surf 缓存"""
        try:
            surf.clear_cache()
            return {"status": "ok", "message": "Surf 缓存已清空"}
        except Exception as e:
            return {"status": "error", "error": str(e)}, 500


def main():
    args = parse_args()
    banner()
    
    # 检查依赖
    missing = check_dependencies()
    if missing:
        for msg in missing:
            print(f"⚠️  {msg}")
        print("\n请安装缺失的依赖后重试。")
        sys.exit(1)
    
    # 日志
    is_debug = args.debug or not args.prod
    setup_logging(is_debug)
    logger = logging.getLogger(__name__)
    
    # 初始化
    print("🔧 初始化系统...")
    
    init_cache()
    surf = init_surf(args.no_surf, args.surf_cache)
    
    # 注入 Surf 到 Web 应用
    if surf:
        patch_web_app_with_surf(surf)
    
    # 导入 Web 应用
    from web.app import app
    
    # 页面模板中使用 Surf 的标记
    _inject_surf_context(app, surf)
    
    # 打印启动信息
    host = args.host
    port = args.port
    mode = "PRODUCTION" if args.prod else "DEVELOPMENT"
    
    print(f"\n{'='*50}")
    print(f"  🌐 服务器地址: http://{host if host != '127.0.0.1' else 'localhost'}:{port}")
    print(f"  ⚙️  运行模式: {mode}")
    print(f"  🔄 Debug: {is_debug}")
    print(f"  🌊 Surf 工具: {'✅' if surf else '❌'} (缓存 {args.surf_cache}s)")
    print(f"  🚀 Worker: {args.workers}")
    print(f"{'='*50}\n")
    
    # 启动
    if args.prod and not is_debug:
        # 生产模式: 使用 waitress 或 gunicorn
        try:
            from waitress import serve
            logger.info(f"使用 waitress 启动生产服务器 (:{port})")
            serve(app, host=host, port=port, threads=args.workers * 4)
        except ImportError:
            try:
                from gunicorn.app.wsgiapp import WSGIApplication
                logger.info(f"使用 gunicorn 启动生产服务器 (:{port})")
                app.run(host=host, port=port, debug=False, threaded=True)
            except ImportError:
                logger.warning("waitress/gunicorn 未安装，使用 Flask 内置服务器")
                app.run(host=host, port=port, debug=False)
    else:
        # 开发模式
        app.run(host=host, port=port, debug=False, threaded=True)


def _inject_surf_context(app, surf):
    """向 Flask 模板上下文注入 Surf 信息"""
    @app.context_processor
    def inject_surf():
        return {
            "surf_enabled": surf is not None,
            "surf_cache_ttl": getattr(surf, "cache_ttl", 0) if surf else 0,
        }


if __name__ == "__main__":
    main()
