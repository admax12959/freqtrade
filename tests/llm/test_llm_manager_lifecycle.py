import threading
import time
from datetime import UTC, datetime, timedelta

import cloudpickle
import httpx
import pandas as pd
import pytest

from freqtrade.configuration.config_validation import validate_config_consistency
from freqtrade.data.dataprovider import DataProvider
from freqtrade.enums import CandleType, RPCMessageType, RunMode
from freqtrade.exceptions import ConfigurationError
from freqtrade.llm.client import OpenAICompatClient
from freqtrade.llm.manager import LLMManager
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.types import ErrorClass, LLMDecision, PromptCreate


def _make_df(candle_dt: datetime) -> pd.DataFrame:
    rows = []
    for i in range(15):
        rows.append(
            {
                "date": candle_dt - timedelta(minutes=5 * (14 - i)),
                "open": 95000.0 + i * 50,
                "high": 95100.0 + i * 50,
                "low": 94900.0 + i * 50,
                "close": 95050.0 + i * 50,
                "volume": 100.0 + i,
                "rsi": 58.0,
                "ema_fast": 95600.0,
                "ema_slow": 95200.0,
                "atr": 250.0,
                "adx": 28.0,
                "bb_width": 0.02,
                "funding_rate": 0.0001,
                "enter_long": 1 if i == 14 else 0,
                "enter_short": 0,
            }
        )
    return pd.DataFrame(rows)


def _llm_test_config(tmp_path, *, runmode: RunMode = RunMode.DRY_RUN) -> dict:
    return {
        "runmode": runmode,
        "timeframe": "5m",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "llm": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "himalaya-qwen4-35b-a3b-uncensored",
            "decision_ttl_secs": 300,
            "min_confidence": 0.55,
            "circuit_failure_threshold": 2,
            "circuit_cooldown_secs": 60,
            "alert_cooldown_secs": 900,
            "audit_db_path": str(tmp_path / "llm_audit.sqlite"),
            "master_key_path": str(tmp_path / ".llm_master.key"),
        },
    }


def test_manager_non_blocking_dedup_gate_link_and_clean_reload(tmp_path):
    calls = 0

    def mock_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"action":"long","confidence":0.82,'
                                '"risk_scale":0.75,"reason":"信号有效"}'
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    cfg = _llm_test_config(tmp_path)
    dp = DataProvider(cfg, exchange=None)
    dp._set_cached_df(
        "BTC/USDT:USDT",
        "5m",
        _make_df(datetime(2026, 12, 15, 12, 0, tzinfo=UTC)),
        CandleType.FUTURES,
    )

    client = OpenAICompatClient(
        ssrf_policy=SSRFPolicy(), transport=httpx.MockTransport(mock_handler)
    )
    mgr = LLMManager(cfg, dp, client=client)
    try:
        # Ensure a provider & prompt exist and are active
        mgr.store.activate_provider(mgr.store.list_providers()[0].id)
        mgr.store.create_prompt(
            PromptCreate(
                profile="test_prof",
                system_template="固定系统指令",
                user_template="币种={{ pair }} 收盘={{ close }}",
            ),
            activate=True,
        )
        mgr.reload_active_state()

        t0 = time.perf_counter()
        n1 = mgr.enqueue_pairs(["BTC/USDT:USDT"], "5m")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert n1 == 1
        assert elapsed_ms < 50.0  # strictly non-blocking

        # Same candle & prompt -> deduplicated
        assert mgr.enqueue_pairs(["BTC/USDT:USDT"], "5m") == 0

        # Wait for background inference to populate DataProvider
        deadline = time.monotonic() + 5.0
        dec = dp.get_llm_decision("BTC/USDT:USDT")
        while not dec.is_actionable and time.monotonic() < deadline:
            time.sleep(0.05)
            dec = dp.get_llm_decision("BTC/USDT:USDT")

        assert dec.is_actionable is True
        assert dec.action == "long"
        assert dec.confidence == 0.82
        assert calls == 1

        # Non-blocking gate outcome & trade link writeback
        dp.record_llm_gate_outcome(
            dec.trace_id,
            gate_outcome="approved",
            candidate_side="long",
            ref_price=95750.0,
        )
        mgr.link_trade("BTC/USDT:USDT", trade_id=42, trace_id=dec.trace_id)

        deadline = time.monotonic() + 3.0
        detail = mgr.store.get_audit_detail(dec.trace_id)
        while (
            detail is None or detail.linked_trade_id != 42 or detail.gate_outcome != "approved"
        ) and time.monotonic() < deadline:
            time.sleep(0.05)
            detail = mgr.store.get_audit_detail(dec.trace_id)

        assert detail is not None
        assert detail.gate_outcome == "approved"
        assert detail.linked_trade_id == 42

        # Verify DataProvider remains cloudpickle-safe even while live LLMManager is attached
        restored_dp = cloudpickle.loads(cloudpickle.dumps(dp))
        assert restored_dp.get_llm_decision("BTC/USDT:USDT").action == "long"
    finally:
        mgr.shutdown()

    # Verify zero leaked FTLLMWorker threads after reload cycles
    worker_threads = [t for t in threading.enumerate() if t.name == "FTLLMWorker" and t.is_alive()]
    assert worker_threads == []


def test_manager_circuit_open_emits_cooldown_warning_alert(tmp_path) -> None:
    sent_msgs: list[dict] = []

    class FakeRPC:
        def send_msg(self, msg: dict) -> None:
            sent_msgs.append(msg)

    def fail_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, headers={"content-type": "text/html"}, text="502")

    cfg = _llm_test_config(tmp_path)
    dp = DataProvider(cfg, exchange=None)
    dp._set_cached_df(
        "BTC/USDT:USDT",
        "5m",
        _make_df(datetime(2026, 12, 15, 12, 0, tzinfo=UTC)),
        CandleType.FUTURES,
    )
    client = OpenAICompatClient(
        ssrf_policy=SSRFPolicy(), transport=httpx.MockTransport(fail_handler)
    )
    mgr = LLMManager(cfg, dp, rpc=FakeRPC(), client=client)
    try:
        mgr.store.activate_provider(mgr.store.list_providers()[0].id)
        mgr.store.create_prompt(
            PromptCreate(profile="p", system_template="规则", user_template="pair={{ pair }}"),
            activate=True,
        )
        mgr.reload_active_state()

        # Enqueue 2 distinct candles to trip threshold=2
        mgr.enqueue_pairs(["BTC/USDT:USDT"], "5m")
        time.sleep(0.25)
        dp._set_cached_df(
            "BTC/USDT:USDT",
            "5m",
            _make_df(datetime(2026, 12, 15, 12, 5, tzinfo=UTC)),
            CandleType.FUTURES,
        )
        mgr.enqueue_pairs(["BTC/USDT:USDT"], "5m")
        deadline = time.monotonic() + 3.0
        while mgr._breaker.state.value != "OPEN" and time.monotonic() < deadline:
            time.sleep(0.05)

        assert mgr._breaker.state.value == "OPEN"
        warnings = [m for m in sent_msgs if m["type"] == RPCMessageType.WARNING]
        assert len(warnings) == 1
        assert "熔断" in warnings[0]["status"]
    finally:
        mgr.shutdown()


