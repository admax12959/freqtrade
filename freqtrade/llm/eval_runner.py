# ruff: noqa: RUF001
"""Offline A/B Replay Evaluation Runner with live-GPU yield and promotion gates."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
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
from freqtrade.llm.prompts import PromptBundle, render_prompt_pair
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import ErrorClass, EvalRunCreate, EvalRunOut


logger = logging.getLogger(__name__)


def _score_directional_hit(action: str, ret: float | None) -> bool | None:
    if ret is None or action not in ("long", "short"):
        return None
    return (action == "long" and ret > 0) or (action == "short" and ret < 0)


def _score_sim_pnl_bps(
    action: str,
    raw_ret_4: float | None,
    *,
    fee_stress_multiplier: float,
    base_taker_fee: float = DEFAULT_TAKER_FEE,
) -> float | None:
    """Compute fee-stressed simulated PnL in bps on unsigned pre-fee raw_ret_4."""
    if raw_ret_4 is None:
        return None
    if action not in ("long", "short"):
        return 0.0
    side = 1.0 if action == "long" else -1.0
    stressed_fee = 2.0 * base_taker_fee * fee_stress_multiplier
    return round(((side * raw_ret_4) - stressed_fee) * 10_000.0, 2)


def _summarize_arm(samples: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(samples)
    if total == 0:
        return {
            "samples": 0,
            "json_valid_rate": 0.0,
            "json_error_rate": 1.0,
            "latency_p50_ms": 0.0,
            "latency_p95_ms": 0.0,
            "hit_rate_1": None,
            "hit_rate_4": None,
            "hit_rate_12": None,
            "avg_sim_pnl_bps": None,
            "total_sim_pnl_bps": 0.0,
        }

    json_errors = sum(
        1
        for s in samples
        if s["error_class"]
        in (
            ErrorClass.INVALID_JSON.value,
            ErrorClass.SCHEMA_VALIDATION_ERROR.value,
            ErrorClass.THINKING_TRUNCATED.value,
        )
    )
    latencies = sorted(float(s["total_ms"]) for s in samples)
    p50 = latencies[int(0.50 * (total - 1))]
    p95 = latencies[int(0.95 * (total - 1))]

    def _hit_rate(key: str) -> float | None:
        vals = [s[key] for s in samples if s[key] is not None]
        return round(sum(1 for v in vals if v) / len(vals), 4) if vals else None

    pnls = [float(s["sim_pnl_bps"]) for s in samples if s["sim_pnl_bps"] is not None]
    return {
        "samples": total,
        "json_valid_rate": round(1.0 - (json_errors / total), 4),
        "json_error_rate": round(json_errors / total, 4),
        "latency_p50_ms": round(p50, 2),
        "latency_p95_ms": round(p95, 2),
        "hit_rate_1": _hit_rate("hit_1"),
        "hit_rate_4": _hit_rate("hit_4"),
        "hit_rate_12": _hit_rate("hit_12"),
        "avg_sim_pnl_bps": round(sum(pnls) / len(pnls), 2) if pnls else None,
        "total_sim_pnl_bps": round(sum(pnls), 2) if pnls else 0.0,
    }


def evaluate_promotion_gates(
    arm_a: dict[str, Any],
    arm_b: dict[str, Any] | None,
    *,
    min_samples: int,
    max_json_error_rate: float,
) -> tuple[bool, list[str]]:
    """Evaluate hard promotion gates (min samples, JSON error cap, cost-stressed net PnL)."""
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


class EvalRunner:
    """Concurrency=1 background replay runner that yields to live Colab inference."""

    def __init__(
        self,
        store: LLMStore,
        config: Config,
        ssrf_policy: SSRFPolicy,
        *,
        is_live_busy_fn: Callable[[], bool] | None = None,
        live_base_url_fn: Callable[[], str | None] | None = None,
        client_factory: Callable[[], OpenAICompatClient] | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._ssrf_policy = ssrf_policy
        self._is_live_busy = is_live_busy_fn or (lambda: False)
        self._live_base_url = live_base_url_fn or (lambda: None)
        self._client_factory = client_factory or (
            lambda: OpenAICompatClient(ssrf_policy=self._ssrf_policy)
        )
        self._lock = threading.Lock()
        self._active_run_id: str | None = None
        self._cancel_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}

    def start_run(self, req: EvalRunCreate) -> EvalRunOut:
        llm_cfg = self._config.get("llm", {})
        allow_shared = bool(llm_cfg.get("allow_shared_live_provider", False))
        min_delay = float(llm_cfg.get("eval_min_delay_secs", 2.0))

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

        live_url = self._live_base_url()
        if live_url and not allow_shared:
            for p in (prov_a, prov_b):
                if p and p.base_url.rstrip("/") == live_url.rstrip("/"):
                    raise ValueError(
                        "当前实盘正在使用相同的 Provider 端点；为避免抢占 Colab GPU 算力，"
                        "请使用独立测评 Provider，或在 config.json 中设置 "
                        "llm.allow_shared_live_provider = true。"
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

        rows = self._store.fetch_raw_audit_rows(
            pair=req.pair,
            since=req.since,
            until=req.until,
            limit=req.limit,
        )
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
        )

        thread = threading.Thread(
            target=self._run_worker_sync,
            name=f"FTLLMEval-{run_id}",
            args=(run_id, req, rows, prov_a, prompt_a, prov_b, prompt_b, min_delay, cancel_ev),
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
                    run_id, req, rows, prov_a, prompt_a, prov_b, prompt_b, min_delay, cancel_ev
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

    async def _execute_run_async(
        self,
        run_id: str,
        req: EvalRunCreate,
        rows: list[dict[str, Any]],
        prov_a: ProviderRuntimeConfig,
        prompt_a: PromptBundle,
        prov_b: ProviderRuntimeConfig | None,
        prompt_b: PromptBundle | None,
        min_delay: float,
        cancel_ev: threading.Event,
    ) -> None:
        client = self._client_factory()
        fwd_map = compute_raw_forward_returns_for_rows(rows, self._config)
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
                rets = fwd_map.get(str(row["trace_id"]), (None, None, None))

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

            sum_a = _summarize_arm(arm_a_samples)
            sum_b = _summarize_arm(arm_b_samples) if prov_b and prompt_b else None
            passed, reasons = evaluate_promotion_gates(
                sum_a,
                sum_b,
                min_samples=req.min_samples,
                max_json_error_rate=req.max_json_error_rate,
            )
            summary_payload: dict[str, Any] = {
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
            await asyncio.to_thread(
                self._store.update_eval_run,
                run_id,
                status="completed",
                completed_samples=completed,
                summary_metrics=summary_payload,
                passed_gates=passed,
                gate_reasons=reasons,
                finished=True,
            )
        finally:
            await client.aclose()

    async def _replay_one(
        self,
        *,
        client: OpenAICompatClient,
        run_id: str,
        arm: str,
        row: dict[str, Any],
        snapshot: dict[str, Any],
        rets: tuple[float | None, float | None, float | None],
        provider: ProviderRuntimeConfig,
        prompt: PromptBundle,
        fee_stress_multiplier: float,
    ) -> dict[str, Any]:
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
                "source_trace_id": str(row["trace_id"]),
                "pair": str(row["pair"]),
                "candle_ts": row.get("candle_ts"),
                "ref_price": row.get("ref_price"),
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
            }

        outcome = await client.complete_decision(
            provider,
            system_prompt=sys_txt,
            user_prompt=usr_txt,
            temperature=prompt.temperature,
            max_tokens=prompt.max_tokens,
            allow_thinking=prompt.allow_thinking,
            min_confidence=0.0,
        )
        action = outcome.payload.action if outcome.payload else "hold"
        conf = outcome.payload.confidence if outcome.payload else 0.0
        return {
            "eval_run_id": run_id,
            "arm": arm,
            "source_trace_id": str(row["trace_id"]),
            "pair": str(row["pair"]),
            "candle_ts": row.get("candle_ts"),
            "ref_price": row.get("ref_price"),
            "forward_ret_1": rets[0],
            "forward_ret_4": rets[1],
            "forward_ret_12": rets[2],
            "action": action,
            "confidence": conf,
            "error_class": outcome.error_class.value,
            "total_ms": round(outcome.http_ms + outcome.parse_ms, 2),
            "hit_1": _score_directional_hit(action, rets[0]),
            "hit_4": _score_directional_hit(action, rets[1]),
            "hit_12": _score_directional_hit(action, rets[2]),
            "sim_pnl_bps": _score_sim_pnl_bps(
                action, rets[1], fee_stress_multiplier=fee_stress_multiplier
            ),
        }
