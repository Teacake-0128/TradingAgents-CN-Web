# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Exercise OAuth validation, concurrent refresh, and real SDK/LangChain SSE parsing."""

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel

from tradingagents.llm_clients import chatgpt_auth as auth
from tradingagents.llm_clients.chatgpt_auth import ChatGPTAuthError, ChatGPTSession
from tradingagents.llm_clients.chatgpt_client import ChatGPTChatOpenAI, ChatGPTClient


@pytest.fixture
def session(tmp_path):
    value = ChatGPTSession(tmp_path / "auth")
    yield value
    value.pending = None


def save(session, **overrides):
    with session._storage():
        session._write("session.json", {"client_id": "oaiapp_test", "subject": "subject",
                       "access_token": "access-one", "refresh_token": "refresh-one",
                       "scopes": [auth.PLAN_SCOPE], "expires_at": time.time() + 3600, **overrides})


def test_login_pkce_callback_and_protected_storage(session, monkeypatch):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    key["kid"] = "test-key"
    url = session.start_login()
    params = parse_qs(urlparse(url).query)
    pending = dict(session.pending)
    assert params["client_id"] == ["dynamic_agent_client"]
    assert params["scope"] == [auth.SCOPES]
    assert params["redirect_uri"][0].startswith("http://127.0.0.1:")
    claims = {"sub": "subject", "aud": "oaiapp_test", "iss": auth.ISSUER,
              "iat": int(time.time()), "exp": int(time.time()) + 3600,
              "nonce": pending["nonce"], "email": "test@example.com"}
    token = jwt.encode(claims, private, algorithm="RS256", headers={"kid": "test-key"})
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if "jwks" in url:
            return {"keys": [key]}
        assert kwargs["data"]["client_id"] == "oaiapp_test"
        assert kwargs["data"]["code_verifier"] == pending["verifier"]
        assert kwargs["data"]["redirect_uri"] == pending["redirect_uri"]
        return {"access_token": "access-one", "refresh_token": "refresh-one", "id_token": token,
                "scope": auth.SCOPES, "expires_in": 3600}

    monkeypatch.setattr(auth, "_request_json", request)
    with pytest.raises(ChatGPTAuthError, match="不匹配"):
        session.finish_login({"state": ["wrong"], "code": ["code"], "client_id": ["oaiapp_test"]})
    assert calls == []
    session.finish_login({"state": [pending["state"]], "code": ["code"], "client_id": ["oaiapp_test"]})
    assert session.status()["plan_enabled"]
    assert "access_token" not in session.status()
    assert (session.directory / "session.json").stat().st_mode & 0o777 == 0o600
    assert session.directory.stat().st_mode & 0o777 == 0o700
    with pytest.raises(ChatGPTAuthError, match="身份验证失败"):
        session._validate_identity(token, "wrong-audience", pending["nonce"])
    with pytest.raises(ChatGPTAuthError, match="身份验证失败"):
        session._validate_identity(token, "oaiapp_test", "wrong-nonce")


def test_concurrent_token_rotation_is_serialized(session, monkeypatch):
    save(session, expires_at=0)
    calls = []

    def refresh(method, url, **kwargs):
        calls.append(kwargs["data"])
        assert "scope" not in kwargs["data"]
        return {"access_token": "access-two", "refresh_token": "refresh-two", "expires_in": 3600}

    monkeypatch.setattr(auth, "_request_json", refresh)
    # Separate instances represent independent quick/deep clients/process storage readers.
    clients = [ChatGPTSession(session.directory) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda s: s.access_token(), clients)) == ["access-two"] * 8
    assert len(calls) == 1
    assert session._read("session.json")["refresh_token"] == "refresh-two"


def test_declined_scope_does_not_enable_inference(session, monkeypatch):
    session.start_login()
    state = session.pending["state"]
    monkeypatch.setattr(auth, "_request_json", lambda *a, **k: {"id_token": "test", "access_token": "x", "scope": "openid"})
    monkeypatch.setattr(session, "_validate_identity", lambda *a: {"sub": "subject"})
    with pytest.raises(ChatGPTAuthError, match="尚未授权"):
        session.finish_login({"state": [state], "code": ["code"], "client_id": ["oaiapp_test"]})
    assert not session.status()["connected"]


