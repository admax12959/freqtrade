# ruff: noqa: RUF001
"""Blind parallel Reviewer || Critic council coordinator with heterogeneity and tail bounds."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
from freqtrade.llm.client import CompletionOutcome, OpenAICompatClient, ProviderRuntimeConfig
from freqtrade.llm.prompts import (
    PromptBundle,
    estimate_tokens,
    normalize_endpoint_scope,
    render_prompt_pair,
)
from freqtrade.llm.types import (
    AgentMode,
    CouncilDecision,
    CriticDecisionPayload,
    ErrorClass,
    ExecutionStatus,
    HeterogeneityStatus,
    LLMAction,
    LLMDecision,
    LLMDecisionPayload,
    LLMRole,
)


logger = logging.getLogger(__name__)

MAX_HETEROGENEOUS_TAIL_SLOTS = 4
DEFAULT_MAX_ENTRY_DRIFT_BPS = 35.0


@dataclass(frozen=True, slots=True)
class RoleBinding:
    """Immutable binding of one council role to a provider runtime config and prompt bundle."""

    role: LLMRole
    provider: ProviderRuntimeConfig
    prompt: PromptBundle


@dataclass(frozen=True, slots=True)
class CouncilJobSnapshot:
    """Immutable job context frozen at enqueue time and fenced by (risk_epoch_id, binding_epoch)."""

    job_id: str
    run_id: str
    quant_strategy: str
    pair: str
    timeframe: str
    candle_ts: int | None
    agent_mode: AgentMode
    risk_epoch_id: int | None
    binding_epoch: int
    bindings: dict[LLMRole, RoleBinding]
    feature_packet: dict[str, Any]
    candidate_side: str
    ref_price: float | None
    enqueued_mono: float


@dataclass(frozen=True, slots=True)
class RoleExecutionOutcome:
    """Audit and telemetry outcome for a single role execution inside a council run."""

    role: LLMRole
    trace_id: str
    provider: ProviderRuntimeConfig
    prompt: PromptBundle
    rendered_system: str
    rendered_user: str
    error_class: ErrorClass
    error_detail: str
    action: str
    confidence: float
    risk_scale: float
    veto: bool | None
    risk_multiplier: float | None
    is_truncated: bool
    execution_status: ExecutionStatus
    http_status: int | None
    queue_wait_ms: float
    http_ms: float
    parse_ms: float
    prompt_tokens: int
    completion_tokens: int
    parsed_decision: dict[str, Any] | None
    thinking_text: str
    raw_output: str
    timestamp_utc: datetime
    is_local_fast_fail: bool = False


@dataclass(frozen=True, slots=True)
class CouncilExecutionResult:
    """Synthesized result from a single CouncilCoordinator execution."""

    decision: CouncilDecision
    llm_decision: LLMDecision
    heterogeneity_status: HeterogeneityStatus
    reviewer_outcome: RoleExecutionOutcome | None
    critic_outcome: RoleExecutionOutcome | None
    tail_task_scheduled: bool = False


def check_entry_drift_bps(
    current_price: float | None,
    ref_price: float | None,
    max_drift_bps: float = DEFAULT_MAX_ENTRY_DRIFT_BPS,
) -> tuple[bool, float | None]:
    """Verify bidirectional absolute price drift against ref_price (fail-closed)."""
    if current_price is None or ref_price is None:
        return False, None
    try:
        cur = float(current_price)
        ref = float(ref_price)
        limit = float(max_drift_bps)
    except (TypeError, ValueError):
        return False, None
    if not (math.isfinite(cur) and math.isfinite(ref) and math.isfinite(limit)):
        return False, None
    if cur <= 0.0 or ref <= 0.0 or limit < 0.0:
        return False, None
    drift_bps = abs(cur - ref) / ref * 10_000.0
    return drift_bps <= limit, round(drift_bps, 4)


def classify_heterogeneity(
    agent_mode: AgentMode,
    reviewer: RoleBinding | None,
    critic: RoleBinding | None,
) -> HeterogeneityStatus:
    """Classify single/multi heterogeneity; hard-block identical (provider, model, prompt_hash)."""
    if agent_mode == AgentMode.SINGLE:
        return HeterogeneityStatus.SINGLE
    if reviewer is None or critic is None:
        return HeterogeneityStatus.BLOCKED

    r_triple = (
        reviewer.provider.id,
        reviewer.provider.model.strip(),
        reviewer.prompt.prompt_hash,
    )
    c_triple = (
        critic.provider.id,
        critic.provider.model.strip(),
        critic.prompt.prompt_hash,
    )
    if r_triple == c_triple:
        return HeterogeneityStatus.BLOCKED

    r_scope = normalize_endpoint_scope(reviewer.provider.base_url)
    c_scope = normalize_endpoint_scope(critic.provider.base_url)
    same_provider = reviewer.provider.id == critic.provider.id
    same_model_same_endpoint = (
        reviewer.provider.model.strip().lower() == critic.provider.model.strip().lower()
        and r_scope == c_scope
    )
    same_model = reviewer.provider.model.strip().lower() == critic.provider.model.strip().lower()
    if same_provider or same_model_same_endpoint or same_model:
        return HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT

    return HeterogeneityStatus.HETEROGENEOUS


def synthesize_multi_decision(
    *,
    run_id: str,
    binding_epoch: int,
    candidate_side: str,
    ref_price: float | None,
    reviewer: RoleExecutionOutcome | None,
    critic: RoleExecutionOutcome | None,
) -> CouncilDecision:
    """Fail-closed synthesis for multi-agent entry candidates."""
    rev_tid = reviewer.trace_id if reviewer else None
    cri_tid = critic.trace_id if critic else None

    if candidate_side not in ("long", "short"):
        return CouncilDecision(
            run_id=run_id,
            agent_mode=AgentMode.MULTI,
            binding_epoch=binding_epoch,
            machine_verdict=LLMAction.HOLD,
            final_confidence=0.0,
            final_risk_scale=0.0,
            reason_code="INVALID_CANDIDATE_SIDE",
            reviewer_trace_id=rev_tid,
            critic_trace_id=cri_tid,
            ref_price=ref_price,
        )

    if reviewer is None or critic is None:
        return CouncilDecision(
            run_id=run_id,
            agent_mode=AgentMode.MULTI,
            binding_epoch=binding_epoch,
            machine_verdict=LLMAction.HOLD,
            final_confidence=0.0,
            final_risk_scale=0.0,
            reason_code="MISSING_ROLE_OUTCOME",
            reviewer_trace_id=rev_tid,
            critic_trace_id=cri_tid,
            ref_price=ref_price,
        )

    if reviewer.execution_status != ExecutionStatus.COMPLETED:
        reason_code = "REVIEWER_CANCELLED_EARLY"
    elif reviewer.error_class == ErrorClass.LOW_CONFIDENCE:
        reason_code = "REVIEWER_LOW_CONFIDENCE"
    elif reviewer.error_class != ErrorClass.NONE:
        reason_code = f"REVIEWER_ERROR:{reviewer.error_class.value}"
    elif reviewer.action != candidate_side:
        reason_code = (
            "REVIEWER_OPPOSITE_SIDE"
            if reviewer.action in ("long", "short")
            else "REVIEWER_HOLD"
        )
    elif critic.execution_status != ExecutionStatus.COMPLETED:
        reason_code = "CRITIC_CANCELLED_EARLY"
    elif critic.error_class != ErrorClass.NONE:
        reason_code = f"CRITIC_ERROR:{critic.error_class.value}"
    elif critic.veto is not False:
        reason_code = "CRITIC_VETO"
    else:
        risk_mult = critic.risk_multiplier if critic.risk_multiplier is not None else 0.0
        final_conf = round(min(float(reviewer.confidence), float(critic.confidence)), 6)
        final_scale = round(max(0.0, min(1.0, float(reviewer.risk_scale) * float(risk_mult))), 6)
        return CouncilDecision(
            run_id=run_id,
            agent_mode=AgentMode.MULTI,
            binding_epoch=binding_epoch,
            machine_verdict=LLMAction(candidate_side),
            final_confidence=final_conf,
            final_risk_scale=final_scale,
            reason_code="APPROVED",
            reviewer_trace_id=rev_tid,
            critic_trace_id=cri_tid,
            ref_price=ref_price,
        )

    return CouncilDecision(
        run_id=run_id,
        agent_mode=AgentMode.MULTI,
        binding_epoch=binding_epoch,
        machine_verdict=LLMAction.HOLD,
        final_confidence=0.0,
        final_risk_scale=0.0,
        reason_code=reason_code,
        reviewer_trace_id=rev_tid,
        critic_trace_id=cri_tid,
        ref_price=ref_price,
    )


def _is_reviewer_terminal_reject(outcome: RoleExecutionOutcome, candidate_side: str) -> bool:
    return (
        outcome.execution_status != ExecutionStatus.COMPLETED
        or outcome.error_class != ErrorClass.NONE
        or outcome.action != candidate_side
    )


def _is_critic_terminal_reject(outcome: RoleExecutionOutcome) -> bool:
    return (
        outcome.execution_status != ExecutionStatus.COMPLETED
        or outcome.error_class != ErrorClass.NONE
        or outcome.veto is not False
    )


class CouncilCoordinator:
    """Blind parallel council orchestrator with pre-dispatch gating and bounded tail draining."""

    def __init__(
        self,
        *,
        get_client: Callable[[str], OpenAICompatClient],
        get_breaker: Callable[[str], CircuitBreaker],
        get_budget: Callable[[str], UsageBudgetGuard],
        get_provider_semaphore: Callable[[str], asyncio.Semaphore],
        get_current_epoch: Callable[[], tuple[int | None, int]],
        on_role_audit: Callable[[CouncilJobSnapshot, RoleExecutionOutcome], Awaitable[None]],
        on_role_telemetry: Callable[[CouncilJobSnapshot, RoleExecutionOutcome, bool], None],
        on_clear_in_flight: Callable[[CouncilJobSnapshot], None] | None = None,
        min_confidence: float = 0.55,
        max_bg_tail_slots: int = MAX_HETEROGENEOUS_TAIL_SLOTS,
    ) -> None:
        self._get_client = get_client
        self._get_breaker = get_breaker
        self._get_budget = get_budget
        self._get_provider_semaphore = get_provider_semaphore
        self._get_current_epoch = get_current_epoch
        self._on_role_audit = on_role_audit
        self._on_role_telemetry = on_role_telemetry
        self._on_clear_in_flight = on_clear_in_flight
        self._min_confidence = float(min_confidence)
        self._max_bg_tail_slots = max(1, min(MAX_HETEROGENEOUS_TAIL_SLOTS, int(max_bg_tail_slots)))
        self._bg_tail_tasks: set[asyncio.Task[Any]] = set()

    @property
    def active_tail_count(self) -> int:
        return len(self._bg_tail_tasks)

    async def shutdown(self) -> None:
        tasks = list(self._bg_tail_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._bg_tail_tasks.clear()

    def _clear_in_flight(self, snapshot: CouncilJobSnapshot) -> None:
        if self._on_clear_in_flight is not None:
            try:
                self._on_clear_in_flight(snapshot)
            except Exception:
                logger.debug("清除 PENDING_IN_FLIGHT 回调失败，已忽略。", exc_info=True)

    def _epoch_matches(self, snapshot: CouncilJobSnapshot) -> bool:
        cur_risk_epoch, cur_binding_epoch = self._get_current_epoch()
        return (
            cur_risk_epoch == snapshot.risk_epoch_id
            and cur_binding_epoch == snapshot.binding_epoch
        )

    def _make_local_outcome(
        self,
        *,
        binding: RoleBinding,
        trace_id: str,
        error_class: ErrorClass,
        error_detail: str,
        queue_wait_ms: float,
        rendered_system: str = "",
        rendered_user: str = "",
        execution_status: ExecutionStatus = ExecutionStatus.COMPLETED,
        is_local_fast_fail: bool = True,
    ) -> RoleExecutionOutcome:
        return RoleExecutionOutcome(
            role=binding.role,
            trace_id=trace_id,
            provider=binding.provider,
            prompt=binding.prompt,
            rendered_system=rendered_system,
            rendered_user=rendered_user,
            error_class=error_class,
            error_detail=error_detail,
            action=LLMAction.HOLD.value,
            confidence=0.0,
            risk_scale=0.0,
            veto=True if binding.role == LLMRole.CRITIC else None,
            risk_multiplier=0.0 if binding.role == LLMRole.CRITIC else None,
            is_truncated=False,
            execution_status=execution_status,
            http_status=None,
            queue_wait_ms=queue_wait_ms,
            http_ms=0.0,
            parse_ms=0.0,
            prompt_tokens=0,
            completion_tokens=0,
            parsed_decision=None,
            thinking_text="",
            raw_output="",
            timestamp_utc=datetime.now(UTC),
            is_local_fast_fail=is_local_fast_fail,
        )

    def _outcome_from_completion(
        self,
        *,
        binding: RoleBinding,
        trace_id: str,
        rendered_system: str,
        rendered_user: str,
        queue_wait_ms: float,
        comp: CompletionOutcome,
    ) -> RoleExecutionOutcome:
        now = datetime.now(UTC)
        parsed_dict = comp.payload.model_dump() if comp.payload is not None else None
        if binding.role == LLMRole.CRITIC:
            if (
                comp.error_class == ErrorClass.NONE
                and isinstance(comp.payload, CriticDecisionPayload)
            ):
                return RoleExecutionOutcome(
                    role=LLMRole.CRITIC,
                    trace_id=trace_id,
                    provider=binding.provider,
                    prompt=binding.prompt,
                    rendered_system=rendered_system,
                    rendered_user=rendered_user,
                    error_class=ErrorClass.NONE,
                    error_detail=comp.payload.reason_code,
                    action=LLMAction.HOLD.value,
                    confidence=comp.payload.confidence,
                    risk_scale=0.0,
                    veto=comp.payload.veto,
                    risk_multiplier=comp.payload.risk_multiplier,
                    is_truncated=comp.is_truncated,
                    execution_status=ExecutionStatus.COMPLETED,
                    http_status=comp.http_status,
                    queue_wait_ms=queue_wait_ms,
                    http_ms=comp.http_ms,
                    parse_ms=comp.parse_ms,
                    prompt_tokens=comp.prompt_tokens,
                    completion_tokens=comp.completion_tokens,
                    parsed_decision=parsed_dict,
                    thinking_text=comp.thinking_text,
                    raw_output=comp.raw_output,
                    timestamp_utc=now,
                    is_local_fast_fail=False,
                )
            return RoleExecutionOutcome(
                role=LLMRole.CRITIC,
                trace_id=trace_id,
                provider=binding.provider,
                prompt=binding.prompt,
                rendered_system=rendered_system,
                rendered_user=rendered_user,
                error_class=comp.error_class,
                error_detail=comp.error_detail,
                action=LLMAction.HOLD.value,
                confidence=0.0,
                risk_scale=0.0,
                veto=True,
                risk_multiplier=0.0,
                is_truncated=comp.is_truncated,
                execution_status=ExecutionStatus.COMPLETED,
                http_status=comp.http_status,
                queue_wait_ms=queue_wait_ms,
                http_ms=comp.http_ms,
                parse_ms=comp.parse_ms,
                prompt_tokens=comp.prompt_tokens,
                completion_tokens=comp.completion_tokens,
                parsed_decision=parsed_dict,
                thinking_text=comp.thinking_text,
                raw_output=comp.raw_output,
                timestamp_utc=now,
                is_local_fast_fail=False,
            )

        # Reviewer role
        if comp.error_class in (ErrorClass.NONE, ErrorClass.LOW_CONFIDENCE) and isinstance(
            comp.payload, LLMDecisionPayload
        ):
            is_low = comp.error_class == ErrorClass.LOW_CONFIDENCE
            action = LLMAction.HOLD.value if is_low else comp.payload.action
            risk_scale = (
                0.0 if (is_low or action == LLMAction.HOLD.value) else comp.payload.risk_scale
            )
            reason = comp.error_detail if is_low else comp.payload.reason
            return RoleExecutionOutcome(
                role=LLMRole.REVIEWER,
                trace_id=trace_id,
                provider=binding.provider,
                prompt=binding.prompt,
                rendered_system=rendered_system,
                rendered_user=rendered_user,
                error_class=comp.error_class,
                error_detail=reason,
                action=action,
                confidence=comp.payload.confidence,
                risk_scale=risk_scale,
                veto=None,
                risk_multiplier=None,
                is_truncated=comp.is_truncated,
                execution_status=ExecutionStatus.COMPLETED,
                http_status=comp.http_status,
                queue_wait_ms=queue_wait_ms,
                http_ms=comp.http_ms,
                parse_ms=comp.parse_ms,
                prompt_tokens=comp.prompt_tokens,
                completion_tokens=comp.completion_tokens,
                parsed_decision=parsed_dict,
                thinking_text=comp.thinking_text,
                raw_output=comp.raw_output,
                timestamp_utc=now,
                is_local_fast_fail=False,
            )

        return RoleExecutionOutcome(
            role=LLMRole.REVIEWER,
            trace_id=trace_id,
            provider=binding.provider,
            prompt=binding.prompt,
            rendered_system=rendered_system,
            rendered_user=rendered_user,
            error_class=comp.error_class,
            error_detail=comp.error_detail,
            action=LLMAction.HOLD.value,
            confidence=0.0,
            risk_scale=0.0,
            veto=None,
            risk_multiplier=None,
            is_truncated=comp.is_truncated,
            execution_status=ExecutionStatus.COMPLETED,
            http_status=comp.http_status,
            queue_wait_ms=queue_wait_ms,
            http_ms=comp.http_ms,
            parse_ms=comp.parse_ms,
            prompt_tokens=comp.prompt_tokens,
            completion_tokens=comp.completion_tokens,
            parsed_decision=parsed_dict,
            thinking_text=comp.thinking_text,
            raw_output=comp.raw_output,
            timestamp_utc=now,
            is_local_fast_fail=False,
        )

    async def _invoke_role_http(
        self,
        *,
        binding: RoleBinding,
        trace_id: str,
        rendered_system: str,
        rendered_user: str,
        queue_wait_ms: float,
        use_provider_semaphore: bool,
    ) -> RoleExecutionOutcome:
        client = self._get_client(binding.provider.id)
        min_conf = self._min_confidence if binding.role == LLMRole.REVIEWER else 0.0

        async def _call() -> CompletionOutcome:
            return await client.complete_decision(
                binding.provider,
                system_prompt=rendered_system,
                user_prompt=rendered_user,
                temperature=binding.prompt.temperature,
                max_tokens=binding.prompt.max_tokens,
                allow_thinking=binding.prompt.allow_thinking,
                min_confidence=min_conf,
                role=binding.role,
            )

        if use_provider_semaphore:
            sem = self._get_provider_semaphore(binding.provider.id)
            async with sem:
                comp = await _call()
        else:
            comp = await _call()

        return self._outcome_from_completion(
            binding=binding,
            trace_id=trace_id,
            rendered_system=rendered_system,
            rendered_user=rendered_user,
            queue_wait_ms=queue_wait_ms,
            comp=comp,
        )

    async def _record_role_result(
        self,
        snapshot: CouncilJobSnapshot,
        outcome: RoleExecutionOutcome,
    ) -> None:
        epoch_matches = self._epoch_matches(snapshot)
        if outcome.execution_status == ExecutionStatus.COMPLETED and not outcome.is_local_fast_fail:
            budget = self._get_budget(outcome.provider.id)
            budget.record_tokens(outcome.prompt_tokens + outcome.completion_tokens)
        self._on_role_telemetry(snapshot, outcome, epoch_matches)
        await self._on_role_audit(snapshot, outcome)

    async def _cancel_tail_and_audit(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        tail_task: asyncio.Task[RoleExecutionOutcome],
        binding: RoleBinding,
        trace_id: str,
        rendered_system: str,
        rendered_user: str,
        queue_wait_ms: float,
        reason: str,
    ) -> RoleExecutionOutcome:
        tail_task.cancel()
        try:
            await tail_task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug("取消并发尾任务时捕获异常，已忽略。", exc_info=True)

        est_tokens = estimate_tokens(rendered_system) + estimate_tokens(rendered_user)
        budget = self._get_budget(binding.provider.id)
        budget.record_tokens(est_tokens)

        cancelled_outcome = RoleExecutionOutcome(
            role=binding.role,
            trace_id=trace_id,
            provider=binding.provider,
            prompt=binding.prompt,
            rendered_system=rendered_system,
            rendered_user=rendered_user,
            error_class=ErrorClass.NONE,
            error_detail=reason,
            action=LLMAction.HOLD.value,
            confidence=0.0,
            risk_scale=0.0,
            veto=None,
            risk_multiplier=None,
            is_truncated=False,
            execution_status=ExecutionStatus.CANCELLED_EARLY,
            http_status=None,
            queue_wait_ms=queue_wait_ms,
            http_ms=0.0,
            parse_ms=0.0,
            prompt_tokens=est_tokens,
            completion_tokens=0,
            parsed_decision=None,
            thinking_text="",
            raw_output="",
            timestamp_utc=datetime.now(UTC),
            is_local_fast_fail=True,
        )
        await self._on_role_audit(snapshot, cancelled_outcome)
        return cancelled_outcome

    def _schedule_bg_tail_drain(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        tail_task: asyncio.Task[RoleExecutionOutcome],
    ) -> bool:
        if len(self._bg_tail_tasks) >= self._max_bg_tail_slots:
            return False

        async def _drain() -> None:
            try:
                tail_outcome = await tail_task
                await self._record_role_result(snapshot, tail_outcome)
            except asyncio.CancelledError:
                tail_task.cancel()
                raise
            except Exception:
                logger.exception(
                    "异构并行后台尾任务审计落盘失败：pair=%s run_id=%s",
                    snapshot.pair,
                    snapshot.run_id,
                )

        wrapper = asyncio.create_task(_drain())
        self._bg_tail_tasks.add(wrapper)
        wrapper.add_done_callback(self._bg_tail_tasks.discard)
        return True

    async def execute(self, snapshot: CouncilJobSnapshot) -> CouncilExecutionResult:
        """Execute single-role or blind parallel Reviewer || Critic council."""
        queue_wait_ms = round(max(0.0, (time.monotonic() - snapshot.enqueued_mono) * 1000.0), 2)
        reviewer_binding = snapshot.bindings.get(LLMRole.REVIEWER)
        critic_binding = snapshot.bindings.get(LLMRole.CRITIC)
        is_entry_candidate = snapshot.candidate_side in ("long", "short")

        # Open-position inspection or Single mode: ONLY Reviewer, NEVER Critic
        if snapshot.agent_mode == AgentMode.SINGLE or not is_entry_candidate:
            return await self._execute_reviewer_only(
                snapshot=snapshot,
                reviewer_binding=reviewer_binding,
                queue_wait_ms=queue_wait_ms,
                is_entry_candidate=is_entry_candidate,
            )

        # Multi mode on an entry candidate
        hetero_status = classify_heterogeneity(AgentMode.MULTI, reviewer_binding, critic_binding)
        if hetero_status == HeterogeneityStatus.BLOCKED or (
            reviewer_binding is None or critic_binding is None
        ):
            self._clear_in_flight(snapshot)
            dec = CouncilDecision(
                run_id=snapshot.run_id,
                agent_mode=AgentMode.MULTI,
                binding_epoch=snapshot.binding_epoch,
                machine_verdict=LLMAction.HOLD,
                final_confidence=0.0,
                final_risk_scale=0.0,
                reason_code="HETEROGENEITY_BLOCKED",
                ref_price=snapshot.ref_price,
            )
            llm_dec = LLMDecision.degraded(
                pair=snapshot.pair,
                error_class=ErrorClass.UNAVAILABLE,
                reason=(
                    "多角色议会异构校验未通过（禁止相同 provider_id/model/prompt_hash 三元组）。"
                ),
                trace_id="",
                candle_ts=snapshot.candle_ts,
                prompt_version=reviewer_binding.prompt.version if reviewer_binding else "",
                prompt_hash=reviewer_binding.prompt.prompt_hash if reviewer_binding else "",
                provider_id=reviewer_binding.provider.id if reviewer_binding else "",
            )
            return CouncilExecutionResult(
                decision=dec,
                llm_decision=llm_dec,
                heterogeneity_status=HeterogeneityStatus.BLOCKED,
                reviewer_outcome=None,
                critic_outcome=None,
            )

        return await self._execute_multi_parallel(
            snapshot=snapshot,
            reviewer_binding=reviewer_binding,
            critic_binding=critic_binding,
            hetero_status=hetero_status,
            queue_wait_ms=queue_wait_ms,
        )

    async def _execute_reviewer_only(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        reviewer_binding: RoleBinding | None,
        queue_wait_ms: float,
        is_entry_candidate: bool,
    ) -> CouncilExecutionResult:
        if reviewer_binding is None:
            self._clear_in_flight(snapshot)
            dec = CouncilDecision(
                run_id=snapshot.run_id,
                agent_mode=snapshot.agent_mode,
                binding_epoch=snapshot.binding_epoch,
                machine_verdict=LLMAction.HOLD,
                final_confidence=0.0,
                final_risk_scale=0.0,
                reason_code="MISSING_REVIEWER_BINDING",
                ref_price=snapshot.ref_price,
            )
            llm_dec = LLMDecision.degraded(
                pair=snapshot.pair,
                error_class=ErrorClass.UNAVAILABLE,
                reason="未配置有效的 Reviewer 绑定。",
                candle_ts=snapshot.candle_ts,
            )
            return CouncilExecutionResult(
                decision=dec,
                llm_decision=llm_dec,
                heterogeneity_status=HeterogeneityStatus.SINGLE,
                reviewer_outcome=None,
                critic_outcome=None,
            )

        trace_id = uuid4().hex
        breaker = self._get_breaker(reviewer_binding.provider.id)
        budget = self._get_budget(reviewer_binding.provider.id)

        allowed, cb_state = breaker.allow_request()
        if not allowed:
            reason = f"熔断器处于 {cb_state.value} 状态，已跳过本次远程调用。"
            outcome = self._make_local_outcome(
                binding=reviewer_binding,
                trace_id=trace_id,
                error_class=ErrorClass.CIRCUIT_OPEN,
                error_detail=reason,
                queue_wait_ms=queue_wait_ms,
            )
            await self._record_role_result(snapshot, outcome)
            self._clear_in_flight(snapshot)
            return self._build_single_result(snapshot, outcome, is_entry_candidate)

        budget_ok, budget_msg = budget.check_and_consume_request()
        if not budget_ok:
            outcome = self._make_local_outcome(
                binding=reviewer_binding,
                trace_id=trace_id,
                error_class=ErrorClass.RATE_LIMITED,
                error_detail=budget_msg,
                queue_wait_ms=queue_wait_ms,
            )
            await self._record_role_result(snapshot, outcome)
            self._clear_in_flight(snapshot)
            return self._build_single_result(snapshot, outcome, is_entry_candidate)

        rendered_sys, rendered_usr, missing = render_prompt_pair(
            system_template=reviewer_binding.prompt.system_template,
            user_template=reviewer_binding.prompt.user_template,
            context=snapshot.feature_packet,
            required_vars=list(reviewer_binding.prompt.required_vars),
        )
        if missing:
            err_msg = f"渲染 Prompt 缺少必需变量：{', '.join(missing)}"
            logger.warning(
                "LLM job rejected (missing required prompt vars): pair=%s candle_ts=%s "
                "trace_id=%s missing=%s prompt=%s@%s",
                snapshot.pair,
                snapshot.candle_ts,
                trace_id,
                ",".join(missing),
                reviewer_binding.prompt.profile,
                reviewer_binding.prompt.version,
            )
            outcome = self._make_local_outcome(
                binding=reviewer_binding,
                trace_id=trace_id,
                error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
                error_detail=err_msg,
                queue_wait_ms=queue_wait_ms,
                rendered_system=rendered_sys,
                rendered_user=rendered_usr,
            )
            await self._record_role_result(snapshot, outcome)
            self._clear_in_flight(snapshot)
            return self._build_single_result(snapshot, outcome, is_entry_candidate)

        outcome = await self._invoke_role_http(
            binding=reviewer_binding,
            trace_id=trace_id,
            rendered_system=rendered_sys,
            rendered_user=rendered_usr,
            queue_wait_ms=queue_wait_ms,
            use_provider_semaphore=False,
        )
        await self._record_role_result(snapshot, outcome)
        self._clear_in_flight(snapshot)
        return self._build_single_result(snapshot, outcome, is_entry_candidate)

    def _build_single_result(
        self,
        snapshot: CouncilJobSnapshot,
        outcome: RoleExecutionOutcome,
        is_entry_candidate: bool,
    ) -> CouncilExecutionResult:
        if outcome.error_class == ErrorClass.NONE:
            if is_entry_candidate and outcome.action == snapshot.candidate_side:
                verdict = LLMAction(snapshot.candidate_side)
                final_conf = outcome.confidence
                final_scale = outcome.risk_scale
                reason_code = "APPROVED"
            elif not is_entry_candidate and outcome.action == LLMAction.EXIT.value:
                verdict = LLMAction.HOLD
                final_conf = outcome.confidence
                final_scale = 0.0
                reason_code = "REVIEWER_EXIT"
            elif is_entry_candidate and outcome.action in ("long", "short"):
                verdict = LLMAction.HOLD
                final_conf = 0.0
                final_scale = 0.0
                reason_code = "REVIEWER_OPPOSITE_SIDE"
            else:
                verdict = LLMAction.HOLD
                final_conf = outcome.confidence if outcome.action == LLMAction.HOLD.value else 0.0
                final_scale = 0.0
                reason_code = "REVIEWER_HOLD"
        else:
            verdict = LLMAction.HOLD
            final_conf = (
                outcome.confidence
                if outcome.error_class == ErrorClass.LOW_CONFIDENCE
                else 0.0
            )
            final_scale = 0.0
            reason_code = (
                "REVIEWER_LOW_CONFIDENCE"
                if outcome.error_class == ErrorClass.LOW_CONFIDENCE
                else f"REVIEWER_ERROR:{outcome.error_class.value}"
            )

        decision = CouncilDecision(
            run_id=snapshot.run_id,
            agent_mode=snapshot.agent_mode,
            binding_epoch=snapshot.binding_epoch,
            machine_verdict=verdict,
            final_confidence=final_conf,
            final_risk_scale=final_scale,
            reason_code=reason_code,
            reviewer_trace_id=outcome.trace_id,
            critic_trace_id=None,
            ref_price=snapshot.ref_price,
        )
        llm_decision = LLMDecision(
            pair=snapshot.pair,
            action=outcome.action,
            confidence=outcome.confidence,
            risk_scale=outcome.risk_scale,
            reason=outcome.error_detail,
            trace_id=outcome.trace_id,
            timestamp_utc=outcome.timestamp_utc,
            candle_ts=snapshot.candle_ts,
            prompt_version=outcome.prompt.version,
            prompt_hash=outcome.prompt.prompt_hash,
            provider_id=outcome.provider.id,
            error_class=outcome.error_class,
            is_actionable=outcome.error_class == ErrorClass.NONE,
        )
        return CouncilExecutionResult(
            decision=decision,
            llm_decision=llm_decision,
            heterogeneity_status=HeterogeneityStatus.SINGLE,
            reviewer_outcome=outcome,
            critic_outcome=None,
        )

    async def _short_circuit_multi(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        reviewer_binding: RoleBinding,
        critic_binding: RoleBinding,
        hetero_status: HeterogeneityStatus,
        rev_trace: str,
        cri_trace: str,
        error_class: ErrorClass,
        rev_detail: str,
        cri_detail: str,
        reason_code: str,
        queue_wait_ms: float,
        rev_sys: str = "",
        rev_usr: str = "",
        cri_sys: str = "",
        cri_usr: str = "",
    ) -> CouncilExecutionResult:
        rev_out = self._make_local_outcome(
            binding=reviewer_binding,
            trace_id=rev_trace,
            error_class=error_class,
            error_detail=rev_detail,
            queue_wait_ms=queue_wait_ms,
            rendered_system=rev_sys,
            rendered_user=rev_usr,
        )
        cri_out = self._make_local_outcome(
            binding=critic_binding,
            trace_id=cri_trace,
            error_class=error_class,
            error_detail=cri_detail,
            queue_wait_ms=queue_wait_ms,
            rendered_system=cri_sys,
            rendered_user=cri_usr,
        )
        await self._record_role_result(snapshot, rev_out)
        await self._record_role_result(snapshot, cri_out)
        self._clear_in_flight(snapshot)
        dec = CouncilDecision(
            run_id=snapshot.run_id,
            agent_mode=AgentMode.MULTI,
            binding_epoch=snapshot.binding_epoch,
            machine_verdict=LLMAction.HOLD,
            final_confidence=0.0,
            final_risk_scale=0.0,
            reason_code=reason_code,
            reviewer_trace_id=rev_trace,
            critic_trace_id=cri_trace,
            ref_price=snapshot.ref_price,
        )
        llm_dec = LLMDecision.degraded(
            pair=snapshot.pair,
            error_class=error_class,
            reason=rev_detail,
            trace_id=rev_trace,
            candle_ts=snapshot.candle_ts,
            prompt_version=reviewer_binding.prompt.version,
            prompt_hash=reviewer_binding.prompt.prompt_hash,
            provider_id=reviewer_binding.provider.id,
        )
        return CouncilExecutionResult(
            decision=dec,
            llm_decision=llm_dec,
            heterogeneity_status=hetero_status,
            reviewer_outcome=rev_out,
            critic_outcome=cri_out,
        )

    def _precheck_multi_providers(
        self,
        reviewer_binding: RoleBinding,
        critic_binding: RoleBinding,
    ) -> tuple[ErrorClass, str, str] | None:
        rev_breaker = self._get_breaker(reviewer_binding.provider.id)
        cri_breaker = self._get_breaker(critic_binding.provider.id)
        rev_budget = self._get_budget(reviewer_binding.provider.id)
        cri_budget = self._get_budget(critic_binding.provider.id)

        if not rev_breaker.can_allow():
            return (
                ErrorClass.CIRCUIT_OPEN,
                f"Reviewer Provider（{reviewer_binding.provider.name}）熔断中，已短路取消派发。",
                "PRECHECK_REVIEWER_CIRCUIT_OPEN",
            )
        if not cri_breaker.can_allow():
            return (
                ErrorClass.CIRCUIT_OPEN,
                f"Critic Provider（{critic_binding.provider.name}）熔断中，已短路取消派发。",
                "PRECHECK_CRITIC_CIRCUIT_OPEN",
            )
        if not rev_budget.can_consume_request():
            return (
                ErrorClass.RATE_LIMITED,
                f"Reviewer Provider（{reviewer_binding.provider.name}）限流/配额耗尽，已短路。",
                "PRECHECK_REVIEWER_RATE_LIMITED",
            )
        if not cri_budget.can_consume_request():
            return (
                ErrorClass.RATE_LIMITED,
                f"Critic Provider（{critic_binding.provider.name}）限流/配额耗尽，已短路。",
                "PRECHECK_CRITIC_RATE_LIMITED",
            )
        return None

    def _claim_multi_slots(
        self,
        reviewer_binding: RoleBinding,
        critic_binding: RoleBinding,
    ) -> tuple[ErrorClass, str, str] | None:
        rev_breaker = self._get_breaker(reviewer_binding.provider.id)
        cri_breaker = self._get_breaker(critic_binding.provider.id)
        same_provider = reviewer_binding.provider.id == critic_binding.provider.id
        rev_ok, rev_cb_state = rev_breaker.allow_request()
        cri_ok, cri_cb_state = (
            (rev_ok, rev_cb_state) if same_provider else cri_breaker.allow_request()
        )
        if not (rev_ok and cri_ok):
            detail = (
                f"并发抢占熔断探测槽失败（reviewer={rev_cb_state.value}, "
                f"critic={cri_cb_state.value}），已短路放弃本次派发。"
            )
            return ErrorClass.CIRCUIT_OPEN, detail, "CLAIM_CIRCUIT_OPEN"

        rev_budget = self._get_budget(reviewer_binding.provider.id)
        cri_budget = self._get_budget(critic_binding.provider.id)
        rev_b_ok, rev_b_msg = rev_budget.check_and_consume_request()
        if not rev_b_ok:
            return ErrorClass.RATE_LIMITED, rev_b_msg, "CLAIM_REVIEWER_RATE_LIMITED"
        cri_b_ok, cri_b_msg = cri_budget.check_and_consume_request()
        if not cri_b_ok:
            return ErrorClass.RATE_LIMITED, cri_b_msg, "CLAIM_CRITIC_RATE_LIMITED"
        return None

    async def _handle_terminal_early_reject(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        reviewer_binding: RoleBinding,
        critic_binding: RoleBinding,
        hetero_status: HeterogeneityStatus,
        first_outcome: RoleExecutionOutcome,
        first_is_reviewer: bool,
        tail_task: asyncio.Task[RoleExecutionOutcome],
        rev_trace: str,
        cri_trace: str,
        tail_binding: RoleBinding,
        tail_trace: str,
        tail_sys: str,
        tail_usr: str,
        queue_wait_ms: float,
    ) -> CouncilExecutionResult:
        await self._record_role_result(snapshot, first_outcome)
        self._clear_in_flight(snapshot)

        rev_outcome: RoleExecutionOutcome | None = first_outcome if first_is_reviewer else None
        cri_outcome: RoleExecutionOutcome | None = None if first_is_reviewer else first_outcome
        tail_scheduled = False

        if hetero_status == HeterogeneityStatus.HETEROGENEOUS:
            tail_scheduled = self._schedule_bg_tail_drain(
                snapshot=snapshot,
                tail_task=tail_task,
            )
            if not tail_scheduled:
                cancelled = await self._cancel_tail_and_audit(
                    snapshot=snapshot,
                    tail_task=tail_task,
                    binding=tail_binding,
                    trace_id=tail_trace,
                    rendered_system=tail_sys,
                    rendered_user=tail_usr,
                    queue_wait_ms=queue_wait_ms,
                    reason="异构并行后台尾任务槽已满（上限 4），遇终态拒绝提前取消。",
                )
                if tail_binding.role == LLMRole.CRITIC:
                    cri_outcome = cancelled
                else:
                    rev_outcome = cancelled
        else:
            cancelled = await self._cancel_tail_and_audit(
                snapshot=snapshot,
                tail_task=tail_task,
                binding=tail_binding,
                trace_id=tail_trace,
                rendered_system=tail_sys,
                rendered_user=tail_usr,
                queue_wait_ms=queue_wait_ms,
                reason="同模型双提示词模式遇终态拒绝，立即硬取消尾任务释放单卡算力。",
            )
            if tail_binding.role == LLMRole.CRITIC:
                cri_outcome = cancelled
            else:
                rev_outcome = cancelled

        if first_is_reviewer:
            if first_outcome.error_class == ErrorClass.LOW_CONFIDENCE:
                reason_code = "REVIEWER_LOW_CONFIDENCE"
            elif first_outcome.error_class != ErrorClass.NONE:
                reason_code = f"REVIEWER_ERROR:{first_outcome.error_class.value}"
            elif first_outcome.action in ("long", "short"):
                reason_code = "REVIEWER_OPPOSITE_SIDE"
            else:
                reason_code = "REVIEWER_HOLD"
        elif first_outcome.error_class != ErrorClass.NONE:
            reason_code = f"CRITIC_ERROR:{first_outcome.error_class.value}"
        else:
            reason_code = "CRITIC_VETO"

        decision = CouncilDecision(
            run_id=snapshot.run_id,
            agent_mode=AgentMode.MULTI,
            binding_epoch=snapshot.binding_epoch,
            machine_verdict=LLMAction.HOLD,
            final_confidence=0.0,
            final_risk_scale=0.0,
            reason_code=reason_code,
            reviewer_trace_id=rev_trace,
            critic_trace_id=cri_trace,
            ref_price=snapshot.ref_price,
        )
        primary_err = first_outcome.error_class
        llm_decision = LLMDecision(
            pair=snapshot.pair,
            action=LLMAction.HOLD.value,
            confidence=0.0,
            risk_scale=0.0,
            reason=first_outcome.error_detail or reason_code,
            trace_id=rev_trace,
            timestamp_utc=datetime.now(UTC),
            candle_ts=snapshot.candle_ts,
            prompt_version=reviewer_binding.prompt.version,
            prompt_hash=reviewer_binding.prompt.prompt_hash,
            provider_id=reviewer_binding.provider.id,
            error_class=primary_err,
            is_actionable=primary_err == ErrorClass.NONE,
        )
        return CouncilExecutionResult(
            decision=decision,
            llm_decision=llm_decision,
            heterogeneity_status=hetero_status,
            reviewer_outcome=rev_outcome,
            critic_outcome=cri_outcome,
            tail_task_scheduled=tail_scheduled,
        )

    @staticmethod
    def _build_multi_result(
        *,
        snapshot: CouncilJobSnapshot,
        reviewer_binding: RoleBinding,
        hetero_status: HeterogeneityStatus,
        rev_trace: str,
        rev_outcome: RoleExecutionOutcome | None,
        cri_outcome: RoleExecutionOutcome | None,
    ) -> CouncilExecutionResult:
        decision = synthesize_multi_decision(
            run_id=snapshot.run_id,
            binding_epoch=snapshot.binding_epoch,
            candidate_side=snapshot.candidate_side,
            ref_price=snapshot.ref_price,
            reviewer=rev_outcome,
            critic=cri_outcome,
        )
        approved = decision.machine_verdict.value in ("long", "short")
        err_cls = ErrorClass.NONE
        if rev_outcome and rev_outcome.error_class != ErrorClass.NONE:
            err_cls = rev_outcome.error_class
        elif cri_outcome and cri_outcome.error_class != ErrorClass.NONE:
            err_cls = cri_outcome.error_class

        if approved and rev_outcome is not None:
            reason_text = rev_outcome.error_detail
        elif cri_outcome and cri_outcome.veto is True and cri_outcome.error_detail:
            reason_text = cri_outcome.error_detail
        elif rev_outcome and rev_outcome.error_detail:
            reason_text = rev_outcome.error_detail
        else:
            reason_text = decision.reason_code

        llm_decision = LLMDecision(
            pair=snapshot.pair,
            action=decision.machine_verdict.value,
            confidence=decision.final_confidence,
            risk_scale=decision.final_risk_scale,
            reason=reason_text,
            trace_id=rev_trace,
            timestamp_utc=datetime.now(UTC),
            candle_ts=snapshot.candle_ts,
            prompt_version=reviewer_binding.prompt.version,
            prompt_hash=reviewer_binding.prompt.prompt_hash,
            provider_id=reviewer_binding.provider.id,
            error_class=err_cls,
            is_actionable=err_cls == ErrorClass.NONE,
        )
        return CouncilExecutionResult(
            decision=decision,
            llm_decision=llm_decision,
            heterogeneity_status=hetero_status,
            reviewer_outcome=rev_outcome,
            critic_outcome=cri_outcome,
            tail_task_scheduled=False,
        )

    async def _execute_multi_parallel(
        self,
        *,
        snapshot: CouncilJobSnapshot,
        reviewer_binding: RoleBinding,
        critic_binding: RoleBinding,
        hetero_status: HeterogeneityStatus,
        queue_wait_ms: float,
    ) -> CouncilExecutionResult:
        rev_trace = uuid4().hex
        cri_trace = uuid4().hex

        precheck_err = self._precheck_multi_providers(reviewer_binding, critic_binding)
        if precheck_err is not None:
            err_cls, detail, reason_code = precheck_err
            return await self._short_circuit_multi(
                snapshot=snapshot,
                reviewer_binding=reviewer_binding,
                critic_binding=critic_binding,
                hetero_status=hetero_status,
                rev_trace=rev_trace,
                cri_trace=cri_trace,
                error_class=err_cls,
                rev_detail=detail,
                cri_detail=detail,
                reason_code=reason_code,
                queue_wait_ms=queue_wait_ms,
            )

        rev_sys, rev_usr, rev_missing = render_prompt_pair(
            system_template=reviewer_binding.prompt.system_template,
            user_template=reviewer_binding.prompt.user_template,
            context=snapshot.feature_packet,
            required_vars=list(reviewer_binding.prompt.required_vars),
        )
        cri_sys, cri_usr, cri_missing = render_prompt_pair(
            system_template=critic_binding.prompt.system_template,
            user_template=critic_binding.prompt.user_template,
            context=snapshot.feature_packet,
            required_vars=list(critic_binding.prompt.required_vars),
        )
        if rev_missing or cri_missing:
            rev_err = (
                f"渲染 Prompt 缺少必需变量：{', '.join(rev_missing)}"
                if rev_missing
                else "因对端角色缺少必需变量取消派发。"
            )
            cri_err = (
                f"渲染 Prompt 缺少必需变量：{', '.join(cri_missing)}"
                if cri_missing
                else "因对端角色缺少必需变量取消派发。"
            )
            return await self._short_circuit_multi(
                snapshot=snapshot,
                reviewer_binding=reviewer_binding,
                critic_binding=critic_binding,
                hetero_status=hetero_status,
                rev_trace=rev_trace,
                cri_trace=cri_trace,
                error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
                rev_detail=rev_err,
                cri_detail=cri_err,
                reason_code="MISSING_REQUIRED_VARS",
                queue_wait_ms=queue_wait_ms,
                rev_sys=rev_sys,
                rev_usr=rev_usr,
                cri_sys=cri_sys,
                cri_usr=cri_usr,
            )

        claim_err = self._claim_multi_slots(reviewer_binding, critic_binding)
        if claim_err is not None:
            err_cls, detail, reason_code = claim_err
            return await self._short_circuit_multi(
                snapshot=snapshot,
                reviewer_binding=reviewer_binding,
                critic_binding=critic_binding,
                hetero_status=hetero_status,
                rev_trace=rev_trace,
                cri_trace=cri_trace,
                error_class=err_cls,
                rev_detail=detail,
                cri_detail=detail,
                reason_code=reason_code,
                queue_wait_ms=queue_wait_ms,
            )

        use_sem = hetero_status == HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT
        rev_task = asyncio.create_task(
            self._invoke_role_http(
                binding=reviewer_binding,
                trace_id=rev_trace,
                rendered_system=rev_sys,
                rendered_user=rev_usr,
                queue_wait_ms=queue_wait_ms,
                use_provider_semaphore=use_sem,
            )
        )
        cri_task = asyncio.create_task(
            self._invoke_role_http(
                binding=critic_binding,
                trace_id=cri_trace,
                rendered_system=cri_sys,
                rendered_user=cri_usr,
                queue_wait_ms=queue_wait_ms,
                use_provider_semaphore=use_sem,
            )
        )

        done, pending = await asyncio.wait(
            {rev_task, cri_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if not pending:
            rev_outcome = rev_task.result()
            cri_outcome = cri_task.result()
            await self._record_role_result(snapshot, rev_outcome)
            await self._record_role_result(snapshot, cri_outcome)
            self._clear_in_flight(snapshot)
        else:
            first_task = next(iter(done))
            tail_task = next(iter(pending))
            first_outcome = first_task.result()
            first_is_reviewer = first_task is rev_task
            is_reject = (
                _is_reviewer_terminal_reject(first_outcome, snapshot.candidate_side)
                if first_is_reviewer
                else _is_critic_terminal_reject(first_outcome)
            )
            if is_reject:
                return await self._handle_terminal_early_reject(
                    snapshot=snapshot,
                    reviewer_binding=reviewer_binding,
                    critic_binding=critic_binding,
                    hetero_status=hetero_status,
                    first_outcome=first_outcome,
                    first_is_reviewer=first_is_reviewer,
                    tail_task=tail_task,
                    rev_trace=rev_trace,
                    cri_trace=cri_trace,
                    tail_binding=critic_binding if first_is_reviewer else reviewer_binding,
                    tail_trace=cri_trace if first_is_reviewer else rev_trace,
                    tail_sys=cri_sys if first_is_reviewer else rev_sys,
                    tail_usr=cri_usr if first_is_reviewer else rev_usr,
                    queue_wait_ms=queue_wait_ms,
                )

            second_outcome = await tail_task
            rev_outcome = first_outcome if first_is_reviewer else second_outcome
            cri_outcome = second_outcome if first_is_reviewer else first_outcome
            await self._record_role_result(snapshot, first_outcome)
            await self._record_role_result(snapshot, second_outcome)
            self._clear_in_flight(snapshot)

        return self._build_multi_result(
            snapshot=snapshot,
            reviewer_binding=reviewer_binding,
            hetero_status=hetero_status,
            rev_trace=rev_trace,
            rev_outcome=rev_outcome,
            cri_outcome=cri_outcome,
        )