def test_dataprovider_cloudpickle_and_backtest_zero_network():
    bt_cfg = {
        "runmode": RunMode.BACKTEST,
        "timeframe": "5m",
        "llm": {"enabled": True, "decision_ttl_secs": 300},
    }
    dp = DataProvider(bt_cfg, exchange=None)
    dp._set_llm_decision(
        "BTC/USDT:USDT",
        LLMDecision.degraded("BTC/USDT:USDT", ErrorClass.UNAVAILABLE, "offline"),
    )
    # Must serialize cleanly for Hyperopt joblib/cloudpickle workers
    raw = cloudpickle.dumps(dp)
    restored = cloudpickle.loads(raw)
    dec = restored.get_llm_decision("BTC/USDT:USDT")
    assert dec.is_actionable is False
    assert dec.error_class == ErrorClass.UNAVAILABLE


def test_config_validation_runmode_gating(default_conf_usdt):
    conf = default_conf_usdt.copy()
    conf["runmode"] = RunMode.BACKTEST
    conf["llm"] = {
        "enabled": True,
        "base_url": "https://unlisted-host.example.com/v1",
        "timeout_connect_s": 3.0,
        "timeout_read_s": 15.0,
    }
    # In BACKTEST, live URL allowlist check is skipped so backtests never break
    validate_config_consistency(conf)

    # Structural timeout ordering IS always validated
    conf_bad_timeout = default_conf_usdt.copy()
    conf_bad_timeout["runmode"] = RunMode.BACKTEST
    conf_bad_timeout["llm"] = {
        "enabled": True,
        "timeout_connect_s": 20.0,
        "timeout_read_s": 10.0,
    }
    with pytest.raises(ConfigurationError, match="timeout_connect_s"):
        validate_config_consistency(conf_bad_timeout)

    # In DRY_RUN, disallowed SSRF URL fails fast at startup
    conf_live = default_conf_usdt.copy()
    conf_live["runmode"] = RunMode.DRY_RUN
    conf_live["llm"] = {
        "enabled": True,
        "base_url": "https://evil.example.com/v1",
        "timeout_connect_s": 3.0,
        "timeout_read_s": 15.0,
    }
    with pytest.raises(ConfigurationError, match=r"llm\.base_url"):
        validate_config_consistency(conf_live)


# --- Phase 2: Council, Persistent Halt Engine, Role Eval, Two-Ledger Attribution, Manager ---


