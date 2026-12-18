"""Hypothesis property-based regression tests for Issue #27 residual fixes & perf/stability."""

from __future__ import annotations

import logging

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from freqtrade.enums import CandleType
from freqtrade.llm.attribution import ForwardReturnMaterializer
from freqtrade.rpc.api_server import api_wick
from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime
from freqtrade.wickcatch.core.engine import Admission, EngineConfig
from freqtrade.wickcatch.core.replay import read_ledger, replay
from freqtrade.wickcatch.feeds import ReadOnlyFeedHub


class _DummyStore:
    pass


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    base=st.sampled_from(["BTC", "ETH", "BNB", "SOL", "DOGE", "AVAX"]),
    quote=st.sampled_from(["USDT", "USDC", "BUSD"]),
    is_futures=st.booleans(),
    trading_mode=st.sampled_from(["spot", "futures"]),
)
def test_pbt_outcome_evaluator_candle_type_matches_pair_shape(
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
    base: str,
    quote: str,
    is_futures: bool,
    trading_mode: str,
) -> None:
    """Futures pairs (':') must never query CandleType.SPOT or spam missing-history warnings."""
    pair = f"{base}/{quote}:{quote}" if is_futures else f"{base}/{quote}"
    datadir = tmp_path_factory.mktemp("ohlcv")
    ev = ForwardReturnMaterializer(
        _DummyStore(),  # type: ignore[arg-type]
        {"trading_mode": trading_mode, "datadir": str(datadir), "dataformat_ohlcv": "feather"},
        dataprovider=None,
    )
    resolved = ev._candle_type_for_pair(pair)
    if is_futures:
        assert resolved is CandleType.FUTURES
    else:
        assert resolved is CandleType.SPOT

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        df = ev._load_ohlcv(pair, "5m")
    assert df.empty
    assert not any("No history for" in rec.getMessage() for rec in caplog.records)


