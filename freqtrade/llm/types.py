"""Typed contracts, enums, and Pydantic schemas for the native Freqtrade LLM subsystem."""

from __future__ import annotations

from dataclasses import dataclass, field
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


class LLMRole(StrEnum):
    REVIEWER = "reviewer"
    CRITIC = "critic"


class AgentMode(StrEnum):
    SINGLE = "single"
    MULTI = "multi"


class HeterogeneityStatus(StrEnum):
    HETEROGENEOUS = "heterogeneous"
    SAME_MODEL_DIFF_PROMPT = "same_model_diff_prompt"
    SINGLE = "single"
    BLOCKED = "blocked"


class TriggerSource(StrEnum):
    LLM_COUNCIL = "llm_council"
    LLM_SINGLE = "llm_single"
    STRATEGY_TA = "strategy_ta"
    EXCHANGE_STOPLOSS = "exchange_stoploss"
    HUMAN_FORCE = "human_force"
    HUMAN_APPROVAL = "human_approval"


class AttributionEventType(StrEnum):
    ENTRY = "entry"
    POS_ADJUST = "pos_adjust"
    PARTIAL_EXIT = "partial_exit"
    EXIT = "exit"
    STOPLOSS = "stoploss"
    FORCE_EXIT = "force_exit"


class HumanDecision(StrEnum):
    NONE = "none"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    VOIDED_BY_HALT = "voided_by_halt"


class ExecutionStatus(StrEnum):
    COMPLETED = "completed"
    CANCELLED_EARLY = "cancelled_early"


class ForwardStatus(StrEnum):
    PENDING = "pending"
    MATERIALIZED = "materialized"
    UNAVAILABLE = "unavailable"


class PromptDeleteDisposition(StrEnum):
    DELETED = "deleted"
    ARCHIVED = "archived"


ResponseFormatMode = Literal["json_schema", "json_object", "none"]
RoleSlot = Literal["fast", "reasoning", "eval"]
CertSourceEnv = Literal["live", "dry_run", "cold_start_override", "legacy_migrated"]
CertificateStatus = Literal[
    "passed", "failed", "missing", "legacy_migrated", "cold_start_override"
]


class LLMDecisionPayload(BaseModel):
    """Strict validated decision contract returned by Qwen / OpenAI-compatible models."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: Literal["hold", "long", "short", "exit"]
    confidence: float = Field(ge=0.0, le=1.0)
    risk_scale: float = Field(ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=280)


class CriticDecisionPayload(BaseModel):
    """Strict validated falsification contract returned by Critic role models."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    veto: bool
    confidence: float = Field(ge=0.0, le=1.0)
    risk_multiplier: float = Field(ge=0.0, le=1.0)
    reason_code: str = Field(default="", max_length=280)
    thesis_falsifiers: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class CouncilDecision:
    """Immutable synthesized council decision for a single candidate run."""

    run_id: str
    agent_mode: AgentMode
    binding_epoch: int
    machine_verdict: LLMAction
    final_confidence: float
    final_risk_scale: float
    reason_code: str
    reviewer_trace_id: str | None = None
    critic_trace_id: str | None = None
    ref_price: float | None = None


@dataclass(frozen=True, slots=True)
class AccountPnLSnapshot:
    """Immutable conservative MtM snapshot produced by main-thread Trade ORM."""

    ts_utc: str
    is_degraded: bool
    degraded_reason: str
    realized_cum_pnl: float
    open_total_profit: float
    total_mtm_pnl: float
    closed_trades_since_epoch: list[dict[str, Any]]
    has_open_trades: bool
    computed_baseline_capital: float | None