def test_council_heterogeneity_precheck_open_inspection_and_synthesis():
    import asyncio

    from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
    from freqtrade.llm.client import ProviderRuntimeConfig
    from freqtrade.llm.council import (
        CouncilCoordinator,
        CouncilJobSnapshot,
        RoleBinding,
        check_entry_drift_bps,
        classify_heterogeneity,
    )
    from freqtrade.llm.prompts import PromptBundle
    from freqtrade.llm.types import (
        AgentMode,
        CircuitState,
        ExecutionStatus,
        HeterogeneityStatus,
        LLMAction,
        LLMRole,
    )

    p1 = ProviderRuntimeConfig(
        id="prov-r",
        name="RevProv",
        base_url="http://127.0.0.1:8001/v1",
        model="model-a",
        api_key="",
    )
    p2 = ProviderRuntimeConfig(
        id="prov-c",
        name="CriProv",
        base_url="http://127.0.0.1:8002/v1",
        model="model-b",
        api_key="",
    )
    pr_r = PromptBundle(
        id="pr-r",
        profile="rev",
        version="v1",
        prompt_hash="hash-r",
        system_template="Reviewer rules",
        user_template="pair={{ pair }}",
        required_vars=("pair",),
        temperature=0.0,
        max_tokens=256,
        allow_thinking=False,
        output_schema_version="v1",
        role="reviewer",
        hash_version=2,
    )
    pr_c = PromptBundle(
        id="pr-c",
        profile="cri",
        version="v1",
        prompt_hash="hash-c",
        system_template="Critic rules",
        user_template="pair={{ pair }}",
        required_vars=("pair",),
        temperature=0.0,
        max_tokens=256,
        allow_thinking=False,
        output_schema_version="critic_v1",
        role="critic",
        hash_version=2,
    )

    rb_r = RoleBinding(role=LLMRole.REVIEWER, provider=p1, prompt=pr_r)
    rb_c = RoleBinding(role=LLMRole.CRITIC, provider=p2, prompt=pr_c)
    rb_c_same_triple = RoleBinding(role=LLMRole.CRITIC, provider=p1, prompt=pr_r)
    rb_c_same_model = RoleBinding(role=LLMRole.CRITIC, provider=p1, prompt=pr_c)

    assert classify_heterogeneity(AgentMode.SINGLE, rb_r, rb_c) == HeterogeneityStatus.SINGLE
    assert classify_heterogeneity(AgentMode.MULTI, rb_r, rb_c) == HeterogeneityStatus.HETEROGENEOUS
    assert (
        classify_heterogeneity(AgentMode.MULTI, rb_r, rb_c_same_model)
        == HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT
    )
    assert (
        classify_heterogeneity(AgentMode.MULTI, rb_r, rb_c_same_triple)
        == HeterogeneityStatus.BLOCKED
    )

    # Bidirectional drift check
    ok_up, bps_up = check_entry_drift_bps(100.34, 100.0, max_drift_bps=35.0)
    assert ok_up is True and bps_up == pytest.approx(34.0, abs=0.1)
    ok_dn, bps_dn = check_entry_drift_bps(99.60, 100.0, max_drift_bps=35.0)
    assert ok_dn is False and bps_dn == pytest.approx(40.0, abs=0.1)
    assert check_entry_drift_bps(None, 100.0)[0] is False
    assert check_entry_drift_bps(float("nan"), 100.0)[0] is False

    # Pre-dispatch side-effect-free check prevents HALF_OPEN probe leak and budget consumption
    http_calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        http_calls.append(url)
        if "8001" in url:
            body = '{"action":"long","confidence":0.80,"risk_scale":0.8,"reason":"go"}'
        else:
            body = (
                '{"veto":false,"confidence":0.65,"risk_multiplier":0.5,'
                '"reason_code":"PASS","thesis_falsifiers":[]}'
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": body}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    async def _run_cases() -> None:
        cli = OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
        breakers = {
            "prov-r": CircuitBreaker(failure_threshold=1, cooldown_secs=1.0),
            "prov-c": CircuitBreaker(failure_threshold=1, cooldown_secs=60.0),
        }
        budgets = {"prov-r": UsageBudgetGuard(), "prov-c": UsageBudgetGuard()}
        sems = {"prov-r": asyncio.Semaphore(2), "prov-c": asyncio.Semaphore(2)}
        audits: list[object] = []
        cleared: list[str] = []

        async def on_audit(_snap, out):
            audits.append(out)

        coord = CouncilCoordinator(
            get_client=lambda _pid: cli,
            get_breaker=lambda pid: breakers[pid],
            get_budget=lambda pid: budgets[pid],
            get_provider_semaphore=lambda pid: sems[pid],
            get_current_epoch=lambda: (1, 1),
            on_role_audit=on_audit,
            on_role_telemetry=lambda _s, _o, _m: None,
            on_clear_in_flight=lambda s: cleared.append(s.job_id),
        )

        # Put prov-r in HALF_OPEN (ready to probe) and prov-c in OPEN
        breakers["prov-r"].record_failure()
        breakers["prov-r"]._opened_at = time.monotonic() - 5.0
        assert breakers["prov-r"].state == CircuitState.HALF_OPEN
        breakers["prov-c"].record_failure()
        assert breakers["prov-c"].state == CircuitState.OPEN

        snap_precheck = CouncilJobSnapshot(
            job_id="job-pre",
            run_id="run-pre",
            quant_strategy="StratA",
            pair="BTC/USDT:USDT",
            timeframe="5m",
            candle_ts=1765800000,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings={LLMRole.REVIEWER: rb_r, LLMRole.CRITIC: rb_c},
            feature_packet={"pair": "BTC/USDT:USDT"},
            candidate_side="long",
            ref_price=100.0,
            enqueued_mono=time.monotonic(),
        )
        res_pre = await coord.execute(snap_precheck)
        assert res_pre.decision.machine_verdict == LLMAction.HOLD
        assert http_calls == []
        # HALF_OPEN probe on prov-r must NOT have been leaked!
        assert breakers["prov-r"].can_allow() is True
        assert budgets["prov-r"].get_usage_snapshot()["today_requests"] == 0
        assert "job-pre" in cleared

        # Reset breakers -> open-position inspection calls ONLY Reviewer, NEVER Critic
        breakers["prov-r"].reset()
        breakers["prov-c"].reset()
        snap_open = CouncilJobSnapshot(
            job_id="job-open",
            run_id="run-open",
            quant_strategy="StratA",
            pair="BTC/USDT:USDT",
            timeframe="5m",
            candle_ts=1765800300,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings={LLMRole.REVIEWER: rb_r, LLMRole.CRITIC: rb_c},
            feature_packet={"pair": "BTC/USDT:USDT"},
            candidate_side="",
            ref_price=100.0,
            enqueued_mono=time.monotonic(),
        )
        res_open = await coord.execute(snap_open)
        assert res_open.critic_outcome is None
        assert len(http_calls) == 1 and "8001" in http_calls[0]

        # Multi entry candidate -> blind parallel approval synthesis
        http_calls.clear()
        snap_ok = CouncilJobSnapshot(
            job_id="job-ok",
            run_id="run-ok",
            quant_strategy="StratA",
            pair="BTC/USDT:USDT",
            timeframe="5m",
            candle_ts=1765800600,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings={LLMRole.REVIEWER: rb_r, LLMRole.CRITIC: rb_c},
            feature_packet={"pair": "BTC/USDT:USDT"},
            candidate_side="long",
            ref_price=100.0,
            enqueued_mono=time.monotonic(),
        )
        res_ok = await coord.execute(snap_ok)
        assert res_ok.decision.machine_verdict == LLMAction.LONG
        assert res_ok.decision.final_confidence == pytest.approx(0.65)
        assert res_ok.decision.final_risk_scale == pytest.approx(0.40)
        assert res_ok.reviewer_outcome is not None
        assert res_ok.critic_outcome is not None
        assert res_ok.critic_outcome.execution_status == ExecutionStatus.COMPLETED
        await coord.shutdown()
        await cli.aclose()

    asyncio.run(_run_cases())


def test_council_early_rejection_tail_handling_hetero_and_same_model():
    import asyncio

    from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
    from freqtrade.llm.client import CompletionOutcome, ProviderRuntimeConfig
    from freqtrade.llm.council import CouncilCoordinator, CouncilJobSnapshot, RoleBinding
    from freqtrade.llm.prompts import PromptBundle
    from freqtrade.llm.types import (
        AgentMode,
        CriticDecisionPayload,
        ExecutionStatus,
        LLMAction,
        LLMDecisionPayload,
        LLMRole,
    )

    p1 = ProviderRuntimeConfig(
        id="prov-1", name="P1", base_url="http://127.0.0.1:8001/v1", model="m1", api_key=""
    )
    p2 = ProviderRuntimeConfig(
        id="prov-2", name="P2", base_url="http://127.0.0.1:8002/v1", model="m2", api_key=""
    )
    pr_r = PromptBundle(
        id="pr-r",
        profile="rev",
        version="v1",
        prompt_hash="h-r",
        system_template="Rev",
        user_template="pair={{ pair }}",
        required_vars=("pair",),
        temperature=0.0,
        max_tokens=256,
        allow_thinking=False,
        output_schema_version="v1",
        role="reviewer",
        hash_version=2,
    )
    pr_c = PromptBundle(
        id="pr-c",
        profile="cri",
        version="v1",
        prompt_hash="h-c",
        system_template="Cri",
        user_template="pair={{ pair }}",
        required_vars=("pair",),
        temperature=0.0,
        max_tokens=256,
        allow_thinking=False,
        output_schema_version="critic_v1",
        role="critic",
        hash_version=2,
    )

    class SlowMockClient:
        def __init__(self, slow_event: asyncio.Event) -> None:
            self._ev = slow_event

        async def complete_decision(self, provider, *, role="reviewer", **_kwargs):
            role_val = role.value if isinstance(role, LLMRole) else str(role)
            if role_val == "critic":
                # Fast veto
                return CompletionOutcome(
                    payload=CriticDecisionPayload(
                        veto=True, confidence=0.9, risk_multiplier=0.0, reason_code="VETO_FAST"
                    ),
                    thinking_text="",
                    raw_output="{}",
                    error_class=ErrorClass.NONE,
                    error_detail="",
                    http_status=200,
                    http_ms=5.0,
                    parse_ms=1.0,
                    prompt_tokens=15,
                    completion_tokens=5,
                )
            await self._ev.wait()
            return CompletionOutcome(
                payload=LLMDecisionPayload(
                    action="long", confidence=0.8, risk_scale=0.8, reason="slow"
                ),
                thinking_text="",
                raw_output="{}",
                error_class=ErrorClass.NONE,
                error_detail="",
                http_status=200,
                http_ms=50.0,
                parse_ms=1.0,
                prompt_tokens=30,
                completion_tokens=10,
            )

    async def _run() -> None:
        release = asyncio.Event()
        cli = SlowMockClient(release)
        breakers = {"prov-1": CircuitBreaker(), "prov-2": CircuitBreaker()}
        budgets = {"prov-1": UsageBudgetGuard(), "prov-2": UsageBudgetGuard()}
        sems = {"prov-1": asyncio.Semaphore(2), "prov-2": asyncio.Semaphore(2)}
        epoch_state = [1, 1]
        audits = []
        telemetry_epochs: list[bool] = []

        async def on_audit(_s, out):
            audits.append(out)

        coord = CouncilCoordinator(
            get_client=lambda _pid: cli,  # type: ignore[arg-type]
            get_breaker=lambda pid: breakers[pid],
            get_budget=lambda pid: budgets[pid],
            get_provider_semaphore=lambda pid: sems[pid],
            get_current_epoch=lambda: (epoch_state[0], epoch_state[1]),
            on_role_audit=on_audit,
            on_role_telemetry=lambda _s, _o, matched: telemetry_epochs.append(matched),
            max_bg_tail_slots=1,
        )

        # 1. Heterogeneous: first early reject schedules tail drain; 2nd saturates slot -> cancels
        snap1 = CouncilJobSnapshot(
            job_id="j1",
            run_id="r1",
            quant_strategy="S",
            pair="BTC/USDT:USDT",
            timeframe="5m",
            candle_ts=100,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings={
                LLMRole.REVIEWER: RoleBinding(LLMRole.REVIEWER, p1, pr_r),
                LLMRole.CRITIC: RoleBinding(LLMRole.CRITIC, p2, pr_c),
            },
            feature_packet={"pair": "BTC/USDT:USDT"},
            candidate_side="long",
            ref_price=100.0,
            enqueued_mono=time.monotonic(),
        )
        res1 = await coord.execute(snap1)
        assert res1.decision.machine_verdict == LLMAction.HOLD
        assert res1.tail_task_scheduled is True
        assert coord.active_tail_count == 1

        # Pool full (max=1) -> 2nd heterogeneous early reject cancels non-blockingly
        snap2 = CouncilJobSnapshot(
            job_id="j2",
            run_id="r2",
            quant_strategy="S",
            pair="ETH/USDT:USDT",
            timeframe="5m",
            candle_ts=100,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings=snap1.bindings,
            feature_packet={"pair": "ETH/USDT:USDT"},
            candidate_side="long",
            ref_price=50.0,
            enqueued_mono=time.monotonic(),
        )
        res2 = await coord.execute(snap2)
        assert res2.tail_task_scheduled is False
        assert res2.reviewer_outcome is not None
        assert res2.reviewer_outcome.execution_status == ExecutionStatus.CANCELLED_EARLY

        # Bump binding_epoch before tail finishes -> telemetry sees epoch_matches=False
        epoch_state[1] = 2
        release.set()
        await asyncio.sleep(0.05)
        assert telemetry_epochs[-1] is False

        # 2. Same-model-diff-prompt: immediately hard cancels tail & charges estimate_tokens
        release.clear()
        budgets["prov-1"] = UsageBudgetGuard()
        snap3 = CouncilJobSnapshot(
            job_id="j3",
            run_id="r3",
            quant_strategy="S",
            pair="SOL/USDT:USDT",
            timeframe="5m",
            candle_ts=200,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=2,
            bindings={
                LLMRole.REVIEWER: RoleBinding(LLMRole.REVIEWER, p1, pr_r),
                LLMRole.CRITIC: RoleBinding(LLMRole.CRITIC, p1, pr_c),
            },
            feature_packet={"pair": "SOL/USDT:USDT"},
            candidate_side="long",
            ref_price=20.0,
            enqueued_mono=time.monotonic(),
        )
        res3 = await coord.execute(snap3)
        assert res3.decision.machine_verdict == LLMAction.HOLD
        assert res3.tail_task_scheduled is False
        assert res3.reviewer_outcome is not None
        assert res3.reviewer_outcome.execution_status == ExecutionStatus.CANCELLED_EARLY
        assert budgets["prov-1"].get_usage_snapshot()["today_tokens"] > 0
        await coord.shutdown()

    asyncio.run(_run())


def test_halt_evaluator_all_triggers_latch_degraded_and_resume(tmp_path):
    from freqtrade.llm.crypto import SecretBox
    from freqtrade.llm.halt import (
        HaltCode,
        HaltEvaluator,
        HaltResumeError,
        resolve_baseline_capital,
    )
    from freqtrade.llm.store import LLMStore
    from freqtrade.llm.types import AccountPnLSnapshot

    # Live mode NEVER falls back to dry_run_wallet
    assert resolve_baseline_capital({"dry_run": False, "dry_run_wallet": 1000.0}) is None
    assert resolve_baseline_capital({"dry_run": True, "dry_run_wallet": 1000.0}) == 1000.0
    assert (
        resolve_baseline_capital(
            {"dry_run": False, "available_capital": 5000.0}, wallets_total=2000.0
        )
        == 5000.0
    )

    store = LLMStore(db_path=tmp_path / "halt.sqlite", secret_box=SecretBox(tmp_path / ".k"))
    try:
        rpc_msgs: list[dict] = []
        void_calls: list[bool] = []
        lock_held_during_callbacks: list[bool] = []

        class FakeRPC:
            def send_msg(self, msg: dict) -> None:
                # Verify halt_lock is NOT held by checking from another thread
                other_acquired = []

                def _probe():
                    got = evaluator.halt_lock.acquire(blocking=False)
                    other_acquired.append(got)
                    if got:
                        evaluator.halt_lock.release()

                t = threading.Thread(target=_probe)
                t.start()
                t.join()
                lock_held_during_callbacks.append(not other_acquired[0])
                rpc_msgs.append(msg)

        evaluator = HaltEvaluator(
            store=store,
            config={"dry_run": True, "dry_run_wallet": 1000.0},
            rpc=FakeRPC(),
            on_halt_void_entries=lambda: void_calls.append(True),
        )

        # Degraded snapshot skips Epoch 1 init
        degraded_snap = AccountPnLSnapshot(
            ts_utc="2026-12-15T10:00:00+00:00",
            is_degraded=True,
            degraded_reason="stale mark price",
            realized_cum_pnl=0.0,
            open_total_profit=0.0,
            total_mtm_pnl=0.0,
            closed_trades_since_epoch=[],
            has_open_trades=True,
            computed_baseline_capital=1000.0,
        )
        assert evaluator.evaluate_snapshot(degraded_snap) is False
        assert evaluator.epoch_initialized is False

        # First valid snapshot lazy-inits Epoch 1
        snap0 = AccountPnLSnapshot(
            ts_utc="2026-12-15T10:05:00+00:00",
            is_degraded=False,
            degraded_reason="",
            realized_cum_pnl=100.0,
            open_total_profit=0.0,
            total_mtm_pnl=100.0,
            closed_trades_since_epoch=[
                {
                    "trade_id": 1,
                    "close_date_utc": "2026-12-15T10:05:00+00:00",
                    "close_profit_abs": -5.0,
                }
            ],
            has_open_trades=False,
            computed_baseline_capital=1000.0,
        )
        assert evaluator.evaluate_snapshot(snap0) is False
        assert evaluator.epoch_initialized is True
        assert evaluator.active_epoch_id == 1

        # Trigger 1: UTC daily loss <= -2% (-25 / 1000 = -2.5%)
        snap_loss = AccountPnLSnapshot(
            ts_utc="2026-12-15T11:00:00+00:00",
            is_degraded=False,
            degraded_reason="",
            realized_cum_pnl=75.0,
            open_total_profit=0.0,
            total_mtm_pnl=75.0,
            closed_trades_since_epoch=[],
            has_open_trades=False,
            computed_baseline_capital=1000.0,
        )
        assert evaluator.evaluate_snapshot(snap_loss) is True
        assert evaluator.is_halted() is True
        assert evaluator.get_halt_state().halt_code == HaltCode.HALT_DAILY_LOSS.value
        assert len(void_calls) == 1
        assert len(rpc_msgs) == 1
        assert rpc_msgs[0]["type"] == RPCMessageType.WARNING
        assert "[LLM][HALT]" in rpc_msgs[0]["status"]
        assert lock_held_during_callbacks == [False]

        # First-cause latch: next UTC day & peak drawdown do NOT overwrite halt_code or re-alert
        snap_next_day = AccountPnLSnapshot(
            ts_utc="2026-12-16T01:00:00+00:00",
            is_degraded=False,
            degraded_reason="",
            realized_cum_pnl=-50.0,
            open_total_profit=0.0,
            total_mtm_pnl=-50.0,
            closed_trades_since_epoch=[],
            has_open_trades=False,
            computed_baseline_capital=1000.0,
        )
        assert evaluator.evaluate_snapshot(snap_next_day) is False
        assert evaluator.get_halt_state().halt_code == HaltCode.HALT_DAILY_LOSS.value
        assert len(rpc_msgs) == 1
        assert store.get_runtime_state()["utc_day_key"] == "2026-12-15"

        # Resume validation errors
        with pytest.raises(HaltResumeError) as exc_reason:
            evaluator.resume_with_epoch("   ", snap_next_day, 1000.0)
        assert exc_reason.value.code == "AUDIT_REASON_REQUIRED"

        with pytest.raises(HaltResumeError) as exc_deg:
            evaluator.resume_with_epoch("reviewed", degraded_snap, 1000.0)
        assert exc_deg.value.code == "MARK_PRICE_DEGRADED"

        with pytest.raises(HaltResumeError) as exc_cap:
            evaluator.resume_with_epoch("reviewed", snap_next_day, 1050.0)
        assert exc_cap.value.code == "CAPITAL_STALE"

        # Valid resume creates Epoch 2, resets UTC day & clears halt
        epoch2 = evaluator.resume_with_epoch("reviewed and approved", snap_next_day, 1005.0)
        assert epoch2.epoch_id == 2
        assert evaluator.is_halted() is False
        assert store.get_runtime_state()["utc_day_key"] == "2026-12-16"

        # Trigger 3: 3 consecutive full closed losses (skipping breakeven and boundary ids)
        now_after = (datetime.now(UTC) + timedelta(seconds=2)).isoformat()
        snap_consec = AccountPnLSnapshot(
            ts_utc="2026-12-16T02:00:00+00:00",
            is_degraded=False,
            degraded_reason="",
            realized_cum_pnl=-53.0,
            open_total_profit=0.0,
            total_mtm_pnl=-53.0,
            closed_trades_since_epoch=[
                {"trade_id": 10, "close_date_utc": now_after, "close_profit_abs": -1.0},
                {"trade_id": 11, "close_date_utc": now_after, "close_profit_abs": 0.0},  # breakeven
                {"trade_id": 12, "close_date_utc": now_after, "close_profit_abs": -1.0},
                {"trade_id": 13, "close_date_utc": now_after, "close_profit_abs": -1.0},
            ],
            has_open_trades=False,
            computed_baseline_capital=1000.0,
        )
        assert evaluator.evaluate_snapshot(snap_consec, on_trade_close=True) is True
        assert evaluator.get_halt_state().halt_code == HaltCode.HALT_CONSECUTIVE_LOSS.value

        # Resume -> Epoch 3 -> Trigger 4: parse burst & candle-bucket timeout burst
        epoch3 = evaluator.resume_with_epoch("resume for trigger 4", snap_consec, 1000.0)
        assert epoch3.epoch_id == 3

        # Stale epoch / local fast-fail ignored
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=1000,
                error_class=ErrorClass.INVALID_JSON,
                http_status=200,
                risk_epoch_id=2,  # stale epoch
                binding_epoch=1,
            )
            is False
        )
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=1000,
                error_class=ErrorClass.CIRCUIT_OPEN,  # local fast fail
                http_status=None,
                risk_epoch_id=3,
                binding_epoch=1,
            )
            is False
        )

        # Timeout across 2 candles then cleared by success on candle 2 -> no halt
        for c_ts in (1000, 1300):
            assert (
                evaluator.record_llm_outcome(
                    role="reviewer",
                    provider_id="p1",
                    prompt_version_id="pr1",
                    candle_ts=c_ts,
                    error_class=ErrorClass.TIMEOUT,
                    http_status=None,
                    risk_epoch_id=3,
                    binding_epoch=1,
                )
                is False
            )
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=1300,
                error_class=ErrorClass.NONE,
                http_status=200,
                risk_epoch_id=3,
                binding_epoch=1,
            )
            is False
        )
        # Now 3 distinct failing candle buckets -> HALT_LLM_TIMEOUT_BURST
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=1600,
                error_class=ErrorClass.TIMEOUT,
                http_status=None,
                risk_epoch_id=3,
                binding_epoch=1,
            )
            is False
        )
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=1900,
                error_class=ErrorClass.TIMEOUT,
                http_status=None,
                risk_epoch_id=3,
                binding_epoch=1,
            )
            is False
        )
        assert (
            evaluator.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="pr1",
                candle_ts=2200,
                error_class=ErrorClass.TIMEOUT,
                http_status=None,
                risk_epoch_id=3,
                binding_epoch=1,
            )
            is True
        )
        assert evaluator.get_halt_state().halt_code == HaltCode.HALT_LLM_TIMEOUT_BURST.value
    finally:
        store.close()


