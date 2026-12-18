"""Unit and Hypothesis property tests for ExecutionPolicy.OBSERVE_ONLY and live Wick Radar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime, WickCatchStrategy
from freqtrade.wickcatch.core.engine import (
    ExecutionPolicy,
    WickActivityLevel,
    classify_live_wick_activity,
    parse_execution_policy,
)
from freqtrade.wickcatch.feeds import ReadOnlyFeedHub


def _base_config(
    *,
    dry_run: bool = False,
    policy: str = "observe_only",
    observe_equity: float = 10_000.0,
    tmp_path: Path,
) -> dict:
    return {
        "dry_run": dry_run,
        "dry_run_wallet": 10_000.0,
        "cancel_open_orders_on_exit": False,
        "manual_approval_required": True,
        "user_data_dir": str(tmp_path),
        "exchange": {
            "name": "binance",
            "pair_whitelist": ["BTC/USDT", "ETH/USDT", "BNB/USDT"],
        },
        "wick_catch": {
            "execution_policy": policy,
            "observe_equity": observe_equity,
            "enable_ro_feeds": False,
            "ref_exchange": "okx",
            "dt_stale_ms": 10_000.0,
            "dt_ref_stale_ms": 30_000.0,
        },
        "internals": {"process_throttle_secs": 1},
    }


def test_parse_execution_policy_valid_and_fail_closed() -> None:
    assert parse_execution_policy(None) is ExecutionPolicy.APPROVAL_REQUIRED
    assert parse_execution_policy("") is ExecutionPolicy.APPROVAL_REQUIRED
    assert parse_execution_policy("approval_required") is ExecutionPolicy.APPROVAL_REQUIRED
    assert parse_execution_policy("observe_only") is ExecutionPolicy.OBSERVE_ONLY
    assert parse_execution_policy("  OBSERVE_ONLY ") is ExecutionPolicy.OBSERVE_ONLY
    with pytest.raises(ValueError, match="invalid execution_policy"):
        parse_execution_policy("auto_trade")
    with pytest.raises(ValueError, match="invalid execution_policy"):
        parse_execution_policy(123)


@settings(max_examples=40, deadline=None)
@given(
    wallet_equity=st.one_of(
        st.just(0.0),
        st.floats(min_value=-1000.0, max_value=100_000.0, allow_nan=False, allow_infinity=False),
    ),
    proposed_notional=st.floats(
        min_value=1.0, max_value=50_000.0, allow_nan=False, allow_infinity=False
    ),
    exit_reason=st.sampled_from(
        [
            "wick_hard_stop",
            "wick_trailing",
            "wick_target",
            "wick_time_stop",
            "force_exit",
            "emergency_exit",
        ]
    ),
)
def test_pbt_observe_only_never_executes_entry_exit_or_stake(
    tmp_path_factory: pytest.TempPathFactory,
    wallet_equity: float,
    proposed_notional: float,
    exit_reason: str,
) -> None:
    tmp = tmp_path_factory.mktemp("obs_pbt")
    cfg = _base_config(dry_run=False, policy="observe_only", observe_equity=10_000.0, tmp_path=tmp)
    strat = WickCatchStrategy(cfg)
    assert strat.order_types["stoploss_on_exchange"] is False

    mgr = MagicMock()
    rt = WickCatchRuntime(
        config=cfg,
        approval_manager=mgr,
        ledger_path=tmp / "ledger.sqlite",
        start_feeds=False,
    )
    strat.runtime = rt
    try:
        now_ms = 1_797_588_000_000
        rt.tick(
            equity=wallet_equity,
            observations={},
            ref_prices={"BTC/USDT": 50_000.0, "ETH/USDT": 2_000.0, "BNB/USDT": 500.0},
            dp_candle_age_ms=100.0,
            now_ms=now_ms,
        )
        assert rt.halted_reason is None
        assert rt.boot_state.value == "READY"
        assert rt.execution_policy is ExecutionPolicy.OBSERVE_ONLY

        ok, stake = rt.authorize_entry_execution(
            pair="BTC/USDT",
            side="long",
            entry_tag="approved:SIG-1",
            proposed_notional=proposed_notional,
            committed_notional=0.0,
            committed_tail=0.0,
        )
        assert ok is False
        assert stake == 0.0

        now_dt = datetime.now(UTC)
        assert (
            strat.custom_stake_amount(
                pair="BTC/USDT",
                current_time=now_dt,
                current_rate=50_000.0,
                proposed_stake=proposed_notional,
                min_stake=10.0,
                max_stake=proposed_notional,
                leverage=1.0,
                entry_tag="approved:SIG-1",
                side="long",
            )
            == 0.0
        )
        assert (
            strat.confirm_trade_entry(
                pair="BTC/USDT",
                order_type="limit",
                amount=0.1,
                rate=50_000.0,
                time_in_force="GTC",
                current_time=now_dt,
                entry_tag="approved:SIG-1",
                side="long",
            )
            is False
        )
        fake_trade = SimpleNamespace(open_rate=50_000.0)
        assert (
            strat.confirm_trade_exit(
                pair="BTC/USDT",
                trade=fake_trade,  # type: ignore[arg-type]
                order_type="market",
                amount=0.1,
                rate=40_000.0,
                time_in_force="GTC",
                exit_reason=exit_reason,
                current_time=now_dt,
            )
            is False
        )
        assert (
            strat.custom_exit(
                pair="BTC/USDT",
                trade=fake_trade,  # type: ignore[arg-type]
                current_time=now_dt,
                current_rate=40_000.0,
                current_profit=-0.20,
            )
            is None
        )
        assert strat.check_entry_timeout() is False
        assert strat.check_exit_timeout() is False
        mgr.submit_signal.assert_not_called()
    finally:
        rt.close()


def test_approval_required_still_halts_on_zero_equity(tmp_path: Path) -> None:
    cfg = _base_config(dry_run=False, policy="approval_required", tmp_path=tmp_path)
    rt = WickCatchRuntime(
        config=cfg, ledger_path=tmp_path / "ledger.sqlite", start_feeds=False
    )
    try:
        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 50_000.0},
            dp_candle_age_ms=100.0,
            now_ms=1_797_588_000_000,
        )
        assert rt.halted_reason == "invalid_equity"
    finally:
        rt.close()


@settings(max_examples=80, deadline=None)
@given(
    op=st.floats(min_value=1.0, max_value=100_000.0, allow_nan=False, allow_infinity=False),
    drop_frac=st.floats(min_value=0.0, max_value=0.5, allow_nan=False, allow_infinity=False),
    rebound_frac=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_pbt_feed_hub_candle_ohlc_invariants(
    op: float, drop_frac: float, rebound_frac: float
) -> None:
    hub = ReadOnlyFeedHub(symbols=["BTC/USDT"], enabled=False)
    low = op * (1.0 - drop_frac)
    close = low + (op - low) * rebound_frac
    snap = hub.update(
        venue="own",
        symbol="BTC/USDT",
        price=close,
        high=max(op, close),
        low=low,
        candle_open=op,
        candle_ts_ms=60_000,
        ts_ms=65_000,
    )
    tick = snap.own["BTC/USDT"]
    assert tick.intrabar_drawdown >= 0.0
    assert abs(tick.intrabar_drawdown - drop_frac) <= 1e-9
    assert 0.0 <= tick.intrabar_rebound_ratio <= 1.0
    if drop_frac > 1e-9:
        assert abs(tick.intrabar_rebound_ratio - rebound_frac) <= 1e-6

    # Same minute keeps deeper low; next minute resets cleanly.
    snap2 = hub.update(
        venue="own",
        symbol="BTC/USDT",
        price=op,
        high=op,
        low=op,
        candle_open=op,
        candle_ts_ms=60_000,
        ts_ms=70_000,
    )
    assert snap2.own["BTC/USDT"].candle_low == pytest.approx(low)
    snap3 = hub.update(
        venue="own",
        symbol="BTC/USDT",
        price=op,
        high=op,
        low=op,
        candle_open=op,
        candle_ts_ms=120_000,
        ts_ms=125_000,
    )
    assert snap3.own["BTC/USDT"].candle_low == pytest.approx(op)
    assert snap3.own["BTC/USDT"].intrabar_drawdown == 0.0


@settings(max_examples=100, deadline=None)
@given(
    dd=st.floats(min_value=0.0, max_value=0.5, allow_nan=False, allow_infinity=False),
    z=st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False),
    rho=st.one_of(
        st.none(), st.floats(min_value=0.0, max_value=3.0, allow_nan=False, allow_infinity=False)
    ),
    breadth=st.one_of(
        st.none(), st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)
    ),
)
def test_pbt_classify_live_wick_activity_total_and_consistent(
    dd: float, z: float, rho: float | None, breadth: float | None
) -> None:
    lvl = classify_live_wick_activity(
        own_wick_dd=dd, own_wick_z=z, rho_venue=rho, basket_breadth=breadth
    )
    assert isinstance(lvl, WickActivityLevel)
    if z < 2.5 and dd < 0.005:
        assert lvl in (WickActivityLevel.CALM, WickActivityLevel.RIPPLE)
    else:
        assert lvl in (
            WickActivityLevel.ISOLATED_PROBE,
            WickActivityLevel.CROSS_VENUE_SPIKE,
            WickActivityLevel.MARKET_PANIC_SPIKE,
        )


def test_startup_backfill_and_live_wick_radar_spike_debounce(tmp_path: Path) -> None:
    cfg = _base_config(dry_run=False, policy="observe_only", tmp_path=tmp_path)
    rt = WickCatchRuntime(
        config=cfg, ledger_path=tmp_path / "ledger.sqlite", start_feeds=False
    )
    try:
        # Feed 40 closed bars directly (simulating startup backfill).
        base_ts = 1_797_580_000_000
        for i in range(40):
            dd = 0.001 + (i % 5) * 0.0005
            ret = 0.0004 if i % 2 == 0 else -0.0004
            rt.ingest_closed_bar("BTC/USDT", dd, ret, base_ts + i * 60_000)

        # Feed live Binance spike & OKX basket panic.
        rt.feeds.update(
            venue="own",
            symbol="BTC/USDT",
            price=49_400.0,
            high=50_000.0,
            low=49_000.0,
            candle_open=50_000.0,
            candle_ts_ms=base_ts + 41 * 60_000,
            ts_ms=base_ts + 41 * 60_000 + 5_000,
        )
        for idx, coin in enumerate(["BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT"]):
            rt.feeds.update(
                venue="ref",
                symbol=coin,
                price=98.5,
                high=100.0,
                low=98.0,
                candle_open=100.0,
                candle_ts_ms=base_ts + 41 * 60_000,
                ts_ms=base_ts + 41 * 60_000 + 5_000 + idx,
            )

        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 50_000.0, "ETH/USDT": 2_000.0, "BNB/USDT": 500.0},
            dp_candle_age_ms=100.0,
            now_ms=base_ts + 41 * 60_000 + 5_000,
        )
        # Second tick in same minute must NOT emit a duplicate live_wick_spike event.
        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 50_000.0, "ETH/USDT": 2_000.0, "BNB/USDT": 500.0},
            dp_candle_age_ms=100.0,
            now_ms=base_ts + 41 * 60_000 + 6_000,
        )

        snap = rt.telemetry.snapshot()
        assert snap["execution_policy"] == "observe_only"
        btc = next(s for s in snap["symbols"] if s["symbol"] == "BTC/USDT")
        assert btc["price"] == pytest.approx(49_400.0)
        radar = btc["wick_radar"]
        assert radar is not None
        assert radar["activity"] == "MARKET_PANIC_SPIKE"
        assert radar["own_wick_dd"] == pytest.approx(0.02)
        assert radar["own_rebound_ratio"] == pytest.approx(0.4)
        assert radar["basket_total"] == 4
        assert radar["basket_dropping"] == 4
        assert radar["basket_breadth"] == pytest.approx(1.0)
        assert radar["warmup"]["z_count"] == 38
        assert radar["warmup"]["posterior_obs"] == 0
        assert len(radar["theoretical_ladder"]) == 3
        assert btc["p_lcb"] == 0.0

        spike_events = [
            e
            for e in snap["events"]
            if e["event_kind"] == "REF_SNAPSHOT"
            and e["payload"].get("kind") == "live_wick_spike"
        ]
        assert len(spike_events) == 1
    finally:
        rt.close()


def test_strategy_bot_loop_start_backfills_closed_dataframe(tmp_path: Path) -> None:
    cfg = _base_config(dry_run=False, policy="observe_only", tmp_path=tmp_path)
    strat = WickCatchStrategy(cfg)
    now = datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC)
    rows = []
    for i in range(50):
        dt = now - timedelta(minutes=51 - i)
        rows.append(
            {
                "date": dt,
                "open": 100.0 + (i % 3) * 0.2,
                "high": 100.5,
                "low": 99.6 - (i % 4) * 0.05,
                "close": 100.1 + (i % 2) * 0.15,
                "volume": 10.0,
            }
        )
    df = pd.DataFrame(rows)
    dp = MagicMock()
    dp.get_approval_manager.return_value = None
    dp.get_pair_dataframe.return_value = df
    strat.dp = dp
    strat.wallets = MagicMock()
    strat.wallets.get_total_stake_amount.return_value = 0.0

    strat.bot_start()
    try:
        assert strat.runtime is not None
        from unittest.mock import patch

        with patch("freqtrade.wickcatch.adapter_strategy.Trade.get_open_trades", return_value=[]):
            strat.bot_loop_start(now)
            first_count = len(strat.runtime.state.z_fifo)
            strat.bot_loop_start(now + timedelta(seconds=1))
            second_count = len(strat.runtime.state.z_fifo)
        assert first_count >= 30
        assert second_count == first_count
        snap = strat.runtime.telemetry.snapshot()
        btc = next(s for s in snap["symbols"] if s["symbol"] == "BTC/USDT")
        assert len(btc["wick_radar"]["theoretical_ladder"]) == 3
    finally:
        if strat.runtime is not None:
            strat.runtime.close()