def events(tool=False, terminal="completed"):
    output = ({"type": "function_call", "id": "fc_test", "call_id": "call_test",
               "name": "Decision", "namespace": "tradingagents", "arguments": '{"value":"hold"}', "status": "completed"}
              if tool else {"type": "message", "id": "msg_test", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": "connected", "annotations": []}]})
    response = {"id": "resp_test", "created_at": 1, "object": "response", "status": terminal,
                "model": "test-model", "output": [output], "error": None, "incomplete_details": None,
                "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}}
    stream = [{"type": "response.created", "response": {**response, "status": "in_progress", "output": []}}]
    if tool:
        stream += [{"type": "response.output_item.added", "output_index": 0, "item": {**output, "arguments": ""}},
                   {"type": "response.function_call_arguments.delta", "output_index": 0, "item_id": "fc_test", "delta": output["arguments"]}]
    else:
        stream += [{"type": "response.output_item.added", "output_index": 0, "item": {**output, "content": []}},
                   {"type": "response.output_text.delta", "output_index": 0, "content_index": 0, "item_id": "msg_test", "delta": "connected"}]
    if terminal == "failed":
        response["error"] = {"code": "subscription_sharing_usage_limit_exceeded", "message": "quota"}
    if terminal:
        stream.append({"type": "response." + terminal, "response": response})
    return "".join("data: " + json.dumps({**e, "sequence_number": i}) + "\n\n" for i, e in enumerate(stream))


class Decision(BaseModel):
    value: str


def client(transport):
    return ChatGPTChatOpenAI(model="test-model", api_key=lambda: "oauth-token",
                             base_url=auth.API_BASE, use_responses_api=True, streaming=True,
                             store=False, stream_usage=False, max_retries=0,
                             http_client=httpx.Client(transport=transport),
                             http_async_client=httpx.AsyncClient(transport=transport))


@pytest.mark.parametrize("structured", [False, True])
def test_sdk_stream_text_tools_structured_and_history(structured):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text=events(tool=structured), headers={"content-type": "text/event-stream"})

    llm = client(httpx.MockTransport(handler))
    chain = llm.with_structured_output(Decision) if structured else llm
    result = chain.invoke([SystemMessage("policy"), HumanMessage("hello")])
    assert result.value == "hold" if structured else result.content == "connected"
    payload = json.loads(requests[0].content)
    assert payload["store"] is False and payload["stream"] is True
    assert payload["input"][0]["role"] == "developer"
    assert requests[0].headers["authorization"] == "Bearer oauth-token"
    assert requests[0].url.path == "/v1/responses"
    assert "temperature" not in payload
    if structured:
        assert payload["tool_choice"] == "required"
        assert payload["tools"][0]["type"] == "namespace"
    history = llm._get_request_payload([
        HumanMessage("hello"),
        AIMessage(content="", tool_calls=[{"id": "call_test", "name": "Decision", "args": {"value": "hold"}}]),
        ToolMessage(content="ok", tool_call_id="call_test")])
    assert next(i for i in history["input"] if i["type"] == "function_call")["namespace"] == "tradingagents"
    assert next(i for i in history["input"] if i["type"] == "function_call_output")["call_id"] == "call_test"


def test_async_invoke_uses_same_adapter():
    llm = client(httpx.MockTransport(lambda r: httpx.Response(200, text=events(), headers={"content-type": "text/event-stream"})))
    result = asyncio.run(llm.ainvoke("hello"))
    assert result.content == "connected"


@pytest.mark.parametrize("terminal", ["failed", "incomplete", ""])
def test_stream_failure_never_returns_partial_success(terminal):
    llm = client(httpx.MockTransport(lambda r: httpx.Response(200, text=events(terminal=terminal), headers={"content-type": "text/event-stream"})))
    with pytest.raises(ChatGPTAuthError):
        llm.invoke("hello")


def test_factory_no_key_fallback_or_proxy(monkeypatch):
    from tradingagents.llm_clients import chatgpt_client
    from tradingagents.llm_clients.factory import create_llm_client

    monkeypatch.setattr(chatgpt_client.session, "models", lambda: [{"value": "test-model"}])
    llm = create_llm_client("chatgpt", "test-model").get_llm()
    assert llm.openai_api_base == auth.API_BASE
    assert callable(llm.openai_api_key)
    with pytest.raises(ValueError, match="仅发送到"):
        ChatGPTClient("test-model", "https://example.com/v1").get_llm()
    with pytest.raises(ChatGPTAuthError, match="不在"):
        ChatGPTClient("not-available").get_llm()


def test_routes_block_remote_and_cross_site_and_missing_login(session, monkeypatch):
    from web.app import app
    import web.chatgpt_routes as routes

    monkeypatch.setattr(routes, "session", session)
    with app.test_client() as browser:
        assert browser.post("/api/chatgpt/login", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
        assert browser.get("/api/chatgpt/status", environ_base={"REMOTE_ADDR": "192.0.2.1"}).status_code == 403
        assert browser.get("/api/chatgpt/status", headers={"Host": "evil.example"}).status_code == 403
        assert browser.post("/api/chatgpt/login", data={}).status_code == 415
        assert browser.post("/api/chatgpt/login", data="null", content_type="application/json").status_code == 400
        assert browser.get("/api/chatgpt/status").json["connected"] is False
        assert browser.get("/api/chatgpt/models").status_code == 409


def test_plan_analysis_rejects_rebinding_and_no_auth_before_run_creation(session, monkeypatch, tmp_path):
    from web.app import app
    monkeypatch.setattr(auth, "session", session)
    monkeypatch.setitem(app.config, "RUNS_DATA_DIR", str(tmp_path / "runs"))
    config = {"llm_provider": "chatgpt", "quick_model": "test-model", "deep_model": "test-model"}
    with app.test_client() as browser:
        assert browser.post("/api/analyze", json=config, headers={"Host": "evil.example"}).status_code == 403
        assert browser.post("/api/analyze", json=config).status_code == 409


def test_factory_async_token_provider_and_quota_no_freetext_retry(monkeypatch):
    from unittest.mock import Mock
    from tradingagents.llm_clients import chatgpt_client
    from tradingagents.agents.utils.structured import invoke_structured_or_freetext

    monkeypatch.setattr(chatgpt_client.session, "models", lambda: [{"value": "test-model"}])
    monkeypatch.setattr(chatgpt_client.session, "access_token", lambda: "async-oauth-token")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, text=events(), headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    llm = ChatGPTClient("test-model", http_client=httpx.Client(transport=transport),
                        http_async_client=httpx.AsyncClient(transport=transport)).get_llm()
    assert asyncio.run(llm.ainvoke("hello")).content == "connected"
    assert seen[0].headers["authorization"] == "Bearer async-oauth-token"
    structured, plain = Mock(), Mock()
    structured.invoke.side_effect = ChatGPTAuthError("额度用完")
    with pytest.raises(ChatGPTAuthError):
        invoke_structured_or_freetext(structured, plain, "prompt", str, "test")
    plain.invoke.assert_not_called()
