"""Regression tests for leverage alignment, stale LLM gating, perps features, and log hygiene."""

from __future__ import annotations

import importlib.util
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import numpy as np
import pandas as pd
import pytest

from freqtrade.configuration.config_validation import (
    validate_config_consistency,
    validate_config_schema,
)
from freqtrade.data.dataprovider import DataProvider
from freqtrade.enums import CandleType, RunMode
from freqtrade.llm.client import OpenAICompatClient
from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.manager import LLMManager, _InferenceJob, resolve_llm_paths
from freqtrade.llm.parser import parse_llm_output
from freqtrade.llm.prompts import (
    default_sample_context,
    load_prompt_bundle_from_dir,
    render_prompt_pair,
)
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import ErrorClass, LLMDecision, LLMDecisionPayload, PromptCreate
from freqtrade.loggers import bufferHandler, setup_logging
from freqtrade.loggers.redaction import SensitiveDataFilter, redact_sensitive_text
from freqtrade.rpc.api_server.api_llm import _get_store, reset_llm_api_caches
from freqtrade.rpc.approval import SignalApprovalManager


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_strategy_cls():
    strat_path = _REPO_ROOT / "user_data/strategies/QwenBinancePerpsStrategy.py"
    spec = importlib.util.spec_from_file_location("qwen_perps_strat_fixes", strat_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.QwenBinancePerpsStrategy


def _make_decision(
    *,
    pair: str = "BTC/USDT:USDT",
    action: str = "short",
    confidence: float = 0.72,
    risk_scale: float = 0.55,
    candle_ts: int | None = 1765881300,
    age_secs: float = 1.0,
    trace_id: str = "trace-abc",
    error_class: ErrorClass = ErrorClass.NONE,
    is_actionable: bool = True,
) -> LLMDecision:
    return LLMDecision(
        pair=pair,
        action=action,
        confidence=confidence,
        risk_scale=risk_scale,
        reason="趋势一致",
        trace_id=trace_id,
        timestamp_utc=datetime.now(UTC) - timedelta(seconds=age_secs),
        candle_ts=candle_ts,
        prompt_version="1.0.0",
        prompt_hash="deadbeef",
        provider_id="p1",
        error_class=error_class,
        is_actionable=is_actionable,
    )


def _make_ohlcv(candle_dt: datetime, *, rows: int = 30, unit: str = "ns") -> pd.DataFrame:
    data = []
    for i in range(rows):
        ts = candle_dt - timedelta(minutes=5 * (rows - 1 - i))
        data.append(
            {
                "date": ts,
                "open": 44000.0 - i * 10.0,
                "high": 44050.0 - i * 10.0,
                "low": 43950.0 - i * 10.0,
                "close": 43990.0 - i * 10.0,
                "volume": 100.0 + i,
                "rsi": 42.0,
                "ema_fast": 43700.0,
                "ema_slow": 43850.0,
                "atr": 160.0,
                "adx": 32.0,
                "bb_width": 0.015,
                "funding_rate": 0.0001,
                "enter_long": 0,
                "enter_short": 1 if i == rows - 1 else 0,
            }
        )
    df = pd.DataFrame(data)
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.as_unit(unit)
    return df


# --- 1. Leverage alignment & double-scaling elimination ---


@pytest.mark.parametrize(
    "risk_scale,expected_lev",
    [
        (0.45, 1.0),
        (0.55, 1.0),  # 3.0 * 0.55 = 1.6500000000000001 -> must floor to 1.0
        (0.65, 1.0),
        (2.0 / 3.0, 2.0),  # exact boundary -> 2.0 despite float representation
        (0.67, 2.0),
        (0.90, 2.0),
        (1.00, 3.0),
    ],
)
def test_strategy_leverage_floors_for_binance_futures(risk_scale: float, expected_lev: float):
    StrategyCls = _load_strategy_cls()
    cfg = {
        "exchange": {"name": "binance"},
        "trading_mode": "futures",
        "timeframe": "5m",
        "stake_currency": "USDT",
    }
    strat = StrategyCls(cfg)
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp._exchange = SimpleNamespace(_ft_has={"floor_leverage": True}, markets={})
    dp.get_analyzed_dataframe.return_value = (pd.DataFrame(), datetime.now(UTC))
    dp.get_llm_decision.return_value = _make_decision(risk_scale=risk_scale)
    strat.dp = dp

    now = datetime.now(UTC)
    assert (
        strat.leverage(
            "BTC/USDT:USDT",
            now,
            43751.0,
            proposed_leverage=1.0,
            max_leverage=20.0,
            entry_tag="ta_ema_momentum_short",
            side="short",
        )
        == expected_lev
    )


def test_strategy_leverage_preserves_decimal_when_exchange_allows():
    StrategyCls = _load_strategy_cls()
    strat = StrategyCls({"exchange": {"name": "bybit"}, "trading_mode": "futures"})
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp._exchange = SimpleNamespace(_ft_has={"floor_leverage": False}, markets={})
    dp.get_analyzed_dataframe.return_value = (pd.DataFrame(), datetime.now(UTC))
    dp.get_llm_decision.return_value = _make_decision(risk_scale=0.55)
    strat.dp = dp

    assert (
        strat.leverage("BTC/USDT:USDT", datetime.now(UTC), 43751.0, 1.0, 20.0, None, "short")
        == 1.7
    )


def test_strategy_custom_stake_amount_no_quadratic_double_scaling():
    StrategyCls = _load_strategy_cls()
    strat = StrategyCls({"exchange": {"name": "binance"}, "trading_mode": "futures"})
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp.get_approval_manager.return_value = None
    dp._exchange = SimpleNamespace(_ft_has={"floor_leverage": True}, markets={})
    dp.get_analyzed_dataframe.return_value = (pd.DataFrame(), datetime.now(UTC))
    strat.dp = dp
    now = datetime.now(UTC)

    # At risk_scale=0.55 with leverage already floored to 1x (out of 3x), do NOT shrink stake again
    dp.get_llm_decision.return_value = _make_decision(risk_scale=0.55)
    assert strat.custom_stake_amount(
        "BNB/USDT:USDT", now, 426.5, 18.0, 5.0, 100.0, 1.0, "ta", "short"
    ) == pytest.approx(18.0)

    # At risk_scale=0.80 with leverage=2x, do NOT shrink stake again
    dp.get_llm_decision.return_value = _make_decision(risk_scale=0.80)
    assert strat.custom_stake_amount(
        "BNB/USDT:USDT", now, 426.5, 18.0, 5.0, 100.0, 2.0, "ta", "short"
    ) == pytest.approx(18.0)

    # At risk_scale=0.25 with leverage=1x, scale stake linearly so notional = 0.25 * (20 * 3) = 15
    dp.get_llm_decision.return_value = _make_decision(risk_scale=0.25)
    assert strat.custom_stake_amount(
        "BNB/USDT:USDT", now, 426.5, 20.0, 5.0, 100.0, 1.0, "ta", "short"
    ) == pytest.approx(15.0)

    # When leverage stays at full 3x cap, scale stake directly by risk_scale (28.5 * 0.8 = 22.8)
    dp.get_llm_decision.return_value = _make_decision(risk_scale=0.80)
    assert strat.custom_stake_amount(
        "BTC/USDT:USDT", now, 43751.0, 28.5, 5.0, 100.0, 3.0, "ta", "short"
    ) == pytest.approx(22.8)


def test_approval_manager_floors_leverage_and_blocks_under_min_notional():
    cfg = {
        "manual_approval_required": True,
        "approval_ttl_secs": 300,
        "tradable_balance_ratio": 0.95,
        "exchange": {"name": "binance"},
        "trading_mode": "futures",
    }
    mgr = SignalApprovalManager(cfg)
    sig, created = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="short",
        ref_price=43751.0,
        stake_amount=31.84,
        leverage=1.7,
        available_margin=39.84,
        min_notional=50.0,
    )
    assert created is True and sig is not None
    assert sig.leverage == 1.0
    # 39.84 * 0.95 = 37.85 * 1.0 = 37.85 < 50.0 -> NOT executable at 1x!
    assert sig.sizing_options[0]["meets_min_notional"] is False
    assert sig.sizing_options[0]["notional"] == pytest.approx(37.85, abs=0.01)

    fake_rpc = MagicMock()
    fake_rpc._freqtrade = SimpleNamespace(
        wallets=SimpleNamespace(get_free=lambda _: 39.84),
        exchange=SimpleNamespace(
            _ft_has={"floor_leverage": True},
            markets={"BTC/USDT:USDT": {"limits": {"cost": {"min": 50.0}}}},
        ),
    )
    ok, still_sig, msg = mgr.approve_and_execute(
        sig.id, rpc=fake_rpc, position_fraction=1.0, leverage=1.7
    )
    assert ok is False
    assert still_sig is sig and sig.status == "pending"
    assert "低于" in msg
    assert fake_rpc._rpc_force_entry.call_count == 0


