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
        # Ensure a prompt exists & is active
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