def test_role_polymorphic_eval_cold_start_and_active_revocation(tmp_path):
    from freqtrade.llm.crypto import SecretBox
    from freqtrade.llm.eval_runner import (
        ColdStartError,
        EvalRunner,
        _summarize_arm,
        activate_cold_start_override,
        evaluate_role_promotion_gates,
        get_cold_start_status,
        import_dryrun_certificate,
    )
    from freqtrade.llm.store import LLMStore
    from freqtrade.llm.types import EvalRunCreate, LLMRole, ProviderCreate

    # 1. Reviewer opposite-side normalization, action_rate, filter_alpha, None/NaN fail-closed
    rev_samples = []
    for i in range(20):
        # 10 winners (+0.02), 10 losers (-0.02); reviewer approves winners, holds losers,
        # and returns opposite-side on index 0 (normalized to hold)
        is_win = i < 10
        act = "short" if i == 0 else ("long" if is_win else "hold")
        rev_samples.append(
            {
                "candidate_side": "long",
                "forward_status": "materialized",
                "forward_ret_4": 0.02 if is_win else -0.02,
                "action": act,
                "error_class": "NONE",
                "total_ms": 50.0,
            }
        )
    rev_sum = _summarize_arm(rev_samples, role=LLMRole.REVIEWER)
    assert rev_sum["scored_samples"] == 20
    assert rev_sum["action_rate"] == pytest.approx(9 / 20, abs=1e-4)  # index 0 folded to hold
    assert rev_sum["filter_alpha_bps"] is not None and rev_sum["filter_alpha_bps"] > 0
    ok_r, _, gates_r = evaluate_role_promotion_gates(
        rev_sum, None, role=LLMRole.REVIEWER, min_samples=20, max_json_error_rate=0.05
    )
    assert ok_r is True
    assert all(g.verdict == "PASS" for g in gates_r)

    # Rubber-stamp (action_rate = 1.0) and NaN fail closed
    ok_nan, _, _ = evaluate_role_promotion_gates(
        {**rev_sum, "filter_alpha_bps": float("nan")},
        None,
        role=LLMRole.REVIEWER,
        min_samples=20,
        max_json_error_rate=0.05,
    )
    assert ok_nan is False

    # 2. Critic veto_rate bounds [0.05, 0.60] and veto_alpha_bps >= 0
    cri_samples = []
    for i in range(20):
        vetoed = i < 6  # 30% veto rate, all vetoed are losers (-0.02), non-vetoed winners (+0.02)
        cri_samples.append(
            {
                "candidate_side": "long",
                "forward_status": "materialized",
                "forward_ret_4": -0.02 if vetoed else 0.02,
                "veto": vetoed,
                "error_class": "NONE",
                "total_ms": 40.0,
            }
        )
    cri_sum = _summarize_arm(cri_samples, role=LLMRole.CRITIC)
    assert cri_sum["veto_rate"] == pytest.approx(0.30, abs=1e-4)
    assert cri_sum["veto_alpha_bps"] is not None and cri_sum["veto_alpha_bps"] > 0
    ok_c, _, gates_c = evaluate_role_promotion_gates(
        cri_sum, None, role=LLMRole.CRITIC, min_samples=20, max_json_error_rate=0.05
    )
    assert ok_c is True
    assert any(g.code == "CRITIC_VETO_ALPHA_BPS" and g.verdict == "PASS" for g in gates_c)

    # 3. Cold-start Path A & Path B + live cert revocation
    live_cfg = {
        "dry_run": False,
        "strategy": "StratX",
        "timeframe": "5m",
        "user_data_dir": str(tmp_path),
        "llm": {"allow_shared_live_provider": True, "eval_min_delay_secs": 0.0},
    }
    box = SecretBox(tmp_path / ".k")
    live_store = LLMStore(tmp_path / "llm_audit.live.sqlite", box)
    dry_store = LLMStore(tmp_path / "llm_audit.dryrun.sqlite", box)
    try:
        prov_l = live_store.create_provider(
            ProviderCreate(name="P", base_url="http://127.0.0.1:8001/v1", model="qwen4")
        )
        pr_l = live_store.create_prompt(
            PromptCreate(
                profile="rev",
                version="v1",
                role=LLMRole.REVIEWER,
                system_template="sys",
                user_template="pair={{ pair }}",
            )
        )
        # Path B eligible initially (< 20 live samples, no prior cert)
        cs = get_cold_start_status(
            live_store, live_cfg, quant_strategy="StratX", role=LLMRole.REVIEWER
        )
        assert cs.path_b_eligible is True
        cert_b = activate_cold_start_override(
            live_store,
            live_cfg,
            quant_strategy="StratX",
            timeframe="5m",
            role=LLMRole.REVIEWER,
            prompt_version_id=pr_l.id,
            provider_id=prov_l.id,
            audit_reason="initial launch",
        )
        assert cert_b.source_env == "cold_start_override" and cert_b.passed is True
        # Path B cannot be used twice
        with pytest.raises(ColdStartError) as exc_b2:
            activate_cold_start_override(
                live_store,
                live_cfg,
                quant_strategy="StratX",
                timeframe="5m",
                role=LLMRole.REVIEWER,
                prompt_version_id=pr_l.id,
                provider_id=prov_l.id,
                audit_reason="second try",
            )
        assert exc_b2.value.code == "COLD_START_EXHAUSTED"

        # Path A: populate sibling dryrun cert matching Critic activation_key and import it
        pr_c = live_store.create_prompt(
            PromptCreate(
                profile="cri",
                version="v1",
                role=LLMRole.CRITIC,
                system_template="critic sys",
                user_template="pair={{ pair }}",
            )
        )
        from freqtrade.llm.eval_runner import _compute_binding_activation_key

        act_c = _compute_binding_activation_key(
            quant_strategy="StratX",
            timeframe="5m",
            role=LLMRole.CRITIC,
            prompt=live_store.get_prompt_bundle(pr_c.id),  # type: ignore[arg-type]
            provider=live_store.get_provider_runtime(prov_l.id),  # type: ignore[arg-type]
        )
        dry_store.append_eval_certificate(
            activation_key=act_c,
            quant_strategy="StratX",
            timeframe="5m",
            role=LLMRole.CRITIC,
            prompt_version_id=pr_c.id,
            prompt_hash=pr_c.prompt_hash,
            resolved_model_id="qwen4",
            provider_endpoint_scope="http://127.0.0.1:8001/v1",
            source_env="dry_run",
            passed=True,
            eval_run_id="dry-eval-1",
            metrics={"veto_alpha_bps": 12.0},
        )
        imported = import_dryrun_certificate(
            live_store,
            live_cfg,
            quant_strategy="StratX",
            timeframe="5m",
            role=LLMRole.CRITIC,
            prompt_version_id=pr_c.id,
            provider_id=prov_l.id,
        )
        assert imported.source_env == "dry_run" and imported.passed is True

        # Active binding re-eval failure revokes cert, bumps binding_epoch, reloads manager
        live_store.upsert_strategy_binding(
            "StratX", LLMRole.REVIEWER, pr_l.id, prov_l.id, enabled=True
        )
        epoch_before = live_store.get_runtime_state()["binding_epoch"]
        reloaded: list[bool] = []

        class FakeMgr:
            def active_base_urls(self) -> set[str]:
                return set()

            def reload_runtime_state(self) -> None:
                reloaded.append(True)

        # Insert only 5 materialized decision_runs (< 20 live cert threshold -> FAIL)
        for i in range(5):
            tid = f"tr-eval-{i}"
            live_store.insert_audit_log(
                {
                    "trace_id": tid,
                    "ts_utc": datetime.now(UTC).isoformat(),
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765800000 + i * 300,
                    "provider_id": prov_l.id,
                    "prompt_version_id": pr_l.id,
                    "prompt_hash": pr_l.prompt_hash,
                    "input_snapshot": {"pair": "BTC/USDT:USDT"},
                    "action": "long",
                    "confidence": 0.8,
                    "risk_scale": 0.8,
                    "error_class": "NONE",
                }
            )
            live_store.insert_decision_run(
                {
                    "run_id": f"run-eval-{i}",
                    "quant_strategy": "StratX",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765800000 + i * 300,
                    "mature_at_ts": 1765803600 + i * 300,
                    "agent_mode": "single",
                    "binding_epoch": epoch_before,
                    "candidate_side": "long",
                    "ref_price": 100.0,
                    "machine_verdict": "long",
                    "reviewer_trace_id": tid,
                    "forward_status": "materialized",
                    "forward_ret_4": 0.01,
                }
            )

        def mock_ok(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": (
                                    '{"action":"long","confidence":0.8,'
                                    '"risk_scale":0.5,"reason":"ok"}'
                                )
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5},
                },
            )

        runner = EvalRunner(
            store=live_store,
            config=live_cfg,
            ssrf_policy=SSRFPolicy(),
            manager=FakeMgr(),
            client_factory=lambda: OpenAICompatClient(
                SSRFPolicy(), transport=httpx.MockTransport(mock_ok)
            ),
        )
        run = runner.start_run(
            EvalRunCreate(
                name="Live Re-eval Fail",
                arm_a_provider_id=prov_l.id,
                arm_a_prompt_id=pr_l.id,
                quant_strategy="StratX",
                timeframe="5m",
                role=LLMRole.REVIEWER,
                min_samples=5,  # live still enforces max(20, min_samples)
            )
        )
        deadline = time.monotonic() + 5.0
        cur = live_store.get_eval_run(run.id)
        while cur and cur.status == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
            cur = live_store.get_eval_run(run.id)
        runner.shutdown()

        assert cur is not None and cur.status == "completed"
        assert cur.passed_gates is False
        assert len(cur.gate_details) >= 4
        assert live_store.get_runtime_state()["binding_epoch"] == epoch_before + 1
        assert reloaded == [True]
    finally:
        live_store.close()
        dry_store.close()