# --- 2. Stale candle_ts race, audit overwrite guard, hydration, priority ---


def test_dataprovider_rejects_mismatched_candle_ts_even_within_ttl():
    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "candle_type_def": CandleType.FUTURES,
        "llm": {"enabled": True, "decision_ttl_secs": 300},
    }
    dp = DataProvider(cfg, exchange=None)
    t_old = datetime(2026, 12, 16, 10, 30, tzinfo=UTC)
    t_new = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    dp._set_cached_df("BTC/USDT:USDT", "5m", _make_ohlcv(t_new), CandleType.FUTURES)

    dp._set_llm_decision(
        "BTC/USDT:USDT",
        _make_decision(candle_ts=int(t_old.timestamp()), age_secs=2.0, trace_id="old-trace"),
    )
    dec = dp.get_llm_decision("BTC/USDT:USDT")
    assert dec.is_actionable is False
    assert dec.error_class == ErrorClass.STALE_TTL
    # Empty trace_id ensures callers do not clobber the previous candle's audit row
    assert dec.trace_id == ""

    # None candle_ts when expected_candle_ts is known also degrades
    dp._set_llm_decision("BTC/USDT:USDT", _make_decision(candle_ts=None, age_secs=1.0))
    assert dp.get_llm_decision("BTC/USDT:USDT").is_actionable is False

    # Matching candle_ts succeeds
    dp._set_llm_decision(
        "BTC/USDT:USDT",
        _make_decision(candle_ts=int(t_new.timestamp()), age_secs=1.0, trace_id="new-trace"),
    )
    fresh = dp.get_llm_decision("BTC/USDT:USDT")
    assert fresh.is_actionable is True
    assert fresh.trace_id == "new-trace"

    # Explicit expected_candle_ts mismatch degrades even if cached df matches
    assert (
        dp.get_llm_decision(
            "BTC/USDT:USDT", expected_candle_ts=int(t_new.timestamp()) + 300
        ).is_actionable
        is False
    )


def test_store_gate_outcome_does_not_overwrite_terminal_with_degraded(tmp_path, caplog):
    store = LLMStore(db_path=tmp_path / "audit.sqlite", secret_box=SecretBox(tmp_path / ".k"))
    try:
        store.insert_audit_log(
            {
                "trace_id": "t-keep",
                "ts_utc": datetime.now(UTC).isoformat(),
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": 1765881000,
                "provider_id": "p1",
                "prompt_version_id": "pr1",
                "prompt_hash": "h1",
                "action": "short",
                "confidence": 0.8,
                "risk_scale": 0.7,
                "error_class": "NONE",
            }
        )
        store.update_audit_gate_outcome("t-keep", gate_outcome="pending_approval")
        store.update_audit_gate_outcome("t-keep", gate_outcome="degraded")
        detail = store.get_audit_detail("t-keep")
        assert detail is not None and detail.gate_outcome == "pending_approval"

        with caplog.at_level(logging.WARNING):
            store.update_audit_gate_outcome("nonexistent-trace", gate_outcome="blocked")
        assert "matched 0 rows" in caplog.text
    finally:
        store.close()


