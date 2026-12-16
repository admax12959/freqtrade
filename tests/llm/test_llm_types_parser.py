# ruff: noqa: RUF001
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from freqtrade.llm.parser import parse_llm_output
from freqtrade.llm.types import ErrorClass, LLMDecision, LLMDecisionPayload


def test_decision_payload_rejects_nan_inf_and_extra_fields():
    with pytest.raises(ValidationError):
        LLMDecisionPayload(action="long", confidence=float("nan"), risk_scale=0.5)
    with pytest.raises(ValidationError):
        LLMDecisionPayload(action="long", confidence=0.8, risk_scale=float("inf"))
    with pytest.raises(ValidationError):
        LLMDecisionPayload(action="long", confidence=0.8, risk_scale=0.5, extra_field=123)


def test_parse_valid_json_with_think_and_code_fence():
    raw = (
        "<think>先看趋势与波动率，EMA多头且未超买。</think>\n"
        '```json\n{"action":"long","confidence":0.78,"risk_scale":0.6,"reason":"顺势多头"}\n```'
    )
    res = parse_llm_output(raw, min_confidence=0.55)
    assert res.error_class == ErrorClass.NONE
    assert res.payload is not None
    assert res.payload.action == "long"
    assert res.payload.confidence == 0.78
    assert res.payload.risk_scale == 0.6
    assert "EMA多头" in res.thinking_text


def test_parse_unclosed_think_is_thinking_truncated():
    raw = "<think>正在深入推理多空结构但是输出被截断了..."
    res = parse_llm_output(raw, finish_reason="length")
    assert res.payload is None
    assert res.error_class == ErrorClass.THINKING_TRUNCATED
    assert "未闭合" in res.error_detail


def test_parse_finish_reason_length_truncated_json():
    raw = '{"action":"long","confid'
    res = parse_llm_output(raw, finish_reason="length")
    assert res.payload is None
    assert res.error_class == ErrorClass.THINKING_TRUNCATED


def test_parse_invalid_json_and_schema_error():
    bad_json = parse_llm_output("not a json response at all")
    assert bad_json.error_class == ErrorClass.INVALID_JSON

    bad_schema = parse_llm_output('{"action":"buy_moon","confidence":2.5}')
    assert bad_schema.error_class == ErrorClass.SCHEMA_VALIDATION_ERROR


def test_parse_low_confidence_downgrades_actionable():
    raw = '{"action":"short","confidence":0.41,"risk_scale":0.5,"reason":"弱信号"}'
    res = parse_llm_output(raw, min_confidence=0.6)
    assert res.error_class == ErrorClass.LOW_CONFIDENCE
    assert res.payload is not None
    assert res.payload.action == "short"


def test_llm_decision_freshness_and_degraded():
    old = LLMDecision(
        pair="BTC/USDT:USDT",
        action="long",
        confidence=0.8,
        risk_scale=0.5,
        reason="ok",
        trace_id="t1",
        timestamp_utc=datetime.now(UTC) - timedelta(seconds=120),
        candle_ts=1765800000,
        prompt_version="1.0.0",
        prompt_hash="abc",
        provider_id="p1",
    )
    assert old.is_fresh(300)
    assert not old.is_fresh(60)

    deg = LLMDecision.degraded("BTC/USDT:USDT", ErrorClass.CIRCUIT_OPEN, "熔断")
    assert deg.action == "hold"
    assert deg.confidence == 0.0
    assert deg.is_actionable is False