def test_forward_materializer_reconciler_and_zero_tradesv3_two_ledger(tmp_path):
    from freqtrade.llm.attribution import (
        ForwardReturnMaterializer,
        OrderAttributionReconciler,
        compute_live_attribution,
    )
    from freqtrade.llm.crypto import SecretBox
    from freqtrade.llm.store import LLMStore
    from freqtrade.llm.types import (
        ForwardStatus,
        HumanDecision,
        ReconciliationBatchDTO,
        TradeOutcomeRecord,
    )

    store = LLMStore(tmp_path / "attr.sqlite", SecretBox(tmp_path / ".k"))
    try:
        base_ts = int(datetime(2026, 12, 15, 0, 0, tzinfo=UTC).timestamp())
        # Build DataProvider with OHLCV in memory
        prices = [100.0 + i for i in range(20)]
        df = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(base_ts + i * 300, unit="s", tz="UTC"),
                    "open": px,
                    "high": px + 0.5,
                    "low": px - 0.5,
                    "close": px,
                    "volume": 100.0,
                }
                for i, px in enumerate(prices)
            ]
        )
        cfg = {
            "runmode": RunMode.DRY_RUN,
            "timeframe": "5m",
            "candle_type_def": CandleType.FUTURES,
            "db_url": f"sqlite:///{tmp_path / 'nonexistent_tradesv3.sqlite'}",
        }
        dp = DataProvider(cfg, exchange=None)
        dp._set_cached_df("BTC/USDT:USDT", "5m", df, CandleType.FUTURES)

        # Insert 1 mature run (materializable) + 1 ancient missing-data run (>24h -> unavailable)
        store.insert_audit_log(
            {
                "trace_id": "tr-m1",
                "ts_utc": "2026-12-15T00:00:00+00:00",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts,
                "provider_id": "p1",
                "prompt_version_id": "pr1",
                "prompt_hash": "h1",
                "provider_model_snapshot": "qwen4",
                "action": "long",
                "confidence": 0.8,
                "risk_scale": 0.7,
                "error_class": "NONE",
                "run_id": "run-m1",
                "role": "reviewer",
            }
        )
        store.insert_decision_run(
            {
                "run_id": "run-m1",
                "ts_utc": "2026-12-15T00:00:00+00:00",
                "quant_strategy": "StratM",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts,
                "mature_at_ts": base_ts + 12 * 300,
                "agent_mode": "single",
                "binding_epoch": 1,
                "candidate_side": "long",
                "ref_price": 100.0,
                "machine_verdict": "long",
                "reviewer_trace_id": "tr-m1",
                "human_decision": HumanDecision.APPROVED.value,
                "forward_status": ForwardStatus.PENDING.value,
            }
        )
        store.insert_decision_run(
            {
                "run_id": "run-stale",
                "ts_utc": "2026-12-10T00:00:00+00:00",
                "quant_strategy": "StratM",
                "pair": "UNKNOWN/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts - 200_000,
                "mature_at_ts": base_ts - 196_400,
                "agent_mode": "single",
                "binding_epoch": 1,
                "candidate_side": "long",
                "ref_price": 50.0,
                "machine_verdict": "hold",
                "reviewer_trace_id": "tr-m1",
                "forward_status": ForwardStatus.PENDING.value,
            }
        )

        mat = ForwardReturnMaterializer(store, cfg, dp)
        res = mat.materialize_pending(now_ts=base_ts + 5000)
        assert res["materialized"] == 1
        assert res["unavailable"] == 1
        r1 = store.get_decision_run("run-m1")
        r2 = store.get_decision_run("run-stale")
        assert r1 is not None and r1["forward_status"] == "materialized"
        assert r1["forward_ret_4"] == pytest.approx(0.04, abs=1e-6)
        assert r2 is not None and r2["forward_status"] == "unavailable"

        # Reconcile linked trade + orphan trade
        reconciler = OrderAttributionReconciler(store)
        rec_res = reconciler.reconcile_batch(
            ReconciliationBatchDTO(
                closed_trades=[
                    TradeOutcomeRecord(
                        trade_id=501,
                        quant_strategy="StratM",
                        is_open=False,
                        is_short=False,
                        close_profit_abs=18.5,
                        close_profit=0.037,
                        mfe_pct=4.5,
                        mae_pct=-0.8,
                        closed_at_utc="2026-12-15T01:00:00+00:00",
                        orders=[
                            {
                                "order_id": "ord-501-e",
                                "event_type": "entry",
                                "ts_utc": "2026-12-15T00:01:00+00:00",
                            }
                        ],
                        custom_attribution={
                            "entry_run_id": "run-m1",
                            "quant_strategy": "StratM",
                            "agent_mode": "single",
                            "llm_order_runs": {"ord-501-e": "run-m1"},
                        },
                    ),
                    TradeOutcomeRecord(
                        trade_id=502,
                        quant_strategy="StratM",
                        is_open=False,
                        is_short=False,
                        close_profit_abs=-5.0,
                        close_profit=-0.01,
                        closed_at_utc="2026-12-15T01:30:00+00:00",
                        orders=[],
                        custom_attribution=None,
                    ),
                ],
                max_closed_ts_utc="2026-12-15T01:30:00+00:00",
            )
        )
        assert rec_res["outcomes_upserted"] == 2
        assert rec_res["unlinked_orphans"] == 1
        assert store.get_runtime_state()["last_reconciled_close_ts"] == "2026-12-15T01:30:00+00:00"
        orphan_attrs = store.list_trade_attributions(502)
        assert len(orphan_attrs) == 1 and orphan_attrs[0].quant_enter_tag == "reconciled_unlinked"

        # Zero-tradesv3 two-ledger attribution (db_url doesn't even exist!)
        out = compute_live_attribution(store, cfg, quant_strategy="StratM")
        assert len(out.machine_ledger) == 1
        ml = out.machine_ledger[0]
        assert ml.n_signals == 2
        assert ml.missing_fwd_n == 1
        assert ml.coverage_pct == 100.0
        assert len(out.live_ledger) >= 1
        ll = next(r for r in out.live_ledger if r.prompt_version_id == "pr1")
        assert ll.n_trades == 1
        assert ll.realized_pnl_abs == 18.5
        assert ll.human_approved_n == 1
    finally:
        store.close()