def test_manager_hydrates_fresh_decisions_on_restart_and_prioritizes_candidates(tmp_path):
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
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
                                '{"action":"hold","confidence":0.7,"risk_scale":0.5,"reason":"观望"}'
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 15},
            },
        )

    db_path = tmp_path / "llm_audit.live.sqlite"
    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "trading_mode": "futures",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "llm": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "qwen4",
            "decision_ttl_secs": 120,
            "max_concurrency": 1,
            "audit_db_path": str(db_path),
            "master_key_path": str(tmp_path / ".key"),
        },
    }
    candle_dt = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    df = _make_ohlcv(candle_dt)

    dp1 = DataProvider(cfg, exchange=None)
    dp1._set_cached_df("BTC/USDT:USDT", "5m", df, CandleType.FUTURES)
    mgr1 = LLMManager(
        cfg, dp1, client=OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
    )
    try:
        # Priority pop check (candidate popped ahead of flat pair)
        with mgr1._state_lock:
            mgr1._pending_jobs["ETH/USDT:USDT"] = _InferenceJob(
                "ETH/USDT:USDT", "5m", 1, {"pair": "ETH/USDT:USDT"}, 0.0, "", 100.0
            )
            mgr1._pending_jobs["BTC/USDT:USDT"] = _InferenceJob(
                "BTC/USDT:USDT", "5m", 1, {"pair": "BTC/USDT:USDT"}, 0.1, "short", 100.0
            )
            popped = mgr1._pop_next_job()
            mgr1._pending_jobs.clear()
        assert popped is not None and popped.pair == "BTC/USDT:USDT"

        mgr1.store.activate_provider(mgr1.store.list_providers()[0].id)
        mgr1.store.create_prompt(
            PromptCreate(profile="p", system_template="规则", user_template="pair={{ pair }}"),
            activate=True,
        )
        mgr1.reload_active_state()
        assert mgr1.enqueue_pairs(["BTC/USDT:USDT"], "5m") == 1
        deadline = time.monotonic() + 3.0
        while (
            not dp1.get_llm_decision("BTC/USDT:USDT").is_actionable and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        dec1 = dp1.get_llm_decision("BTC/USDT:USDT")
        assert dec1.is_actionable is True
        assert dec1.action == "hold"
        assert dec1.risk_scale == 0.0  # hold action forces risk_scale=0.0
        assert calls == 1
    finally:
        mgr1.shutdown()

    # Restart with fresh DataProvider & LLMManager: hydrates & skips duplicate inference
    dp2 = DataProvider(cfg, exchange=None)
    dp2._set_cached_df("BTC/USDT:USDT", "5m", df, CandleType.FUTURES)
    mgr2 = LLMManager(
        cfg, dp2, client=OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
    )
    try:
        dec2 = dp2.get_llm_decision("BTC/USDT:USDT")
        assert dec2.is_actionable is True
        assert dec2.trace_id == dec1.trace_id
        assert mgr2.enqueue_pairs(["BTC/USDT:USDT"], "5m") == 0
        assert calls == 1

        # link_trade still resolves trace_id even after candle_ts rolls forward
        dp2._set_cached_df(
            "BTC/USDT:USDT",
            "5m",
            _make_ohlcv(candle_dt + timedelta(minutes=5)),
            CandleType.FUTURES,
        )
        assert dp2.get_llm_decision("BTC/USDT:USDT").is_actionable is False
        mgr2.link_trade("BTC/USDT:USDT", trade_id=77)
        deadline = time.monotonic() + 3.0
        detail = mgr2.store.get_audit_detail(dec1.trace_id)
        while (detail is None or detail.linked_trade_id != 77) and time.monotonic() < deadline:
            time.sleep(0.05)
            detail = mgr2.store.get_audit_detail(dec1.trace_id)
        assert detail is not None and detail.linked_trade_id == 77
    finally:
        mgr2.shutdown()


def test_strategy_defers_stale_candle_without_setting_cooldown():
    StrategyCls = _load_strategy_cls()
    cfg = {
        "manual_approval_required": True,
        "approval_ttl_secs": 300,
        "approval_cooldown_secs": 300,
        "exchange": {"name": "binance"},
        "trading_mode": "futures",
        "timeframe": "5m",
        "stake_currency": "USDT",
        "llm": {"enabled": True, "decision_ttl_secs": 120},
        "runmode": RunMode.LIVE,
        "candle_type_def": CandleType.FUTURES,
    }
    strat = StrategyCls(cfg)
    mgr = SignalApprovalManager(cfg)
    dp = DataProvider(cfg, exchange=None)
    dp._exchange = SimpleNamespace(  # type: ignore[assignment]
        _ft_has={"floor_leverage": True},
        markets={"BNB/USDT:USDT": {"limits": {"cost": {"min": 5.0}}}},
    )
    dp._set_approval_manager(mgr)
    recorded: list[dict] = []
    dp._set_llm_gate_recorder(lambda tid, **kw: recorded.append({"trace_id": tid, **kw}))

    t_old = datetime(2026, 12, 16, 10, 30, tzinfo=UTC)
    t_new = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    dp._set_cached_df("BNB/USDT:USDT", "5m", _make_ohlcv(t_new), CandleType.FUTURES)
    dp._set_llm_decision(
        "BNB/USDT:USDT",
        _make_decision(
            pair="BNB/USDT:USDT",
            action="short",
            risk_scale=0.55,
            candle_ts=int(t_old.timestamp()),
            trace_id="old-bnb",
        ),
    )
    strat.dp = dp
    strat.wallets = SimpleNamespace(get_free=lambda _: 40.0)

    # Tick 1: stale candle -> deferred, NO brief emitted, NO audit overwrite, NO cooldown
    assert (
        strat.confirm_trade_entry(
            "BNB/USDT:USDT", "limit", 0.04, 426.5, "GTC", datetime.now(UTC), "ta", "short"
        )
        is False
    )
    assert mgr.get_pending() == []
    assert recorded == []

    # Tick 2: fresh decision arrives -> emits brief with floored 1x leverage and exact SL (+3%)
    dp._set_llm_decision(
        "BNB/USDT:USDT",
        _make_decision(
            pair="BNB/USDT:USDT",
            action="short",
            risk_scale=0.45,
            candle_ts=int(t_new.timestamp()),
            trace_id="new-bnb",
        ),
    )
    assert (
        strat.confirm_trade_entry(
            "BNB/USDT:USDT", "limit", 0.04, 426.5, "GTC", datetime.now(UTC), "ta", "short"
        )
        is False
    )
    pending = mgr.get_pending()
    assert len(pending) == 1
    assert pending[0].trace_id == "new-bnb"
    assert pending[0].leverage == 1.0
    assert pending[0].stoploss_price == pytest.approx(426.5 * 1.03, rel=1e-4)
    assert len(recorded) == 1 and recorded[0]["gate_outcome"] == "pending_approval"

    # Tick 3: duplicate tick while pending does NOT spam record_llm_gate_outcome
    strat.confirm_trade_entry(
        "BNB/USDT:USDT", "limit", 0.04, 426.5, "GTC", datetime.now(UTC), "ta", "short"
    )
    assert len(recorded) == 1


# --- 3. required_vars enforcement & perps feature population ---


def test_required_vars_rejects_null_nan_inf_blank_while_optional_renders_na(tmp_path):
    usr = "pair={{ pair }} fr={{ funding_rate }} oi={{ open_interest_change_pct }}"
    for bad in (None, float("nan"), float("inf"), "   ", "\x00"):
        _, _, missing = render_prompt_pair(
            system_template="sys",
            user_template=usr,
            context={"pair": "BTC/USDT:USDT", "funding_rate": bad, "open_interest_change_pct": 1.0},
            required_vars=["pair", "funding_rate"],
        )
        assert missing == ["funding_rate"]

    # Zero / negative funding rate are valid; optional None OI renders as N/A
    for ok_fr in (0.0, -0.0001):
        _, rendered, missing = render_prompt_pair(
            system_template="sys",
            user_template=usr,
            context={
                "pair": "BTC/USDT:USDT",
                "funding_rate": ok_fr,
                "open_interest_change_pct": None,
            },
            required_vars=["pair", "funding_rate"],
        )
        assert missing == []
        assert "oi=N/A" in rendered

    # Bundle and store preserve explicit required_vars (do not promote optional vars)
    bundle = load_prompt_bundle_from_dir(_REPO_ROOT / "user_data/llm_prompts/binance_perps_v1")
    assert "funding_rate" in bundle.required_vars
    assert "open_interest_change_pct" not in bundle.required_vars

    store = LLMStore(db_path=tmp_path / "p.sqlite", secret_box=SecretBox(tmp_path / ".k"))
    try:
        pr = store.create_prompt(
            PromptCreate(
                profile="p",
                system_template="sys",
                user_template=usr,
                required_vars=["pair", "funding_rate"],
            )
        )
        assert pr.required_vars == ["pair", "funding_rate"]
    finally:
        store.close()


def test_strategy_populates_funding_rate_and_open_interest_with_mixed_units():
    StrategyCls = _load_strategy_cls()
    cfg = {"trading_mode": "futures", "timeframe": "5m", "exchange": {"name": "binance"}}
    strat = StrategyCls(cfg)

    candle_dt = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    df = _make_ohlcv(candle_dt, rows=30, unit="ms").drop(columns=["funding_rate"])
    fr_hist = pd.DataFrame(
        {
            "date": pd.to_datetime([candle_dt - timedelta(hours=2)], utc=True).as_unit("ns"),
            "funding_rate": [0.00005],
        }
    )
    oi_hist = pd.DataFrame(
        {
            "date": pd.to_datetime(
                [candle_dt - timedelta(minutes=5), candle_dt], utc=True
            ).as_unit("us"),
            "open_interest_amount": [1000.0, 1025.0],
            "open_interest_value": [np.nan, np.nan],
        }
    )

    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp.current_whitelist.return_value = ["BTC/USDT:USDT"]
    dp.get_funding_rate_timeframe.return_value = "1h"
    dp._exchange = SimpleNamespace(
        check_candle_type_support=lambda ct: ct
        in (CandleType.FUNDING_RATE, CandleType.OPEN_INTEREST)
    )
    dp.get_pair_dataframe.side_effect = (
        lambda pair, tf, ct: fr_hist if ct == CandleType.FUNDING_RATE else oi_hist
    )
    dp.funding_rate.return_value = {"fundingRate": 0.0, "markPrice": 43705.5}
    strat.dp = dp

    assert set(strat.informative_pairs()) == {
        ("BTC/USDT:USDT", "1h", "funding_rate"),
        ("BTC/USDT:USDT", "5m", "open_interest"),
    }

    out = strat.populate_indicators(df.copy(), {"pair": "BTC/USDT:USDT"})
    # Earlier candle gets historical funding rate; latest candle gets live 0.0 (preserved!)
    assert out.iloc[-2]["funding_rate"] == pytest.approx(0.00005)
    assert out.iloc[-1]["funding_rate"] == pytest.approx(0.0)
    assert out.iloc[-1]["mark_price"] == pytest.approx(43705.5)
    assert out.iloc[-1]["open_interest_change_pct"] == pytest.approx(2.5)

    # Backtest returns no live informative pairs
    dp.runmode = RunMode.BACKTEST
    assert strat.informative_pairs() == []


# --- 4. Schema & prompt contract ---


def test_decision_payload_requires_risk_scale_and_prompt_rubric_present():
    schema = LLMDecisionPayload.model_json_schema()
    assert "risk_scale" in schema["required"]
    assert "action" in schema["required"]
    assert "confidence" in schema["required"]

    res = parse_llm_output('{"action":"long","confidence":0.8,"reason":"no risk_scale"}')
    assert res.error_class == ErrorClass.SCHEMA_VALIDATION_ERROR

    bundle = load_prompt_bundle_from_dir(_REPO_ROOT / "user_data/llm_prompts/binance_perps_v1")
    assert "Mission" in bundle.system_template
    assert "Never" in bundle.system_template
    assert "0.67" in bundle.system_template
    assert "280" in bundle.system_template
    _, rendered, missing = render_prompt_pair(
        system_template=bundle.system_template,
        user_template=bundle.user_template,
        context=default_sample_context(),
        required_vars=list(bundle.required_vars),
    )
    assert missing == [] and "BTC/USDT:USDT" in rendered


# --- 5. Audit DB separation ---


def test_resolve_llm_paths_separates_live_and_dryrun(tmp_path):
    _, live_db, _ = resolve_llm_paths({"user_data_dir": str(tmp_path), "runmode": RunMode.LIVE})
    _, dry_db, _ = resolve_llm_paths({"user_data_dir": str(tmp_path), "runmode": RunMode.DRY_RUN})
    _, ws_live, _ = resolve_llm_paths(
        {"user_data_dir": str(tmp_path), "runmode": RunMode.WEBSERVER, "dry_run": False}
    )
    _, ws_dry, _ = resolve_llm_paths(
        {"user_data_dir": str(tmp_path), "runmode": RunMode.WEBSERVER, "dry_run": True}
    )
    _, bt_db, _ = resolve_llm_paths({"user_data_dir": str(tmp_path), "runmode": RunMode.BACKTEST})
    _, explicit, _ = resolve_llm_paths(
        {
            "user_data_dir": str(tmp_path),
            "runmode": RunMode.LIVE,
            "llm": {"audit_db_path": str(tmp_path / "custom.sqlite")},
        }
    )
    assert live_db.name == "llm_audit.live.sqlite"
    assert dry_db.name == "llm_audit.dryrun.sqlite"
    assert ws_live == live_db
    assert ws_dry == dry_db
    assert bt_db.name == "llm_audit.sqlite"
    assert explicit.name == "custom.sqlite"

    reset_llm_api_caches()
    try:
        s_live = _get_store({"user_data_dir": str(tmp_path), "runmode": RunMode.LIVE, "llm": {}})
        s_dry = _get_store({"user_data_dir": str(tmp_path), "runmode": RunMode.DRY_RUN, "llm": {}})
        assert s_live is not s_dry
        assert s_live.db_path == live_db
        assert s_dry.db_path == dry_db
    finally:
        reset_llm_api_caches()


# --- 6. Log redaction & config validation ---


@pytest.mark.usefixtures("keep_log_config_loggers")
def test_sensitive_data_filter_redacts_uvicorn_ws_token_and_preserves_formatting(tmp_path):
    jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ1IjoiYWRtaW4ifQ.signature1234567890"
    assert "[REDACTED]" in redact_sensitive_text(f"/api/v1/message/ws?token={jwt}")
    assert jwt not in redact_sensitive_text(f"/api/v1/message/ws?token={jwt}")
    assert "sk-secret" not in redact_sensitive_text("https://x/y?a=1&api_key=sk-secret&b=2")
    assert "b=2" in redact_sensitive_text("https://x/y?a=1&api_key=sk-secret&b=2")
    assert "mytoken12345" not in redact_sensitive_text("Authorization: Bearer mytoken12345")
    assert redact_sensitive_text("pair=BTC/USDT:USDT rsi=42.5") == "pair=BTC/USDT:USDT rsi=42.5"
    # Idempotency across repeated filter passes
    once = redact_sensitive_text(f"/api/v1/message/ws?token={jwt}&ws_token=rawtok123")
    assert once == "/api/v1/message/ws?token=[REDACTED]&ws_token=[REDACTED]"
    assert redact_sensitive_text(once) == once

    # End-to-end via setup_logging + child uvicorn.error logger with tuple args
    root = logging.getLogger()
    orig_handlers = root.handlers[:]
    orig_root_level = root.level
    orig_levels = {
        name: lgr.level
        for name, lgr in logging.root.manager.loggerDict.items()
        if isinstance(lgr, logging.Logger)
    }
    root.handlers = []
    logfile = tmp_path / "app.log"
    try:
        setup_logging(
            {
                "ft_tests_force_logging": True,
                "verbosity": 0,
                "logfile": str(logfile),
            }
        )
        uv_logger = logging.getLogger("uvicorn.error")
        uv_logger.info(
            '%s - "WebSocket %s" %d',
            "127.0.0.1:55567",
            f"/api/v1/message/ws?token={jwt}&ws_token=rawtok123",
            403,
        )
        for h in root.handlers:
            h.flush()
            assert any(isinstance(f, SensitiveDataFilter) for f in h.filters)
        content = logfile.read_text(encoding="utf-8")
        assert jwt not in content
        assert "rawtok123" not in content
        assert "token=[REDACTED]&ws_token=[REDACTED]" in content
        assert "403" in content

        buf_text = "\n".join(bufferHandler.format(r) for r in bufferHandler.buffer[-5:])
        assert jwt not in buf_text
        assert "token=[REDACTED]" in buf_text
    finally:
        for h in root.handlers:
            if h not in orig_handlers and h is not bufferHandler:
                h.close()
        root.handlers = orig_handlers
        root.setLevel(orig_root_level)
        for name, lgr in logging.root.manager.loggerDict.items():
            if isinstance(lgr, logging.Logger):
                lgr.setLevel(orig_levels.get(name, logging.NOTSET))


def test_config_validation_warns_when_ttl_gte_timeframe_and_example_schema_valid(
    default_conf_usdt, caplog
):
    conf = default_conf_usdt.copy()
    conf["runmode"] = RunMode.BACKTEST
    conf["timeframe"] = "5m"
    conf["llm"] = {
        "enabled": True,
        "decision_ttl_secs": 300,
        "timeout_connect_s": 3.0,
        "timeout_read_s": 15.0,
    }
    with caplog.at_level(logging.WARNING):
        validate_config_consistency(conf)
    assert "decision_ttl_secs" in caplog.text

    example = json.loads(
        (_REPO_ROOT / "user_data/config.qwen_binance_perps.example.json").read_text(
            encoding="utf-8"
        )
    )
    assert example["llm"]["decision_ttl_secs"] == 120
    assert example["llm"]["max_concurrency"] == 1
    validate_config_schema(example)


def test_strategy_perps_features_oi_value_fallback_zero_guard_and_error_logging(caplog):
    StrategyCls = _load_strategy_cls()
    strat = StrategyCls({"trading_mode": "futures", "timeframe": "5m"})
    candle_dt = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    df = _make_ohlcv(candle_dt, rows=30).drop(columns=["funding_rate"])
    oi_hist = pd.DataFrame(
        {
            "date": pd.to_datetime(
                [candle_dt - timedelta(minutes=10), candle_dt - timedelta(minutes=5), candle_dt],
                utc=True,
            ),
            "open_interest_amount": [np.nan, np.nan, np.nan],
            "open_interest_value": [0.0, 200.0, 210.0],
        }
    )
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp.get_funding_rate_timeframe.return_value = "1h"
    dp.get_pair_dataframe.side_effect = (
        lambda pair, tf, ct: pd.DataFrame() if ct == CandleType.FUNDING_RATE else oi_hist
    )
    dp.funding_rate.side_effect = RuntimeError("network timeout")
    strat.dp = dp

    with caplog.at_level(logging.WARNING):
        out = strat.populate_indicators(df.copy(), {"pair": "ETH/USDT:USDT"})
    assert np.isnan(out.iloc[-1]["funding_rate"])
    assert np.isnan(out.iloc[-2]["open_interest_change_pct"])  # division by 0.0 guarded
    assert out.iloc[-1]["open_interest_change_pct"] == pytest.approx(5.0)
    assert "Failed fetching live funding_rate" in caplog.text
    assert "funding_rate unavailable" in caplog.text


async def test_manager_late_job_does_not_overwrite_newer_candle_and_logs_missing_req(
    tmp_path, caplog
):
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"action":"short","confidence":0.8,'
                                '"risk_scale":0.7,"reason":"late"}'
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            },
        )

    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "trading_mode": "futures",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "llm": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "qwen4",
            "decision_ttl_secs": 120,
            "audit_db_path": str(tmp_path / "audit.sqlite"),
            "master_key_path": str(tmp_path / ".k"),
        },
    }
    dp = DataProvider(cfg, exchange=None)
    mgr = LLMManager(
        cfg, dp, client=OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
    )
    try:
        mgr.store.activate_provider(mgr.store.list_providers()[0].id)
        mgr.store.create_prompt(
            PromptCreate(
                profile="p",
                system_template="规则",
                user_template="pair={{ pair }} fr={{ funding_rate }}",
                required_vars=["pair", "funding_rate"],
            ),
            activate=True,
        )
        mgr.reload_active_state()

        # Newer decision already cached
        newer = _make_decision(candle_ts=1765881600, action="long", trace_id="newer-tr")
        dp._set_llm_decision("BTC/USDT:USDT", newer)

        late_job = _InferenceJob(
            pair="BTC/USDT:USDT",
            timeframe="5m",
            candle_ts=1765881300,
            snapshot={"pair": "BTC/USDT:USDT", "funding_rate": 0.0001},
            enqueued_mono=time.monotonic(),
            candidate_side="short",
            ref_price=43751.0,
        )
        with caplog.at_level(logging.WARNING):
            await mgr._execute_job(late_job)
        cached = dp._get_all_llm_decisions()["BTC/USDT:USDT"]
        assert cached.trace_id == "newer-tr"
        assert cached.action == "long"
        assert "superseded in cache" in caplog.text

        # Missing required funding_rate logs warning and rejects without calling HTTP
        bad_job = _InferenceJob(
            pair="ETH/USDT:USDT",
            timeframe="5m",
            candle_ts=1765881600,
            snapshot={"pair": "ETH/USDT:USDT", "funding_rate": None},
            enqueued_mono=time.monotonic(),
            candidate_side="short",
            ref_price=1365.0,
        )
        with caplog.at_level(logging.WARNING):
            await mgr._execute_job(bad_job)
        eth_dec = dp._get_all_llm_decisions()["ETH/USDT:USDT"]
        assert eth_dec.is_actionable is False
        assert eth_dec.error_class == ErrorClass.SCHEMA_VALIDATION_ERROR
        assert "missing required prompt vars" in caplog.text
    finally:
        mgr.shutdown()