@dataclass(frozen=True, slots=True)
class TradeOutcomeRecord:
    """Trade summary and order payload extracted by main-thread ORM for reconciliation."""

    trade_id: int
    quant_strategy: str
    is_open: bool
    is_short: bool
    close_profit_abs: float | None = None
    close_profit: float | None = None
    mfe_pct: float | None = None
    mae_pct: float | None = None
    closed_at_utc: str | None = None
    orders: list[dict[str, Any]] = field(default_factory=list)
    custom_attribution: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ReconciliationBatchDTO:
    """Segmented reconciliation batch passed from main thread to OrderAttributionReconciler."""

    open_trades: list[TradeOutcomeRecord] = field(default_factory=list)
    closed_trades: list[TradeOutcomeRecord] = field(default_factory=list)
    max_closed_ts_utc: str | None = None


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
    bound_roles: list[str] = Field(default_factory=list)
    circuit_state: str = CircuitState.CLOSED.value
    consecutive_failures: int = 0
    last_error_class: str | None = None
    last_error_detail: str = ""
    today_requests: int = 0
    today_tokens: int = 0
    daily_token_ratio: float = 0.0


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
    role: LLMRole = LLMRole.REVIEWER
    source_template_id: str = Field(default="", max_length=120)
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
    role: LLMRole = LLMRole.REVIEWER
    hash_version: int = 1
    source_template_id: str = ""
    prompt_hash: str
    system_template: str
    user_template: str
    required_vars: list[str]
    temperature: float
    max_tokens: int
    allow_thinking: bool
    output_schema_version: str
    is_active: bool
    is_archived: bool = False
    bound_roles: list[str] = Field(default_factory=list)
    audit_log_count: int = 0
    eval_run_count: int = 0
    created_at: str


class PromptDeleteOut(BaseModel):
    id: str
    disposition: PromptDeleteDisposition
    audit_log_count: int = 0
    eval_run_count: int = 0
    detail: str = ""


class PromptTemplateOut(BaseModel):
    template_id: str
    profile: str
    version: str
    role: LLMRole
    system_template: str
    user_template: str
    required_vars: list[str]
    temperature: float
    max_tokens: int
    allow_thinking: bool
    output_schema_version: str
    prompt_hash: str


class PromptTemplateListOut(BaseModel):
    templates: list[PromptTemplateOut]


class PromptListOut(BaseModel):
    prompts: list[PromptVersionOut]


class PromptDiffOut(BaseModel):
    from_id: str
    to_id: str
    system_diff: str
    user_diff: str


class PromptPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    role: LLMRole = LLMRole.REVIEWER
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


class GateCheckOut(BaseModel):
    code: str
    actual: Any
    threshold: Any
    verdict: Literal["PASS", "FAIL"]


class PreflightInvariantOut(BaseModel):
    key: Literal["reviewer", "critic", "distinct", "risk"]
    status: Literal["ok", "warn", "error", "na"]
    code: str
    detail: str
    link_path: str


class RuntimeConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    agent_mode: AgentMode


class ColdStartStatusOut(BaseModel):
    live_scored_samples: int = 0
    path_a_dryrun_available: bool = False
    path_a_dryrun_samples: int = 0
    path_a_has_matching_cert: bool = False
    path_b_eligible: bool = False
    path_b_used: bool = False


class EvalCertificateOut(BaseModel):
    cert_id: int
    activation_key: str
    quant_strategy: str
    timeframe: str
    role: LLMRole
    prompt_version_id: str
    prompt_hash: str
    resolved_model_id: str
    provider_endpoint_scope: str
    source_env: CertSourceEnv
    eval_run_id: str | None = None
    passed: bool
    audit_reason: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class StrategyBindingOut(BaseModel):
    quant_strategy: str
    role: LLMRole
    prompt_version_id: str
    provider_id: str
    enabled: bool = True
    updated_at: str
    activation_key: str = ""
    certificate_status: CertificateStatus = "missing"
    latest_certificate: EvalCertificateOut | None = None
    cold_start_status: ColdStartStatusOut | None = None


class StrategyBindingListOut(BaseModel):
    quant_strategy: str | None = None
    agent_mode: AgentMode = AgentMode.SINGLE
    binding_epoch: int = 1
    heterogeneity_status: HeterogeneityStatus = HeterogeneityStatus.SINGLE
    bindings: list[StrategyBindingOut] = Field(default_factory=list)
    cold_start_status: ColdStartStatusOut | None = None


class StrategyBindingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    prompt_version_id: str = Field(min_length=1, max_length=64)
    provider_id: str = Field(min_length=1, max_length=64)
    enabled: bool = True
    cold_start_action: Literal["import_dryrun", "override"] | None = None
    audit_reason: str = Field(default="", max_length=500)


class HaltStateOut(BaseModel):
    is_halted: bool = False
    halt_code: str = ""
    actual_value: float | None = None
    threshold_value: float | None = None
    trigger_detail: dict[str, Any] = Field(default_factory=dict)
    halted_at: str | None = None
    active_epoch_id: int | None = None
    current_baseline_capital: float | None = None
    snapshot_is_degraded: bool = False


