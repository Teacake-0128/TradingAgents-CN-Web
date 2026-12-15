# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Official Sign in with ChatGPT for this local TradingAgents installation.

https://developers.openai.com/siwc/token-sharing-open-source/sign-in
Credentials are separate from API keys and never returned to the browser.
"""

import base64
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import jwt
import requests

ISSUER = "https://auth.openai.com"
API_BASE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
AUTH_DIR = Path(__file__).resolve().parents[2] / ".chatgpt"


class ChatGPTAuthError(RuntimeError):
    """A user-visible message with no token or authorization URL."""

    status_code = 409  # Existing agents must not retry auth/quota failures as free text.


def _request_json(method, url, **kwargs):
    try:
        response = requests.request(method, url, timeout=25, **kwargs)
    except requests.RequestException:
        raise ChatGPTAuthError("无法连接 OpenAI，请检查网络后重试。") from None
    if not response.ok:
        code = ""
        try:
            body = response.json()
            error = body.get("error", "")
            code = error.get("code", "") if isinstance(error, dict) else error
        except (ValueError, AttributeError):
            pass
        # Never echo arbitrary upstream text (it may contain credentials).
        known = {
            "invalid_grant": "登录授权已失效，请重新连接 ChatGPT。",
            "invalid_client": "OpenAI 未接受此应用的登录注册。",
            "subscription_sharing_user_not_eligible": "当前账号或工作区不能授权使用 ChatGPT 套餐。",
            "subscription_sharing_usage_limit_exceeded": "ChatGPT 套餐或此应用的额度已用完，请在 ChatGPT 设置中查看用量。",
        }
        raise ChatGPTAuthError(known.get(code, f"OpenAI 请求失败（HTTP {response.status_code}），请检查账号权限或稍后重试。"))
    try:
        return response.json()
    except ValueError:
        raise ChatGPTAuthError("OpenAI 返回了无法解析的响应。") from None


class ChatGPTSession:
    def __init__(self, directory=None):
        self.directory = Path(directory or AUTH_DIR)
        self._lock = threading.RLock()
        self.pending = None
        self.login_error = None
        self._models = None
        self._model_time = 0

    @contextmanager
    def _storage(self):
        # Serialize rotating refresh tokens across quick/deep clients AND processes.
        import fcntl

        with self._lock:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.directory.chmod(0o700)
            fd = os.open(self.directory / "session.lock", os.O_CREAT | os.O_RDWR, 0o600)
            with os.fdopen(fd, "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def _read(self, name):
        try:
            return json.loads((self.directory / name).read_text())
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):
            raise ChatGPTAuthError("本地 ChatGPT 登录配置无法读取，请重新连接。") from None

    def _write(self, name, value):
        fd, temporary = tempfile.mkstemp(dir=self.directory)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.directory / name)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def status(self):
        with self._storage():
            record = self._read("session.json")
            pending = bool(self.pending and self.pending["expires_at"] > time.time())
            return {"connected": bool(record.get("access_token")),
                    "plan_enabled": PLAN_SCOPE in record.get("scopes", []),
                    "email": record.get("email", ""), "pending": pending,
                    "error": self.login_error}

    def start_login(self, restart=False):
        with self._storage():
            if restart:
                self.pending = None
            if self.pending and self.pending["expires_at"] > time.time():
                return self.pending["url"]
            host = self._read("host.json")
            if not host:
                host = {"ext_agent_host_id": f"urn:uuid:{uuid.uuid4()}"}
                self._write("host.json", host)
            saved = self._read("session.json") or self._read("registration.json")
            verifier = secrets.token_urlsafe(48)
            state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            session = self

            class Callback(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass  # Callback query contains the authorization code.

                def do_GET(self):
                    if urlparse(self.path).path != "/auth/callback":
                        self.send_error(404)
                        return
                    try:
                        session.finish_login(parse_qs(urlparse(self.path).query))
                        message = "ChatGPT 已连接。请返回 TradingAgents 网页选择模型。"
                        status = 200
                    except Exception as exc:
                        message = str(exc) if isinstance(exc, ChatGPTAuthError) else "登录验证失败，请重新连接。"
                        session.login_error = message
                        status = 400
                    body = ("<!doctype html><meta charset=utf-8><title>TradingAgents</title>"
                            "<h2>TradingAgents</h2><p>" + message + "</p>").encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
                    self.end_headers()
                    self.wfile.write(body)

            server = HTTPServer(("127.0.0.1", 0), Callback)
            server.timeout = 1
            redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
            params = {"client_id": saved.get("client_id", "dynamic_agent_client"),
                      "ext_agent_host_id": host["ext_agent_host_id"],
                      "response_type": "code", "redirect_uri": redirect,
                      "scope": SCOPES, "resource": API_BASE, "state": state, "nonce": nonce,
                      "code_challenge_method": "S256",
                      "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()}
            if not saved.get("client_id"):
                params["agent_name_hint"] = "TradingAgents"
            url = ISSUER + "/api/accounts/authorize?" + urlencode(params)
            attempt = {"url": url, "state": state, "nonce": nonce, "verifier": verifier,
                       "redirect_uri": redirect, "client_id": saved.get("client_id"),
                       "subject": saved.get("subject"), "expires_at": time.time() + 600}
            self.pending, self.login_error = attempt, None

            def listen():
                try:
                    while self.pending is attempt and time.time() < attempt["expires_at"]:
                        server.handle_request()
                finally:
                    server.server_close()

            threading.Thread(target=listen, daemon=True).start()
            return url

    def _validate_identity(self, token, client_id, nonce):
        try:
            # Pin issuer and JWKS origin instead of accepting arbitrary discovery URLs.
            keys = _request_json("GET", ISSUER + "/.well-known/jwks.json")
            header = jwt.get_unverified_header(token)
            key = next(k for k in keys["keys"] if k.get("kid") == header.get("kid"))
            claims = jwt.decode(token, jwt.PyJWK.from_dict(key).key, algorithms=["RS256"],
                                audience=client_id, issuer=ISSUER,
                                options={"require": ["exp", "iat", "sub", "aud", "iss", "nonce"]})
            if not secrets.compare_digest(claims["nonce"], nonce):
                raise ValueError
            return claims
        except ChatGPTAuthError:
            raise
        except Exception:
            raise ChatGPTAuthError("OpenAI 登录身份验证失败，请重新连接。") from None

    def finish_login(self, query):
        with self._storage():
            attempt = self.pending
            if not attempt or time.time() > attempt["expires_at"]:
                raise ChatGPTAuthError("登录请求已过期，请重新连接。")
            state = query.get("state", [""])[0]
            if not secrets.compare_digest(state, attempt["state"]):
                raise ChatGPTAuthError("登录回调不匹配，请返回原来的授权窗口。")
            self.pending = None
            if query.get("error"):
                raise ChatGPTAuthError("未完成 ChatGPT 授权，请重新连接并允许套餐使用。")
            client_id = query.get("client_id", [attempt["client_id"]])[0]
            if (not client_id or client_id == "dynamic_agent_client"
                    or (attempt["client_id"] and client_id != attempt["client_id"])):
                raise ChatGPTAuthError("OpenAI 未返回匹配的应用注册信息。")
            code = query.get("code", [""])[0]
            if not code:
                raise ChatGPTAuthError("OpenAI 未返回授权码。")
            # Preserve the issued registration even if the one-time code exchange fails.
            self._write("registration.json", {"client_id": client_id, "subject": attempt["subject"]})
            tokens = _request_json("POST", ISSUER + "/api/accounts/oauth/token", data={
                "grant_type": "authorization_code", "client_id": client_id, "code": code,
                "code_verifier": attempt["verifier"], "redirect_uri": attempt["redirect_uri"],
                "resource": API_BASE})
            identity = self._validate_identity(tokens.get("id_token", ""), client_id, attempt["nonce"])
            if attempt["subject"] and identity["sub"] != attempt["subject"]:
                raise ChatGPTAuthError("返回的 ChatGPT 账号与原注册不一致。")
            scopes = tokens.get("scope", "").split()
            if PLAN_SCOPE not in scopes or not tokens.get("access_token"):
                raise ChatGPTAuthError("尚未授权使用 ChatGPT 套餐，请重新连接并允许套餐使用。")
            record = {**tokens, "client_id": client_id, "subject": identity["sub"],
                      "email": identity.get("email", ""), "scopes": scopes,
                      "expires_at": time.time() + float(tokens.get("expires_in", 3600))}
            self._write("session.json", record)
            self._write("registration.json", {"client_id": client_id, "subject": identity["sub"]})
            self._models = None
            self.login_error = None

    def access_token(self):
        with self._storage():
            record = self._read("session.json")
            if not record.get("access_token") or PLAN_SCOPE not in record.get("scopes", []):
                raise ChatGPTAuthError("请先在模型设置中连接 ChatGPT 并授权使用套餐。")
            if time.time() >= record.get("expires_at", 0) - 60:
                if not record.get("refresh_token"):
                    raise ChatGPTAuthError("ChatGPT 登录已过期，请重新连接。")
                tokens = _request_json("POST", ISSUER + "/api/accounts/oauth/token", data={
                    "grant_type": "refresh_token", "client_id": record["client_id"],
                    "refresh_token": record["refresh_token"], "resource": API_BASE})
                scopes = tokens.get("scope", " ".join(record["scopes"])).split()
                if PLAN_SCOPE not in scopes or not tokens.get("access_token"):
                    raise ChatGPTAuthError("ChatGPT 套餐授权已失效，请重新连接。")
                record.update(tokens)
                record.update(scopes=scopes, expires_at=time.time() + float(tokens.get("expires_in", 3600)))
                self._write("session.json", record)
            return record["access_token"]

    def models(self, force=False):
        with self._lock:
            if not force and self._models is not None and time.time() - self._model_time < 300:
                return self._models
            body = _request_json("GET", API_BASE + "/models", headers={"Authorization": "Bearer " + self.access_token()})
            # This flow has a models array, unlike the API-key catalog's data array.
            models = [{"label": m.get("display_name") or m["slug"], "value": m["slug"]}
                      for m in body.get("models", []) if m.get("visibility") == "list" and m.get("slug")]
            if not models:
                raise ChatGPTAuthError("账号没有返回可用于套餐调用的模型，请检查授权资格。")
            self._models, self._model_time = models, time.time()
            return models

    def disconnect(self):
        with self._storage():
            record = self._read("session.json")
            if record.get("refresh_token"):
                try:
                    response = requests.post(ISSUER + "/api/accounts/oauth/revoke", data={
                        "token": record["refresh_token"], "token_type_hint": "refresh_token",
                        "client_id": record["client_id"]}, timeout=25)
                    response.raise_for_status()
                except requests.RequestException:
                    raise ChatGPTAuthError("无法确认远程撤销，请重试或在 ChatGPT 设置中断开此应用。") from None
            (self.directory / "session.json").unlink(missing_ok=True)
            self.pending, self._models, self.login_error = None, None, None


session = ChatGPTSession()