def test_freqtradebot_floors_leverage_before_sizing(mocker, default_conf_usdt):
    from freqtrade.freqtradebot import FreqtradeBot
    from tests.conftest import get_patched_freqtradebot

    default_conf_usdt["trading_mode"] = "futures"
    default_conf_usdt["margin_mode"] = "isolated"
    bot: FreqtradeBot = get_patched_freqtradebot(mocker, default_conf_usdt)
    bot.exchange._ft_has["floor_leverage"] = True
    mocker.patch.object(bot.exchange, "get_max_leverage", return_value=20.0)
    min_stake_mock = mocker.patch.object(
        bot.exchange, "get_min_pair_stake_amount", return_value=5.0
    )
    mocker.patch.object(bot.exchange, "get_max_pair_stake_amount", return_value=1000.0)
    mocker.patch.object(bot.wallets, "get_available_stake_amount", return_value=100.0)
    mocker.patch.object(bot.strategy, "leverage", return_value=1.7)
    mocker.patch.object(
        bot.strategy, "custom_stake_amount", side_effect=lambda **kw: kw["proposed_stake"]
    )

    _, _, lev = bot.get_valid_enter_price_and_stake(
        "BTC/USDT:USDT", 43751.0, 20.0, "short", None, None, "initial", None
    )
    assert lev == 1.0
    assert min_stake_mock.call_args.args[3] == 1.0