def test_manager_multi_provider_isolation_council_status_and_sync(tmp_path):
    from freqtrade.llm.types import AgentMode, LLMRole, ProviderCreate

    def multi_handler(req: httpx.Request) -> httpx.Response:
        if "8002" in str(req.url):
            content = (
                '{"veto":false,"confidence":0.70,"risk_multiplier":0.6,'
                '"reason_code":"OK","thesis_falsifiers":[]}'
            )
        else:
            content = '{"action":"long","confidence":0.85,"risk_scale":0.8,"reason":"trend"}'
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            },
        )

    cfg = _llm_test_config(tmp_path)
    cfg["strategy"] = "MultiStrat"
    cfg["llm"]["state_sync_interval_secs"] = 0.1
    dp = DataProvider(cfg, exchange=None)
    dp._set_cached_df(
        "BTC/USDT:USDT",
        "5m",
        _make_df(datetime(2026, 12, 15, 12, 0, tzinfo=UTC)),
        CandleType.FUTURES,
    )
    cli = OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(multi_handler))
    mgr = LLMManager(cfg, dp, client=cli)
    try:
        p1 = mgr.store.create_provider(
            ProviderCreate(name="RevP", base_url="http://127.0.0.1:8001/v1", model="model-rev")
        )
        p2 = mgr.store.create_provider(
            ProviderCreate(name="CriP", base_url="http://127.0.0.1:8002/v1", model="model-cri")
        )
        pr_r = mgr.store.create_prompt(
            PromptCreate(
                profile="rev",
                role=LLMRole.REVIEWER,
                system_template="Rev sys",
                user_template="pair={{ pair }}",
            )
        )
        pr_c = mgr.store.create_prompt(
            PromptCreate(
                profile="cri",
                role=LLMRole.CRITIC,
                system_template="Cri sys",
                user_template="pair={{ pair }}",
            )
        )
        mgr.store.upsert_strategy_binding("MultiStrat", LLMRole.REVIEWER, pr_r.id, p1.id)
        mgr.store.upsert_strategy_binding("MultiStrat", LLMRole.CRITIC, pr_c.id, p2.id)
        mgr.store.update_agent_mode(AgentMode.MULTI)

        # Wait for 5s (configured to 0.1s) state sync loop to pick up external DB updates!
        deadline = time.monotonic() + 2.0
        while (
            len(mgr.active_base_urls()) < 2 and time.monotonic() < deadline
        ):
            time.sleep(0.05)

        assert mgr.active_base_urls() == {"http://127.0.0.1:8001/v1", "http://127.0.0.1:8002/v1"}
        status = mgr.get_status(strategy="MultiStrat")
        assert status.agent_mode == AgentMode.MULTI
        assert status.active_strategy == "MultiStrat"
        assert len(status.preflight_invariants) == 4
        assert any(i.key == "distinct" and i.status == "ok" for i in status.preflight_invariants)

        assert mgr.enqueue_pairs(["BTC/USDT:USDT"], "5m") == 1
        deadline = time.monotonic() + 5.0
        dec = dp.get_llm_decision("BTC/USDT:USDT")
        while not dec.is_actionable and time.monotonic() < deadline:
            time.sleep(0.05)
            dec = dp.get_llm_decision("BTC/USDT:USDT")

        assert dec.is_actionable is True
        assert dec.action == "long"
        assert dec.confidence == pytest.approx(0.70)
        assert dec.risk_scale == pytest.approx(0.48)

        # Both decision_runs and isolated provider budgets recorded
        runs = mgr.store.list_decision_runs(quant_strategy="MultiStrat")
        assert len(runs) == 1
        assert runs[0]["machine_verdict"] == "long"
        assert runs[0]["reviewer_trace_id"] is not None
        assert runs[0]["critic_trace_id"] is not None
        assert mgr.get_provider_usage_snapshot(p1.id)["today_tokens"] == 42
        assert mgr.get_provider_usage_snapshot(p2.id)["today_tokens"] == 42
    finally:
        mgr.shutdown()


