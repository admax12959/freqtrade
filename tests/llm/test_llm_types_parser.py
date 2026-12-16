# ruff: noqa: RUF001
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from freqtrade.llm.parser import parse_llm_output
from freqtrade.llm.types import (
    AccountPnLSnapshot,
    AgentMode,
    AttributionEventType,
    CouncilDecision,
    CriticDecisionPayload,
    ErrorClass,
    ExecutionStatus,
    ForwardStatus,
    HaltResumeRequest,
    HeterogeneityStatus,
    HumanDecision,
    LLMAction,
    LLMDecision,
    LLMDecisionPayload,
    LLMRole,
    LLMStatusOut,
    ReconciliationBatchDTO,
    StrategyBindingUpdate,
    TradeOutcomeRecord,
    TriggerSource,
)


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


def test_critic_payload_validation_and_role_aware_parser():
    valid = CriticDecisionPayload(
        veto=True,
        confidence=0.84,
        risk_multiplier=0.25,
        reason_code="FUNDING_CROWDED",
        thesis_falsifiers=["funding extreme positive", "oi spike"],
    )
    assert valid.veto is True
    assert valid.risk_multiplier == 0.25

    with pytest.raises(ValidationError):
        CriticDecisionPayload(
            veto=False, confidence=float("nan"), risk_multiplier=0.5, reason_code="OK"
        )
    with pytest.raises(ValidationError):
        CriticDecisionPayload(
            veto=False, confidence=0.5, risk_multiplier=1.5, reason_code="OK"
        )
    with pytest.raises(ValidationError):
        CriticDecisionPayload(
            veto=False, confidence=0.5, risk_multiplier=0.5, extra_field=True
        )

    raw_critic = (
        "<think>检查资金费率与持仓量背离。</think>\n"
        '```json\n{"veto":false,"confidence":0.40,"risk_multiplier":0.8,'
        '"reason_code":"PASS_WITH_TRIM","thesis_falsifiers":["adx weak"]}\n```'
    )
    # Critic does not downgrade to LOW_CONFIDENCE on min_confidence
    res = parse_llm_output(raw_critic, min_confidence=0.75, role=LLMRole.CRITIC)
    assert res.error_class == ErrorClass.NONE
    assert res.is_truncated is False
    assert isinstance(res.payload, CriticDecisionPayload)
    assert res.payload.veto is False
    assert res.payload.risk_multiplier == 0.8
    assert res.payload.thesis_falsifiers == ["adx weak"]

    # Critic schema error vs invalid JSON vs truncation
    bad_schema = parse_llm_output(
        '{"action":"long","confidence":0.8,"risk_scale":0.5}', role="critic"
    )
    assert bad_schema.error_class == ErrorClass.SCHEMA_VALIDATION_ERROR
    assert bad_schema.is_truncated is False

    bad_json = parse_llm_output("plain text without braces", role="critic")
    assert bad_json.error_class == ErrorClass.INVALID_JSON
    assert bad_json.is_truncated is False

    trunc_unclosed = parse_llm_output("<think>still thinking", role="critic")
    assert trunc_unclosed.error_class == ErrorClass.THINKING_TRUNCATED
    assert trunc_unclosed.is_truncated is True

    trunc_len = parse_llm_output('{"veto":true,"conf', finish_reason="length", role="critic")
    assert trunc_len.error_class == ErrorClass.THINKING_TRUNCATED
    assert trunc_len.is_truncated is True

    with pytest.raises(ValueError, match="不支持的解析角色"):
        parse_llm_output("{}", role="unknown_role")


def test_new_phase1_enums_dataclasses_and_contracts():
    assert LLMRole.REVIEWER == "reviewer" and LLMRole.CRITIC == "critic"
    assert AgentMode.SINGLE == "single" and AgentMode.MULTI == "multi"
    assert HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT == "same_model_diff_prompt"
    assert TriggerSource.LLM_COUNCIL == "llm_council"
    assert AttributionEventType.POS_ADJUST == "pos_adjust"
    assert HumanDecision.VOIDED_BY_HALT == "voided_by_halt"
    assert ExecutionStatus.CANCELLED_EARLY == "cancelled_early"
    assert ForwardStatus.UNAVAILABLE == "unavailable"

    dec = CouncilDecision(
        run_id="run-1",
        agent_mode=AgentMode.MULTI,
        binding_epoch=3,
        machine_verdict=LLMAction.LONG,
        final_confidence=0.72,
        final_risk_scale=0.45,
        reason_code="OK",
        reviewer_trace_id="tr-r",
        critic_trace_id="tr-c",
        ref_price=95000.0,
    )
    assert dec.binding_epoch == 3

    snap = AccountPnLSnapshot(
        ts_utc="2026-12-16T00:00:00+00:00",
        is_degraded=False,
        degraded_reason="",
        realized_cum_pnl=10.0,
        open_total_profit=-2.0,
        total_mtm_pnl=8.0,
        closed_trades_since_epoch=[],
        has_open_trades=True,
        computed_baseline_capital=1000.0,
    )
    assert snap.total_mtm_pnl == 8.0

    rec = TradeOutcomeRecord(
        trade_id=1,
        quant_strategy="QwenBinancePerpsStrategy",
        is_open=False,
        is_short=False,
        close_profit_abs=12.5,
    )
    batch = ReconciliationBatchDTO(closed_trades=[rec], max_closed_ts_utc="2026-12-16T01:00:00Z")
    assert len(batch.closed_trades) == 1

    resume = HaltResumeRequest(audit_reason="verified mark prices", confirmed_capital=1000.0)
    assert resume.confirmed_capital == 1000.0
    with pytest.raises(ValidationError):
        HaltResumeRequest(audit_reason="", confirmed_capital=1000.0)
    with pytest.raises(ValidationError):
        HaltResumeRequest(audit_reason="ok", confirmed_capital=0.0)

    upd = StrategyBindingUpdate(prompt_version_id="pr1", provider_id="p1")
    assert upd.enabled is True and upd.cold_start_action is None

    # Backward-compatible defaults on LLMStatusOut
    status = LLMStatusOut(
        enabled=True,
        runtime_attached=False,
        circuit_state="CLOSED",
        consecutive_failures=0,
        active_provider=None,
        active_prompt=None,
        latency_p50_ms=None,
        latency_p95_ms=None,
        total_requests_1h=0,
        error_rate_1h=0.0,
        error_counts_1h={},
        pair_freshness=[],
    )
    assert status.agent_mode == AgentMode.SINGLE
    assert status.halt_state.is_halted is False