def test_webserver_warns_on_weak_password(mocker, caplog):
    from freqtrade.rpc.api_server.webserver import ApiServer

    mocker.patch("freqtrade.rpc.api_server.webserver.UvicornServer")
    srv = object.__new__(ApiServer)
    srv._config = {
        "api_server": {
            "listen_ip_address": "127.0.0.1",
            "listen_port": 8080,
            "username": "admin",
            "password": "admin",
            "jwt_secret_key": "change-me-to-a-long-random-secret",
            "ws_token": "change-me-ws-token",
            "verbosity": "error",
        }
    }
    srv.app = MagicMock()
    srv._standalone = False
    with caplog.at_level(logging.WARNING):
        srv.start_api()
    assert "api_server.password" in caplog.text
    assert "jwt_secret_key" in caplog.text
    assert "api_server.ws_token" in caplog.text

    # ws_token configured as a list containing a placeholder also warns
    caplog.clear()
    srv._config["api_server"]["ws_token"] = ["strong-token-abc", "change-me-ws"]
    with caplog.at_level(logging.WARNING):
        srv.start_api()
    assert "api_server.ws_token" in caplog.text


def test_sensitive_data_filter_format_placeholders_bearer_exceptions_and_exc_info():
    flt = SensitiveDataFilter()
    lgr = logging.getLogger("test_redaction_edge")

    # 1. %s inside query param with subsequent %d must NOT raise TypeError or leak secret
    rec1 = lgr.makeRecord(
        "t", logging.INFO, "", 0, "GET /ws?token=%s status=%d", ("SECRET123", 200), None
    )
    assert flt.filter(rec1) is True
    assert rec1.getMessage() == "GET /ws?token=[REDACTED] status=200"

    # 2. Split Bearer %s (including 6-char tokens) is scrubbed
    rec2 = lgr.makeRecord("t", logging.INFO, "", 0, "Auth: Bearer %s", ("sk-123",), None)
    assert flt.filter(rec2) is True
    assert rec2.getMessage() == "Auth: Bearer [REDACTED]"

    # 3. Dict mapping placeholder is not corrupted
    rec3 = lgr.makeRecord(
        "t", logging.INFO, "", 0, "GET /ws?token=%(tok)s&u=%(u)s", {"tok": "SECRET", "u": "a"}, None
    )
    assert flt.filter(rec3) is True
    assert rec3.getMessage() == "GET /ws?token=[REDACTED]&u=a"

    # 4. Exception objects in args or msg are scrubbed
    rec4 = lgr.makeRecord(
        "t", logging.ERROR, "", 0, "Failed: %s", (ValueError("wss://h/ws?token=SECRET123"),), None
    )
    assert flt.filter(rec4) is True
    assert "SECRET123" not in rec4.getMessage()
    assert "token=[REDACTED]" in rec4.getMessage()

    rec5 = lgr.makeRecord(
        "t", logging.ERROR, "", 0, ValueError("wss://h/ws?api_key=MYKEY999"), (), None
    )
    assert flt.filter(rec5) is True
    assert "MYKEY999" not in rec5.getMessage()

    # 5. exc_info traceback containing a secret is scrubbed via exc_text
    try:
        raise ValueError("wss://h/ws?token=TRACE_SECRET_XYZ")
    except ValueError:
        import sys

        exc_info = sys.exc_info()
    rec6 = lgr.makeRecord("t", logging.ERROR, "", 0, "Boom", (), exc_info)
    assert flt.filter(rec6) is True
    assert rec6.exc_text is not None
    assert "TRACE_SECRET_XYZ" not in rec6.exc_text
    assert "token=[REDACTED]" in rec6.exc_text

    # 6. Clean records keep original msg and numeric args intact
    rec7 = lgr.makeRecord("t", logging.INFO, "", 0, "count=%d ratio=%.2f", (3, 1.5), None)
    assert flt.filter(rec7) is True
    assert rec7.msg == "count=%d ratio=%.2f"
    assert rec7.args == (3, 1.5)
    assert rec7.getMessage() == "count=3 ratio=1.50"

    # 7. InvalidURI string itself contains token; redact_sensitive_text removes it
    import websockets.exceptions

    err = websockets.exceptions.InvalidURI("ws://127.0.0.1:8080/api/v1/message/ws?token=RAWTOK", "")
    assert "RAWTOK" not in redact_sensitive_text(str(err))


