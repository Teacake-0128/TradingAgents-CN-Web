# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Local-only ChatGPT connection UI; no credential is sent to JavaScript."""

from urllib.parse import urlparse

from flask import Blueprint, request

from tradingagents.llm_clients.chatgpt_auth import ChatGPTAuthError, session

blueprint = Blueprint("chatgpt", __name__, url_prefix="/api/chatgpt")


@blueprint.before_request
def local_only():
    if request.remote_addr not in {"127.0.0.1", "::1"}:
        return {"error": "ChatGPT 连接仅能在本机操作。"}, 403
    host = urlparse(request.host_url)
    if host.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return {"error": "请通过本机地址打开 TradingAgents。"}, 403
    origin = request.headers.get("Origin")
    if origin and origin != request.host_url.rstrip("/"):
        return {"error": "跨站请求已拒绝。"}, 403
    if request.method == "POST" and request.endpoint != "api_pause" and not request.is_json:
        return {"error": "请使用本机网页操作。"}, 415
    if request.method == "POST" and request.endpoint != "api_pause" and not isinstance(request.get_json(silent=True), dict):
        return {"error": "请求必须为 JSON 对象。"}, 400


@blueprint.after_request
def no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@blueprint.errorhandler(ChatGPTAuthError)
def auth_error(error):
    return {"error": str(error)}, 409


@blueprint.get("/status")
def status():
    return session.status()


@blueprint.post("/login")
def login():
    return {"url": session.start_login(restart=request.get_json(silent=True).get("restart") is True)}


@blueprint.get("/models")
def models():
    return {"models": session.models(force=True)}


@blueprint.post("/verify")
def verify():
    from tradingagents.llm_clients.chatgpt_client import ChatGPTClient

    model = (request.get_json(silent=True) or {}).get("model")
    if not isinstance(model, str) or not model:
        return {"error": "请选择一个账号可用模型。"}, 400
    try:
        llm = ChatGPTClient(model=model, timeout=90).get_llm()
        result = llm.invoke([("human", "Reply with exactly: ChatGPT plan connected.")])
        if not result.content.strip():
            raise ChatGPTAuthError("模型完成响应但未返回文本。")
        return {"verified": True, "model": model, "text": result.content}
    except ChatGPTAuthError:
        raise
    except Exception as exc:
        status_code = getattr(exc, "status_code", None)
        raise ChatGPTAuthError(f"模型连接验证未完成{f'（HTTP {status_code}）' if status_code else ''}，请检查账号资格、额度或网络。") from None


@blueprint.post("/disconnect")
def disconnect():
    session.disconnect()
    return {"disconnected": True}
