# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""LangChain adapter for official ChatGPT plan usage, with no API-key fallback."""

import asyncio

from langchain_openai.chat_models.base import _convert_responses_chunk_to_generation_chunk

from .base_client import BaseLLMClient, normalize_content
from .chatgpt_auth import API_BASE, ChatGPTAuthError, session
from .openai_client import NormalizedChatOpenAI

_UNSUPPORTED = {
    "background", "conversation", "max_output_tokens", "max_tool_calls", "metadata",
    "moderation", "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier",
    "temperature", "top_logprobs", "top_p", "truncation", "user", "previous_response_id",
}


def _check_event(event):
    if event.type in {"response.failed", "response.incomplete", "error"}:
        error = getattr(getattr(event, "response", None), "error", None)
        code = getattr(error, "code", None) or getattr(event, "code", None)
        if code == "subscription_sharing_usage_limit_exceeded":
            raise ChatGPTAuthError("ChatGPT Plus 套餐或此应用的额度已用完，请在 ChatGPT 设置中查看用量后继续任务。")
        raise ChatGPTAuthError("ChatGPT 未完成本次响应；任务可以在连接或额度恢复后继续。")


class _EventConverter:
    def __init__(self, schema, output_version):
        self.index = self.output_index = self.sub_index = -1
        self.has_reasoning = self.completed = False
        self.schema, self.output_version = schema, output_version

    def convert(self, event):
        _check_event(event)
        if event.type == "response.completed":
            self.completed = True
        self.index, self.output_index, self.sub_index, chunk = _convert_responses_chunk_to_generation_chunk(
            event, self.index, self.output_index, self.sub_index, schema=self.schema,
            metadata={}, has_reasoning=self.has_reasoning, output_version=self.output_version)
        if chunk and "reasoning" in chunk.message.additional_kwargs:
            self.has_reasoning = True
        return chunk

    def finish(self):
        if not self.completed:
            raise ChatGPTAuthError("ChatGPT 响应流中断，未收到完成确认；请稍后继续任务。")


class ChatGPTChatOpenAI(NormalizedChatOpenAI):
    """Keep LangChain tools/parsers while enforcing the plan route's wire format."""

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        yield from self._stream_responses(messages, stop=stop, run_manager=run_manager, **kwargs)

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        async for chunk in self._astream_responses(messages, stop=stop, run_manager=run_manager, **kwargs):
            yield chunk

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=None, **kwargs)
        for key in _UNSUPPORTED:
            payload.pop(key, None)
        payload["store"], payload["stream"] = False, True
        for item in payload.get("input", []):
            if item.get("role") == "system":
                item["role"] = "developer"
            if item.get("type") in {"function_call", "custom_tool_call"}:
                item["namespace"] = "tradingagents"
        tools = payload.get("tools", [])
        functions = [t for t in tools if t.get("type") in {"function", "custom"}]
        unsupported = [t for t in tools if t.get("type") not in {"function", "custom"}]
        if unsupported:
            raise ValueError("ChatGPT 套餐适配器只接受 TradingAgents 本地函数工具。")
        if functions:
            payload["tools"] = [{"type": "namespace", "name": "tradingagents",
                                 "description": "TradingAgents research and report tools", "tools": functions}]
            choice = payload.get("tool_choice")
            if isinstance(choice, dict) and choice.get("type") in {"function", "custom"}:
                # The plan route groups tools in a namespace. Restrict the
                # namespace to the forced tool and use the documented enum.
                selected = [t for t in functions if t["name"] == choice.get("name")]
                if not selected:
                    raise ValueError("所选函数不在本次工具列表中。")
                payload["tools"][0]["tools"] = selected
                payload["tool_choice"] = "required"
        return payload

    def _stream_responses(self, messages, stop=None, run_manager=None, **kwargs):
        self._ensure_sync_client_available()
        converter = _EventConverter(kwargs.get("response_format"), self.output_version)
        payload = self._get_request_payload(messages, **kwargs)
        with self.root_client.responses.create(**payload) as response:
            for event in response:
                chunk = converter.convert(event)
                if chunk:
                    if run_manager:
                        run_manager.on_llm_new_token(chunk.text, chunk=chunk)
                    yield chunk
        converter.finish()

    async def _astream_responses(self, messages, stop=None, run_manager=None, **kwargs):
        converter = _EventConverter(kwargs.get("response_format"), self.output_version)
        payload = self._get_request_payload(messages, **kwargs)
        async with await self.root_async_client.responses.create(**payload) as response:
            async for event in response:
                chunk = converter.convert(event)
                if chunk:
                    if run_manager:
                        await run_manager.on_llm_new_token(chunk.text, chunk=chunk)
                    yield chunk
        converter.finish()

    async def ainvoke(self, input, config=None, **kwargs):
        return normalize_content(await super().ainvoke(input, config, **kwargs))


class ChatGPTClient(BaseLLMClient):
    provider = "chatgpt"

    def validate_model(self):
        return bool(self.model)

    def get_llm(self):
        if self.base_url and self.base_url.rstrip("/") != API_BASE:
            raise ValueError("ChatGPT 套餐授权仅发送到 https://api.openai.com/v1。")
        if self.model not in {m["value"] for m in session.models()}:
            raise ChatGPTAuthError("所选模型不在当前 ChatGPT 账号的可用列表中，请刷新模型列表。")
        options = {k: self.kwargs[k] for k in ("timeout", "callbacks", "http_client", "http_async_client") if k in self.kwargs}
        # A callable fetches/refreshes the token before every sync AND async request.
        # It never consults OPENAI_API_KEY or the other provider credentials.
        async def async_token():
            return await asyncio.to_thread(session.access_token)

        from openai import AsyncOpenAI

        async_options = {k: options[k] for k in ("timeout",) if k in options}
        if "http_async_client" in options:
            async_options["http_client"] = options["http_async_client"]
        async_client = AsyncOpenAI(api_key=async_token, base_url=API_BASE, max_retries=0, **async_options)
        return ChatGPTChatOpenAI(model=self.model, api_key=session.access_token, base_url=API_BASE,
                                use_responses_api=True, use_previous_response_id=False,
                                streaming=True, stream_usage=False, store=False, max_retries=0,
                                root_async_client=async_client,
                                async_client=async_client.chat.completions,
                                reasoning_effort=self.kwargs.get("reasoning_effort") or "high",
                                **options)
