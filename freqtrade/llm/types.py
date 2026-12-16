"""Typed contracts, enums, and Pydantic schemas for the native Freqtrade LLM subsystem."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ErrorClass(StrEnum):
    NONE = "NONE"
    TIMEOUT = "TIMEOUT"
    CONNECTION_ERROR = "CONNECTION_ERROR"
    HTTP_5XX = "HTTP_5XX"
    HTTP_4XX = "HTTP_4XX"
    INVALID_JSON = "INVALID_JSON"
    SCHEMA_VALIDATION_ERROR = "SCHEMA_VALIDATION_ERROR"
    THINKING_TRUNCATED = "THINKING_TRUNCATED"
    STALE_TTL = "STALE_TTL"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    RATE_LIMITED = "RATE_LIMITED"
    SSRF_BLOCKED = "SSRF_BLOCKED"
    UNAVAILABLE = "UNAVAILABLE"


class CircuitState(StrEnum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class LLMAction(StrEnum):
    HOLD = "hold"
    LONG = "long"
    SHORT = "short"
    EXIT = "exit"


class GateOutcome(StrEnum):
    NONE = "none"
    APPROVED = "approved"
    BLOCKED = "blocked"
    DEGRADED = "degraded"


ResponseFormatMode = Literal["json_schema", "json_object", "none"]
RoleSlot = Literal["fast", "reasoning", "eval"]


class LLMDecisionPayload(BaseModel):
    """Strict validated decision contract returned by Qwen / OpenAI-compatible models."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: Literal["hold", "long", "short", "exit"]
    confidence: float = Field(ge=0.0, le=1.0)
    risk_scale: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=280)


@dataclass(frozen=True, slots=True)
class LLMDecision:
    """Immutable, pickle-safe runtime decision snapshot stored on DataProvider."""

    pair: str
    action: str
    confidence: float
    risk_scale: float
    reason: str
    trace_id: str
    timestamp_utc: datetime
    candle_ts: int | None
    prompt_version: str
    prompt_hash: str
    provider_id: str
    error_class: ErrorClass = ErrorClass.NONE
    is_actionable: bool = True

    def age_secs(self, now: datetime | None = None) -> float:
        ref = now or datetime.now(UTC)
        return max(0.0, (ref - self.timestamp_utc).total_seconds())

    def is_fresh(self, ttl_secs: float, now: datetime | None = None) -> bool:
        return self.age_secs(now) <= ttl_secs

    @classmethod
    def degraded(
        cls,
        pair: str,
        error_class: ErrorClass,
        reason: str = "",
        trace_id: str = "",
        candle_ts: int | None = None,
        prompt_version: str = "",
        prompt_hash: str = "",
        provider_id: str = "",
    ) -> LLMDecision:
        return cls(
            pair=pair,
            action=LLMAction.HOLD.value,
            confidence=0.0,
            risk_scale=0.0,
            reason=reason,
            trace_id=trace_id,
            timestamp_utc=datetime.now(UTC),
            candle_ts=candle_ts,
            prompt_version=prompt_version,
            prompt_hash=prompt_hash,
            provider_id=provider_id,
            error_class=error_class,
            is_actionable=False,
        )


# --- REST API Pydantic Schemas (Frozen Contract) ---


class ProviderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=512)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=512)
    role_slot: RoleSlot = "fast"
    response_format_mode: ResponseFormatMode = "json_schema"
    send_chat_template_kwargs: bool = True
    timeout_connect_s: float = Field(default=3.0, gt=0.1, le=30.0)
    timeout_read_s: float = Field(default=15.0, gt=0.5, le=120.0)
    max_tokens: int = Field(default=512, ge=32, le=8192)
    rpm_limit: int = Field(default=60, ge=1, le=6000)
    daily_token_limit: int = Field(default=2_000_000, ge=1000, le=1_000_000_000)


class ProviderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(default=None, min_length=1, max_length=512)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    # None -> keep existing encrypted key; "" -> clear key; non-empty -> rotate key
    api_key: str | None = Field(default=None, max_length=512)
    role_slot: RoleSlot | None = None
    response_format_mode: ResponseFormatMode | None = None
    send_chat_template_kwargs: bool | None = None
    timeout_connect_s: float | None = Field(default=None, gt=0.1, le=30.0)
    timeout_read_s: float | None = Field(default=None, gt=0.5, le=120.0)
    max_tokens: int | None = Field(default=None, ge=32, le=8192)
    rpm_limit: int | None = Field(default=None, ge=1, le=6000)
    daily_token_limit: int | None = Field(default=None, ge=1000, le=1_000_000_000)


class ProviderOut(BaseModel):
    id: str
    name: str
    base_url: str
    model: str
    role_slot: RoleSlot
    has_api_key: bool
    api_key_masked: str
    response_format_mode: ResponseFormatMode
    send_chat_template_kwargs: bool
    timeout_connect_s: float
    timeout_read_s: float
    max_tokens: int
    rpm_limit: int
    daily_token_limit: int
    is_active: bool
    created_at: str
    updated_at: str


class ProviderListOut(BaseModel):
    providers: list[ProviderOut]


class ProviderDeleteOut(BaseModel):
    deleted: bool
    id: str


class ProviderTestOut(BaseModel):
    ok: bool
    http_status: int | None
    latency_ms: float
    model: str
    error_class: str
    message: str
    json_supported: bool


class PromptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    profile: str = Field(min_length=1, max_length=100)
    version: str | None = Field(default=None, max_length=64)
    system_template: str = Field(min_length=1, max_length=32768)
    user_template: str = Field(min_length=1, max_length=32768)
    required_vars: list[str] = Field(default_factory=list)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=512, ge=32, le=8192)
    allow_thinking: bool = False
    output_schema_version: str = Field(default="v1", max_length=32)


class PromptVersionOut(BaseModel):
    id: str
    profile: str
    version: str
    prompt_hash: str
    system_template: str
    user_template: str
    required_vars: list[str]
    temperature: float
    max_tokens: int
    allow_thinking: bool
    output_schema_version: str
    is_active: bool
    created_at: str


class PromptListOut(BaseModel):
    prompts: list[PromptVersionOut]


class PromptDiffOut(BaseModel):
    from_id: str
    to_id: str
    system_diff: str
    user_diff: str


class PromptPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    system_template: str = Field(min_length=1, max_length=32768)
    user_template: str = Field(min_length=1, max_length=32768)
    required_vars: list[str] | None = None
    source_trace_id: str | None = None
    sample_vars: dict[str, Any] | None = None
    run_real_ai: bool = False
    provider_id: str | None = None


class PromptPreviewResponse(BaseModel):
    rendered_system: str
    rendered_user: str
    estimated_tokens: int
    missing_vars: list[str]
    ai_result: dict[str, Any] | None = None


class ActivePromptRef(BaseModel):
    id: str
    profile: str
    version: str
    prompt_hash: str


class PairFreshnessOut(BaseModel):
    pair: str
    last_candle_ts: int | None
    age_secs: float
    action: str
    confidence: float
    is_actionable: bool
    error_class: str


class LLMStatusOut(BaseModel):
    enabled: bool
    runtime_attached: bool
    circuit_state: str
    consecutive_failures: int
    active_provider: ProviderOut | None
    active_prompt: ActivePromptRef | None
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    total_requests_1h: int
    error_rate_1h: float
    error_counts_1h: dict[str, int]
    pair_freshness: list[PairFreshnessOut]


class AuditLogItemOut(BaseModel):
    trace_id: str
    ts_utc: str
    pair: str
    timeframe: str
    candle_ts: int | None
    provider_id: str
    prompt_version_id: str
    prompt_hash: str
    action: str
    confidence: float
    risk_scale: float
    error_class: str
    http_status: int | None
    total_ms: float
    prompt_tokens: int
    completion_tokens: int
    was_entry_candidate: bool
    gate_outcome: str
    linked_trade_id: int | None