def test_approval_manager_rpc_manager_wrapper_and_stale_notional_retreat_recalc():
    from freqtrade.rpc.brief_protocol import build_default_retreat_plan

    # RPCManager wraps RPC in `_rpc`, which holds `_freqtrade`
    rpc_mgr = SimpleNamespace(
        _rpc=SimpleNamespace(
            _freqtrade=SimpleNamespace(exchange=SimpleNamespace(_ft_has={"floor_leverage": True}))
        ),
        send_msg=lambda _m: None,
    )
    cfg = {
        "manual_approval_required": True,
        "approval_ttl_secs": 300,
        "tradable_balance_ratio": 0.95,
        "exchange": {"name": "customex"},  # Not binance by name; must follow exchange._ft_has
        "trading_mode": "futures",
    }
    mgr = SignalApprovalManager(cfg, rpc_manager=rpc_mgr)
    stale_retreat = build_default_retreat_plan(
        kind="entry",
        side="short",
        ref_price=400.0,
        stoploss_price=412.0,
        take_profit_price=376.0,
        leverage=1.7,
        timeframe="5m",
        expires_at=datetime.now(UTC) + timedelta(seconds=300),
        invalidation_exit="custom invalidation",
    )
    assert stale_retreat.max_margin_loss_pct == pytest.approx(0.03 * 1.7)

    sig, created = mgr.submit_signal(
        kind="entry",
        pair="BNB/USDT:USDT",
        side="short",
        ref_price=400.0,
        stake_amount=30.0,
        leverage=1.7,
        notional=51.0,  # stale caller notional at 1.7x
        stoploss_price=412.0,
        take_profit_price=376.0,
        retreat_plan=stale_retreat,
        available_margin=40.0,
        min_notional=5.0,
        trace_id="trace-1",
    )
    assert created is True and sig is not None
    assert sig.leverage == 1.0
    assert sig.notional == pytest.approx(30.0)
    assert sig.retreat_plan is not None
    assert sig.retreat_plan.max_margin_loss_pct == pytest.approx(0.03)
    assert sig.retreat_plan.invalidation_exit == "custom invalidation"

    # Exit signal preserves real position notional (amount * rate) even when leverage is floored
    exit_sig, exit_created = mgr.submit_signal(
        kind="exit",
        pair="BNB/USDT:USDT",
        side="short",
        ref_price=427.94,
        stake_amount=9.17,
        leverage=1.4,
        notional=12.84,
        trade_id=1,
    )
    assert exit_created is True and exit_sig is not None
    assert exit_sig.leverage == 1.0
    assert exit_sig.notional == pytest.approx(12.84)

    # refresh_pending_signal also recomputes notional & retreat plan if leverage changes
    sig.leverage = 1.7
    sig.notional = 51.0
    sig.retreat_plan = stale_retreat
    fake_rpc = SimpleNamespace(
        _freqtrade=SimpleNamespace(
            wallets=SimpleNamespace(get_free=lambda _: 40.0),
            exchange=SimpleNamespace(
                _ft_has={"floor_leverage": True},
                markets={"BNB/USDT:USDT": {"limits": {"cost": {"min": 5.0}}}},
            ),
        )
    )
    refreshed = mgr.refresh_pending_signal(sig.id, rpc=fake_rpc)
    assert refreshed is not None
    assert refreshed.leverage == 1.0
    assert refreshed.notional == pytest.approx(30.0)
    assert refreshed.retreat_plan is not None
    assert refreshed.retreat_plan.max_margin_loss_pct == pytest.approx(0.03)
    assert mgr.get_trace_id_for_token(f"approved:{sig.id}") == "trace-1"
    assert mgr.get_trace_id_for_token("ta_ema_momentum_short") == ""


async def test_manager_early_degraded_branches_do_not_overwrite_newer_candle_and_nat_safe(tmp_path):
    from freqtrade.llm.manager import _extract_pair_snapshot

    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "trading_mode": "futures",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "llm": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "qwen4",
            "decision_ttl_secs": 120,
            "circuit_failure_threshold": 1,
            "audit_db_path": str(tmp_path / "audit.sqlite"),
            "master_key_path": str(tmp_path / ".k"),
        },
    }
    dp = DataProvider(cfg, exchange=None)
    # NaT in last date must not crash DataProvider.get_llm_decision or _extract_pair_snapshot
    nat_df = pd.DataFrame([{"date": pd.NaT, "close": 100.0}])
    dp._set_cached_df("SOL/USDT:USDT", "5m", nat_df, CandleType.FUTURES)
    dp._set_llm_decision("SOL/USDT:USDT", _make_decision(pair="SOL/USDT:USDT", candle_ts=1234))
    assert dp.get_llm_decision("SOL/USDT:USDT").is_actionable is True
    assert _extract_pair_snapshot(dp, "SOL/USDT:USDT", "5m")[0] is None

    mgr = LLMManager(
        cfg,
        dp,
        client=OpenAICompatClient(
            SSRFPolicy(),
            transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
        ),
    )
    try:
        mgr.store.activate_provider(mgr.store.list_providers()[0].id)
        mgr.store.create_prompt(
            PromptCreate(
                profile="p",
                system_template="规则",
                user_template="pair={{ pair }} fr={{ funding_rate }}",
                required_vars=["pair", "funding_rate"],
            ),
            activate=True,
        )
        mgr.reload_active_state()
        newer = _make_decision(candle_ts=2000, action="long", trace_id="newer-tr")
        dp._set_llm_decision("BTC/USDT:USDT", newer)

        # Missing required var for older candle must NOT overwrite newer cached candle
        old_job = _InferenceJob(
            "BTC/USDT:USDT", "5m", 1700, {"pair": "BTC/USDT:USDT", "funding_rate": None}, 0.0, "", 1
        )
        await mgr._execute_job(old_job)
        assert dp._get_all_llm_decisions()["BTC/USDT:USDT"].trace_id == "newer-tr"

        # CIRCUIT_OPEN for older candle must NOT overwrite newer cached candle
        mgr._breaker.record_failure()
        old_ok = _InferenceJob(
            "BTC/USDT:USDT", "5m", 1700, {"pair": "BTC/USDT:USDT", "funding_rate": 0.0}, 0.0, "", 1
        )
        await mgr._execute_job(old_ok)
        assert dp._get_all_llm_decisions()["BTC/USDT:USDT"].trace_id == "newer-tr"
    finally:
        mgr.shutdown()


