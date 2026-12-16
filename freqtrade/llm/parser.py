# ruff: noqa: RUF001
"""Strict parser for Qwen 4 / OpenAI-compatible structured JSON trading decisions."""

from __future__ import annotations

import re
from dataclasses import dataclass

import orjson
from pydantic import ValidationError

from freqtrade.llm.types import CriticDecisionPayload, ErrorClass, LLMDecisionPayload, LLMRole


_THINK_CLOSED_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN_RE = re.compile(r"<think>(.*)$", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_MAX_THINKING_CHARS = 8192


@dataclass(frozen=True, slots=True)
class ParseResult:
    payload: LLMDecisionPayload | CriticDecisionPayload | None
    thinking_text: str
    error_class: ErrorClass
    error_detail: str
    is_truncated: bool = False


def extract_thinking_and_body(raw_text: str) -> tuple[str, str, bool]:
    """Strip <think>...</think> blocks and detect unclosed thinking blocks.

    Returns (thinking_text, remaining_body, has_unclosed_think).
    """
    thoughts: list[str] = []

    def _collect(match: re.Match[str]) -> str:
        thoughts.append(match.group(1).strip())
        return ""

    body = _THINK_CLOSED_RE.sub(_collect, raw_text)
    unclosed_match = _THINK_OPEN_RE.search(body)
    has_unclosed = False
    if unclosed_match:
        has_unclosed = True
        thoughts.append(unclosed_match.group(1).strip())
        body = body[: unclosed_match.start()]

    thinking = "\n\n".join(t for t in thoughts if t)
    if len(thinking) > _MAX_THINKING_CHARS:
        thinking = thinking[:_MAX_THINKING_CHARS] + "..."
    return thinking, body.strip(), has_unclosed


def _extract_json_candidate(body: str) -> str:
    """Unwrap optional markdown code fence or locate the outermost JSON object."""
    fence_match = _FENCE_RE.search(body)
    candidate = fence_match.group(1).strip() if fence_match else body.strip()
    if candidate.startswith("{") and candidate.endswith("}"):
        return candidate

    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end != -1 and end > start:
        return candidate[start : end + 1]
    return candidate


def parse_llm_output(
    raw_content: str,
    *,
    finish_reason: str | None = None,
    reasoning_content: str | None = None,
    min_confidence: float = 0.0,
    role: str | LLMRole = "reviewer",
) -> ParseResult:
    """Parse raw model text into a validated role payload with exact error taxonomy."""
    raw_role = role.value if isinstance(role, LLMRole) else str(role or "reviewer").strip().lower()
    if raw_role not in (LLMRole.REVIEWER.value, LLMRole.CRITIC.value):
        raise ValueError(f"不支持的解析角色：{role}（仅允许 reviewer 或 critic）。")

    extracted_think, body, has_unclosed_think = extract_thinking_and_body(raw_content or "")
    extra_think = (reasoning_content or "").strip()
    thinking = "\n\n".join(t for t in (extra_think, extracted_think) if t)[:_MAX_THINKING_CHARS]
    length_truncated = finish_reason == "length"

    if has_unclosed_think:
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=ErrorClass.THINKING_TRUNCATED,
            error_detail="模型思考链 <think> 未闭合即结束输出，可能已触及 max_tokens 上限。",
            is_truncated=True,
        )

    if length_truncated and not body:
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=ErrorClass.THINKING_TRUNCATED,
            error_detail="模型输出因 finish_reason=length 被截断，未生成有效 JSON 正文。",
            is_truncated=True,
        )

    json_str = _extract_json_candidate(body)
    if not json_str:
        err = ErrorClass.THINKING_TRUNCATED if length_truncated else ErrorClass.INVALID_JSON
        msg = (
            "模型输出达到 max_tokens 截断，未能输出 JSON 决策。"
            if err == ErrorClass.THINKING_TRUNCATED
            else "模型输出为空或未包含 JSON 对象。"
        )
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=err,
            error_detail=msg,
            is_truncated=length_truncated,
        )

    try:
        parsed_obj = orjson.loads(json_str)
    except orjson.JSONDecodeError as exc:
        if length_truncated:
            return ParseResult(
                payload=None,
                thinking_text=thinking,
                error_class=ErrorClass.THINKING_TRUNCATED,
                error_detail=f"模型输出因长度上限截断导致 JSON 不完整：{exc}",
                is_truncated=True,
            )
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=ErrorClass.INVALID_JSON,
            error_detail=f"模型返回内容不是合法 JSON：{exc}",
            is_truncated=False,
        )

    if not isinstance(parsed_obj, dict):
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
            error_detail="模型返回的 JSON 顶层必须是对象（dict）。",
            is_truncated=length_truncated,
        )

    payload: LLMDecisionPayload | CriticDecisionPayload
    try:
        if raw_role == LLMRole.CRITIC.value:
            payload = CriticDecisionPayload.model_validate(parsed_obj)
        else:
            payload = LLMDecisionPayload.model_validate(parsed_obj)
    except ValidationError as exc:
        first_err = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        loc = ".".join(str(x) for x in first_err.get("loc", ()))
        return ParseResult(
            payload=None,
            thinking_text=thinking,
            error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
            error_detail=f"JSON Schema 校验失败（字段 {loc or 'root'}）：{first_err.get('msg')}",
            is_truncated=length_truncated,
        )

    if (
        isinstance(payload, LLMDecisionPayload)
        and payload.action != "hold"
        and payload.confidence < min_confidence
    ):
        return ParseResult(
            payload=payload,
            thinking_text=thinking,
            error_class=ErrorClass.LOW_CONFIDENCE,
            error_detail=(
                f"置信度 {payload.confidence:.2f} 低于阈值 {min_confidence:.2f}，已降级为 hold。"
            ),
            is_truncated=length_truncated,
        )

    return ParseResult(
        payload=payload,
        thinking_text=thinking,
        error_class=ErrorClass.NONE,
        error_detail="",
        is_truncated=length_truncated,
    )
