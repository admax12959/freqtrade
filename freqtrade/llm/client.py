# ruff: noqa: RUF001
"""Colab-hardened async OpenAI-compatible HTTP client with IP-pinned SSRF protection."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
import orjson

from freqtrade.llm.parser import parse_llm_output
from freqtrade.llm.ssrf import (
    PinnedAsyncHTTPTransport,
    SSRFBlockedError,
    SSRFPolicy,
    validate_url_static,
)
from freqtrade.llm.types import (
    CriticDecisionPayload,
    ErrorClass,
    LLMDecisionPayload,
    LLMRole,
    ResponseFormatMode,
)


logger = logging.getLogger(__name__)

_MAX_RESPONSE_BYTES = 65_536
_RECYCLE_HTTP_CODES = frozenset({502, 503, 504})


@dataclass(frozen=True, slots=True)
class ProviderRuntimeConfig:
    id: str
    name: str
    base_url: str
    model: str
    api_key: str
    response_format_mode: ResponseFormatMode = "json_schema"
    send_chat_template_kwargs: bool = True
    timeout_connect_s: float = 3.0
    timeout_read_s: float = 15.0
    max_tokens: int = 512
    rpm_limit: int = 60
    daily_token_limit: int = 2_000_000


@dataclass(frozen=True, slots=True)
class CompletionOutcome:
    payload: LLMDecisionPayload | CriticDecisionPayload | None
    thinking_text: str
    raw_output: str
    error_class: ErrorClass
    error_detail: str
    http_status: int | None
    http_ms: float
    parse_ms: float
    prompt_tokens: int
    completion_tokens: int
    is_truncated: bool = False


def _chat_completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _build_request_body(
    provider: ProviderRuntimeConfig,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    allow_thinking: bool,
    role: str | LLMRole = "reviewer",
) -> dict[str, Any]:
    norm_role = role.value if isinstance(role, LLMRole) else str(role or "reviewer").strip().lower()
    body: dict[str, Any] = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": min(max_tokens, provider.max_tokens),
        "stream": False,
    }
    if provider.response_format_mode == "json_schema":
        if norm_role == LLMRole.CRITIC.value:
            schema_name = "freqtrade_perps_critic"
            schema_obj = CriticDecisionPayload.model_json_schema()
        else:
            schema_name = "freqtrade_perps_decision"
            schema_obj = LLMDecisionPayload.model_json_schema()
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema_obj,
            },
        }
    elif provider.response_format_mode == "json_object":
        body["response_format"] = {"type": "json_object"}

    if provider.send_chat_template_kwargs:
        body["chat_template_kwargs"] = {"enable_thinking": allow_thinking}
    return body


def _extract_choice_fields(data: dict[str, Any]) -> tuple[str, str | None, str | None, int, int]:
    choices = data.get("choices") or []
    first = choices[0] if isinstance(choices, list) and choices else {}
    message = first.get("message") if isinstance(first, dict) else {}
    if not isinstance(message, dict):
        message = {}
    content = str(message.get("content") or "")
    reasoning = message.get("reasoning_content") or message.get("reasoning")
    reasoning_str = str(reasoning) if reasoning is not None else None
    finish_reason = first.get("finish_reason") if isinstance(first, dict) else None
    raw_usage = data.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    finish_str = str(finish_reason) if finish_reason else None
    return content, reasoning_str, finish_str, prompt_tokens, completion_tokens


class OpenAICompatClient:
    """Async OpenAI-compatible client with IP pinning, byte caps, and pool recycling."""

    def __init__(
        self,
        ssrf_policy: SSRFPolicy | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_response_bytes: int = _MAX_RESPONSE_BYTES,
    ) -> None:
        self._policy = ssrf_policy or SSRFPolicy()
        self._custom_transport = transport
        self._max_response_bytes = max_response_bytes
        self._client: httpx.AsyncClient | None = None
        self._consecutive_transport_errors = 0

    def _build_client(self) -> httpx.AsyncClient:
        limits = httpx.Limits(
            max_connections=4,
            max_keepalive_connections=2,
            keepalive_expiry=30.0,
        )
        transport = self._custom_transport or PinnedAsyncHTTPTransport(
            self._policy,
            limits=limits,
        )
        return httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = self._build_client()
        return self._client

    async def recycle_pool(self) -> None:
        """Close and drop the underlying pool to evict dead Colab/tunnel sockets."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                logger.debug("关闭旧 httpx 连接池时出现异常，已忽略。")
            finally:
                self._client = None

    async def aclose(self) -> None:
        await self.recycle_pool()

    async def _read_bounded_response(self, response: httpx.Response) -> bytes:
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > self._max_response_bytes:
                chunks.append(chunk[: self._max_response_bytes - (total - len(chunk))])
                break
            chunks.append(chunk)
        return b"".join(chunks)

    async def _maybe_recycle_on_transport_error(self) -> None:
        self._consecutive_transport_errors += 1
        if self._consecutive_transport_errors >= 2:
            await self.recycle_pool()
            self._consecutive_transport_errors = 0

    async def complete_decision(
        self,
        provider: ProviderRuntimeConfig,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.0,
        max_tokens: int = 512,
        allow_thinking: bool = False,
        min_confidence: float = 0.0,
        role: str | LLMRole = "reviewer",
    ) -> CompletionOutcome:
        """Send a single structured completion request and classify all errors cleanly."""
        target_url = _chat_completions_url(provider.base_url)
        try:
            validate_url_static(target_url, self._policy)
        except SSRFBlockedError as exc:
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output="",
                error_class=ErrorClass.SSRF_BLOCKED,
                error_detail=str(exc),
                http_status=None,
                http_ms=0.0,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        headers: dict[str, str] = {"Content-Type": "application/json", "Accept": "application/json"}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"

        payload_body = _build_request_body(
            provider,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            allow_thinking=allow_thinking,
            role=role,
        )
        timeout = httpx.Timeout(
            connect=provider.timeout_connect_s,
            read=provider.timeout_read_s,
            write=min(provider.timeout_connect_s, 5.0),
            pool=2.0,
        )
        hard_deadline = provider.timeout_connect_s + provider.timeout_read_s + 2.0

        t0 = time.perf_counter()
        try:
            status_code, content_type, raw_bytes = await asyncio.wait_for(
                self._post_streaming(
                    target_url, headers=headers, body=payload_body, req_timeout=timeout
                ),
                timeout=hard_deadline,
            )
        except (TimeoutError, httpx.TimeoutException) as exc:
            http_ms = (time.perf_counter() - t0) * 1000.0
            await self._maybe_recycle_on_transport_error()
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output="",
                error_class=ErrorClass.TIMEOUT,
                error_detail=f"请求超时（{http_ms:.0f}ms）：{exc}",
                http_status=None,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )
        except SSRFBlockedError as exc:
            http_ms = (time.perf_counter() - t0) * 1000.0
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output="",
                error_class=ErrorClass.SSRF_BLOCKED,
                error_detail=str(exc),
                http_status=None,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )
        except httpx.HTTPError as exc:
            http_ms = (time.perf_counter() - t0) * 1000.0
            await self._maybe_recycle_on_transport_error()
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output="",
                error_class=ErrorClass.CONNECTION_ERROR,
                error_detail=f"网络连接失败（可能 Colab/隧道断开）：{exc}",
                http_status=None,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        http_ms = (time.perf_counter() - t0) * 1000.0
        raw_text = raw_bytes.decode("utf-8", errors="replace")

        if status_code >= 500:
            if status_code in _RECYCLE_HTTP_CODES:
                await self.recycle_pool()
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:4096],
                error_class=ErrorClass.HTTP_5XX,
                error_detail=f"上游服务返回 HTTP {status_code}（网关/隧道异常或服务过载）。",
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        if 300 <= status_code < 400:
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:2048],
                error_class=ErrorClass.SSRF_BLOCKED,
                error_detail=f"已禁止 HTTP {status_code} 重定向以防止 SSRF 跳转。",
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        if status_code == 429:
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:2048],
                error_class=ErrorClass.RATE_LIMITED,
                error_detail="上游 Provider 返回 HTTP 429 限流。",
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        if status_code >= 400:
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:2048],
                error_class=ErrorClass.HTTP_4XX,
                error_detail=(
                    f"上游服务拒绝请求（HTTP {status_code}），请检查模型名、参数或 API Key。"
                ),
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        self._consecutive_transport_errors = 0
        return self._parse_http_ok(
            raw_bytes=raw_bytes,
            raw_text=raw_text,
            content_type=content_type,
            status_code=status_code,
            http_ms=http_ms,
            min_confidence=min_confidence,
            role=role,
        )

    async def _post_streaming(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: dict[str, Any],
        req_timeout: httpx.Timeout,
    ) -> tuple[int, str, bytes]:
        client = self._get_client()
        async with client.stream(
            "POST",
            url,
            headers=headers,
            content=orjson.dumps(body),
            timeout=req_timeout,
        ) as response:
            raw_bytes = await self._read_bounded_response(response)
            content_type = response.headers.get("content-type", "")
            return response.status_code, content_type, raw_bytes

    def _parse_http_ok(
        self,
        *,
        raw_bytes: bytes,
        raw_text: str,
        content_type: str,
        status_code: int,
        http_ms: float,
        min_confidence: float,
        role: str | LLMRole = "reviewer",
    ) -> CompletionOutcome:
        p0 = time.perf_counter()
        if "text/html" in content_type.lower():
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:2048],
                error_class=ErrorClass.HTTP_5XX,
                error_detail=(
                    "上游返回了 HTML 页面而非 JSON（常见于 Colab/Cloudflare/ngrok 隧道掉线）。"
                ),
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=(time.perf_counter() - p0) * 1000.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        try:
            envelope = orjson.loads(raw_bytes)
        except orjson.JSONDecodeError as exc:
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:4096],
                error_class=ErrorClass.INVALID_JSON,
                error_detail=f"响应体不是合法 JSON：{exc}",
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=(time.perf_counter() - p0) * 1000.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        if not isinstance(envelope, dict):
            return CompletionOutcome(
                payload=None,
                thinking_text="",
                raw_output=raw_text[:4096],
                error_class=ErrorClass.INVALID_JSON,
                error_detail="OpenAI 兼容响应顶层结构异常（非对象）。",
                http_status=status_code,
                http_ms=http_ms,
                parse_ms=(time.perf_counter() - p0) * 1000.0,
                prompt_tokens=0,
                completion_tokens=0,
            )

        content, reasoning, finish_reason, p_tok, c_tok = _extract_choice_fields(envelope)
        parsed = parse_llm_output(
            content,
            finish_reason=finish_reason,
            reasoning_content=reasoning,
            min_confidence=min_confidence,
            role=role,
        )
        parse_ms = (time.perf_counter() - p0) * 1000.0
        return CompletionOutcome(
            payload=parsed.payload,
            thinking_text=parsed.thinking_text,
            raw_output=content[:16384],
            error_class=parsed.error_class,
            error_detail=parsed.error_detail,
            http_status=status_code,
            http_ms=http_ms,
            parse_ms=parse_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            is_truncated=parsed.is_truncated,
        )

    async def probe_provider(self, provider: ProviderRuntimeConfig) -> dict[str, Any]:
        """Run a lightweight, bounded (<=64 tokens) health & JSON capability check."""
        probe_provider_cfg = ProviderRuntimeConfig(
            id=provider.id,
            name=provider.name,
            base_url=provider.base_url,
            model=provider.model,
            api_key=provider.api_key,
            response_format_mode=provider.response_format_mode,
            send_chat_template_kwargs=provider.send_chat_template_kwargs,
            timeout_connect_s=min(provider.timeout_connect_s, 5.0),
            timeout_read_s=min(provider.timeout_read_s, 15.0),
            max_tokens=64,
        )
        outcome = await self.complete_decision(
            probe_provider_cfg,
            system_prompt=(
                "你是健康检查探针。只输出一个合法 JSON 对象："
                '{"action":"hold","confidence":0.5,"risk_scale":0.0,"reason":"ok"}'
            ),
            user_prompt="请返回健康检查 JSON。",
            temperature=0.0,
            max_tokens=64,
            allow_thinking=False,
            min_confidence=0.0,
        )
        ok = outcome.error_class == ErrorClass.NONE and outcome.payload is not None
        msg = (
            f"连通性测试通过（模型 {provider.model}，"
            f"耗时 {outcome.http_ms:.0f}ms，JSON 校验通过）。"
            if ok
            else (outcome.error_detail or f"连通性测试失败（{outcome.error_class.value}）。")
        )
        return {
            "ok": ok,
            "http_status": outcome.http_status,
            "latency_ms": round(outcome.http_ms + outcome.parse_ms, 2),
            "model": provider.model,
            "error_class": outcome.error_class.value,
            "message": msg,
            "json_supported": ok,
        }