@settings(max_examples=20, deadline=None)
@given(
    n_idle_ticks=st.integers(min_value=5, max_value=45),
    price_jitter_bps=st.lists(
        st.floats(min_value=-20.0, max_value=20.0, allow_nan=False, allow_infinity=False),
        min_size=5,
        max_size=45,
    ),
)
def test_pbt_decision_dedup_prevents_event_flood_and_preserves_replay(
    tmp_path_factory: pytest.TempPathFactory,
    n_idle_ticks: int,
    price_jitter_bps: list[float],
) -> None:
    """Consecutive idle 1Hz ticks must not flood DECISION rows, yet replay stays bit-exact."""
    tmp = tmp_path_factory.mktemp("dedup")
    cfg = {
        "dry_run": False,
        "trading_mode": "spot",
        "cancel_open_orders_on_exit": False,
        "manual_approval_required": True,
        "exchange": {"name": "binance", "pair_whitelist": ["BTC/USDT"]},
        "wick_catch": {
            "execution_policy": "observe_only",
            "observe_equity": 10000.0,
            "enable_ro_feeds": False,
        },
        "user_data_dir": str(tmp),
    }
    rt = WickCatchRuntime(
        config=cfg,
        engine_cfg=EngineConfig(),
        ledger_path=tmp / "ledger.sqlite",
        start_feeds=False,
    )
    try:
        base_ts = 1_700_000_000_000
        rt.feeds.update(
            venue="own",
            symbol="BTC/USDT",
            price=60_000.0,
            high=60_010.0,
            low=59_990.0,
            mono_s=100.0,
            ts_ms=base_ts,
            candle_open=60_000.0,
            candle_ts_ms=base_ts,
        )
        count = min(n_idle_ticks, len(price_jitter_bps))
        for i in range(count):
            px = 60_000.0 * (1.0 + price_jitter_bps[i] / 10_000.0)
            rt.feeds.update(
                venue="own",
                symbol="BTC/USDT",
                price=px,
                high=max(px, 60_010.0),
                low=min(px, 59_990.0),
                mono_s=100.0 + i,
                ts_ms=base_ts + i * 1000,
                candle_open=60_000.0,
                candle_ts_ms=base_ts,
            )
            rt.tick(
                equity=0.0,
                observations={},
                ref_prices={"BTC/USDT": px},
                dp_candle_age_ms=500.0,
                now_ms=base_ts + i * 1000,
                now_mono=100.0 + i,
            )
        # Trigger one state-mutating closed bar and one more tick; must record a new DECISION.
        rt.feeds.update(
            venue="own",
            symbol="BTC/USDT",
            price=59_900.0,
            high=60_010.0,
            low=59_900.0,
            mono_s=161.0,
            ts_ms=base_ts + 61_000,
            candle_open=60_000.0,
            candle_ts_ms=base_ts + 60_000,
        )
        rt.ingest_closed_bar("BTC/USDT", 0.002, -0.001, base_ts + 60_000)
        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 59_900.0},
            dp_candle_age_ms=500.0,
            now_ms=base_ts + 61_000,
            now_mono=161.0,
        )
        # Admission flip must also immediately emit a DECISION.
        rt.set_admission("BTC/USDT", Admission.DRAINING, changed_by="test")
        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 59_900.0},
            dp_candle_age_ms=500.0,
            now_ms=base_ts + 62_000,
            now_mono=162.0,
        )
        # Going stale (>10s since last feed update) MUST also immediately emit a DECISION.
        rt.tick(
            equity=0.0,
            observations={},
            ref_prices={"BTC/USDT": 59_900.0},
            dp_candle_age_ms=500.0,
            now_ms=base_ts + 75_000,
            now_mono=175.0,
        )
        rt.ledger.flush()

        snap = rt.telemetry.snapshot()
        dec_events = [e for e in snap["events"] if e["event_kind"] == "DECISION"]
        # 1 initial + 1 post-bar + 1 post-admission + 1 stale transition = 4 (never count + 3).
        assert len(dec_events) == 4

        # Bit-exact replay invariant MUST still hold over the deduplicated ledger.
        init_state, init_cfg, recs = read_ledger(tmp / "ledger.sqlite")
        rep = replay(recs, init_state, init_cfg)
        assert rep.ok
        assert rep.decisions == 4
        assert rep.matched == 4
    finally:
        rt.close()