class AuditLogListOut(BaseModel):
    total: int
    items: list[AuditLogItemOut]


class AuditLogDetailOut(BaseModel):
    trace_id: str
    ts_utc: str
    pair: str
    timeframe: str
    candle_ts: int | None
    provider_id: str
    prompt_version_id: str
    prompt_hash: str
    input_snapshot: dict[str, Any]
    rendered_system: str
    rendered_user: str
    thinking_text: str
    raw_output: str
    parsed_decision: dict[str, Any] | None
    action: str
    confidence: float
    risk_scale: float
    error_class: str
    error_detail: str
    http_status: int | None
    queue_wait_ms: float
    http_ms: float
    parse_ms: float
    total_ms: float
    prompt_tokens: int
    completion_tokens: int
    was_entry_candidate: bool
    gate_outcome: str
    candidate_side: str
    ref_price: float | None
    linked_trade_id: int | None


class LiveAttributionSummary(BaseModel):
    total_decisions: int
    linked_trades: int
    realized_pnl_abs: float
    win_rate: float
    profit_factor: float | None
    avg_profit_pct: float
    avg_mfe_pct: float
    avg_mae_pct: float
    approved_count: int
    blocked_count: int
    degraded_count: int
    filter_alpha_1: float | None
    filter_alpha_4: float | None
    filter_alpha_12: float | None
    dodged_loss_rate_4: float | None
    counterfactual_note: str


class LiveAttributionGroup(BaseModel):
    prompt_hash: str
    provider_id: str
    trades: int
    realized_pnl_abs: float
    win_rate: float
    avg_mfe_pct: float
    avg_mae_pct: float
    filter_alpha_4: float | None
    dodged_loss_rate_4: float | None


class LiveAttributionOut(BaseModel):
    summary: LiveAttributionSummary
    by_group: list[LiveAttributionGroup]


class EvalRunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=120)
    arm_a_provider_id: str = Field(min_length=1, max_length=64)
    arm_a_prompt_id: str = Field(min_length=1, max_length=64)
    arm_b_provider_id: str | None = Field(default=None, max_length=64)
    arm_b_prompt_id: str | None = Field(default=None, max_length=64)
    pair: str | None = Field(default=None, max_length=64)
    since: str | None = None
    until: str | None = None
    limit: int = Field(default=100, ge=1, le=2000)
    fee_stress_multiplier: float = Field(default=1.5, ge=1.0, le=5.0)
    min_samples: int = Field(default=20, ge=1, le=2000)
    max_json_error_rate: float = Field(default=0.05, ge=0.0, le=1.0)


class EvalRunOut(BaseModel):
    id: str
    name: str
    status: str
    arm_a_provider_id: str
    arm_a_prompt_id: str
    arm_b_provider_id: str | None
    arm_b_prompt_id: str | None
    total_samples: int
    completed_samples: int
    summary_metrics: dict[str, Any]
    passed_gates: bool | None
    gate_reasons: list[str]
    error_msg: str
    started_at: str
    finished_at: str | None


class EvalRunListOut(BaseModel):
    runs: list[EvalRunOut]


class EvalSampleOut(BaseModel):
    id: int
    eval_run_id: str
    arm: str
    source_trace_id: str
    pair: str
    candle_ts: int | None
    ref_price: float | None
    forward_ret_1: float | None
    forward_ret_4: float | None
    forward_ret_12: float | None
    action: str
    confidence: float
    error_class: str
    total_ms: float
    hit_1: bool | None
    hit_4: bool | None
    hit_12: bool | None
    sim_pnl_bps: float | None


class EvalSampleListOut(BaseModel):
    total: int
    items: list[EvalSampleOut]
