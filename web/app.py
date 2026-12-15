# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""
TradingAgents Web Console — Flask backend with SSE streaming.
Start: python web/app.py  (from the TradingAgents project root)
"""

import json
import sqlite3
import re
import os
import queue
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

# macOS Python 常缺系统证书 -> HTTPS 请求报 CERTIFICATE_VERIFY_FAILED。
# 用 certifi 兜底，保证 LLM 服务商 / 行情 API 可连。
if not os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass

# Ensure the project root is on sys.path so TradingAgents / cli imports resolve.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from dotenv import load_dotenv
from flask import Flask, Response, render_template, request

# Load .env from project root (robust regardless of CWD).
_env_path = _PROJECT_ROOT / ".env"
if _env_path.exists():
    load_dotenv(_env_path)

from cli.models import AnalystType
from cli.stats_handler import StatsCallbackHandler
from cli.utils import (
    _llm_provider_table,
    get_model_options,
    resolve_backend_url,
    detect_asset_type,
)
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.analyst_execution import (
    AnalystWallTimeTracker,
    build_analyst_execution_plan,
    get_initial_analyst_node,
    get_analyst_statuses,
    sync_analyst_tracker_from_chunk,
)
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.graph.control import RunPaused
from web.run_manager import RunManager, EXECUTION_KEYS

app = Flask(__name__)
from web.chatgpt_routes import blueprint as chatgpt_blueprint
app.register_blueprint(chatgpt_blueprint)


@app.before_request
def protect_workspace():
    from web.chatgpt_routes import local_only
    if request.endpoint != "static":
        return local_only()

_run_managers = {}
_manager_lock = threading.Lock()


def get_run_manager():
    data_dir = app.config.get("RUNS_DATA_DIR", DEFAULT_CONFIG["data_cache_dir"])
    with _manager_lock:
        if data_dir not in _run_managers:
            _run_managers[data_dir] = RunManager(data_dir)
        return _run_managers[data_dir]


@app.route("/api/runs")
def api_runs():
    manager = get_run_manager()
    manager.discover_legacy()
    return {"runs": [manager.public_record(record) for record in manager.store.list()
                     if record['status'] != 'completed'][:50]}


def _issuer(record):
    ticker = record['config'].get('ticker','')
    sections = record.get('report_sections') or {}
    text = sections.get('final_trade_decision') or sections.get('market_report') or ''
    match = re.search(re.escape(ticker) + r'\s*[（(]([一-龥A-Za-z]{2,10})(?=[，,；;）)])', text[:1500])
    return match[1] if match else ''


@app.route("/api/completed-runs")
def api_completed_runs():
    """Completed history is paginated separately from resumable work."""
    page = request.args.get('page', '1')
    size = request.args.get('per_page', '20')
    if len(page) > 9 or len(size) > 3 or not page.isascii() or not page.isdigit() or not size.isascii() or not size.isdigit():
        return {'error': '分页参数无效'}, 400
    page, size = int(page), int(size)
    if page < 1 or not 1 <= size <= 100:
        return {'error': '分页参数无效'}, 400
    records = [r for r in get_run_manager().store.list() if r.get('status') == 'completed']
    start = (page - 1) * size
    runs = [{'run_id': r['run_id'], 'name': _issuer(r), 'ticker': r.get('config', {}).get('ticker', ''),
             'analysis_date': r.get('config', {}).get('analysis_date', ''),
             'completed_at': r.get('updated_at', ''),
             'has_report': any(isinstance(v, str) and v.strip() for v in r.get('report_sections', {}).values())}
            for r in records[start:start + size]]
    return {'runs': runs, 'page': page, 'per_page': size, 'total': len(records),
            'has_more': start + size < len(records)}


@app.route("/api/runs/<run_id>")
def api_run_detail(run_id):
    try:
        record = get_run_manager().store.load(run_id)
    except ValueError:
        record = None
    if record is None:
        return {"error": "任务不存在"}, 404
    return get_run_manager().public_record(record)


@app.route("/api/runs/<run_id>/report")
def api_print_report(run_id):
    """A canonical, secret-free report view for browser PDF export."""
    try:
        record = get_run_manager().store.load(run_id)
    except ValueError:
        record = None
    if record is None:
        return {"error": "任务不存在"}, 404
    sections = {key: value for key, value in record.get('report_sections', {}).items()
                if isinstance(value, str) and value.strip()}
    if not sections:
        return {"error": "报告尚未生成，请稍后重试。"}, 409
    payload = {"runId":run_id,"ticker":record.get('config', {}).get('ticker', ''),
               "date":record.get('config', {}).get('analysis_date', ''),
               "status":record.get('status'),"sections":sections}
    return Response(render_template('report.html', report=payload,
                    generated_at=datetime.now().strftime('%Y-%m-%d %H:%M')),
                    mimetype='text/html',headers={'Cache-Control':'no-store',
                    'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'"})


@app.route("/api/runs/<run_id>", methods=["DELETE"])
def discard_run(run_id):
    if request.headers.get('X-Discard-Run') != run_id:
        return {'error': '请确认要删除的断点。'}, 400
    try:
        get_run_manager().discard(run_id)
    except (ValueError, KeyError):
        return {'error': '任务不存在，请刷新列表。'}, 404
    except RuntimeError as exc:
        return {'error': str(exc)}, 409
    except (OSError, sqlite3.Error):
        return {'error': '断点文件暂不可写，请稍后重试。'}, 503
    return '', 204


@app.route("/api/runs/<run_id>/sections")
def archived_sections(run_id):
    try:
        record = get_run_manager().store.load(run_id)
    except ValueError:
        record = None
    if not record or record.get('status') != 'completed':
        return {'error': '没有找到已完成的报告。'}, 404
    return {'sections': record.get('report_sections', {})}, 200, {'Cache-Control':'no-store'}


@app.route("/api/runs/<run_id>/pause", methods=["POST"])
def api_pause(run_id):
    try:
        record = get_run_manager().pause(run_id)
        return {"run_id": run_id, "status": record['status']}
    except (ValueError, KeyError):
        return {"error": "任务不存在"}, 404
    except RuntimeError as exc:
        return {"error": str(exc)}, 409


@app.route("/api/runs/<run_id>/events")
def api_events(run_id):
    manager = get_run_manager()
    try:
        record = manager.store.load(run_id)
    except ValueError:
        record = None
    if record is None:
        return {"error": "任务不存在"}, 404
    if record['status'] in {'completed', 'paused', 'failed', 'interrupted'} and not manager.events.get(run_id):
        def saved_events():
            config = record['config']
            def event(name, data):
                return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            yield event('run', {'run_id':run_id, 'status':record['status']})
            agents = [
                {'agent':name, 'team':team, 'status':restored_agent_status(record, name)}
                for team, names in AGENT_TEAMS.items() for name in names
                if team != 'Analyst Team' or name in [
                    ANALYST_AGENT_NAMES[key] for key in config.get('analysts', [])
                ]
            ]
            yield event('init', {'ticker':config['ticker'], 'date':config['analysis_date'], 'agents':agents})
            for section, content in record.get('report_sections', {}).items():
                if content:
                    yield event('report_section', {'section':section, 'content':content})
            if record['status'] == 'completed':
                yield event('complete', {'performance':record.get('performance', {})})
            elif record['status'] == 'failed':
                yield event('error', {'run_id':run_id, 'message':record.get('error') or '任务失败，可继续分析。', 'resumable':True})
            else:
                yield event(record['status'], {'run_id':run_id, 'message':'已恢复保存的报告，可继续分析。'})
            yield event('done', {})
        return Response(saved_events(), mimetype="text/event-stream", headers={"Cache-Control":"no-cache"})
    if record['status'] in {'running', 'pausing'} and run_id not in manager.workers:
        return {"error": "任务由另一服务进程运行，请连接原服务。"}, 409
    try:
        after = max(0, int(request.args.get("after", request.headers.get("Last-Event-ID", 0))))
    except ValueError:
        return {"error": "无效的事件序号"}, 400
    return Response(manager.stream(run_id, after), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

import logging

logger = logging.getLogger(__name__)

# ── Static data ──────────────────────────────────────────────────────────────

ANALYST_ORDER = ["market", "social", "news", "fundamentals"]
ENHANCED_ANALYST_ORDER = ["compliance", "modeler", "valuation", "competitive", "catalyst"]
ANALYST_AGENT_NAMES = {
    "market": "Market Analyst",
    "social": "Sentiment Analyst",
    "news": "News Analyst",
    "fundamentals": "Fundamentals Analyst",
    "compliance": "Compliance Analyst",
    "modeler": "Financial Modeler",
    "valuation": "Valuation Analyst",
    "competitive": "Competitive Analyst",
    "catalyst": "Catalyst Analyst",
}
ANALYST_REPORT_MAP = {
    "market": "market_report",
    "social": "sentiment_report",
    "news": "news_report",
    "fundamentals": "fundamentals_report",
    "compliance": "compliance_report",
    "modeler": "modeler_report",
    "valuation": "valuation_report",
    "competitive": "competitive_report",
    "catalyst": "catalyst_report",
}
ENHANCED_ANALYST_NAMES_ZH = {
    "compliance": "合规核查",
    "modeler": "财务建模",
    "valuation": "估值分析",
    "competitive": "竞争格局",
    "catalyst": "催化剂追踪",
}

FIXED_AGENTS = {
    "Research Team": ["Bull Researcher", "Bear Researcher", "Research Manager"],
    "Trading Team": ["Trader"],
    "Risk Management": [
        "Aggressive Analyst",
        "Neutral Analyst",
        "Conservative Analyst",
    ],
    "Portfolio Management": ["Portfolio Manager"],
}

AGENT_TEAMS = {
    "Analyst Team": [
        "Market Analyst",
        "Sentiment Analyst",
        "News Analyst",
        "Fundamentals Analyst",
        # Enhanced deep-research analysts (opt-in via UI checkbox)
        "Compliance Analyst",
        "Financial Modeler",
        "Valuation Analyst",
        "Competitive Analyst",
        "Catalyst Analyst",
    ],
    "Research Team": ["Bull Researcher", "Bear Researcher", "Research Manager"],
    "Trading Team": ["Trader"],
    "Risk Management": [
        "Aggressive Analyst",
        "Neutral Analyst",
        "Conservative Analyst",
    ],
    "Portfolio Management": ["Portfolio Manager"],
}

LANGUAGES = [
    ("English (default)", "English"),
    ("Chinese (中文)", "Chinese"),
    ("Japanese (日本語)", "Japanese"),
    ("Korean (한국어)", "Korean"),
    ("Hindi (हिन्दी)", "Hindi"),
    ("Spanish (Español)", "Spanish"),
    ("Portuguese (Português)", "Portuguese"),
    ("French (Français)", "French"),
    ("German (Deutsch)", "German"),
    ("Arabic (العربية)", "Arabic"),
    ("Russian (Русский)", "Russian"),
]

DEPTH_OPTIONS = [
    ("Shallow — Quick research, few debate rounds", 1),
    ("Medium — Moderate debate and strategy rounds", 3),
    ("Deep — Comprehensive, in-depth debate", 5),
]

# ── Routes ───────────────────────────────────────────────────────────────────


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/kline/<ticker>")
def api_kline(ticker):
    """Daily OHLCV used by the chart, capped and filtered to the chosen date."""
    import math
    import pandas as pd
    from datetime import timedelta
    from tradingagents.dataflows.symbol_utils import detect_a_share_market, is_yahoo_safe, normalize_symbol
    from tradingagents.dataflows.config import config_scope
    from tradingagents.utils.request_cache import request_cache_scope
    try:
        days=int(request.args.get("days",250))
        if not 1<=days<=1250:raise ValueError("days 必须在 1 到 1250 之间")
        end=request.args.get("end_date") or datetime.now().strftime("%Y-%m-%d")
        end_dt=datetime.strptime(end,"%Y-%m-%d")
        if end_dt.date()>datetime.now().date():raise ValueError("日期不能在未来")
        if not is_yahoo_safe(ticker):raise ValueError("无效的股票代码")
    except ValueError as exc:
        return {"status":"error","error":str(exc)},400
    try:
        start=(end_dt-timedelta(days=int(days*1.65)+30)).strftime("%Y-%m-%d")
        with config_scope(DEFAULT_CONFIG), request_cache_scope():
            if detect_a_share_market(ticker):
                from tradingagents.dataflows.a_share_vendor import load_a_share_ohlcv
                frame=load_a_share_ohlcv(ticker,start,end)
                source=frame.attrs.get("source");currency="CNY";adjustment="none"
            else:
                from tradingagents.dataflows.y_finance import get_YFin_data_online
                from io import StringIO
                raw=get_YFin_data_online(ticker,start,end)
                frame=pd.read_csv(StringIO(raw),comment="#")
                source="Yahoo Finance";currency="";adjustment="auto"
        candles=[]
        for _,row in frame.tail(days).iterrows():
            date=pd.Timestamp(row["Date"])
            if date.tzinfo is not None:date=date.tz_localize(None)
            if date.date()>end_dt.date():continue
            values={key:float(row[column]) for key,column in [('open','Open'),('close','Close'),('high','High'),('low','Low'),('volume','Volume')]}
            if not all(math.isfinite(value) for value in values.values()):continue
            candles.append({"date":date.strftime("%Y-%m-%d"),**values})
        if not candles:return {"status":"error","error":"请求区间无有效行情数据","ticker":ticker,"candles":[]},503
        return {"status":"ok","ticker":ticker,"currency":currency,"source":source,"adjustment":adjustment,"volume_unit":"shares","as_of":end,"candles":candles}
    except Exception as exc:
        app.logger.warning("Chart data failed for %s: %s",ticker,type(exc).__name__)
        return {"status":"error","error":"行情源暂不可用，请稍后重试","ticker":ticker,"candles":[]},503


@app.route("/api/providers")
def api_providers():
    """Return all providers with their quick/deep model options."""
    providers = []
    for display, key, url in _llm_provider_table():
        try:
            quick_models = [
                {"label": label, "value": value}
                for label, value in get_model_options(key, "quick")
            ]
        except KeyError:
            quick_models = [{"label": "Custom model ID", "value": "custom"}]
        try:
            deep_models = [
                {"label": label, "value": value}
                for label, value in get_model_options(key, "deep")
            ]
        except KeyError:
            deep_models = [{"label": "Custom model ID", "value": "custom"}]

        entry = {
            "display": display,
            "key": key,
            "url": url,
            "models": {"quick": quick_models, "deep": deep_models},
        }
        if key == "chatgpt":
            entry["defaults"] = {"quick": DEFAULT_CONFIG["quick_think_llm"],
                                 "deep": DEFAULT_CONFIG["deep_think_llm"]}
        providers.append(entry)
    return {"providers": providers, "default_provider": "chatgpt",
            "languages": [{"label": l, "value": v} for l, v in LANGUAGES]}


def restored_agent_status(record, name):
    if record['status'] == 'completed':
        return 'completed'
    saved = record.get('agent_status', {}).get(name)
    if saved == 'in_progress':
        return 'error' if record['status'] == 'failed' else 'paused'
    if saved in {'pending', 'completed', 'error'}:
        return saved
    sections = record.get('report_sections', {})
    explicit = {ANALYST_AGENT_NAMES[key]: section for key, section in ANALYST_REPORT_MAP.items()}
    explicit['Trader'] = 'trader_investment_plan'
    return 'completed' if sections.get(explicit.get(name)) else 'pending'


def validate_analysis_config(config):
    if not isinstance(config, dict):
        raise ValueError('配置必须是 JSON 对象')
    for key in ('ticker', 'analysis_date', 'llm_provider', 'backend_url', 'quick_model', 'deep_model', 'output_language', 'resume_run_id'):
        if key in config and (not isinstance(config[key], str) or not config[key].strip()):
            raise ValueError(f'{key} 必须是非空字符串')
    if 'analysis_date' in config:
        try:
            date = datetime.strptime(config['analysis_date'], '%Y-%m-%d')
            if date.strftime('%Y-%m-%d') != config['analysis_date'] or date.date() > datetime.now().date():
                raise ValueError
        except ValueError:
            raise ValueError('分析日期必须为 YYYY-MM-DD，且不能晚于今天') from None
    if 'analysts' in config:
        analysts = config['analysts']
        if not isinstance(analysts, list) or not analysts or any(not isinstance(a, str) or a not in ANALYST_AGENT_NAMES for a in analysts):
            raise ValueError('分析视角必须是非空的合法选项数组')
    for key, maximum in (('research_depth', 5), ('analyst_workers', 4)):
        if key in config and (type(config[key]) is not int or not 1 <= config[key] <= maximum):
            raise ValueError(f'{key} 必须为 1～{maximum} 的整数')
    for key in ('checkpoint_enabled', 'parallel_analysts'):
        if key in config and type(config[key]) is not bool:
            raise ValueError(f'{key} 必须为 JSON 布尔值')


@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    """Accept config JSON and stream analysis progress via SSE."""
    config = request.get_json(silent=True)
    try:
        validate_analysis_config(config)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    manager = get_run_manager()
    resume_id = config.get("resume_run_id")
    record = None
    if resume_id:
        try:
            record = manager.store.load(resume_id)
        except ValueError:
            record = None
        if record is None:
            return {"error": "找不到保存的任务"}, 404
        if record['status'] == 'completed':
            return {"error": "任务已经完成，请开始新分析"}, 409
        if record.get("legacy"):
            config = {**config, **record['config'], "checkpoint_enabled": True}
        else:
            config = dict(record['config'])


    try:
        validate_analysis_config(config)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    ticker = config.get("ticker", "SPY").strip().upper()
    analysis_date = config.get("analysis_date", datetime.now().strftime("%Y-%m-%d"))
    asset_type = detect_asset_type(ticker).value
    selected_analyst_keys = list(dict.fromkeys(config.get("analysts", ["market", "social", "news", "fundamentals"])))
    llm_provider = config.get("llm_provider", "deepseek").lower()
    if llm_provider == "chatgpt":
        from tradingagents.llm_clients.chatgpt_auth import session, ChatGPTAuthError
        from web.chatgpt_routes import local_only
        rejected = local_only()
        if rejected:
            return rejected
        try:
            available = {m['value'] for m in session.models()}
            if any(config.get(key) not in available for key in ("quick_model", "deep_model")):
                return {"error": "请选择当前 ChatGPT 账号可用的快速与深度模型。"}, 400
        except ChatGPTAuthError as exc:
            return {"error": str(exc)}, 409
    # Never let a browser redirect a server-side key to an arbitrary URL.
    backend_url = resolve_backend_url(llm_provider)
    if llm_provider == "openai_compatible":
        backend_url = os.environ.get("TRADINGAGENTS_LLM_BACKEND_URL")
        if not backend_url:
            return {"error": "请在 .env 配置兼容服务地址。"}, 400
    quick_model = config.get("quick_model", DEFAULT_CONFIG["quick_think_llm"])
    deep_model = config.get("deep_model", DEFAULT_CONFIG["deep_think_llm"])
    research_depth = config.get("research_depth", 1)
    output_language = config.get("output_language", "Chinese")

    from copy import deepcopy
    run_config = deepcopy(DEFAULT_CONFIG)
    run_config["llm_provider"] = llm_provider
    run_config["backend_url"] = backend_url
    run_config["quick_think_llm"] = quick_model
    run_config["deep_think_llm"] = deep_model
    run_config["max_debate_rounds"] = research_depth
    run_config["max_risk_discuss_rounds"] = research_depth
    run_config["output_language"] = output_language
    run_config["parallel_analysts"] = config.get("parallel_analysts", run_config.get("parallel_analysts", True))
    run_config["analyst_workers"] = config.get("analyst_workers", run_config.get("analyst_workers", 2))
    if (isinstance(run_config["analyst_workers"], bool)
            or not isinstance(run_config["analyst_workers"], int)
            or not 1 <= run_config["analyst_workers"] <= 4):
        return {"error": "并发数必须为 1～4"}, 400
    # Checkpoint/resume: ON by default so a crash mid-run can be resumed
    # without burning the tokens already spent. The UI checkbox can disable it.
    run_config["checkpoint_enabled"] = config.get("checkpoint_enabled", True)
    # DEFAULT_CONFIG's auto policy selects A-share sources by ticker.
    # Explicit caller/source choices saved with a task retain their precedence.

    if record and record.get("execution_config"):
        run_config.update({key: value for key, value in record["execution_config"].items()
                           if key in EXECUTION_KEYS})

    public_config = {
        "ticker": ticker, "analysis_date": analysis_date, "analysts": selected_analyst_keys,
        "llm_provider": llm_provider, "quick_model": quick_model, "deep_model": deep_model,
        "research_depth": research_depth, "output_language": output_language,
        "checkpoint_enabled": run_config["checkpoint_enabled"],
        "parallel_analysts": run_config.get("parallel_analysts", True),
        "analyst_workers": run_config.get("analyst_workers", 2),
    }
    if record is None:
        record = manager.create(public_config)
    run_id = record['run_id']
    def prepare_run():
        manager.store.update(run_id, config=public_config, execution_config={key: run_config.get(key) for key in EXECUTION_KEYS})
    # Restore the original execution choices even after changing form settings.
    run_config["parallel_analysts"] = public_config["parallel_analysts"]
    run_config["analyst_workers"] = public_config["analyst_workers"]
    if app.config.get("RUNS_DATA_DIR"):
        run_config["data_cache_dir"] = app.config["RUNS_DATA_DIR"]


    def sse_event(name: str, data: dict):
        """Put a JSON-encoded SSE event onto the queue."""
        manager.emit(run_id, name, data)

    def emit_done():
        manager.emit(run_id, "done", {})

    def run_analysis_thread(stop_event):
        graph = None
        report_sections = {}
        agent_status = {}
        try:
            stats_handler = StatsCallbackHandler()
            analyst_execution_plan = build_analyst_execution_plan(selected_analyst_keys)
            analyst_wall_time_tracker = AnalystWallTimeTracker(analyst_execution_plan)

            graph = TradingAgentsGraph(
                selected_analyst_keys,
                config=run_config,
                debug=True,
                callbacks=[stats_handler],
            )

            graph.stop_event = stop_event

            # Build initial agent_status for the frontend
            agent_status = {}
            for key in selected_analyst_keys:
                if key in ANALYST_AGENT_NAMES:
                    agent_status[ANALYST_AGENT_NAMES[key]] = "pending"
            for team_agents in FIXED_AGENTS.values():
                for agent in team_agents:
                    agent_status[agent] = "pending"

            # Track report sections
            report_sections = {}
            for section, (analyst_key, _) in {
                "market_report": ("market", "Market Analyst"),
                "sentiment_report": ("social", "Sentiment Analyst"),
                "news_report": ("news", "News Analyst"),
                "fundamentals_report": ("fundamentals", "Fundamentals Analyst"),
                "investment_plan": (None, "Research Manager"),
                "trader_investment_plan": (None, "Trader"),
                "final_trade_decision": (None, "Portfolio Manager"),
            }.items():
                if analyst_key is None or analyst_key in selected_analyst_keys:
                    report_sections[section] = None

            # Emit initial agent statuses
            sse_event("init", {
                "ticker": ticker,
                "date": analysis_date,
                "agents": [
                    {"agent": a, "team": t, "status": s}
                    for t, agents in AGENT_TEAMS.items()
                    for a in agents
                    if a in agent_status
                    for s in [agent_status[a]]
                ],
            })

            # Mark first analyst as in_progress
            first_analyst = get_initial_analyst_node(analyst_execution_plan)
            if first_analyst:
                agent_status[first_analyst] = "in_progress"
                sse_event("agent_status", {"agent": first_analyst, "status": "in_progress"})
            initial_statuses = get_analyst_statuses(
                analyst_execution_plan, {}, run_config.get("parallel_analysts", False),
                run_config.get("analyst_workers", 2),
            )
            for key, status in initial_statuses.items():
                if status == "in_progress":
                    name = ANALYST_AGENT_NAMES[key]
                    agent_status[name] = status
                    sse_event("agent_status", {"agent": name, "status": status})
                    analyst_wall_time_tracker.mark_started(key)

            saved = None
            # ── Resume pre-fill ─────────────────────────────────────────────
            # When resuming from a checkpoint, the stream only emits chunks for
            # nodes AFTER the saved point — earlier analyst reports never
            # re-arrive, so the UI would leave those agents stuck on "pending".
            # Read the saved state and pre-fill completed reports/statuses now.
            if run_config.get("checkpoint_enabled"):
                try:
                    from tradingagents.graph.checkpointer import (
                        load_checkpoint_state,
                        thread_id,
                    )

                    sig = graph._run_signature(asset_type)
                    saved = load_checkpoint_state(
                        run_config["data_cache_dir"], ticker, analysis_date, sig
                    )
                    if saved:
                        for key in ANALYST_ORDER + ENHANCED_ANALYST_ORDER:
                            if key not in selected_analyst_keys:
                                continue
                            agent_name = ANALYST_AGENT_NAMES[key]
                            report_key = ANALYST_REPORT_MAP[key]
                            content = saved.get(report_key)
                            if content:
                                report_sections[report_key] = content
                                sse_event("report_section", {
                                    "section": report_key,
                                    "content": content[:8192],
                                })
                                if agent_status.get(agent_name) != "completed":
                                    agent_status[agent_name] = "completed"
                                    sse_event("agent_status", {
                                        "agent": agent_name, "status": "completed",
                                    })
                        # Research / trading / risk reports saved mid-run too.
                        for key in ("investment_plan", "trader_investment_plan",
                                    "final_trade_decision"):
                            content = saved.get(key)
                            if content:
                                report_sections[key] = content
                                sse_event("report_section", {
                                    "section": key,
                                    "content": content[:8192],
                                })
                except Exception as exc:
                    logger.warning("Resume pre-fill skipped: %s", exc)

            start_time = time.time()
            processed_ids = set()

            recovered = saved or {}
            if record.get("legacy") and not recovered:
                from tradingagents.graph.checkpointer import load_checkpoint_by_thread
                recovered = load_checkpoint_by_thread(
                    run_config["data_cache_dir"], record["source_ticker"],
                    record["source_thread_id"],
                ) or {}
            # Use saved identity/context first: reconnecting should not fetch it again.
            instrument_context = recovered.get("instrument_context") or graph.resolve_instrument_context(ticker, asset_type)
            try:
                past_context = recovered.get("past_context") or graph.memory_log.get_past_context(ticker, as_of=analysis_date)
            except Exception:
                past_context = ""
            init_state = graph.propagator.create_initial_state(
                ticker, analysis_date, asset_type=asset_type,
                past_context=past_context, instrument_context=instrument_context,
            )
            if recovered:
                for key in list(init_state) + list(ANALYST_REPORT_MAP.values()) + [
                    "investment_plan", "trader_investment_plan", "final_trade_decision",
                ]:
                    if key in recovered:
                        init_state[key] = recovered[key]
            # Compiles the checkpointer into the graph when enabled and injects
            # the deterministic thread_id, so a crashed run resumes from the
            # last saved node instead of burning the tokens already spent.
            stream_args = graph.prepare_stream(
                ticker, analysis_date,
                asset_type=asset_type,
                callbacks=[stats_handler],
            )

            if run_config.get("checkpoint_enabled"):
                from tradingagents.graph.checkpointer import thread_id
                manager.store.update(run_id, checkpoint_thread_id=thread_id(
                    ticker, analysis_date, graph._run_signature(asset_type),
                ))
            final_state = {}
            for chunk in graph.stream(init_state, **stream_args):
                final_state = chunk
                # Process messages
                for message in chunk.get("messages", []):
                    msg_id = getattr(message, "id", None)
                    if msg_id is not None:
                        if msg_id in processed_ids:
                            continue
                        processed_ids.add(msg_id)

                    content = _extract_content(message)
                    msg_type = _classify_msg_type(message)
                    if content and content.strip():
                        sse_event("message", {
                            "type": msg_type,
                            "content": content[:2000],
                            "timestamp": datetime.now().strftime("%H:%M:%S"),
                        })

                    # Tool calls
                    if hasattr(message, "tool_calls") and message.tool_calls:
                        for tc in message.tool_calls:
                            name = tc["name"] if isinstance(tc, dict) else tc.name
                            args = tc["args"] if isinstance(tc, dict) else tc.args
                            sse_event("tool_call", {
                                "name": name,
                                "args": _fmt_args(args),
                                "timestamp": datetime.now().strftime("%H:%M:%S"),
                            })

                # --- Analyst status updates ---
                statuses = get_analyst_statuses(
                    analyst_execution_plan, chunk,
                    run_config.get("parallel_analysts", False),
                    run_config.get("analyst_workers", 2),
                )
                found_active = any(s == "in_progress" for s in statuses.values())
                for analyst_key in ANALYST_ORDER + ENHANCED_ANALYST_ORDER:
                    if analyst_key not in selected_analyst_keys:
                        continue
                    agent_name = ANALYST_AGENT_NAMES[analyst_key]
                    report_key = ANALYST_REPORT_MAP[analyst_key]

                    if chunk.get(report_key):
                        report_sections[report_key] = chunk[report_key]
                        sse_event("report_section", {
                            "section": report_key,
                            "content": chunk[report_key][:8192],
                        })

                    has_report = bool(report_sections.get(report_key))
                    new_status = "completed" if has_report else statuses[analyst_key]
                    if agent_status.get(agent_name) != new_status:
                        agent_status[agent_name] = new_status
                        sse_event("agent_status", {"agent": agent_name, "status": new_status})

                # Transition to Bull Researcher when all analysts done
                if not found_active and selected_analyst_keys and agent_status.get("Bull Researcher") == "pending":
                    agent_status["Bull Researcher"] = "in_progress"
                    sse_event("agent_status", {"agent": "Bull Researcher", "status": "in_progress"})

                sync_analyst_tracker_from_chunk(analyst_wall_time_tracker, chunk)

                # --- Research Team ---
                debate = chunk.get("investment_debate_state")
                if debate:
                    bull = debate.get("bull_history", "").strip()
                    bear = debate.get("bear_history", "").strip()
                    judge = debate.get("judge_decision", "").strip()

                    if bull or bear:
                        for a in ["Bull Researcher", "Bear Researcher", "Research Manager"]:
                            if agent_status.get(a) == "pending":
                                agent_status[a] = "in_progress"
                                sse_event("agent_status", {"agent": a, "status": "in_progress"})

                    if bull:
                        report_sections["investment_plan"] = f"### Bull Researcher\n{bull}"
                        sse_event("report_section", {"section": "investment_plan", "content": f"### Bull Researcher\n{bull[:8192]}"})
                    if bear:
                        report_sections["investment_plan"] = f"### Bear Researcher\n{bear}"
                        sse_event("report_section", {"section": "investment_plan", "content": f"### Bear Researcher\n{bear[:8192]}"})
                    if judge:
                        report_sections["investment_plan"] = f"### Research Manager Decision\n{judge}"
                        sse_event("report_section", {"section": "investment_plan", "content": f"### Research Manager Decision\n{judge[:8192]}"})
                        for a in ["Bull Researcher", "Bear Researcher", "Research Manager"]:
                            agent_status[a] = "completed"
                            sse_event("agent_status", {"agent": a, "status": "completed"})
                        if agent_status.get("Trader") == "pending":
                            agent_status["Trader"] = "in_progress"
                            sse_event("agent_status", {"agent": "Trader", "status": "in_progress"})

                # --- Trading Team ---
                if chunk.get("trader_investment_plan"):
                    report_sections["trader_investment_plan"] = chunk["trader_investment_plan"]
                    sse_event("report_section", {"section": "trader_investment_plan", "content": chunk["trader_investment_plan"][:8192]})
                    if agent_status.get("Trader") != "completed":
                        agent_status["Trader"] = "completed"
                        sse_event("agent_status", {"agent": "Trader", "status": "completed"})
                        if agent_status.get("Aggressive Analyst") == "pending":
                            agent_status["Aggressive Analyst"] = "in_progress"
                            sse_event("agent_status", {"agent": "Aggressive Analyst", "status": "in_progress"})

                # --- Risk Management ---
                risk = chunk.get("risk_debate_state")
                if risk:
                    agg = risk.get("aggressive_history", "").strip()
                    con = risk.get("conservative_history", "").strip()
                    neu = risk.get("neutral_history", "").strip()
                    rjudge = risk.get("judge_decision", "").strip()

                    for hist, agent_name in [
                        (agg, "Aggressive Analyst"),
                        (con, "Conservative Analyst"),
                        (neu, "Neutral Analyst"),
                    ]:
                        if hist and agent_status.get(agent_name) not in ("completed",):
                            agent_status[agent_name] = "in_progress"
                            sse_event("agent_status", {"agent": agent_name, "status": "in_progress"})
                            report_sections["final_trade_decision"] = (
                                report_sections.get("final_trade_decision") or ""
                            ) + f"### {agent_name}\n{hist[:8192]}\n\n"
                            sse_event("report_section", {
                                "section": "final_trade_decision",
                                "content": f"### {agent_name}\n{hist[:8192]}",
                            })

                    if rjudge and agent_status.get("Portfolio Manager") != "completed":
                        agent_status["Portfolio Manager"] = "in_progress"
                        sse_event("agent_status", {"agent": "Portfolio Manager", "status": "in_progress"})
                        report_sections["final_trade_decision"] = (
                            report_sections.get("final_trade_decision") or ""
                        ) + f"### Portfolio Manager Decision\n{rjudge[:8192]}\n\n"
                        sse_event("report_section", {
                            "section": "final_trade_decision",
                            "content": f"### Portfolio Manager Decision\n{rjudge[:8192]}",
                        })
                        for a in ["Aggressive Analyst", "Conservative Analyst", "Neutral Analyst", "Portfolio Manager"]:
                            agent_status[a] = "completed"
                            sse_event("agent_status", {"agent": a, "status": "completed"})

                # Keep complete text available to canonical stage exports; never use SSE slices.
                manager.store.update(run_id, report_sections=dict(report_sections))
                # --- Stats ---
                stats = stats_handler.get_stats()
                elapsed = int(time.time() - start_time)
                reports_done = sum(1 for v in report_sections.values() if v is not None)
                sse_event("stats", {
                    "llm_calls": stats["llm_calls"],
                    "tool_calls": stats["tool_calls"],
                    "tokens_in": stats["tokens_in"],
                    "tokens_out": stats["tokens_out"],
                    "reports_done": reports_done,
                    "reports_total": len(report_sections),
                    "elapsed": elapsed,
                })

            final_decision = final_state.get("final_trade_decision") or report_sections.get("final_trade_decision") or ""
            if final_decision:
                report_sections["final_trade_decision"] = final_decision
            # Send full canonical reports at completion. Interim updates may be
            # abbreviated; the downloadable report must include every paragraph.
            for section in list(ANALYST_REPORT_MAP.values()) + [
                "investment_plan", "trader_investment_plan", "final_trade_decision",
            ]:
                if final_state.get(section):
                    report_sections[section] = final_state[section]
                    sse_event("report_section", {"section": section, "content": final_state[section]})
            completed_stats = stats_handler.get_stats()
            sse_event("stats", {**completed_stats,
                "reports_done": sum(bool(value) for value in report_sections.values()),
                "reports_total": len(report_sections), "elapsed": int(time.time() - start_time),
            })
            performance = graph.metrics.snapshot() if hasattr(graph, "metrics") else {}
            manager.store.update(run_id, status="completed", performance=performance, report_sections=report_sections,
                                 completed_reports=[key for key, value in report_sections.items() if value], agent_status=agent_status)
            # --- Complete ---
            for agent in agent_status:
                agent_status[agent] = "completed"
                sse_event("agent_status", {"agent": agent, "status": "completed"})

            sse_event("complete", {
                "ticker": ticker,
                "date": analysis_date,
                "summary": f"Analysis complete — {len(report_sections)} reports generated in {int(time.time() - start_time)}s",
                "wall_time_summary": analyst_wall_time_tracker.format_summary(),
                "performance": performance,
            })

            # Store this run's decision in the memory log so a future run can
            # reflect on how it played out (mirrors propagate()).
            try:
                final_decision = report_sections.get("final_trade_decision") or ""
                if final_decision:
                    graph.memory_log.store_decision(
                        ticker=ticker,
                        trade_date=analysis_date,
                        final_trade_decision=final_decision,
                    )
            except Exception as exc:
                logger.warning("Decision memory store skipped: %s", exc)

            # Clear the checkpoint on successful completion so a later fresh
            # run for the same ticker+date doesn't accidentally resume the
            # finished state (the graph's own cleanup lives in propagate(),
            # which the web console bypasses).
            if run_config.get("checkpoint_enabled"):
                try:
                    from tradingagents.graph.checkpointer import clear_checkpoint

                    clear_checkpoint(
                        run_config["data_cache_dir"], ticker, analysis_date,
                        graph._run_signature(asset_type),
                    )
                except Exception as exc:
                    logger.warning("Checkpoint cleanup skipped: %s", exc)

        except RunPaused:
            manager.store.update(run_id, status="paused", performance=graph.metrics.snapshot() if graph and hasattr(graph, "metrics") else {}, report_sections=report_sections,
                                 completed_reports=[key for key, value in report_sections.items() if value], agent_status=agent_status)
            sse_event("paused", {"run_id": run_id, "message": "已暂停并保存进度，可以继续。"})
        except Exception as exc:
            manager.store.update(run_id, status="failed", error=str(exc), performance=graph.metrics.snapshot() if graph and hasattr(graph, "metrics") else {}, report_sections=report_sections,
                                 completed_reports=[key for key, value in report_sections.items() if value], agent_status=agent_status)
            sse_event("error", {"message": str(exc), "run_id": run_id, "resumable": True})
        finally:
            # Release the checkpointer connection (safe no-op when disabled).
            try:
                graph.close_stream()
            except Exception:
                pass
            emit_done()
            if graph is not None and manager.store.load(run_id)["status"] == "completed":
                graph.schedule_reflection(ticker)

    try:
        manager.start(run_id, run_analysis_thread, prepare=prepare_run)
    except RuntimeError as exc:
        return {"error": str(exc)}, 409

    return Response(
        manager.stream(run_id),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Run-ID": run_id,
            # Note: "Connection: keep-alive" is deliberately NOT set here —
            # it is a hop-by-hop header and strict WSGI servers (waitress)
            # reject it with a 500 (PEP 3333). The server manages keep-alive.
        },
    )


# ── Helpers ──────────────────────────────────────────────────────────────────


def _extract_content(message) -> str | None:
    """Extract text content from a LangChain message."""
    content = getattr(message, "content", None)
    if content is None or content == "":
        return None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        result = " ".join(p.strip() for p in parts if p.strip())
        return result or None
    return str(content).strip() or None


def _classify_msg_type(message) -> str:
    """Classify a LangChain message as User, Agent, Data, or Control."""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    if isinstance(message, HumanMessage):
        content = _extract_content(message)
        return "Control" if (content and content.strip() == "Continue") else "User"
    if isinstance(message, ToolMessage):
        return "Data"
    if isinstance(message, AIMessage):
        return "Agent"
    return "System"


def _fmt_args(args) -> str:
    """Format tool arguments for compact display."""
    s = str(args)
    return s[:120] + "..." if len(s) > 120 else s


# ── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import signal
    signal.signal(signal.SIGINT, lambda *_: print("\n👋 Shutting down...") or exit(0))
    print("🚀 TradingAgents Web Console starting...")
    print("   Open http://localhost:8787 in your browser")
    app.run(host="127.0.0.1", port=8787, debug=False, threaded=True)
