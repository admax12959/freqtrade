# ruff: noqa: RUF001
"""Role-polymorphic Offline A/B Replay Evaluation Runner and Cold-Start Service."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import orjson

from freqtrade.constants import Config
from freqtrade.llm.attribution import (
    COUNTERFACTUAL_NOTE_ZH,
    DEFAULT_TAKER_FEE,
    compute_raw_forward_returns_for_rows,
)
from freqtrade.llm.client import OpenAICompatClient, ProviderRuntimeConfig
from freqtrade.llm.prompts import (
    PromptBundle,
    compute_activation_key,
    normalize_endpoint_scope,
    render_prompt_pair,
)
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    ColdStartStatusOut,
    CriticDecisionPayload,
    ErrorClass,
    EvalCertificateOut,
    EvalRunCreate,
    EvalRunOut,
    ForwardStatus,
    GateCheckOut,
    LLMDecisionPayload,
    LLMRole,
)


logger = logging.getLogger(__name__)

MIN_LIVE_CERT_SAMPLES = 20
REVIEWER_ACTION_RATE_MIN = 0.05
REVIEWER_ACTION_RATE_MAX = 0.95
CRITIC_VETO_RATE_MIN = 0.05
CRITIC_VETO_RATE_MAX = 0.60

_JSON_ERROR_CLASSES = frozenset(
    {
        ErrorClass.INVALID_JSON.value,
        ErrorClass.SCHEMA_VALIDATION_ERROR.value,
        ErrorClass.THINKING_TRUNCATED.value,
    }
)


class ColdStartError(ValueError):
    """Typed fail-closed error for cold-start Path A / Path B violations."""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _is_finite_num(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _score_directional_hit(action: str, ret: float | None) -> bool | None:
    if ret is None or not _is_finite_num(ret) or action not in ("long", "short"):
        return None
    return (action == "long" and float(ret) > 0) or (action == "short" and float(ret) < 0)


def _compute_net_ret_4_bps(
    candidate_side: str,
    raw_ret_4: float | None,
    *,
    fee_stress_multiplier: float = 1.5,
    base_taker_fee: float = DEFAULT_TAKER_FEE,
) -> float | None:
    """Compute single-sample 1.5x fee-stressed net return in bps on candidate_side."""
    if candidate_side not in ("long", "short") or not _is_finite_num(raw_ret_4):
        return None
    dir_sign = 1.0 if candidate_side == "long" else -1.0
    stressed_fee = float(fee_stress_multiplier) * 2.0 * float(base_taker_fee)
    return round((dir_sign * float(raw_ret_4) - stressed_fee) * 10_000.0, 2)


def _score_sim_pnl_bps(
    action: str,
    raw_ret_4: float | None,
    *,
    fee_stress_multiplier: float,
    base_taker_fee: float = DEFAULT_TAKER_FEE,
) -> float | None:
    """Compute fee-stressed simulated PnL in bps on unsigned pre-fee raw_ret_4."""
    if not _is_finite_num(raw_ret_4):
        return None
    if action not in ("long", "short"):
        return 0.0
    side = 1.0 if action == "long" else -1.0
    stressed_fee = 2.0 * base_taker_fee * fee_stress_multiplier
    return round(((side * float(raw_ret_4)) - stressed_fee) * 10_000.0, 2)


def _is_scored_sample(sample: dict[str, Any]) -> bool:
    c_side = str(sample.get("candidate_side") or "").lower()
    if c_side not in ("long", "short"):
        return False
    fwd_status = str(sample.get("forward_status") or "")
    if fwd_status and fwd_status != ForwardStatus.MATERIALIZED.value:
        return False
    return _is_finite_num(sample.get("forward_ret_4"))


def _sample_net_ret_4_bps(sample: dict[str, Any]) -> float | None:
    if _is_finite_num(sample.get("net_ret_4_bps")):
        return float(sample["net_ret_4_bps"])
    return _compute_net_ret_4_bps(
        str(sample.get("candidate_side") or "").lower(),
        sample.get("forward_ret_4"),
    )


def _summarize_arm(
    samples: list[dict[str, Any]],
    *,
    role: LLMRole | str = LLMRole.REVIEWER,
) -> dict[str, Any]:
    norm_role = LLMRole(role.value if isinstance(role, LLMRole) else str(role or "reviewer"))
    total = len(samples)
    if total == 0:
        return {
            "role": norm_role.value,
            "samples": 0,
            "scored_samples": 0,
            "json_valid_rate": 0.0,
            "json_error_rate": 1.0,
            "latency_p50_ms": 0.0,
            "latency_p95_ms": 0.0,
            "hit_rate_1": None,
            "hit_rate_4": None,
            "hit_rate_12": None,
            "avg_sim_pnl_bps": None,
            "total_sim_pnl_bps": 0.0,
            "action_rate": None,
            "filter_alpha_bps": None,
            "all_candidate_mean_bps": None,
            "approved_mean_bps": None,
            "veto_rate": None,
            "veto_alpha_bps": None,
        }

    json_errors = sum(1 for s in samples if str(s.get("error_class") or "") in _JSON_ERROR_CLASSES)
    latencies = sorted(float(s.get("total_ms") or 0.0) for s in samples)
    p50 = latencies[int(0.50 * (total - 1))]
    p95 = latencies[int(0.95 * (total - 1))]

    def _hit_rate(key: str) -> float | None:
        vals = [s[key] for s in samples if s.get(key) is not None]
        return round(sum(1 for v in vals if v) / len(vals), 4) if vals else None

    pnls = [float(s["sim_pnl_bps"]) for s in samples if _is_finite_num(s.get("sim_pnl_bps"))]
    scored = [s for s in samples if _is_scored_sample(s)]
    scored_n = len(scored)

    all_bps: list[float] = []
    approved_bps: list[float] = []
    vetoed_bps: list[float] = []
    non_vetoed_bps: list[float] = []
    approved_cnt = 0
    vetoed_cnt = 0

    for s in scored:
        c_side = str(s["candidate_side"]).lower()
        net_bps = _sample_net_ret_4_bps(s)
        if net_bps is None:
            continue
        all_bps.append(net_bps)
        err_ok = str(s.get("error_class") or "") == ErrorClass.NONE.value
        if norm_role == LLMRole.REVIEWER:
            raw_act = str(s.get("action") or "hold").lower()
            # Reviewer opposite-side output is normalized to hold per spec §3.2
            eff_act = raw_act if raw_act == c_side else "hold"
            if err_ok and eff_act == c_side:
                approved_cnt += 1
                approved_bps.append(net_bps)
        else:
            raw_veto = s.get("veto")
            if err_ok and raw_veto is not None:
                if bool(raw_veto):
                    vetoed_cnt += 1
                    vetoed_bps.append(net_bps)
                else:
                    non_vetoed_bps.append(net_bps)

    all_mean = round(sum(all_bps) / len(all_bps), 4) if all_bps else None
    approved_mean = round(sum(approved_bps) / len(approved_bps), 4) if approved_bps else None
    action_rate = (
        round(approved_cnt / scored_n, 4)
        if norm_role == LLMRole.REVIEWER and scored_n > 0
        else None
    )
    filter_alpha_bps = (
        round(approved_mean - all_mean, 4)
        if norm_role == LLMRole.REVIEWER and approved_mean is not None and all_mean is not None
        else None
    )

    veto_rate = (
        round(vetoed_cnt / scored_n, 4) if norm_role == LLMRole.CRITIC and scored_n > 0 else None
    )
    veto_alpha_bps = (
        round((sum(non_vetoed_bps) / len(non_vetoed_bps)) - (sum(vetoed_bps) / len(vetoed_bps)), 4)
        if norm_role == LLMRole.CRITIC and non_vetoed_bps and vetoed_bps
        else None
    )

    return {
        "role": norm_role.value,
        "samples": total,
        "scored_samples": scored_n,
        "json_valid_rate": round(1.0 - (json_errors / total), 4),
        "json_error_rate": round(json_errors / total, 4),
        "latency_p50_ms": round(p50, 2),
        "latency_p95_ms": round(p95, 2),
        "hit_rate_1": _hit_rate("hit_1"),
        "hit_rate_4": _hit_rate("hit_4"),
        "hit_rate_12": _hit_rate("hit_12"),
        "avg_sim_pnl_bps": round(sum(pnls) / len(pnls), 2) if pnls else None,
        "total_sim_pnl_bps": round(sum(pnls), 2) if pnls else 0.0,
        "action_rate": action_rate,
        "filter_alpha_bps": filter_alpha_bps,
        "all_candidate_mean_bps": all_mean,
        "approved_mean_bps": approved_mean,
        "veto_rate": veto_rate,
        "veto_alpha_bps": veto_alpha_bps,
    }


def _make_gate(code: str, actual: Any, threshold: Any, passed: bool) -> GateCheckOut:
    is_bad_float = isinstance(actual, float) and not math.isfinite(actual)
    safe_actual = None if is_bad_float else actual
    return GateCheckOut(
        code=code,
        actual=safe_actual,
        threshold=threshold,
        verdict="PASS" if passed else "FAIL",
    )


def _eval_reviewer_gates(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any] | None,
    label: str,
) -> tuple[list[GateCheckOut], list[str]]:
    target = arm_b if arm_b is not None else arm_a
    checks: list[GateCheckOut] = []
    reasons: list[str] = []

    ar = target.get("action_rate")
    ar_ok = _is_finite_num(ar) and REVIEWER_ACTION_RATE_MIN <= float(ar) <= REVIEWER_ACTION_RATE_MAX
    checks.append(
        _make_gate(
            "REVIEWER_ACTION_RATE_BOUNDS",
            ar,
            [REVIEWER_ACTION_RATE_MIN, REVIEWER_ACTION_RATE_MAX],
            ar_ok,
        )
    )
    if not ar_ok:
        reasons.append(
            f"{label} action_rate={ar} 超出允许区间 "
            f"[{REVIEWER_ACTION_RATE_MIN}, {REVIEWER_ACTION_RATE_MAX}]。"
        )

    fa = target.get("filter_alpha_bps")
    fa_ok = _is_finite_num(fa) and float(fa) >= 0.0
    checks.append(_make_gate("REVIEWER_FILTER_ALPHA_BPS", fa, 0.0, fa_ok))
    if not fa_ok:
        reasons.append(f"{label} filter_alpha_bps={fa} 低于 0.0 或无效。")

    if arm_b is not None:
        fa_a = arm_a.get("filter_alpha_bps")
        fa_b = arm_b.get("filter_alpha_bps")
        delta = (
            round(float(fa_b) - float(fa_a), 4)
            if (_is_finite_num(fa_a) and _is_finite_num(fa_b))
            else None
        )
        delta_ok = _is_finite_num(delta) and float(delta) >= 0.0
        checks.append(_make_gate("AB_DELTA_BPS", delta, 0.0, delta_ok))
        if not delta_ok:
            reasons.append(f"Arm B 相对 Arm A 的 delta_bps={delta} 为负或无效。")
    return checks, reasons


def _eval_critic_gates(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any] | None,
    label: str,
) -> tuple[list[GateCheckOut], list[str]]:
    target = arm_b if arm_b is not None else arm_a
    checks: list[GateCheckOut] = []
    reasons: list[str] = []

    vr = target.get("veto_rate")
    vr_ok = _is_finite_num(vr) and CRITIC_VETO_RATE_MIN <= float(vr) <= CRITIC_VETO_RATE_MAX
    checks.append(
        _make_gate(
            "CRITIC_VETO_RATE_BOUNDS",
            vr,
            [CRITIC_VETO_RATE_MIN, CRITIC_VETO_RATE_MAX],
            vr_ok,
        )
    )
    if not vr_ok:
        reasons.append(
            f"{label} veto_rate={vr} 超出允许区间 "
            f"[{CRITIC_VETO_RATE_MIN}, {CRITIC_VETO_RATE_MAX}]。"
        )

    va = target.get("veto_alpha_bps")
    va_ok = _is_finite_num(va) and float(va) >= 0.0
    checks.append(_make_gate("CRITIC_VETO_ALPHA_BPS", va, 0.0, va_ok))
    if not va_ok:
        reasons.append(f"{label} veto_alpha_bps={va} 低于 0.0 或无效。")

    if arm_b is not None:
        va_a = arm_a.get("veto_alpha_bps")
        va_b = arm_b.get("veto_alpha_bps")
        delta = (
            round(float(va_b) - float(va_a), 4)
            if (_is_finite_num(va_a) and _is_finite_num(va_b))
            else None
        )
        delta_ok = _is_finite_num(delta) and float(delta) >= 0.0
        checks.append(_make_gate("AB_DELTA_BPS", delta, 0.0, delta_ok))
        if not delta_ok:
            reasons.append(f"Arm B 相对 Arm A 的 veto_alpha delta_bps={delta} 为负或无效。")
    return checks, reasons


def evaluate_role_promotion_gates(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any] | None,
    *,
    role: LLMRole | str = LLMRole.REVIEWER,
    min_samples: int = MIN_LIVE_CERT_SAMPLES,
    max_json_error_rate: float = 0.05,
) -> tuple[bool, list[str], list[GateCheckOut]]:
    """Evaluate strict §3.2 role-polymorphic promotion gates (fail-closed on None/NaN)."""
    norm_role = LLMRole(role.value if isinstance(role, LLMRole) else str(role or "reviewer"))
    target = arm_b if arm_b is not None else arm_a
    label = "Arm B" if arm_b is not None else "Arm A"
    reasons: list[str] = []
    checks: list[GateCheckOut] = []

    raw_scored = target.get("scored_samples", target.get("samples"))
    scored_ok = _is_finite_num(raw_scored) and int(raw_scored) >= int(min_samples)
    checks.append(_make_gate("MIN_SCORED_SAMPLES", raw_scored, int(min_samples), scored_ok))
    if not scored_ok:
        reasons.append(f"{label} 有效计分样本数 {raw_scored} 低于门槛 {min_samples}。")

    raw_jerr = target.get("json_error_rate")
    jerr_ok = _is_finite_num(raw_jerr) and float(raw_jerr) <= float(max_json_error_rate)
    checks.append(_make_gate("MAX_JSON_ERROR_RATE", raw_jerr, float(max_json_error_rate), jerr_ok))
    if not jerr_ok:
        reasons.append(
            f"{label} JSON 错误率 {raw_jerr} 超过上限 {max_json_error_rate:.2%} 或无效。"
        )

    role_checks, role_reasons = (
        _eval_reviewer_gates(arm_a, arm_b, label)
        if norm_role == LLMRole.REVIEWER
        else _eval_critic_gates(arm_a, arm_b, label)
    )
    checks.extend(role_checks)
    reasons.extend(role_reasons)

    all_passed = all(c.verdict == "PASS" for c in checks)
    if all_passed and not reasons:
        reasons.append(f"{label} 通过全部 {norm_role.value} 角色晋级门禁。")
    return all_passed, reasons, checks


def evaluate_promotion_gates(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any] | None,
    *,
    min_samples: int,
    max_json_error_rate: float,
    role: LLMRole | str | None = None,
    return_details: bool = False,
) -> tuple[bool, list[str]] | tuple[bool, list[str], list[GateCheckOut]]:
    """Evaluate promotion gates (role-polymorphic v2 with legacy 2-tuple compat)."""
    use_v2 = return_details or role is not None or "scored_samples" in arm_a
    if use_v2:
        eff_role = role if role is not None else arm_a.get("role", LLMRole.REVIEWER.value)
        passed, reasons, details = evaluate_role_promotion_gates(
            arm_a,
            arm_b,
            role=eff_role,
            min_samples=min_samples,
            max_json_error_rate=max_json_error_rate,
        )
        if return_details:
            return passed, reasons, details
        return passed, reasons

    # Legacy minimal-dict compat (test_llm_api_attribution_eval.py)
    reasons: list[str] = []
    target = arm_b if arm_b is not None else arm_a
    label = "Arm B" if arm_b is not None else "Arm A"

    if int(target["samples"]) < min_samples:
        reasons.append(f"{label} 有效样本数 {target['samples']} 低于门槛 {min_samples}。")
    if float(target["json_error_rate"]) > max_json_error_rate:
        reasons.append(
            f"{label} JSON 错误率 {target['json_error_rate']:.2%} "
            f"超过上限 {max_json_error_rate:.2%}。"
        )
    if arm_b is not None:
        delta = float(arm_b.get("total_sim_pnl_bps") or 0.0) - float(
            arm_a.get("total_sim_pnl_bps") or 0.0
        )
        if delta < 0:
            reasons.append(f"Arm B 压力测试净收益相对 Arm A 为负（{delta:+.2f} bps）。")

    if not reasons:
        reasons.append(f"{label} 通过全部晋级门槛（样本数、JSON 合法率与成本压力测试）。")
        return True, reasons
    return False, reasons


def _compute_binding_activation_key(
    *,
    quant_strategy: str,
    timeframe: str,
    role: LLMRole,
    prompt: PromptBundle,
    provider: ProviderRuntimeConfig,
) -> str:
    eff_max_tokens = min(int(prompt.max_tokens), int(provider.max_tokens))
    return compute_activation_key(
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        prompt_hash=prompt.prompt_hash,
        resolved_model_id=provider.model.strip(),
        provider_endpoint_scope=normalize_endpoint_scope(provider.base_url),
        response_format_mode=provider.response_format_mode,
        send_chat_template_kwargs=provider.send_chat_template_kwargs,
        effective_max_tokens=eff_max_tokens,
        role=role,
    )


def get_cold_start_status(
    store: LLMStore,
    config: Config,
    *,
    quant_strategy: str,
    role: LLMRole | str,
    activation_key: str | None = None,
) -> ColdStartStatusOut:
    """Compute live cold-start Path A (dryrun) and Path B (one-shot override) eligibility."""
    norm_role = LLMRole(role.value if isinstance(role, LLMRole) else str(role))
    live_scored = store.get_scored_sample_count(quant_strategy)
    user_data_dir = Path(config.get("user_data_dir") or "user_data")
    dry_info = store.pull_sibling_dryrun_data(
        user_data_dir=user_data_dir,
        quant_strategy=quant_strategy,
        activation_key=activation_key,
        limit=1,
    )
    has_live_or_override = store.has_live_or_override_cert(quant_strategy, norm_role)

    conn = store._open_readonly()
    try:
        row = conn.execute(
            """
            SELECT 1 FROM llm_eval_certificates
            WHERE quant_strategy = ? AND role = ?
              AND source_env = 'cold_start_override' AND passed = 1
            LIMIT 1
            """,
            (quant_strategy, norm_role.value),
        ).fetchone()
        path_b_used = row is not None
    finally:
        conn.close()

    path_b_eligible = (live_scored < MIN_LIVE_CERT_SAMPLES) and (not has_live_or_override)
    return ColdStartStatusOut(
        live_scored_samples=live_scored,
        path_a_dryrun_available=bool(dry_info.get("available")),
        path_a_dryrun_samples=int(dry_info.get("scored_sample_count") or 0),
        path_a_has_matching_cert=dry_info.get("matching_certificate") is not None,
        path_b_eligible=path_b_eligible,
        path_b_used=path_b_used,
    )


def import_dryrun_certificate(
    store: LLMStore,
    config: Config,
    *,
    quant_strategy: str,
    timeframe: str,
    role: LLMRole | str,
    prompt_version_id: str,
    provider_id: str,
    audit_reason: str = "",
) -> EvalCertificateOut:
    """Cold-start Path A: import matching PASS certificate from sibling llm_audit.dryrun.sqlite."""
    norm_role = LLMRole(role.value if isinstance(role, LLMRole) else str(role))
    prompt = store.get_prompt_bundle(prompt_version_id)
    provider = store.get_provider_runtime(provider_id)
    if prompt is None or provider is None:
        raise ColdStartError(
            "BINDING_TARGET_NOT_FOUND", "指定的 Prompt 或 Provider 不存在。", status_code=404
        )

    act_key = _compute_binding_activation_key(
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        role=norm_role,
        prompt=prompt,
        provider=provider,
    )
    user_data_dir = Path(config.get("user_data_dir") or "user_data")
    dry_info = store.pull_sibling_dryrun_data(
        user_data_dir=user_data_dir,
        quant_strategy=quant_strategy,
        activation_key=act_key,
        limit=1,
    )
    if dry_info.get("migration_required"):
        raise ColdStartError(
            "DRYRUN_MIGRATION_REQUIRED",
            "同目录模拟盘数据库版本低于 v2，请先启动一次模拟盘完成 schema 迁移后再导入。",
            status_code=409,
        )
    if not dry_info.get("available"):
        raise ColdStartError(
            "DRYRUN_DB_UNAVAILABLE",
            "未找到可用的同目录模拟盘数据库（llm_audit.dryrun.sqlite）。",
            status_code=409,
        )
    matched: EvalCertificateOut | None = dry_info.get("matching_certificate")
    if matched is None or not matched.passed:
        raise ColdStartError(
            "DRYRUN_CERT_NOT_FOUND",
            "模拟盘数据库中未找到与当前 activation_key 匹配的 PASS 评测凭证。",
            status_code=409,
        )

    return store.append_eval_certificate(
        activation_key=act_key,
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        role=norm_role,
        prompt_version_id=prompt.id,
        prompt_hash=prompt.prompt_hash,
        resolved_model_id=provider.model.strip(),
        provider_endpoint_scope=normalize_endpoint_scope(provider.base_url),
        source_env="dry_run",
        passed=True,
        eval_run_id=matched.eval_run_id,
        audit_reason=str(audit_reason or "").strip() or "imported_from_dryrun",
        metrics=dict(matched.metrics),
    )


def activate_cold_start_override(
    store: LLMStore,
    config: Config,
    *,
    quant_strategy: str,
    timeframe: str,
    role: LLMRole | str,
    prompt_version_id: str,
    provider_id: str,
    audit_reason: str,
) -> EvalCertificateOut:
    """Cold-start Path B: one-shot override when live samples < 20 and no prior cert exists."""
    del config  # reserved for signature consistency with cold-start service
    reason = str(audit_reason or "").strip()
    if not reason:
        raise ColdStartError(
            "AUDIT_REASON_REQUIRED",
            "启用一次性冷启动首发通道必须填写非空 audit_reason。",
            status_code=400,
        )

    norm_role = LLMRole(role.value if isinstance(role, LLMRole) else str(role))
    prompt = store.get_prompt_bundle(prompt_version_id)
    provider = store.get_provider_runtime(provider_id)
    if prompt is None or provider is None:
        raise ColdStartError(
            "BINDING_TARGET_NOT_FOUND", "指定的 Prompt 或 Provider 不存在。", status_code=404
        )

    live_scored = store.get_scored_sample_count(quant_strategy)
    if live_scored >= MIN_LIVE_CERT_SAMPLES:
        raise ColdStartError(
            "COLD_START_EXHAUSTED",
            f"实盘已累计 {live_scored} 条可计分样本（>= 20），路径 B 已永久关闭，请执行完整 Eval。",
            status_code=409,
        )
    if store.has_live_or_override_cert(quant_strategy, norm_role):
        raise ColdStartError(
            "COLD_START_EXHAUSTED",
            f"策略 {quant_strategy} 的 {norm_role.value} 已有历史凭证，不可复用路径 B。",
            status_code=409,
        )

    act_key = _compute_binding_activation_key(
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        role=norm_role,
        prompt=prompt,
        provider=provider,
    )
    return store.append_eval_certificate(
        activation_key=act_key,
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        role=norm_role,
        prompt_version_id=prompt.id,
        prompt_hash=prompt.prompt_hash,
        resolved_model_id=provider.model.strip(),
        provider_endpoint_scope=normalize_endpoint_scope(provider.base_url),
        source_env="cold_start_override",
        passed=True,
        eval_run_id=None,
        audit_reason=reason,
        metrics={"live_scored_samples_at_override": live_scored},
    )


class EvalRunner:
    """Concurrency=1 background replay runner with role-polymorphic gates and live-GPU yield."""

    def __init__(
        self,
        store: LLMStore,
        config: Config,
        ssrf_policy: SSRFPolicy,
        *,
        is_live_busy_fn: Callable[[], bool] | None = None,
        live_base_url_fn: Callable[[], str | None] | None = None,
        live_base_urls_fn: Callable[[], set[str]] | None = None,
        manager: Any | None = None,
        client_factory: Callable[[], OpenAICompatClient] | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._ssrf_policy = ssrf_policy
        self._is_live_busy = is_live_busy_fn or (lambda: False)
        self._live_base_url = live_base_url_fn or (lambda: None)
        self._live_base_urls = live_base_urls_fn
        self._manager = manager
        self._client_factory = client_factory or (
            lambda: OpenAICompatClient(ssrf_policy=self._ssrf_policy)
        )
        self._lock = threading.Lock()
        self._active_run_id: str | None = None
        self._cancel_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}

    def _active_live_scopes(self) -> set[str]:
        raw_urls: set[str] = set()
        if self._manager is not None and hasattr(self._manager, "active_base_urls"):
            raw_urls.update(self._manager.active_base_urls())
        if self._live_base_urls is not None:
            raw_urls.update(self._live_base_urls())
        single_url = self._live_base_url()
        if single_url:
            raw_urls.add(single_url)
        return {normalize_endpoint_scope(u) for u in raw_urls if u}

    def _fetch_replay_rows_live(
        self,
        req: EvalRunCreate,
        quant_strategy: str,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Query decision_runs LEFT JOIN llm_audit_logs; fallback to legacy audit rows if needed."""
        clauses = [
            "dr.candidate_side IN ('long', 'short')",
            "dr.forward_status = 'materialized'",
            "dr.forward_ret_4 IS NOT NULL",
        ]
        params: list[Any] = []
        if quant_strategy:
            clauses.append("dr.quant_strategy = ?")
            params.append(quant_strategy)
        if req.pair:
            clauses.append("dr.pair = ?")
            params.append(req.pair)
        if req.since:
            clauses.append("dr.ts_utc >= ?")
            params.append(req.since)
        if req.until:
            clauses.append("dr.ts_utc <= ?")
            params.append(req.until)

        conn = self._store._open_readonly()
        try:
            sql = (
                "SELECT dr.run_id, dr.ts_utc, dr.quant_strategy, dr.pair, dr.timeframe, "
                "       dr.candle_ts, dr.candidate_side, dr.ref_price, "
                "       dr.forward_status, dr.forward_ret_1, dr.forward_ret_4, dr.forward_ret_12, "
                "       COALESCE(dr.reviewer_trace_id, dr.critic_trace_id) AS trace_id, "
                "       al.input_snapshot_json "
                "FROM decision_runs dr "
                "LEFT JOIN llm_audit_logs al "
                "  ON al.trace_id = COALESCE(dr.reviewer_trace_id, dr.critic_trace_id) "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY dr.candle_ts DESC LIMIT ?"
            )
            db_rows = conn.execute(sql, [*params, req.limit]).fetchall()
            rows = [dict(r) for r in db_rows]
        finally:
            conn.close()

        if rows:
            return rows, False

        # Phase 2 backward-compat fallback ONLY for legacy un-strategied runs
        if req.quant_strategy is None and req.role is None:
            legacy_rows = self._store.fetch_raw_audit_rows(
                pair=req.pair,
                since=req.since,
                until=req.until,
                limit=req.limit,
            )
            if legacy_rows:
                return legacy_rows, True
        return [], False

    def _fetch_replay_rows_dryrun(
        self,
        req: EvalRunCreate,
        quant_strategy: str,
    ) -> list[dict[str, Any]]:
        if not quant_strategy:
            raise ColdStartError(
                "STRATEGY_REQUIRED",
                "使用 dry_run 快照源执行 Eval 时必须指定 quant_strategy。",
                status_code=400,
            )
        user_data_dir = Path(self._config.get("user_data_dir") or "user_data")
        dry_info = self._store.pull_sibling_dryrun_data(
            user_data_dir=user_data_dir,
            quant_strategy=quant_strategy,
            limit=req.limit,
        )
        if dry_info.get("migration_required"):
            raise ColdStartError(
                "DRYRUN_MIGRATION_REQUIRED",
                "同目录模拟盘数据库版本低于 v2，请先完成模拟盘迁移后再借用快照。",
                status_code=409,
            )
        if not dry_info.get("available"):
            raise ColdStartError(
                "DRYRUN_DB_UNAVAILABLE",
                "未找到可用的同目录模拟盘数据库（llm_audit.dryrun.sqlite）。",
                status_code=409,
            )
        rows: list[dict[str, Any]] = []
        for snap in dry_info.get("snapshots") or []:
            if req.pair and str(snap.get("pair") or "") != req.pair:
                continue
            if req.since and str(snap.get("ts_utc") or "") < req.since:
                continue
            if req.until and str(snap.get("ts_utc") or "") > req.until:
                continue
            row = dict(snap)
            row["trace_id"] = str(snap.get("source_trace_id") or snap.get("run_id") or "")
            rows.append(row)
        return rows[: req.limit]

    def _resolve_run_arms(
        self, req: EvalRunCreate
    ) -> tuple[
        ProviderRuntimeConfig,
        PromptBundle,
        ProviderRuntimeConfig | None,
        PromptBundle | None,
        LLMRole,
    ]:
        prov_a = self._store.get_provider_runtime(req.arm_a_provider_id)
        prompt_a = self._store.get_prompt_bundle(req.arm_a_prompt_id)
        if not prov_a or not prompt_a:
            raise ValueError("Arm A 指定的 Provider 或 Prompt 版本不存在。")

        prov_b: ProviderRuntimeConfig | None = None
        prompt_b: PromptBundle | None = None
        if req.arm_b_provider_id or req.arm_b_prompt_id:
            b_pid = req.arm_b_provider_id or req.arm_a_provider_id
            prov_b = self._store.get_provider_runtime(b_pid)
            prompt_b = self._store.get_prompt_bundle(req.arm_b_prompt_id or req.arm_a_prompt_id)
            if not prov_b or not prompt_b:
                raise ValueError("Arm B 指定的 Provider 或 Prompt 版本不存在。")

        role = req.role or LLMRole(prompt_b.role if prompt_b else prompt_a.role)
        if LLMRole(prompt_a.role) != role:
            raise ValueError(
                f"Arm A Prompt 角色（{prompt_a.role}）与评测角色（{role.value}）不一致。"
            )
        if prompt_b is not None and LLMRole(prompt_b.role) != role:
            raise ValueError(
                f"Arm B Prompt 角色（{prompt_b.role}）与评测角色（{role.value}）不一致。"
            )
        return prov_a, prompt_a, prov_b, prompt_b, role

    def start_run(self, req: EvalRunCreate) -> EvalRunOut:
        llm_cfg = self._config.get("llm", {})
        allow_shared = bool(llm_cfg.get("allow_shared_live_provider", False))
        min_delay = float(llm_cfg.get("eval_min_delay_secs", 2.0))

        prov_a, prompt_a, prov_b, prompt_b, role = self._resolve_run_arms(req)

        live_scopes = self._active_live_scopes()
        if live_scopes and not allow_shared:
            for p in (prov_a, prov_b):
                if p and normalize_endpoint_scope(p.base_url) in live_scopes:
                    raise ValueError(
                        "当前实盘正在使用相同的 Provider 端点；为避免抢占 Colab GPU 算力，"
                        "请使用独立测评 Provider，或在 config.json 中设置 "
                        "llm.allow_shared_live_provider = true。"
                    )

        quant_strategy = str(req.quant_strategy or self._config.get("strategy") or "").strip()
        timeframe = str(req.timeframe or self._config.get("timeframe") or "").strip()
        if req.snapshot_source == "dry_run":
            rows = self._fetch_replay_rows_dryrun(req, quant_strategy)
            is_legacy_fallback = False
        else:
            rows, is_legacy_fallback = self._fetch_replay_rows_live(req, quant_strategy)

        target_prov = prov_b if (prov_b and prompt_b) else prov_a
        target_prompt = prompt_b if (prov_b and prompt_b) else prompt_a
        activation_key = (
            _compute_binding_activation_key(
                quant_strategy=quant_strategy,
                timeframe=timeframe,
                role=role,
                prompt=target_prompt,
                provider=target_prov,
            )
            if quant_strategy and timeframe
            else ""
        )

        with self._lock:
            if self._active_run_id is not None:
                raise ValueError(
                    f"已有正在执行的测评任务（{self._active_run_id}），请等待或先取消。"
                )
            run_id = uuid4().hex[:12]
            self._active_run_id = run_id
            cancel_ev = threading.Event()
            self._cancel_events[run_id] = cancel_ev

        arm_count = 2 if (prov_b and prompt_b) else 1
        eval_run = self._store.create_eval_run(
            run_id=run_id,
            name=req.name,
            arm_a_provider_id=prov_a.id,
            arm_a_prompt_id=prompt_a.id,
            arm_b_provider_id=prov_b.id if prov_b else None,
            arm_b_prompt_id=prompt_b.id if prompt_b else None,
            filter_payload=req.model_dump(),
            total_samples=len(rows) * arm_count,
            quant_strategy=quant_strategy,
            timeframe=timeframe,
            role=role.value,
            snapshot_source=req.snapshot_source,
            activation_key=activation_key,
        )

        thread = threading.Thread(
            target=self._run_worker_sync,
            name=f"FTLLMEval-{run_id}",
            args=(
                run_id,
                req,
                rows,
                is_legacy_fallback,
                role,
                quant_strategy,
                timeframe,
                activation_key,
                prov_a,
                prompt_a,
                prov_b,
                prompt_b,
                min_delay,
                cancel_ev,
            ),
            daemon=True,
        )
        self._threads[run_id] = thread
        thread.start()
        return eval_run

    def cancel_run(self, run_id: str) -> EvalRunOut | None:
        ev = self._cancel_events.get(run_id)
        if ev is not None:
            ev.set()
        run = self._store.get_eval_run(run_id)
        if run and run.status == "running":
            return self._store.update_eval_run(
                run_id,
                status="canceled",
                error_msg="任务已被用户取消。",
                finished=True,
            )
        return run

    def shutdown(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        for t in list(self._threads.values()):
            if t.is_alive():
                t.join(timeout=3.0)

    def _run_worker_sync(
        self,
        run_id: str,
        req: EvalRunCreate,
        rows: list[dict[str, Any]],
        is_legacy_fallback: bool,
        role: LLMRole,
        quant_strategy: str,
        timeframe: str,
        activation_key: str,
        prov_a: ProviderRuntimeConfig,
        prompt_a: PromptBundle,
        prov_b: ProviderRuntimeConfig | None,
        prompt_b: PromptBundle | None,
        min_delay: float,
        cancel_ev: threading.Event,
    ) -> None:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(
                self._execute_run_async(
                    run_id=run_id,
                    req=req,
                    rows=rows,
                    is_legacy_fallback=is_legacy_fallback,
                    role=role,
                    quant_strategy=quant_strategy,
                    timeframe=timeframe,
                    activation_key=activation_key,
                    prov_a=prov_a,
                    prompt_a=prompt_a,
                    prov_b=prov_b,
                    prompt_b=prompt_b,
                    min_delay=min_delay,
                    cancel_ev=cancel_ev,
                )
            )
        except Exception as exc:
            logger.exception(f"离线回放测评任务 {run_id} 异常中止")
            self._store.update_eval_run(
                run_id, status="failed", error_msg=f"测评执行异常：{exc}", finished=True
            )
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
            with self._lock:
                if self._active_run_id == run_id:
                    self._active_run_id = None
            self._cancel_events.pop(run_id, None)
            self._threads.pop(run_id, None)

    async def _yield_to_live_gpu(
        self,
        cancel_ev: threading.Event,
        min_delay: float,
        *,
        apply_min_delay: bool = True,
    ) -> None:
        waited = 0.0
        while self._is_live_busy() and not cancel_ev.is_set() and waited < 30.0:
            await asyncio.sleep(0.25)
            waited += 0.25
        if apply_min_delay and min_delay > 0 and not cancel_ev.is_set():
            await asyncio.sleep(min_delay)

    def _resolve_row_returns(
        self,
        row: dict[str, Any],
        fallback_fwd_map: dict[str, tuple[float | None, float | None, float | None]],
    ) -> tuple[float | None, float | None, float | None]:
        if str(row.get("forward_status") or "") == ForwardStatus.MATERIALIZED.value:
            return (
                row.get("forward_ret_1"),
                row.get("forward_ret_4"),
                row.get("forward_ret_12"),
            )
        return fallback_fwd_map.get(str(row.get("trace_id") or ""), (None, None, None))

    def _issue_certificate_and_maybe_revoke(
        self,
        *,
        run_id: str,
        req: EvalRunCreate,
        role: LLMRole,
        quant_strategy: str,
        timeframe: str,
        activation_key: str,
        target_prov: ProviderRuntimeConfig,
        target_prompt: PromptBundle,
        passed: bool,
        target_summary: dict[str, Any],
    ) -> None:
        if not activation_key or not quant_strategy or not timeframe:
            return

        is_dry_run = bool(self._config.get("dry_run", True))
        source_env = "dry_run" if (is_dry_run or req.snapshot_source == "dry_run") else "live"
        cert_min_samples = max(MIN_LIVE_CERT_SAMPLES, int(req.min_samples))
        scored_n = int(target_summary.get("scored_samples") or 0)
        cert_passed = bool(passed) and (scored_n >= cert_min_samples)

        self._store.append_eval_certificate(
            activation_key=activation_key,
            quant_strategy=quant_strategy,
            timeframe=timeframe,
            role=role,
            prompt_version_id=target_prompt.id,
            prompt_hash=target_prompt.prompt_hash,
            resolved_model_id=target_prov.model.strip(),
            provider_endpoint_scope=normalize_endpoint_scope(target_prov.base_url),
            source_env=source_env,
            passed=cert_passed,
            eval_run_id=run_id,
            audit_reason=f"eval_run:{run_id}",
            metrics=dict(target_summary),
        )

        # Online revocation: if an active live binding fails re-eval, bump binding_epoch & reload
        if not cert_passed:
            binding = self._store.get_strategy_binding(quant_strategy, role)
            if (
                binding is not None
                and bool(binding.get("enabled"))
                and str(binding.get("prompt_version_id")) == target_prompt.id
                and str(binding.get("provider_id")) == target_prov.id
            ):
                self._store.bump_binding_epoch()
                if self._manager is not None and hasattr(self._manager, "reload_runtime_state"):
                    self._manager.reload_runtime_state()

    async def _execute_run_async(
        self,
        *,
        run_id: str,
        req: EvalRunCreate,
        rows: list[dict[str, Any]],
        is_legacy_fallback: bool,
        role: LLMRole,
        quant_strategy: str,
        timeframe: str,
        activation_key: str,
        prov_a: ProviderRuntimeConfig,
        prompt_a: PromptBundle,
        prov_b: ProviderRuntimeConfig | None,
        prompt_b: PromptBundle | None,
        min_delay: float,
        cancel_ev: threading.Event,
    ) -> None:
        client = self._client_factory()
        fallback_fwd_map = (
            compute_raw_forward_returns_for_rows(rows, self._config) if is_legacy_fallback else {}
        )
        arm_a_samples: list[dict[str, Any]] = []
        arm_b_samples: list[dict[str, Any]] = []
        completed = 0
        arms: list[tuple[str, ProviderRuntimeConfig, PromptBundle, list[dict[str, Any]]]] = [
            ("A", prov_a, prompt_a, arm_a_samples)
        ]
        if prov_b and prompt_b:
            arms.append(("B", prov_b, prompt_b, arm_b_samples))

        try:
            for row in rows:
                if cancel_ev.is_set():
                    self._store.update_eval_run(
                        run_id, status="canceled", completed_samples=completed, finished=True
                    )
                    return

                snapshot = orjson.loads(row.get("input_snapshot_json") or "{}")
                if not isinstance(snapshot, dict):
                    snapshot = {}
                rets = self._resolve_row_returns(row, fallback_fwd_map)

                for arm_label, provider, prompt, bucket in arms:
                    if cancel_ev.is_set():
                        self._store.update_eval_run(
                            run_id, status="canceled", completed_samples=completed, finished=True
                        )
                        return

                    await self._yield_to_live_gpu(
                        cancel_ev, min_delay, apply_min_delay=(completed > 0)
                    )

                    sample = await self._replay_one(
                        client=client,
                        run_id=run_id,
                        arm=arm_label,
                        role=role,
                        row=row,
                        snapshot=snapshot,
                        rets=rets,
                        provider=provider,
                        prompt=prompt,
                        fee_stress_multiplier=req.fee_stress_multiplier,
                    )
                    bucket.append(sample)
                    await asyncio.to_thread(self._store.insert_eval_sample, sample)
                    completed += 1
                    await asyncio.to_thread(
                        self._store.update_eval_run, run_id, completed_samples=completed
                    )

            sum_a = _summarize_arm(arm_a_samples, role=role)
            sum_b = _summarize_arm(arm_b_samples, role=role) if prov_b and prompt_b else None
            is_dry_run = bool(self._config.get("dry_run", True))

            if is_legacy_fallback:
                passed, reasons = evaluate_promotion_gates(
                    {
                        "samples": sum_a["samples"],
                        "json_error_rate": sum_a["json_error_rate"],
                        "total_sim_pnl_bps": sum_a["total_sim_pnl_bps"],
                    },
                    (
                        {
                            "samples": sum_b["samples"],
                            "json_error_rate": sum_b["json_error_rate"],
                            "total_sim_pnl_bps": sum_b["total_sim_pnl_bps"],
                        }
                        if sum_b is not None
                        else None
                    ),
                    min_samples=req.min_samples,
                    max_json_error_rate=req.max_json_error_rate,
                )
                _, _, gate_details = evaluate_role_promotion_gates(
                    sum_a,
                    sum_b,
                    role=role,
                    min_samples=req.min_samples,
                    max_json_error_rate=req.max_json_error_rate,
                )
            else:
                eff_min = (
                    max(MIN_LIVE_CERT_SAMPLES, int(req.min_samples))
                    if not is_dry_run
                    else int(req.min_samples)
                )
                passed, reasons, gate_details = evaluate_role_promotion_gates(
                    sum_a,
                    sum_b,
                    role=role,
                    min_samples=eff_min,
                    max_json_error_rate=req.max_json_error_rate,
                )

            summary_payload: dict[str, Any] = {
                "role": role.value,
                "arm_a": sum_a,
                "arm_b": sum_b,
                "fee_stress_multiplier": req.fee_stress_multiplier,
                "counterfactual_note": COUNTERFACTUAL_NOTE_ZH,
            }
            if sum_b is not None:
                summary_payload["sim_pnl_delta_bps"] = round(
                    float(sum_b.get("total_sim_pnl_bps") or 0.0)
                    - float(sum_a.get("total_sim_pnl_bps") or 0.0),
                    2,
                )
                metric_key = (
                    "filter_alpha_bps" if role == LLMRole.REVIEWER else "veto_alpha_bps"
                )
                val_a = sum_a.get(metric_key)
                val_b = sum_b.get(metric_key)
                if _is_finite_num(val_a) and _is_finite_num(val_b):
                    summary_payload["delta_bps"] = round(float(val_b) - float(val_a), 4)

            await asyncio.to_thread(
                self._store.update_eval_run,
                run_id,
                status="completed",
                completed_samples=completed,
                summary_metrics=summary_payload,
                passed_gates=passed,
                gate_reasons=reasons,
                gate_details=gate_details,
                finished=True,
            )

            if not is_legacy_fallback:
                target_prov = prov_b if (prov_b and prompt_b) else prov_a
                target_prompt = prompt_b if (prov_b and prompt_b) else prompt_a
                target_summary = sum_b if sum_b is not None else sum_a
                await asyncio.to_thread(
                    self._issue_certificate_and_maybe_revoke,
                    run_id=run_id,
                    req=req,
                    role=role,
                    quant_strategy=quant_strategy,
                    timeframe=timeframe,
                    activation_key=activation_key,
                    target_prov=target_prov,
                    target_prompt=target_prompt,
                    passed=passed,
                    target_summary=target_summary,
                )
        finally:
            await client.aclose()

    async def _replay_one(
        self,
        *,
        client: OpenAICompatClient,
        run_id: str,
        arm: str,
        role: LLMRole,
        row: dict[str, Any],
        snapshot: dict[str, Any],
        rets: tuple[float | None, float | None, float | None],
        provider: ProviderRuntimeConfig,
        prompt: PromptBundle,
        fee_stress_multiplier: float,
    ) -> dict[str, Any]:
        c_side = str(row.get("candidate_side") or snapshot.get("candidate_side") or "").lower()
        fwd_status = str(row.get("forward_status") or "")
        net_ret_4_bps = _compute_net_ret_4_bps(
            c_side,
            rets[1],
            fee_stress_multiplier=fee_stress_multiplier,
        )

        sys_txt, usr_txt, missing = render_prompt_pair(
            system_template=prompt.system_template,
            user_template=prompt.user_template,
            context=snapshot,
            required_vars=list(prompt.required_vars),
        )
        if missing:
            return {
                "eval_run_id": run_id,
                "arm": arm,
                "source_trace_id": str(row.get("trace_id") or ""),
                "pair": str(row["pair"]),
                "candle_ts": row.get("candle_ts"),
                "ref_price": row.get("ref_price"),
                "forward_status": fwd_status,
                "forward_ret_1": rets[0],
                "forward_ret_4": rets[1],
                "forward_ret_12": rets[2],
                "action": "hold",
                "confidence": 0.0,
                "error_class": ErrorClass.SCHEMA_VALIDATION_ERROR.value,
                "total_ms": 0.0,
                "hit_1": None,
                "hit_4": None,
                "hit_12": None,
                "sim_pnl_bps": 0.0,
                "role": role.value,
                "candidate_side": c_side,
                "veto": True if role == LLMRole.CRITIC else None,
                "risk_multiplier": 0.0 if role == LLMRole.CRITIC else None,
                "net_ret_4_bps": net_ret_4_bps,
            }

        outcome = await client.complete_decision(
            provider,
            system_prompt=sys_txt,
            user_prompt=usr_txt,
            temperature=prompt.temperature,
            max_tokens=prompt.max_tokens,
            allow_thinking=prompt.allow_thinking,
            min_confidence=0.0,
            role=role,
        )

        if role == LLMRole.CRITIC:
            if isinstance(outcome.payload, CriticDecisionPayload):
                veto_val: bool | None = outcome.payload.veto
                conf = outcome.payload.confidence
                risk_mult: float | None = outcome.payload.risk_multiplier
            else:
                veto_val = None
                conf = 0.0
                risk_mult = None
            sim_pnl = (
                net_ret_4_bps
                if (veto_val is False and net_ret_4_bps is not None)
                else (0.0 if rets[1] is not None else None)
            )
            return {
                "eval_run_id": run_id,
                "arm": arm,
                "source_trace_id": str(row.get("trace_id") or ""),
                "pair": str(row["pair"]),
                "candle_ts": row.get("candle_ts"),
                "ref_price": row.get("ref_price"),
                "forward_status": fwd_status,
                "forward_ret_1": rets[0],
                "forward_ret_4": rets[1],
                "forward_ret_12": rets[2],
                "action": "hold",
                "confidence": conf,
                "error_class": outcome.error_class.value,
                "total_ms": round(outcome.http_ms + outcome.parse_ms, 2),
                "hit_1": None,
                "hit_4": None,
                "hit_12": None,
                "sim_pnl_bps": sim_pnl,
                "role": role.value,
                "candidate_side": c_side,
                "veto": veto_val,
                "risk_multiplier": risk_mult,
                "net_ret_4_bps": net_ret_4_bps,
            }

        # Reviewer role
        if isinstance(outcome.payload, LLMDecisionPayload):
            raw_action = outcome.payload.action
            conf = outcome.payload.confidence
        else:
            raw_action = "hold"
            conf = 0.0
        # Normalize opposite-side Reviewer output to hold when candidate_side is known
        eff_action = (
            raw_action
            if (c_side not in ("long", "short") or raw_action == c_side)
            else "hold"
        )
        return {
            "eval_run_id": run_id,
            "arm": arm,
            "source_trace_id": str(row.get("trace_id") or ""),
            "pair": str(row["pair"]),
            "candle_ts": row.get("candle_ts"),
            "ref_price": row.get("ref_price"),
            "forward_status": fwd_status,
            "forward_ret_1": rets[0],
            "forward_ret_4": rets[1],
            "forward_ret_12": rets[2],
            "action": eff_action,
            "confidence": conf,
            "error_class": outcome.error_class.value,
            "total_ms": round(outcome.http_ms + outcome.parse_ms, 2),
            "hit_1": _score_directional_hit(eff_action, rets[0]),
            "hit_4": _score_directional_hit(eff_action, rets[1]),
            "hit_12": _score_directional_hit(eff_action, rets[2]),
            "sim_pnl_bps": _score_sim_pnl_bps(
                eff_action, rets[1], fee_stress_multiplier=fee_stress_multiplier
            ),
            "role": role.value,
            "candidate_side": c_side,
            "veto": None,
            "risk_multiplier": None,
            "net_ret_4_bps": net_ret_4_bps,
        }