@settings(max_examples=40, deadline=None)
@given(
    ref_prices=st.lists(
        st.floats(min_value=10.0, max_value=100_000.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=15,
    ),
    move_bps=st.floats(min_value=3.0, max_value=500.0, allow_nan=False, allow_infinity=False),
)
def test_pbt_feed_hub_isolates_venue_proxies_and_preserves_spike_pushes(
    ref_prices: list[float],
    move_bps: float,
) -> None:
    """Bug-to-PBT: Ref ticks never clone own proxy; >=2bps own moves push immediately."""
    pushes: list[tuple[str, float, int]] = []
    hub = ReadOnlyFeedHub(
        symbols=("BTC/USDT",),
        basket=("BTC/USDT", "ETH/USDT"),
        on_price=lambda s, p, t: pushes.append((s, p, t)),
        enabled=False,
    )
    snap0 = hub.update(venue="own", symbol="BTC/USDT", price=50_000.0, mono_s=10.0, ts_ms=10_000)
    assert len(pushes) == 1

    # Ref ticks must NOT replace snap0.own proxy object.
    for idx, rpx in enumerate(ref_prices):
        snap_r = hub.update(
            venue="ref",
            symbol="ETH/USDT",
            price=rpx,
            mono_s=10.0 + idx * 0.01,
            ts_ms=10_000 + idx * 10,
        )
        assert snap_r.own is snap0.own

    # Tiny <2bps own jitter within 200ms is throttled without losing VenueTick accuracy.
    snap_tiny = hub.update(
        venue="own", symbol="BTC/USDT", price=50_000.5, mono_s=10.05, ts_ms=10_050
    )
    assert snap_tiny.own["BTC/USDT"].price == 50_000.5
    assert len(pushes) == 1

    # A >=2bps move pushes immediately even inside 200ms.
    spike_px = 50_000.0 * (1.0 - move_bps / 10_000.0)
    hub.update(venue="own", symbol="BTC/USDT", price=spike_px, mono_s=10.08, ts_ms=10_080)
    assert len(pushes) == 2
    assert pushes[-1][1] == spike_px


@settings(max_examples=25, deadline=None)
@given(
    n_initial=st.integers(min_value=30, max_value=120),
    n_extra=st.integers(min_value=1, max_value=40),
)
def test_pbt_incremental_bars_and_history_scan_cache_coherence(
    tmp_path_factory: pytest.TempPathFactory,
    n_initial: int,
    n_extra: int,
) -> None:
    """Incremental append matches full buffer; scan cache hits then invalidates on new bar."""
    tmp = tmp_path_factory.mktemp("hist_cache")
    cfg = {
        "dry_run": True,
        "trading_mode": "spot",
        "cancel_open_orders_on_exit": False,
        "manual_approval_required": True,
        "exchange": {"name": "binance", "pair_whitelist": ["BTC/USDT"]},
        "wick_catch": {"execution_policy": "observe_only", "enable_ro_feeds": False},
        "user_data_dir": str(tmp),
    }
    rt = WickCatchRuntime(
        config=cfg,
        engine_cfg=EngineConfig(),
        ledger_path=tmp / "ledger.sqlite",
        start_feeds=False,
    )
    try:
        base_ts = 1_700_000_000_000
        all_bars = [
            {
                "ts_ms": base_ts + i * 60_000,
                "open": 50_000.0,
                "high": 50_050.0,
                "low": 49_700.0 if i == 25 else 49_980.0,
                "close": 50_000.0,
                "volume": 10.0,
            }
            for i in range(n_initial + n_extra)
        ]
        rt.update_recent_bars("BTC/USDT", all_bars[:n_initial])
        rt.append_recent_bars("BTC/USDT", all_bars[n_initial - 2 :])  # overlapping timestamps ok

        got = rt.get_recent_bars()["BTC/USDT"]
        assert len(got) == len(all_bars)
        assert [b["ts_ms"] for b in got] == [b["ts_ms"] for b in all_bars]

        class _FakeRPC:
            _freqtrade = type("_FT", (), {"wick_runtime": rt})()

        r1 = api_wick._scan_history_for_request(
            config=cfg,
            rpc=_FakeRPC(),  # type: ignore[arg-type]
            symbols=["BTC/USDT"],
            min_z=1.5,
            min_dd=0.001,
            limit=50,
            include_okx=False,
        )
        r2 = api_wick._scan_history_for_request(
            config=cfg,
            rpc=_FakeRPC(),  # type: ignore[arg-type]
            symbols=["BTC/USDT"],
            min_z=1.5,
            min_dd=0.001,
            limit=50,
            include_okx=False,
        )
        assert r1["cache_hit"] is False
        assert r2["cache_hit"] is True
        assert r1["summary"] == r2["summary"]

        # Appending a new bar MUST invalidate the cache immediately.
        rt.append_recent_bars(
            "BTC/USDT",
            [
                {
                    "ts_ms": base_ts + (n_initial + n_extra) * 60_000,
                    "open": 50_000.0,
                    "high": 50_050.0,
                    "low": 49_990.0,
                    "close": 50_000.0,
                    "volume": 10.0,
                }
            ],
        )
        r3 = api_wick._scan_history_for_request(
            config=cfg,
            rpc=_FakeRPC(),  # type: ignore[arg-type]
            symbols=["BTC/USDT"],
            min_z=1.5,
            min_dd=0.001,
            limit=50,
            include_okx=False,
        )
        assert r3["cache_hit"] is False
    finally:
        rt.close()
