# ruff: noqa: RUF001
"""FastAPI REST endpoints for the native Freqtrade LLM platform (/api/v1/llm/*).

Works in BOTH trading mode (live/dry-run) and webserver mode (JWT/Basic auth only).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from freqtrade.constants import Config
from freqtrade.llm.attribution import compute_live_attribution
from freqtrade.llm.client import OpenAICompatClient
from freqtrade.llm.eval_runner import EvalRunner
from freqtrade.llm.manager import build_ssrf_policy, create_llm_store
from freqtrade.llm.prompts import (
    default_sample_context,
    diff_prompts,
    estimate_tokens,
    render_prompt_pair,
)
from freqtrade.llm.ssrf import SSRFBlockedError, validate_url_static
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    ActivePromptRef,
    AuditLogDetailOut,
    AuditLogListOut,
    CircuitState,
    EvalRunCreate,
    EvalRunListOut,
    EvalRunOut,
    EvalSampleListOut,
    LiveAttributionOut,
    LLMStatusOut,
    PromptCreate,
    PromptDiffOut,
    PromptListOut,
    PromptPreviewRequest,
    PromptPreviewResponse,
    PromptVersionOut,
    ProviderCreate,
    ProviderDeleteOut,
    ProviderListOut,
    ProviderOut,
    ProviderTestOut,
    ProviderUpdate,
)
from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/llm", tags=["LLM"])

_probe_lock = asyncio.Lock()
_standalone_stores: dict[str, LLMStore] = {}
_eval_runners: dict[str, EvalRunner] = {}


def _get_live_manager() -> Any | None:
    rpc = get_rpc_optional()
    if rpc is None:
        return None
    return getattr(rpc._freqtrade, "llm", None)


def _get_store(config: Config) -> LLMStore:
    mgr = _get_live_manager()
    if mgr is not None:
        return mgr.store
    llm_db = config.get("llm", {}).get("audit_db_path")
    key = str(llm_db or config.get("user_data_dir") or "default")
    if key not in _standalone_stores:
        _standalone_stores[key] = create_llm_store(config)
    return _standalone_stores[key]


def _get_eval_runner(config: Config) -> EvalRunner:
    store = _get_store(config)
    key = str(store.db_path)
    if key not in _eval_runners:
        policy = build_ssrf_policy(config)
        _eval_runners[key] = EvalRunner(
            store=store,
            config=config,
            ssrf_policy=policy,
            is_live_busy_fn=lambda: bool((m := _get_live_manager()) and m.is_live_busy()),
            live_base_url_fn=lambda: m.active_base_url() if (m := _get_live_manager()) else None,
        )
    return _eval_runners[key]


def reset_llm_api_caches() -> None:
    """Cleanup cached standalone stores and eval runners (used on shutdown and tests)."""
    for runner in list(_eval_runners.values()):
        runner.shutdown()
    _eval_runners.clear()
    for store in list(_standalone_stores.values()):
        store.close()
    _standalone_stores.clear()


# --- Providers ---


@router.get("/providers", response_model=ProviderListOut)
def list_providers(config: Config = Depends(get_config)) -> ProviderListOut:
    store = _get_store(config)
    return ProviderListOut(providers=store.list_providers())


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
    activate = len(store.list_providers()) == 0
    created = store.create_provider(payload, activate=activate)
    if activate and (mgr := _get_live_manager()) is not None:
        mgr.reload_active_state()
    return created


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
    if updated.is_active and (mgr := _get_live_manager()) is not None:
        mgr.reload_active_state()
    return updated


@router.delete("/providers/{provider_id}", response_model=ProviderDeleteOut)
def delete_provider(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderDeleteOut:
    store = _get_store(config)
    ok, msg = store.delete_provider(provider_id)
    if not ok:
        code = 404 if "未找到" in msg else 400
        raise HTTPException(status_code=code, detail=msg)
    return ProviderDeleteOut(deleted=True, id=provider_id)


@router.post("/providers/{provider_id}/activate", response_model=ProviderOut)
def activate_provider(
    provider_id: str,
    config: Config = Depends(get_config),
) -> ProviderOut:
    store = _get_store(config)
    activated = store.activate_provider(provider_id)
    if activated is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Provider。")
    if (mgr := _get_live_manager()) is not None:
        mgr.reload_active_state()
    return activated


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


# --- Prompts ---


@router.get("/prompts", response_model=PromptListOut)
def list_prompts(config: Config = Depends(get_config)) -> PromptListOut:
    store = _get_store(config)
    return PromptListOut(prompts=store.list_prompts())


@router.post("/prompts", response_model=PromptVersionOut)
def create_prompt(
    payload: PromptCreate,
    config: Config = Depends(get_config),
) -> PromptVersionOut:
    store = _get_store(config)
    try:
        activate = len(store.list_prompts()) == 0
        created = store.create_prompt(payload, activate=activate)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if activate and (mgr := _get_live_manager()) is not None:
        mgr.reload_active_state()
    return created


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
    store = _get_store(config)
    activated = store.activate_prompt(prompt_id)
    if activated is None:
        raise HTTPException(status_code=404, detail="未找到指定的 Prompt 版本。")
    if (mgr := _get_live_manager()) is not None:
        mgr.reload_active_state()
    return activated


# --- Status & Request Logs ---


@router.get("/status", response_model=LLMStatusOut)
def get_llm_status(config: Config = Depends(get_config)) -> LLMStatusOut:
    mgr = _get_live_manager()
    if mgr is not None:
        return mgr.get_status()

    store = _get_store(config)
    stats = store.get_recent_1h_stats()
    providers = store.list_providers()
    active_prov = next((p for p in providers if p.is_active), None)
    prompts = store.list_prompts()
    active_p = next((p for p in prompts if p.is_active), None)
    active_ref = (
        ActivePromptRef(
            id=active_p.id,
            profile=active_p.profile,
            version=active_p.version,
            prompt_hash=active_p.prompt_hash,
        )
        if active_p
        else None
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
    )


@router.post("/eval/runs", response_model=EvalRunOut)
def create_eval_run(
    payload: EvalRunCreate,
    config: Config = Depends(get_config),
) -> EvalRunOut:
    runner = _get_eval_runner(config)
    try:
        return runner.start_run(payload)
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