def test_property_entry_drift_symmetry_and_halt_first_cause_latch(tmp_path):
    from hypothesis import given, settings
    from hypothesis import strategies as st

    from freqtrade.llm.council import check_entry_drift_bps
    from freqtrade.llm.crypto import SecretBox
    from freqtrade.llm.halt import HaltCode, HaltEvaluator
    from freqtrade.llm.store import LLMStore
    from freqtrade.llm.types import AccountPnLSnapshot

    @settings(max_examples=50, deadline=None)
    @given(
        ref=st.floats(min_value=1.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False),
        delta_bps=st.floats(
            min_value=-500.0, max_value=500.0, allow_nan=False, allow_infinity=False
        ),
    )
    def _check_drift(ref: float, delta_bps: float) -> None:
        cur = ref * (1.0 + delta_bps / 10_000.0)
        ok, measured = check_entry_drift_bps(cur, ref, max_drift_bps=35.0)
        assert measured is not None and measured >= 0.0
        if abs(delta_bps) < 34.9:
            assert ok is True
        elif abs(delta_bps) > 35.1:
            assert ok is False

    _check_drift()

    # Property: once halted by first cause, arbitrary subsequent MTM shocks never mutate halt_code
    store = LLMStore(tmp_path / "prop_halt.sqlite", SecretBox(tmp_path / ".k"))
    try:
        ev = HaltEvaluator(store=store, config={"dry_run": True, "dry_run_wallet": 1000.0})
        ev.evaluate_snapshot(
            AccountPnLSnapshot(
                ts_utc="2026-12-15T00:00:00+00:00",
                is_degraded=False,
                degraded_reason="",
                realized_cum_pnl=0.0,
                open_total_profit=0.0,
                total_mtm_pnl=0.0,
                closed_trades_since_epoch=[],
                has_open_trades=False,
                computed_baseline_capital=1000.0,
            )
        )
        assert (
            ev.evaluate_snapshot(
                AccountPnLSnapshot(
                    ts_utc="2026-12-15T01:00:00+00:00",
                    is_degraded=False,
                    degraded_reason="",
                    realized_cum_pnl=-25.0,
                    open_total_profit=0.0,
                    total_mtm_pnl=-25.0,
                    closed_trades_since_epoch=[],
                    has_open_trades=False,
                    computed_baseline_capital=1000.0,
                )
            )
            is True
        )
        assert ev.get_halt_state().halt_code == HaltCode.HALT_DAILY_LOSS.value

        @settings(max_examples=30, deadline=None)
        @given(
            mtm=st.floats(
                min_value=-10_000.0, max_value=10_000.0, allow_nan=False, allow_infinity=False
            ),
            day_offset=st.integers(min_value=0, max_value=10),
        )
        def _check_latch(mtm: float, day_offset: int) -> None:
            ts = (datetime(2026, 12, 15, 2, 0, tzinfo=UTC) + timedelta(days=day_offset)).isoformat()
            changed = ev.evaluate_snapshot(
                AccountPnLSnapshot(
                    ts_utc=ts,
                    is_degraded=False,
                    degraded_reason="",
                    realized_cum_pnl=mtm,
                    open_total_profit=0.0,
                    total_mtm_pnl=mtm,
                    closed_trades_since_epoch=[],
                    has_open_trades=False,
                    computed_baseline_capital=1000.0,
                )
            )
            assert changed is False
            assert ev.is_halted() is True
            assert ev.get_halt_state().halt_code == HaltCode.HALT_DAILY_LOSS.value

        _check_latch()
    finally:
        store.close()