def test_manager_dispatcher_acquires_semaphore_before_pop_for_candidate_priority(tmp_path):
    import threading

    first_started = threading.Event()
    release_first = threading.Event()
    order: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        usr = body["messages"][1]["content"]
        pair = usr.split("pair=", 1)[1].strip()
        order.append(pair)
        if len(order) == 1:
            first_started.set()
            release_first.wait(timeout=3.0)
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"action":"hold","confidence":0.6,'
                                '"risk_scale":0.0,"reason":"ok"}'
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            },
        )

    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "llm": {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001/v1",
            "model": "qwen4",
            "max_concurrency": 1,
            "audit_db_path": str(tmp_path / "audit.sqlite"),
            "master_key_path": str(tmp_path / ".k"),
        },
    }
    dp = DataProvider(cfg, exchange=None)
    mgr = LLMManager(
        cfg, dp, client=OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
    )
    try:
        mgr.store.activate_provider(mgr.store.list_providers()[0].id)
        mgr.store.create_prompt(
            PromptCreate(profile="p", system_template="s", user_template="pair={{ pair }}"),
            activate=True,
        )
        mgr.reload_active_state()
        t0 = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
        df_flat = _make_ohlcv(t0)
        df_flat["enter_short"] = 0
        df_cand = _make_ohlcv(t0)
        dp._set_cached_df("AAA/USDT:USDT", "5m", df_flat, CandleType.FUTURES)
        dp._set_cached_df("BBB/USDT:USDT", "5m", df_flat, CandleType.FUTURES)
        dp._set_cached_df("CCC/USDT:USDT", "5m", df_cand, CandleType.FUTURES)

        # Enqueue two flat pairs; AAA grabs the sole slot, BBB waits in _pending_jobs
        mgr.enqueue_pairs(["AAA/USDT:USDT", "BBB/USDT:USDT"], "5m")
        assert first_started.wait(timeout=2.0)
        # While AAA is busy, enqueue active candidate CCC; it must run BEFORE BBB
        mgr.enqueue_pairs(["CCC/USDT:USDT"], "5m")
        release_first.set()

        deadline = time.monotonic() + 3.0
        while len(order) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert order == ["AAA/USDT:USDT", "CCC/USDT:USDT", "BBB/USDT:USDT"]
    finally:
        release_first.set()
        mgr.shutdown()


def test_store_bootstrap_warns_on_disk_prompt_drift(tmp_path, caplog):
    store = LLMStore(db_path=tmp_path / "audit.sqlite", secret_box=SecretBox(tmp_path / ".k"))
    try:
        store.create_prompt(
            PromptCreate(
                profile="binance_perps_v1",
                version="1.0.0",
                system_template="old prompt",
                user_template="pair={{ pair }}",
                required_vars=["pair"],
            ),
            activate=True,
        )
        with caplog.at_level(logging.WARNING):
            store.bootstrap_defaults(
                {
                    "active_prompt": "binance_perps_v1",
                    "prompt_dir": str(_REPO_ROOT / "user_data/llm_prompts"),
                },
                tmp_path,
            )
        assert "differs from disk bundle" in caplog.text
        # Existing DB row is preserved (not silently overwritten)
        active = store.get_active_prompt_bundle()
        assert active is not None and active.system_template == "old prompt"
    finally:
        store.close()


def test_required_vars_rejects_numpy_float32_nan():
    _, _, missing = render_prompt_pair(
        system_template="sys",
        user_template="pair={{ pair }} fr={{ funding_rate }}",
        context={"pair": "BTC/USDT:USDT", "funding_rate": np.float32("nan")},
        required_vars=["pair", "funding_rate"],
    )
    assert missing == ["funding_rate"]


def test_strategy_oi_unsorted_duplicates_gaps_stale_nat_and_gate_write_throttle():
    StrategyCls = _load_strategy_cls()
    strat = StrategyCls({"trading_mode": "futures", "timeframe": "5m"})
    t = datetime(2026, 12, 16, 10, 35, tzinfo=UTC)
    df = _make_ohlcv(t, rows=30).drop(columns=["funding_rate"])

    # Descending + duplicate timestamp (last value wins) + NaT row
    oi_messy = pd.DataFrame(
        {
            "date": pd.to_datetime(
                [t, t - timedelta(minutes=5), t, pd.NaT, t - timedelta(minutes=25)],
                utc=True,
            ),
            "open_interest_amount": [999.0, 100.0, 110.0, 50.0, 80.0],
        }
    )
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp.get_funding_rate_timeframe.return_value = "1h"
    dp.get_pair_dataframe.side_effect = (
        lambda pair, tf, ct: pd.DataFrame() if ct == CandleType.FUNDING_RATE else oi_messy
    )
    dp.funding_rate.return_value = {"fundingRate": 0.0001}
    strat.dp = dp

    out = strat.populate_indicators(df.copy(), {"pair": "BTC/USDT:USDT"})
    # (110 - 100) / 100 * 100 = +10.0%
    assert out.iloc[-1]["open_interest_change_pct"] == pytest.approx(10.0)
    # t-5m had a 20m gap from t-25m -> masked to NaN
    assert np.isnan(out.iloc[-2]["open_interest_change_pct"])

    # Stale OI (2 hours old) is masked to NaN via tolerance
    oi_stale = pd.DataFrame(
        {
            "date": pd.to_datetime(
                [t - timedelta(hours=2, minutes=5), t - timedelta(hours=2)], utc=True
            ),
            "open_interest_amount": [100.0, 120.0],
        }
    )
    dp.get_pair_dataframe.side_effect = (
        lambda pair, tf, ct: pd.DataFrame() if ct == CandleType.FUNDING_RATE else oi_stale
    )
    out_stale = strat.populate_indicators(df.copy(), {"pair": "BTC/USDT:USDT"})
    assert np.isnan(out_stale.iloc[-1]["open_interest_change_pct"])

    # NaT in left dataframe does not crash merge_asof
    df_nat = df.copy()
    df_nat.loc[df_nat.index[0], "date"] = pd.NaT
    dp.get_pair_dataframe.side_effect = (
        lambda pair, tf, ct: pd.DataFrame() if ct == CandleType.FUNDING_RATE else oi_messy
    )
    out_nat = strat.populate_indicators(df_nat, {"pair": "BTC/USDT:USDT"})
    assert out_nat.iloc[-1]["open_interest_change_pct"] == pytest.approx(10.0)

    # Unsupported 1m timeframe falls back to 5m for open_interest
    strat.timeframe = "1m"
    assert strat._oi_timeframe() == "5m"

    # _record_gate_once throttles duplicate SQLite writes for identical (trace_id, outcome, side)
    strat._record_gate_once("tr-1", gate_outcome="blocked", candidate_side="short", ref_price=100.0)
    strat._record_gate_once("tr-1", gate_outcome="blocked", candidate_side="short", ref_price=101.0)
    strat._record_gate_once(
        "tr-1", gate_outcome="degraded", candidate_side="short", ref_price=101.0
    )
    assert dp.record_llm_gate_outcome.call_count == 2


