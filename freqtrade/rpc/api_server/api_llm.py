# ruff: noqa: RUF001
"""FastAPI REST endpoints for the native Freqtrade LLM platform (/api/v1/llm/*).

Works in BOTH trading mode (live/dry-run) and webserver mode (JWT/Basic auth only).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from freqtrade.constants import Config
from freqtrade.llm.attribution import compute_live_attribution
from freqtrade.llm.client import OpenAICompatClient
from freqtrade.llm.council import RoleBinding, classify_heterogeneity
from freqtrade.llm.eval_runner import (
    MIN_LIVE_CERT_SAMPLES,
    ColdStartError,
    EvalRunner,
    activate_cold_start_override,
    get_cold_start_status,
    import_dryrun_certificate,
)
from freqtrade.llm.halt import HaltResumeError
from freqtrade.llm.manager import (
    _binding_activation_key,
    _is_live_mode,
    build_ssrf_policy,
    create_llm_store,
    resolve_llm_paths,
)
from freqtrade.llm.prompts import (
    default_sample_context,
    diff_prompts,
    estimate_tokens,
    list_prompt_templates,
    render_prompt_pair,
)
from freqtrade.llm.ssrf import SSRFBlockedError, validate_url_static
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    ActivePromptRef,
    AgentMode,
    AuditLogDetailOut,
    AuditLogListOut,
    CertificateStatus,
    CircuitState,
    EvalCertificateOut,
    EvalRunCreate,
    EvalRunListOut,
    EvalRunOut,
    EvalSampleListOut,
    GateCheckOut,
    HaltStateOut,
    HeterogeneityStatus,
    HumanDecision,
    LiveAttributionOut,
    LLMRole,
    LLMStatusOut,
    PreflightInvariantOut,
    PromptCreate,
    PromptDeleteOut,
    PromptDiffOut,
    PromptListOut,
    PromptPreviewRequest,
    PromptPreviewResponse,
    PromptTemplateListOut,
    PromptVersionOut,
    ProviderCreate,
    ProviderDeleteOut,
    ProviderListOut,
    ProviderOut,
    ProviderTestOut,
    ProviderUpdate,
    RuntimeConfigUpdate,
    StrategyBindingListOut,
    StrategyBindingOut,
    StrategyBindingUpdate,
    TradeAttributionOut,
)
from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/llm", tags=["LLM"])

_probe_lock = asyncio.Lock()
_standalone_stores: dict[str, LLMStore] = {}
_eval_runners: dict[str, EvalRunner] = {}
_RISK_QUOTA_WARN_RATIO = 0.85


class _HaltResumeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    audit_reason: str = Field(default="", max_length=500)
    confirmed_capital: float


def _raise_structured_error(
    status_code: int,
    code: str,
    message: str,
    *,
    gates: list[GateCheckOut] | list[dict[str, Any]] | None = None,
) -> NoReturn:
    gate_payload = [
        g.model_dump() if isinstance(g, GateCheckOut) else dict(g) for g in (gates or [])
    ]
    raise HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "gates": gate_payload,
        },
    )


def _get_live_manager() -> Any | None:
    rpc = get_rpc_optional()
    if rpc is None:
        return None
    return getattr(rpc._freqtrade, "llm", None)


def _get_store(config: Config) -> LLMStore:
    mgr = _get_live_manager()
    if mgr is not None:
        return mgr.store
    _, db_path, _ = resolve_llm_paths(config)
    key = str(db_path.resolve())
    if key not in _standalone_stores:
        _standalone_stores[key] = create_llm_store(config)
    return _standalone_stores[key]


def _get_eval_runner(config: Config) -> EvalRunner:
    store = _get_store(config)
    key = str(store.db_path)
    mgr = _get_live_manager()
    if key not in _eval_runners:
        policy = build_ssrf_policy(config)
        _eval_runners[key] = EvalRunner(
            store=store,
            config=config,
            ssrf_policy=policy,
            is_live_busy_fn=lambda: bool((m := _get_live_manager()) and m.is_live_busy()),
            live_base_urls_fn=lambda: (
                m.active_base_urls() if (m := _get_live_manager()) is not None else set()
            ),
            manager=mgr,
        )
    elif mgr is not None and _eval_runners[key]._manager is None:
        _eval_runners[key]._manager = mgr
    return _eval_runners[key]


def reset_llm_api_caches() -> None:
    """Cleanup cached standalone stores and eval runners (used on shutdown and tests)."""
    for runner in list(_eval_runners.values()):
        runner.shutdown()
    _eval_runners.clear()
    for store in list(_standalone_stores.values()):
        store.close()
    _standalone_stores.clear()


def _resolve_strategy(config: Config, strategy_param: str | None) -> str | None:
    if strategy_param and strategy_param.strip():
        return strategy_param.strip()
    mgr = _get_live_manager()
    if mgr is not None and getattr(mgr, "_quant_strategy", None):
        return str(mgr._quant_strategy).strip() or None
    cfg_strat = str(config.get("strategy") or "").strip()
    return cfg_strat or None


def _resolve_timeframe(config: Config) -> str:
    return str(config.get("timeframe") or "5m").strip() or "5m"


def _load_enabled_role_bindings(
    store: LLMStore,
    strategy: str | None,
) -> dict[LLMRole, RoleBinding]:
    bindings: dict[LLMRole, RoleBinding] = {}
    if not strategy:
        return bindings
    for row in store.list_strategy_bindings(strategy):
        if not row.get("enabled"):
            continue
        role = LLMRole(str(row["role"]))
        prov = store.get_provider_runtime(str(row["provider_id"]))
        prompt = store.get_prompt_bundle(str(row["prompt_version_id"]))
        if prov is not None and prompt is not None:
            bindings[role] = RoleBinding(role=role, provider=prov, prompt=prompt)
    return bindings


def _certificate_status(cert: EvalCertificateOut | None) -> CertificateStatus:
    if cert is None:
        return "missing"
    if not cert.passed:
        return "failed"
    if cert.source_env == "legacy_migrated":
        return "legacy_migrated"
    if cert.source_env == "cold_start_override":
        return "cold_start_override"
    return "passed"


def _enrich_provider_out(
    store: LLMStore,
    prov_out: ProviderOut,
    mgr: Any | None,
    bound_roles_map: dict[str, list[str]],
    latest_errors_map: dict[str, tuple[str, str]] | None = None,
) -> ProviderOut:
    roles = bound_roles_map.get(prov_out.id, prov_out.bound_roles)
    if mgr is not None:
        usage = mgr.get_provider_usage_snapshot(prov_out.id)
        cb_state = mgr.get_provider_circuit_state(prov_out.id).value
        consec_failures = (
            int(mgr.get_provider_consecutive_failures(prov_out.id))
            if hasattr(mgr, "get_provider_consecutive_failures")
            else 0
        )
        today_req = int(usage["today_requests"])
        today_tok = int(usage["today_tokens"])
        ratio = float(usage["daily_token_ratio"])
    else:
        usage = store.get_provider_today_usage(prov_out.id)
        cb_state = CircuitState.CLOSED.value
        consec_failures = 0
        today_req = int(usage.get("requests_used") or 0)
        today_tok = int(usage.get("tokens_used") or 0)
        limit = int(prov_out.daily_token_limit or 0)
        ratio = round(today_tok / limit, 4) if limit > 0 else 0.0

    err_map = (
        latest_errors_map
        if latest_errors_map is not None
        else store.get_providers_latest_errors()
    )
    err_entry = err_map.get(prov_out.id)
    last_err_class = err_entry[0] if err_entry else None
    last_err_detail = err_entry[1] if err_entry else ""

    return prov_out.model_copy(
        update={
            "bound_roles": list(roles),
            "circuit_state": cb_state,
            "consecutive_failures": consec_failures,
            "last_error_class": last_err_class,
            "last_error_detail": last_err_detail,
            "today_requests": today_req,
            "today_tokens": today_tok,
            "daily_token_ratio": ratio,
        }
    )


def _build_binding_out(
    store: LLMStore,
    config: Config,
    row: dict[str, Any],
    *,
    timeframe: str,
) -> StrategyBindingOut:
    row_strat = str(row["quant_strategy"])
    row_role = LLMRole(str(row["role"]))
    prompt_id = str(row["prompt_version_id"])
    provider_id = str(row["provider_id"])
    prompt = store.get_prompt_bundle(prompt_id)
    provider = store.get_provider_runtime(provider_id)

    act_key = ""
    latest_cert: EvalCertificateOut | None = None
    if prompt is not None and provider is not None:
        rb = RoleBinding(role=row_role, provider=provider, prompt=prompt)
        act_key = _binding_activation_key(
            quant_strategy=row_strat,
            timeframe=timeframe,
            binding=rb,
        )
        latest_cert = store.get_latest_eval_certificate(act_key)

    cold_start = get_cold_start_status(
        store,
        config,
        quant_strategy=row_strat,
        role=row_role,
        activation_key=act_key or None,
    )
    return StrategyBindingOut(
        quant_strategy=row_strat,
        role=row_role,
        prompt_version_id=prompt_id,
        provider_id=provider_id,
        enabled=bool(row.get("enabled", True)),
        updated_at=str(row.get("updated_at") or ""),
        activation_key=act_key,
        certificate_status=_certificate_status(latest_cert),
        latest_certificate=latest_cert,
        cold_start_status=cold_start,
    )


def _offline_role_invariant(
    *,
    store: LLMStore,
    role: LLMRole,
    strategy: str | None,
    timeframe: str,
    mode: AgentMode,
    bindings: dict[LLMRole, RoleBinding],
    is_live: bool,
) -> PreflightInvariantOut:
    key: Any = "reviewer" if role == LLMRole.REVIEWER else "critic"
    if role == LLMRole.CRITIC and mode == AgentMode.SINGLE:
        return PreflightInvariantOut(
            key="critic",
            status="na",
            code="SINGLE_MODE_NA",
            detail="Single 模式下 Critic 不参与",
            link_path="/llm/prompts",
        )
    rb = bindings.get(role)
    if rb is None:
        return PreflightInvariantOut(
            key=key,
            status="error",
            code="UNBOUND",
            detail=f"{role.value} 角色尚未绑定 Prompt 与 Provider",
            link_path="/llm/prompts",
        )
    if not strategy:
        return PreflightInvariantOut(
            key=key,
            status="ok",
            code="BOUND",
            detail=f"{rb.prompt.profile}@{rb.prompt.version}",
            link_path="/llm/prompts",
        )

    act_key = _binding_activation_key(quant_strategy=strategy, timeframe=timeframe, binding=rb)
    cert = store.get_latest_eval_certificate(act_key)
    if cert is not None and cert.passed:
        if cert.source_env == "legacy_migrated":
            return PreflightInvariantOut(
                key=key,
                status="warn",
                code="LEGACY_MIGRATED_PENDING_EVAL",
                detail="历史迁移过渡凭证，建议重新评测",
                link_path="/llm/prompts",
            )
        if cert.source_env == "cold_start_override":
            scored = store.get_scored_sample_count(strategy)
            if scored >= MIN_LIVE_CERT_SAMPLES:
                return PreflightInvariantOut(
                    key=key,
                    status="warn",
                    code="COLD_START_REEVAL_DUE",
                    detail=f"冷启动已满 {scored} 条样本，待重新评测",
                    link_path="/llm/prompts",
                )
            return PreflightInvariantOut(
                key=key,
                status="warn",
                code="COLD_START_OVERRIDE",
                detail=f"冷启动首发中（{scored}/20 样本）",
                link_path="/llm/prompts",
            )
        return PreflightInvariantOut(
            key=key,
            status="ok",
            code="CERT_PASSED",
            detail=f"凭证有效（{cert.source_env}）",
            link_path="/llm/prompts",
        )

    if is_live:
        return PreflightInvariantOut(
            key=key,
            status="error",
            code="CERT_FAILED" if cert is not None else "CERT_MISSING",
            detail="实盘缺少有效 PASS 评测凭证",
            link_path="/llm/prompts",
        )
    return PreflightInvariantOut(
        key=key,
        status="ok",
        code="DRYRUN_UNRESTRICTED",
        detail="模拟盘运行中（允许积累样本）",
        link_path="/llm/prompts",
    )


def _offline_preflight_invariants(
    *,
    store: LLMStore,
    strategy: str | None,
    timeframe: str,
    mode: AgentMode,
    bindings: dict[LLMRole, RoleBinding],
    hetero: HeterogeneityStatus,
    halt_state: HaltStateOut,
    is_live: bool,
) -> list[PreflightInvariantOut]:
    rev_inv = _offline_role_invariant(
        store=store,
        role=LLMRole.REVIEWER,
        strategy=strategy,
        timeframe=timeframe,
        mode=mode,
        bindings=bindings,
        is_live=is_live,
    )
    cri_inv = _offline_role_invariant(
        store=store,
        role=LLMRole.CRITIC,
        strategy=strategy,
        timeframe=timeframe,
        mode=mode,
        bindings=bindings,
        is_live=is_live,
    )
    if mode == AgentMode.SINGLE:
        distinct_inv = PreflightInvariantOut(
            key="distinct",
            status="na",
            code="SINGLE_MODE_NA",
            detail="Single 模式无需异构校验",
            link_path="/llm/providers",
        )
    elif hetero == HeterogeneityStatus.HETEROGENEOUS:
        distinct_inv = PreflightInvariantOut(
            key="distinct",
            status="ok",
            code="HETEROGENEOUS",
            detail="异构双模型",
            link_path="/llm/providers",
        )
    elif hetero == HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT:
        distinct_inv = PreflightInvariantOut(
            key="distinct",
            status="warn",
            code="SAME_MODEL_DIFF_PROMPT",
            detail="同模型双提示词（单卡并发限流 <= 2）",
            link_path="/llm/providers",
        )
    else:
        distinct_inv = PreflightInvariantOut(
            key="distinct",
            status="error",
            code="HETEROGENEITY_BLOCKED",
            detail="Reviewer 与 Critic 三元组完全相同或缺失绑定（已阻断）",
            link_path="/llm/providers",
        )

    if halt_state.is_halted:
        risk_inv = PreflightInvariantOut(
            key="risk",
            status="error",
            code=halt_state.halt_code or "HALTED",
            detail=f"账户已持久化停机锁存（{halt_state.halt_code}）",
            link_path="/llm/providers",
        )
    else:
        risk_inv = PreflightInvariantOut(
            key="risk",
            status="ok",
            code="RISK_OK",
            detail="风控与熔断状态正常",
            link_path="/llm/providers",
        )
        roles = (
            (LLMRole.REVIEWER, LLMRole.CRITIC)
            if mode == AgentMode.MULTI
            else (LLMRole.REVIEWER,)
        )
        for role in roles:
            rb = bindings.get(role)
            if rb is None or rb.provider.daily_token_limit <= 0:
                continue
            usage = store.get_provider_today_usage(rb.provider.id)
            ratio = float(usage.get("tokens_used") or 0) / float(rb.provider.daily_token_limit)
            if ratio >= _RISK_QUOTA_WARN_RATIO:
                risk_inv = PreflightInvariantOut(
                    key="risk",
                    status="warn",
                    code="QUOTA_HIGH",
                    detail=f"{rb.provider.name} 日配额已使用 {ratio * 100:.1f}%",
                    link_path="/llm/providers",
                )
                break

    return [rev_inv, cri_inv, distinct_inv, risk_inv]


# --- Providers ---


@router.get("/providers", response_model=ProviderListOut)
def list_providers(config: Config = Depends(get_config)) -> ProviderListOut:
    store = _get_store(config)
    mgr = _get_live_manager()
    bound_map = store.list_provider_bound_roles()
    latest_errors_map = store.get_providers_latest_errors()
    enriched = [
        _enrich_provider_out(store, p, mgr, bound_map, latest_errors_map)
        for p in store.list_providers()
    ]
    return ProviderListOut(providers=enriched)


@router.get("/providers/{provider_id}", response_model=ProviderOut)
def get_provider_detail(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderOut:
    store = _get_store(config)
    prov = store.get_provider(provider_id)
    if prov is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Provider。")
    mgr = _get_live_manager()
    bound_map = store.list_provider_bound_roles()
    return _enrich_provider_out(store, prov, mgr, bound_map)


@router.post("/providers", response_model=ProviderOut)
def create_provider(
    payload: ProviderCreate,
    config: Config = Depends(get_config),
) -> ProviderOut:
    policy = build_ssrf_policy(config)
    try:
        validate_url_static(payload.base_url, policy)
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = _get_store(config)
    # 2D strategy bindings own activation; never auto-write legacy is_active=1
    return store.create_provider(payload, activate=False)


@router.put("/providers/{provider_id}", response_model=ProviderOut)
def update_provider(
    provider_id: str,
    payload: ProviderUpdate,
    config: Config = Depends(get_config),
) -> ProviderOut:
    if payload.base_url is not None:
        policy = build_ssrf_policy(config)
        try:
            validate_url_static(payload.base_url, policy)
        except SSRFBlockedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    store = _get_store(config)
    updated = store.update_provider(provider_id, payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Provider。")
    mgr = _get_live_manager()
    if mgr is not None:
        mgr.reload_runtime_state()
    bound_map = store.list_provider_bound_roles()
    return _enrich_provider_out(store, updated, mgr, bound_map)


@router.delete("/providers/{provider_id}", response_model=ProviderDeleteOut)
def delete_provider(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderDeleteOut:
    store = _get_store(config)
    ok, msg = store.delete_provider(provider_id)
    if not ok:
        if "未找到" in msg:
            raise HTTPException(status_code=404, detail=msg)
        _raise_structured_error(409, "PROVIDER_IN_USE", msg)
    return ProviderDeleteOut(deleted=True, id=provider_id)


@router.post("/providers/{provider_id}/activate", response_model=ProviderOut)
def activate_provider(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderOut:
    del provider_id, config
    _raise_structured_error(
        410,
        "ENDPOINT_DEPRECATED",
        "旧版 Provider 全局激活端点已下线，请改用 PUT /api/v1/llm/bindings/{strategy}/{role}。",
    )


@router.post("/providers/{provider_id}/test", response_model=ProviderTestOut)
async def test_provider(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderTestOut:
    if _probe_lock.locked():
        raise HTTPException(status_code=429, detail="已有连通性测试正在进行中，请稍后再试。")
    store = _get_store(config)
    prov = store.get_provider_runtime(provider_id)
    if prov is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Provider。")

    async with _probe_lock:
        client = OpenAICompatClient(ssrf_policy=build_ssrf_policy(config))
        try:
            res = await client.probe_provider(prov)
        finally:
            await client.aclose()
    return ProviderTestOut(**res)


# --- Prompts & Starter Templates ---


@router.get("/templates", response_model=PromptTemplateListOut)
def list_templates(config: Config = Depends(get_config)) -> PromptTemplateListOut:
    user_data_dir, _, _ = resolve_llm_paths(config)
    prompts_root = user_data_dir / "llm_prompts"
    return PromptTemplateListOut(templates=list_prompt_templates(prompts_root))


@router.get("/prompts", response_model=PromptListOut)
def list_prompts(
    include_archived: bool = Query(default=False, description="是否包含已归档的 Prompt 版本"),
    config: Config = Depends(get_config),
) -> PromptListOut:
    store = _get_store(config)
    return PromptListOut(prompts=store.list_prompts(include_archived=include_archived))


@router.get("/prompts/{prompt_id}", response_model=PromptVersionOut)
def get_prompt_detail(
    prompt_id: str,
    config: Config = Depends(get_config),
) -> PromptVersionOut:
    store = _get_store(config)
    prompt = store.get_prompt(prompt_id)
    if prompt is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Prompt 版本。")
    return prompt


@router.delete("/prompts/{prompt_id}", response_model=PromptDeleteOut)
def delete_prompt(
    prompt_id: str,
    config: Config = Depends(get_config),
) -> PromptDeleteOut:
    store = _get_store(config)
    ok, result, msg = store.delete_prompt(prompt_id)
    if not ok or result is None:
        if "未找到" in msg:
            raise HTTPException(status_code=404, detail=msg)
        _raise_structured_error(409, "PROMPT_IN_USE", msg)
    return result


@router.post("/prompts", response_model=PromptVersionOut)
def create_prompt(
    payload: PromptCreate,
    config: Config = Depends(get_config),
) -> PromptVersionOut:
    store = _get_store(config)
    try:
        # 2D strategy bindings own activation; never auto-write legacy is_active=1
        return store.create_prompt(payload, activate=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/prompts/{prompt_id}/diff", response_model=PromptDiffOut)
def diff_prompt_versions(
    prompt_id: str,
    against: str = Query(..., description="对比目标 Prompt 版本 ID"),
    config: Config = Depends(get_config),
) -> PromptDiffOut:
    store = _get_store(config)
    p_from = store.get_prompt(prompt_id)
    p_to = store.get_prompt(against)
    if p_from is None or p_to is None:
        raise HTTPException(status_code=404, detail="未找到待对比的 Prompt 版本。")
    sys_diff, usr_diff = diff_prompts(
        p_from.system_template,
        p_to.system_template,
        p_from.user_template,
        p_to.user_template,
        from_label=f"{p_from.profile}@{p_from.version}",
        to_label=f"{p_to.profile}@{p_to.version}",
    )
    return PromptDiffOut(
        from_id=prompt_id,
        to_id=against,
        system_diff=sys_diff,
        user_diff=usr_diff,
    )


@router.post("/prompts/preview", response_model=PromptPreviewResponse)
async def preview_prompt(
    payload: PromptPreviewRequest,
    config: Config = Depends(get_config),
) -> PromptPreviewResponse:
    store = _get_store(config)
    context: dict[str, Any] = default_sample_context()
    if payload.source_trace_id:
        detail = store.get_audit_detail(payload.source_trace_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="未找到指定的历史 Trace ID 快照。")
        context.update(detail.input_snapshot)
    if payload.sample_vars:
        context.update(payload.sample_vars)

    try:
        rendered_sys, rendered_usr, missing = render_prompt_pair(
            system_template=payload.system_template,
            user_template=payload.user_template,
            context=context,
            required_vars=payload.required_vars,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    est_tokens = estimate_tokens(rendered_sys) + estimate_tokens(rendered_usr)
    ai_result: dict[str, Any] | None = None

    if payload.run_real_ai and not missing:
        if _probe_lock.locked():
            raise HTTPException(status_code=429, detail="已有试跑请求在执行，请稍后再试。")
        prov = store.get_provider_runtime(payload.provider_id)
        if prov is None and payload.provider_id is None:
            eff_strat = _resolve_strategy(config, None)
            bindings = _load_enabled_role_bindings(store, eff_strat)
            rb = bindings.get(payload.role) or bindings.get(LLMRole.REVIEWER)
            if rb is not None:
                prov = rb.provider
        if prov is None:
            raise HTTPException(status_code=400, detail="未找到可用的 Provider 进行试跑。")
        async with _probe_lock:
            client = OpenAICompatClient(ssrf_policy=build_ssrf_policy(config))
            try:
                outcome = await client.complete_decision(
                    prov,
                    system_prompt=rendered_sys,
                    user_prompt=rendered_usr,
                    temperature=0.0,
                    max_tokens=min(prov.max_tokens, 512),
                    allow_thinking=False,
                    min_confidence=0.0,
                    role=payload.role,
                )
            finally:
                await client.aclose()
        ai_result = {
            "ok": outcome.error_class.value == "NONE",
            "error_class": outcome.error_class.value,
            "error_detail": outcome.error_detail,
            "http_status": outcome.http_status,
            "latency_ms": round(outcome.http_ms + outcome.parse_ms, 2),
            "thinking_text": outcome.thinking_text,
            "raw_output": outcome.raw_output,
            "parsed_decision": outcome.payload.model_dump() if outcome.payload else None,
            "prompt_tokens": outcome.prompt_tokens,
            "completion_tokens": outcome.completion_tokens,
        }

    return PromptPreviewResponse(
        rendered_system=rendered_sys,
        rendered_user=rendered_usr,
        estimated_tokens=est_tokens,
        missing_vars=missing,
        ai_result=ai_result,
    )


@router.post("/prompts/{prompt_id}/activate", response_model=PromptVersionOut)
def activate_prompt(
    prompt_id: str,
    config: Config = Depends(get_config),
) -> PromptVersionOut:
    del prompt_id, config
    _raise_structured_error(
        410,
        "ENDPOINT_DEPRECATED",
        "旧版 Prompt 全局激活端点已下线，请改用 PUT /api/v1/llm/bindings/{strategy}/{role} 绑定。",
    )


# --- Council Config, 2D Bindings & Halt Control ---


@router.put("/config", response_model=LLMStatusOut)
def update_runtime_config(
    payload: RuntimeConfigUpdate,
    strategy: str | None = None,
    config: Config = Depends(get_config),
) -> LLMStatusOut:
    store = _get_store(config)
    eff_strategy = _resolve_strategy(config, strategy)

    if payload.agent_mode == AgentMode.MULTI:
        target_strat = eff_strategy
        if target_strat is None:
            all_rows = [r for r in store.list_strategy_bindings() if r.get("enabled")]
            strats = sorted({str(r["quant_strategy"]) for r in all_rows})
            target_strat = strats[0] if len(strats) == 1 else None
        bindings = _load_enabled_role_bindings(store, target_strat)
        rev = bindings.get(LLMRole.REVIEWER)
        cri = bindings.get(LLMRole.CRITIC)
        if rev is None or cri is None:
            _raise_structured_error(
                409,
                "INCOMPLETE_COUNCIL_BINDINGS",
                "切换到 Multi 模式前必须为当前策略同时配置启用的 Reviewer 与 Critic 绑定。",
            )
        hetero = classify_heterogeneity(AgentMode.MULTI, rev, cri)
        if hetero == HeterogeneityStatus.BLOCKED:
            _raise_structured_error(
                409,
                "IDENTICAL_COUNCIL_PAIR",
                "Multi 模式下 Reviewer 与 Critic 不可使用相同的 "
                "(provider_id, model, prompt_hash) 三元组。",
            )

    store.update_agent_mode(payload.agent_mode)
    if (mgr := _get_live_manager()) is not None:
        mgr.reload_runtime_state()
    return get_llm_status(strategy=eff_strategy, config=config)


@router.get("/bindings", response_model=StrategyBindingListOut)
def list_strategy_bindings(
    strategy: str | None = None,
    config: Config = Depends(get_config),
) -> StrategyBindingListOut:
    store = _get_store(config)
    eff_strategy = _resolve_strategy(config, strategy)
    timeframe = _resolve_timeframe(config)
    runtime_state = store.get_runtime_state()
    agent_mode = AgentMode(str(runtime_state.get("agent_mode") or AgentMode.SINGLE.value))
    binding_epoch = int(runtime_state.get("binding_epoch") or 1)

    rows = store.list_strategy_bindings(eff_strategy)
    bindings_out = [
        _build_binding_out(store, config, row, timeframe=timeframe) for row in rows
    ]

    role_map = _load_enabled_role_bindings(store, eff_strategy)
    if not role_map and eff_strategy is None and rows:
        strats = sorted({str(r["quant_strategy"]) for r in rows if r.get("enabled")})
        if len(strats) == 1:
            role_map = _load_enabled_role_bindings(store, strats[0])

    hetero = classify_heterogeneity(
        agent_mode,
        role_map.get(LLMRole.REVIEWER),
        role_map.get(LLMRole.CRITIC),
    )
    top_cold_start = (
        get_cold_start_status(
            store,
            config,
            quant_strategy=eff_strategy,
            role=LLMRole.REVIEWER,
        )
        if eff_strategy
        else None
    )
    return StrategyBindingListOut(
        quant_strategy=eff_strategy,
        agent_mode=agent_mode,
        binding_epoch=binding_epoch,
        heterogeneity_status=hetero,
        bindings=bindings_out,
        cold_start_status=top_cold_start,
    )


def _apply_binding_cold_start(
    store: LLMStore,
    config: Config,
    *,
    norm_strat: str,
    timeframe: str,
    role: LLMRole,
    prompt_id: str,
    provider_id: str,
    payload: StrategyBindingUpdate,
) -> None:
    if payload.cold_start_action == "import_dryrun":
        try:
            import_dryrun_certificate(
                store,
                config,
                quant_strategy=norm_strat,
                timeframe=timeframe,
                role=role,
                prompt_version_id=prompt_id,
                provider_id=provider_id,
                audit_reason=payload.audit_reason,
            )
        except ColdStartError as exc:
            _raise_structured_error(exc.status_code, exc.code, exc.message)
    elif payload.cold_start_action == "override":
        if not str(payload.audit_reason or "").strip():
            _raise_structured_error(
                422,
                "VALIDATION_ERROR",
                "启用一次性冷启动首发通道必须填写非空 audit_reason。",
            )
        try:
            activate_cold_start_override(
                store,
                config,
                quant_strategy=norm_strat,
                timeframe=timeframe,
                role=role,
                prompt_version_id=prompt_id,
                provider_id=provider_id,
                audit_reason=payload.audit_reason,
            )
        except ColdStartError as exc:
            status = 422 if exc.code == "AUDIT_REASON_REQUIRED" else exc.status_code
            code = "VALIDATION_ERROR" if exc.code == "AUDIT_REASON_REQUIRED" else exc.code
            _raise_structured_error(status, code, exc.message)


def _check_binding_live_cert(
    store: LLMStore,
    *,
    norm_strat: str,
    role: LLMRole,
    act_key: str,
) -> None:
    cert = store.get_latest_eval_certificate(act_key)
    if cert is not None and cert.passed:
        return
    gates: list[GateCheckOut] = []
    if cert is not None and cert.eval_run_id:
        run = store.get_eval_run(cert.eval_run_id)
        if run is not None:
            gates = list(run.gate_details)
    _raise_structured_error(
        409,
        "EVAL_GATE_FAILED",
        f"实盘启用 {norm_strat}/{role.value} 绑定前必须具备匹配的 PASS 评测凭证。",
        gates=gates,
    )


@router.put("/bindings/{strategy}/{role}", response_model=StrategyBindingOut)
def upsert_strategy_binding(
    strategy: str,
    role: LLMRole,
    payload: StrategyBindingUpdate,
    config: Config = Depends(get_config),
) -> StrategyBindingOut:
    norm_strat = strategy.strip()
    if not norm_strat:
        _raise_structured_error(422, "VALIDATION_ERROR", "strategy 参数不能为空。")

    store = _get_store(config)
    timeframe = _resolve_timeframe(config)
    prompt = store.get_prompt_bundle(payload.prompt_version_id)
    provider = store.get_provider_runtime(payload.provider_id)
    if prompt is None or provider is None:
        _raise_structured_error(
            404,
            "BINDING_TARGET_NOT_FOUND",
            "指定的 Prompt 版本或 Provider 不存在。",
        )

    if LLMRole(prompt.role) != role:
        _raise_structured_error(
            422,
            "VALIDATION_ERROR",
            f"Prompt 角色（{prompt.role}）与目标绑定角色（{role.value}）不匹配。",
        )

    runtime_state = store.get_runtime_state()
    agent_mode = AgentMode(str(runtime_state.get("agent_mode") or AgentMode.SINGLE.value))
    candidate_rb = RoleBinding(role=role, provider=provider, prompt=prompt)

    if payload.enabled and agent_mode == AgentMode.MULTI:
        existing_map = _load_enabled_role_bindings(store, norm_strat)
        existing_map[role] = candidate_rb
        rev = existing_map.get(LLMRole.REVIEWER)
        cri = existing_map.get(LLMRole.CRITIC)
        if (
            rev is not None
            and cri is not None
            and classify_heterogeneity(AgentMode.MULTI, rev, cri) == HeterogeneityStatus.BLOCKED
        ):
            _raise_structured_error(
                409,
                "IDENTICAL_COUNCIL_PAIR",
                "Multi 模式下 Reviewer 与 Critic 不可绑定相同的 "
                "(provider_id, model, prompt_hash) 三元组。",
            )

    _apply_binding_cold_start(
        store,
        config,
        norm_strat=norm_strat,
        timeframe=timeframe,
        role=role,
        prompt_id=prompt.id,
        provider_id=provider.id,
        payload=payload,
    )

    act_key = _binding_activation_key(
        quant_strategy=norm_strat,
        timeframe=timeframe,
        binding=candidate_rb,
    )
    if payload.enabled and _is_live_mode(config):
        _check_binding_live_cert(store, norm_strat=norm_strat, role=role, act_key=act_key)

    row = store.upsert_strategy_binding(
        norm_strat,
        role,
        prompt.id,
        provider.id,
        enabled=payload.enabled,
    )
    if (mgr := _get_live_manager()) is not None:
        mgr.reload_runtime_state()
    return _build_binding_out(store, config, row, timeframe=timeframe)


@router.post("/halt/resume")
def resume_halt(
    payload: _HaltResumeBody,
    config: Config = Depends(get_config),
) -> dict[str, Any]:
    reason = str(payload.audit_reason or "").strip()
    if not reason:
        _raise_structured_error(
            422,
            "VALIDATION_ERROR",
            "人工恢复停机锁存必须填写非空 audit_reason。",
        )
    if payload.confirmed_capital <= 0.0:
        _raise_structured_error(
            422,
            "VALIDATION_ERROR",
            "confirmed_capital 必须为大于 0 的有限正数。",
        )

    mgr = _get_live_manager()
    if mgr is None:
        _raise_structured_error(
            409,
            "RUNTIME_REQUIRED",
            "独立 webserver 离线模式无法执行停机恢复，请在在线交易进程运行后重试。",
        )

    rpc = get_rpc_optional()
    ft = getattr(rpc, "_freqtrade", None) if rpc is not None else None
    snapshot = None
    if ft is not None and callable(getattr(ft, "build_llm_account_snapshot", None)):
        snapshot = ft.build_llm_account_snapshot()
    if snapshot is None:
        snapshot = mgr.halt_evaluator.last_snapshot
    if snapshot is None:
        _raise_structured_error(
            409,
            "MARK_PRICE_DEGRADED",
            "尚未获取有效的主线程账户 MtM 快照，已 fail-closed 拒绝恢复。",
        )

    try:
        new_epoch = mgr.resume_from_halt(reason, snapshot, payload.confirmed_capital)
    except HaltResumeError as exc:
        status = 422 if exc.code == "AUDIT_REASON_REQUIRED" else exc.status_code
        code = "VALIDATION_ERROR" if exc.code == "AUDIT_REASON_REQUIRED" else exc.code
        _raise_structured_error(status, code, exc.message)

    status_out = mgr.get_status()
    return {
        "risk_epoch": new_epoch.model_dump(),
        "epoch_id": new_epoch.epoch_id,
        "halt_state": status_out.halt_state.model_dump(),
        "status": status_out.model_dump(),
    }


@router.get("/trades/{trade_id}/attribution", response_model=TradeAttributionOut)
def get_trade_attribution(
    trade_id: int,
    config: Config = Depends(get_config),
) -> TradeAttributionOut:
    store = _get_store(config)
    events = store.list_trade_attributions(trade_id)
    seen_runs: set[str] = set()
    runs: list[dict[str, Any]] = []
    for ev in events:
        if ev.run_id and ev.run_id not in seen_runs:
            seen_runs.add(ev.run_id)
            run_row = store.get_decision_run(ev.run_id)
            if run_row is not None:
                runs.append(run_row)
    return TradeAttributionOut(trade_id=trade_id, events=events, runs=runs)


# --- Status & Request Logs ---


@router.get("/status", response_model=LLMStatusOut)
def get_llm_status(
    strategy: str | None = None,
    config: Config = Depends(get_config),
) -> LLMStatusOut:
    mgr = _get_live_manager()
    if mgr is not None:
        return mgr.get_status(strategy=strategy)

    store = _get_store(config)
    stats = store.get_recent_1h_stats()
    runtime_state = store.get_runtime_state()
    mode = AgentMode(str(runtime_state.get("agent_mode") or AgentMode.SINGLE.value))
    binding_epoch = int(runtime_state.get("binding_epoch") or 1)
    eff_strategy = _resolve_strategy(config, strategy)
    timeframe = _resolve_timeframe(config)

    bindings = _load_enabled_role_bindings(store, eff_strategy)
    rev_binding = bindings.get(LLMRole.REVIEWER)

    active_prov: ProviderOut | None = None
    active_ref: ActivePromptRef | None = None
    if rev_binding is not None:
        raw_prov = store.get_provider(rev_binding.provider.id)
        if raw_prov is not None:
            bound_map = store.list_provider_bound_roles()
            active_prov = _enrich_provider_out(store, raw_prov, None, bound_map)
        active_ref = ActivePromptRef(
            id=rev_binding.prompt.id,
            profile=rev_binding.prompt.profile,
            version=rev_binding.prompt.version,
            prompt_hash=rev_binding.prompt.prompt_hash,
        )

    active_epoch_id = runtime_state.get("active_epoch_id")
    active_epoch = (
        store.get_risk_epoch(int(active_epoch_id)) if active_epoch_id is not None else None
    )
    trigger_detail = runtime_state.get("trigger_detail")
    halt_state = HaltStateOut(
        is_halted=bool(runtime_state.get("is_halted", False)),
        halt_code=str(runtime_state.get("halt_code") or ""),
        actual_value=runtime_state.get("actual_value"),
        threshold_value=runtime_state.get("threshold_value"),
        trigger_detail=dict(trigger_detail) if isinstance(trigger_detail, dict) else {},
        halted_at=runtime_state.get("halted_at"),
        active_epoch_id=int(active_epoch_id) if active_epoch_id is not None else None,
        current_baseline_capital=(
            active_epoch.baseline_capital if active_epoch is not None else None
        ),
        snapshot_is_degraded=False,
    )
    hetero = classify_heterogeneity(
        mode,
        bindings.get(LLMRole.REVIEWER),
        bindings.get(LLMRole.CRITIC),
    )
    invariants = _offline_preflight_invariants(
        store=store,
        strategy=eff_strategy,
        timeframe=timeframe,
        mode=mode,
        bindings=bindings,
        hetero=hetero,
        halt_state=halt_state,
        is_live=_is_live_mode(config),
    )

    return LLMStatusOut(
        enabled=bool(config.get("llm", {}).get("enabled", False)),
        runtime_attached=False,
        circuit_state=CircuitState.CLOSED.value,
        consecutive_failures=0,
        active_provider=active_prov,
        active_prompt=active_ref,
        latency_p50_ms=stats["latency_p50_ms"],
        latency_p95_ms=stats["latency_p95_ms"],
        total_requests_1h=stats["total_requests_1h"],
        error_rate_1h=stats["error_rate_1h"],
        error_counts_1h=stats["error_counts_1h"],
        pair_freshness=[],
        active_strategy=eff_strategy,
        epoch_initialized=active_epoch is not None,
        agent_mode=mode,
        binding_epoch=binding_epoch,
        heterogeneity_status=hetero,
        preflight_invariants=invariants,
        halt_state=halt_state,
    )


@router.get("/logs", response_model=AuditLogListOut)
def list_audit_logs(
    pair: str | None = None,
    provider_id: str | None = None,
    prompt_hash: str | None = None,
    error_class: str | None = None,
    action: str | None = None,
    gate_outcome: str | None = None,
    trade_id: int | None = None,
    run_id: str | None = None,
    role: LLMRole | None = None,
    quant_strategy: str | None = None,
    human_decision: HumanDecision | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    config: Config = Depends(get_config),
) -> AuditLogListOut:
    store = _get_store(config)
    total, items = store.query_audit_logs(
        pair=pair,
        provider_id=provider_id,
        prompt_hash=prompt_hash,
        error_class=error_class,
        action=action,
        gate_outcome=gate_outcome,
        trade_id=trade_id,
        run_id=run_id,
        role=role.value if role is not None else None,
        quant_strategy=quant_strategy,
        human_decision=human_decision.value if human_decision is not None else None,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return AuditLogListOut(total=total, items=items)


@router.get("/logs/{trace_id}", response_model=AuditLogDetailOut)
def get_audit_log_detail(
    trace_id: str,
    config: Config = Depends(get_config),
) -> AuditLogDetailOut:
    store = _get_store(config)
    detail = store.get_audit_detail(trace_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Trace ID 请求记录。")
    return detail


# --- Evaluation & Offline A/B Replay ---


@router.get("/eval/live-attribution", response_model=LiveAttributionOut)
def get_live_attribution(
    since: str | None = None,
    until: str | None = None,
    prompt_hash: str | None = None,
    provider_id: str | None = None,
    quant_strategy: str | None = None,
    config: Config = Depends(get_config),
) -> LiveAttributionOut:
    store = _get_store(config)
    return compute_live_attribution(
        store,
        config,
        since=since,
        until=until,
        prompt_hash=prompt_hash,
        provider_id=provider_id,
        quant_strategy=quant_strategy,
    )


@router.post("/eval/runs", response_model=EvalRunOut)
def create_eval_run(
    payload: EvalRunCreate,
    config: Config = Depends(get_config),
) -> EvalRunOut:
    runner = _get_eval_runner(config)
    try:
        return runner.start_run(payload)
    except ColdStartError as exc:
        _raise_structured_error(exc.status_code, exc.code, exc.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/eval/runs", response_model=EvalRunListOut)
def list_eval_runs(config: Config = Depends(get_config)) -> EvalRunListOut:
    store = _get_store(config)
    return EvalRunListOut(runs=store.list_eval_runs())


@router.get("/eval/runs/{run_id}", response_model=EvalRunOut)
def get_eval_run(run_id: str, config: Config = Depends(get_config)) -> EvalRunOut:
    store = _get_store(config)
    run = store.get_eval_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="未找到指定的离线测评任务。")
    return run


@router.get("/eval/runs/{run_id}/samples", response_model=EvalSampleListOut)
def list_eval_samples(
    run_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    config: Config = Depends(get_config),
) -> EvalSampleListOut:
    store = _get_store(config)
    if store.get_eval_run(run_id) is None:
        raise HTTPException(status_code=404, detail="未找到指定的离线测评任务。")
    total, items = store.query_eval_samples(run_id, limit=limit, offset=offset)
    return EvalSampleListOut(total=total, items=items)


@router.post("/eval/runs/{run_id}/cancel", response_model=EvalRunOut)
def cancel_eval_run(run_id: str, config: Config = Depends(get_config)) -> EvalRunOut:
    runner = _get_eval_runner(config)
    run = runner.cancel_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="未找到指定的离线测评任务。")
    return run