class RiskEpochOut(BaseModel):
    epoch_id: int
    baseline_total_pnl_abs: float
    peak_pnl_abs: float
    baseline_capital: float
    created_at: str
    boundary_closed_trade_ids: list[int] = Field(default_factory=list)
    audit_reason: str = ""


class HaltResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    audit_reason: str = Field(min_length=1, max_length=500)
    confirmed_capital: float = Field(gt=0.0)


class OrderAttributionOut(BaseModel):
    id: int
    trade_id: int
    order_id: str
    event_type: AttributionEventType
    trigger_source: TriggerSource
    run_id: str | None = None
    trace_id: str | None = None
    quant_enter_tag: str = ""
    exit_reason: str = ""
    ts_utc: str


class TradeAttributionOut(BaseModel):
    trade_id: int
    events: list[OrderAttributionOut] = Field(default_factory=list)
    runs: list[dict[str, Any]] = Field(default_factory=list)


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
    active_strategy: str | None = None
    epoch_initialized: bool = False
    agent_mode: AgentMode = AgentMode.SINGLE
    binding_epoch: int = 1
    heterogeneity_status: HeterogeneityStatus = HeterogeneityStatus.SINGLE
    preflight_invariants: list[PreflightInvariantOut] = Field(default_factory=list)
    halt_state: HaltStateOut = Field(default_factory=HaltStateOut)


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
    run_id: str | None = None
    role: str = LLMRole.REVIEWER.value
    execution_status: str = ExecutionStatus.COMPLETED.value
    veto: bool | None = None
    risk_multiplier: float | None = None
    is_truncated: bool = False
    quant_strategy: str | None = None
    human_decision: str | None = None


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
    run_id: str | None = None
    role: str = LLMRole.REVIEWER.value
    execution_status: str = ExecutionStatus.COMPLETED.value
    veto: bool | None = None
    risk_multiplier: float | None = None
    is_truncated: bool = False
    quant_strategy: str | None = None
    human_decision: str | None = None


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


class MachineLedgerRow(BaseModel):
    group_key: str
    quant_strategy: str
    role: str
    prompt_version_id: str
    provider_model_snapshot: str
    n_signals: int
    action_rate: float
    veto_rate: float | None = None
    avg_fwd_ret_4_bps: float | None = None
    filter_alpha_bps: float | None = None
    missing_fwd_n: int = 0
    degraded_n: int = 0
    coverage_pct: float = 0.0


class LiveLedgerRow(BaseModel):
    group_key: str
    quant_strategy: str
    prompt_version_id: str
    n_trades: int
    win_rate: float
    profit_factor: float | None = None
    realized_pnl_abs: float
    avg_mfe_pct: float
    avg_mae_pct: float
    human_approved_n: int = 0
    human_rejected_n: int = 0
    human_expired_n: int = 0


class LiveAttributionOut(BaseModel):
    summary: LiveAttributionSummary
    by_group: list[LiveAttributionGroup]
    machine_ledger: list[MachineLedgerRow] = Field(default_factory=list)
    live_ledger: list[LiveLedgerRow] = Field(default_factory=list)


class EvalRunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str = Field(min_length=1, max_length=120)
    arm_a_provider_id: str = Field(min_length=1, max_length=64)
    arm_a_prompt_id: str = Field(min_length=1, max_length=64)
    arm_b_provider_id: str | None = Field(default=None, max_length=64)
    arm_b_prompt_id: str | None = Field(default=None, max_length=64)
    quant_strategy: str | None = Field(default=None, max_length=120)
    timeframe: str | None = Field(default=None, max_length=32)
    role: LLMRole | None = None
    snapshot_source: Literal["live", "dry_run"] = "live"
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
    quant_strategy: str = ""
    timeframe: str = ""
    role: str = LLMRole.REVIEWER.value
    snapshot_source: str = "live"
    activation_key: str = ""
    gate_details: list[GateCheckOut] = Field(default_factory=list)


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
    role: str = LLMRole.REVIEWER.value
    candidate_side: str = ""
    veto: bool | None = None
    risk_multiplier: float | None = None
    net_ret_4_bps: float | None = None


class EvalSampleListOut(BaseModel):
    total: int
    items: list[EvalSampleOut]