def test_exchange_set_leverage_rounding_and_bot_link_trade_uses_signal_trace(
    mocker, default_conf_usdt
):
    from freqtrade.freqtradebot import FreqtradeBot
    from tests.conftest import get_patched_freqtradebot

    default_conf_usdt["trading_mode"] = "futures"
    default_conf_usdt["margin_mode"] = "isolated"
    bot: FreqtradeBot = get_patched_freqtradebot(mocker, default_conf_usdt)
    bot.config["dry_run"] = False
    bot.exchange._ft_has["floor_leverage"] = True
    mocker.patch.object(bot.exchange, "exchange_has", return_value=True)
    set_lev_mock = mocker.patch.object(bot.exchange._api, "set_leverage", return_value={})
    bot.exchange._set_leverage(1.9999999, "BTC/USDT:USDT")
    bot.exchange._set_leverage(0.9999999, "BTC/USDT:USDT")
    assert set_lev_mock.call_args_list[0].kwargs["leverage"] == 2
    assert set_lev_mock.call_args_list[1].kwargs["leverage"] == 1

    # _link_llm_trade binds approved entry to the approved signal's trace_id, not a newer cached one
    bot.llm = MagicMock()
    sig, _ = bot.approval_manager.submit_signal(
        kind="entry",
        pair="BNB/USDT:USDT",
        side="short",
        ref_price=426.5,
        stake_amount=18.0,
        leverage=1.0,
        trace_id="orig-signal-trace",
    )
    assert sig is not None
    trade = SimpleNamespace(
        id=99, enter_tag=f"approved:{sig.id}", is_short=True, open_rate=426.5
    )
    bot._link_llm_trade("BNB/USDT:USDT", trade, pos_adjust=False)  # type: ignore[arg-type]
    bot.llm.link_trade.assert_called_once_with(
        "BNB/USDT:USDT", 99, trace_id="orig-signal-trace"
    )
    bot.llm.record_gate_outcome.assert_called_once_with(
        "orig-signal-trace",
        gate_outcome="approved",
        was_entry_candidate=True,
        candidate_side="short",
        ref_price=426.5,
    )

    # Approved entry with unknown signal trace_id skips linking (never grabs unrelated trace)
    bot.llm.reset_mock()
    trade_no_trace = SimpleNamespace(
        id=100, enter_tag="approved:SIG-MISSING", is_short=True, open_rate=426.5
    )
    bot._link_llm_trade("BNB/USDT:USDT", trade_no_trace, pos_adjust=False)  # type: ignore[arg-type]
    bot.llm.link_trade.assert_not_called()


def test_dataprovider_in_flight_cas_halt_and_cloudpickle_roundtrip():
    import cloudpickle

    cfg = {
        "runmode": RunMode.LIVE,
        "timeframe": "5m",
        "candle_type_def": CandleType.FUTURES,
        "llm": {"enabled": True, "decision_ttl_secs": 300},
    }
    dp = DataProvider(cfg, exchange=None)

    # Job-id Compare-And-Delete prevents older job from clearing newer job's marker
    dp.mark_llm_in_flight("BTC/USDT:USDT", 1000, "job-1", binding_epoch=1, deadline=9e12)
    assert dp.is_llm_in_flight("BTC/USDT:USDT", 1000) is True
    dp.mark_llm_in_flight("BTC/USDT:USDT", 1000, "job-2", binding_epoch=2, deadline=9e12)
    assert dp.clear_llm_in_flight("BTC/USDT:USDT", 1000, "job-1") is False
    assert dp.is_llm_in_flight("BTC/USDT:USDT", 1000) is True
    assert dp.clear_llm_in_flight("BTC/USDT:USDT", 1000, "job-2") is True
    assert dp.is_llm_in_flight("BTC/USDT:USDT", 1000) is False

    # Halt checker with non-picklable lock closure still survives cloudpickle.dumps/loads
    import threading

    non_picklable_lock = threading.Lock()
    dp.set_llm_halt_checker(lambda: non_picklable_lock.locked() or True)
    assert dp.is_llm_entry_halted() is True

    raw = cloudpickle.dumps(dp)
    restored = cloudpickle.loads(raw)
    assert restored.is_llm_entry_halted() is False
    restored.mark_llm_in_flight("ETH/USDT:USDT", 2000, "job-3", binding_epoch=1, deadline=9e12)
    assert restored.is_llm_in_flight("ETH/USDT:USDT", 2000) is True


def test_strategy_protections_tick_cache_in_flight_halt_and_drift_guard():
    from freqtrade.llm.types import AgentMode, CouncilDecision, LLMAction

    StrategyCls = _load_strategy_cls()
    cfg = {
        "exchange": {"name": "binance"},
        "trading_mode": "futures",
        "timeframe": "5m",
        "stake_currency": "USDT",
        "llm": {"enabled": True, "max_entry_drift_bps": 35.0},
    }
    strat = StrategyCls(cfg)

    # Native MaxDrawdown (8%) removed; CooldownPeriod & StoplossGuard retained
    methods = [p["method"] for p in strat.protections]
    assert "MaxDrawdown" not in methods
    assert "CooldownPeriod" in methods
    assert "StoplossGuard" in methods

    now = datetime.now(UTC)
    df = _make_ohlcv(now)
    candle_ts = int(df.iloc[-1]["date"].timestamp())
    dp = MagicMock()
    dp.runmode = RunMode.LIVE
    dp._exchange = SimpleNamespace(_ft_has={"floor_leverage": True}, markets={})
    dp.get_analyzed_dataframe.return_value = (df, now)
    dp.is_llm_entry_halted.return_value = False
    dp.is_llm_in_flight.return_value = False
    strat.dp = dp

    # Halt early-exit skips LLM reads entirely
    dp.is_llm_entry_halted.return_value = True
    assert (
        strat.confirm_trade_entry(
            "BTC/USDT:USDT", "limit", 0.01, 43700.0, "GTC", now, "ta", "short"
        )
        is False
    )
    assert dp.get_llm_decision.call_count == 0
    dp.is_llm_entry_halted.return_value = False

    # PENDING_IN_FLIGHT silently defers without recording degraded or caching
    strat.bot_loop_start(now)
    dp.is_llm_in_flight.return_value = True
    dp.get_llm_decision.return_value = _make_decision(
        candle_ts=candle_ts, is_actionable=False, error_class=ErrorClass.UNAVAILABLE
    )
    dp.get_llm_council_decision.return_value = None
    assert (
        strat.confirm_trade_entry(
            "BTC/USDT:USDT", "limit", 0.01, 43700.0, "GTC", now, "ta", "short"
        )
        is False
    )
    assert dp.record_llm_gate_outcome.call_count == 0

    # Once inference finishes in same tick, NOT cached as PENDING_IN_FLIGHT -> sees fresh decision
    dp.is_llm_in_flight.return_value = False
    dp.get_llm_decision.return_value = _make_decision(
        candle_ts=candle_ts, action="short", confidence=0.8, risk_scale=0.7
    )
    dp.get_llm_council_decision.return_value = CouncilDecision(
        run_id="run-1",
        agent_mode=AgentMode.MULTI,
        binding_epoch=3,
        machine_verdict=LLMAction.SHORT,
        final_confidence=0.8,
        final_risk_scale=0.7,
        reason_code="APPROVED",
        reviewer_trace_id="trace-abc",
        ref_price=43700.0,
    )
    # Drift > 35 bps (44000 vs 43700 = ~68.6 bps) -> blocked
    assert (
        strat.confirm_trade_entry(
            "BTC/USDT:USDT", "limit", 0.01, 44000.0, "GTC", now, "ta", "short"
        )
        is False
    )
    # Within 35 bps -> approved, and tick cache serves same decision to leverage()
    dp.get_llm_decision.reset_mock()
    assert (
        strat.confirm_trade_entry(
            "BTC/USDT:USDT", "limit", 0.01, 43710.0, "GTC", now, "ta", "short"
        )
        is True
    )
    assert dp.get_llm_decision.call_count == 0
    # Next tick clears cache
    strat.bot_loop_start(now + timedelta(seconds=5))
    strat.leverage("BTC/USDT:USDT", now, 43710.0, 1.0, 20.0, "ta", "short")
    assert dp.get_llm_decision.call_count == 1
