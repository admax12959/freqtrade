"""Property-based & integration tests for Phase 2 shadow settlement and dual-venue 1m history."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from freqtrade.rpc.api_server import api_wick
from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime
from freqtrade.wickcatch.core.engine import EngineConfig, ExecutionPolicy, initial_state
from freqtrade.wickcatch.core.replay import read_ledger, replay
from freqtrade.wickcatch.history_analyst import Bar1m, coerce_bars
from freqtrade.wickcatch.history_store import (
    VENUE_BINANCE,
    VENUE_OKX,
    BackfillState,
    DualVenueBackfillManager,
    DualVenueHistoryStore,
)
from freqtrade.wickcatch.shadow_settler import (
    GraduationStage,
    ObserveShadowSettler,
    compute_graduation_stage,
)


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    horizon_bars=st.integers(min_value=3, max_value=12),
    rebound_frac=st.floats(min_value=0.88, max_value=0.99, allow_nan=False, allow_infinity=False),
)
def test_pbt_shadow_settler_causal_graduation_and_replay(
    tmp_path: Path,
    horizon_bars: int,
    rebound_frac: float,
) -> None:
    """Invariant: observe-only shadow fills settle causally, update posteriors, and replay exact."""
    db_path = tmp_path / f"shadow_{uuid4().hex[:10]}.sqlite"
    cfg: dict[str, Any] = {
        "dry_run": False,
        "user_data_dir": str(tmp_path),
        "exchange": {"pair_whitelist": ["BTC/USDT"]},
        "wick_catch": {
            "execution_policy": "observe_only",
            "observe_equity": 10_000.0,
            "shadow_horizon_bars": horizon_bars,
        },
    }
    rt = WickCatchRuntime(
        config=cfg,
        ledger_path=db_path,
        start_feeds=False,
    )
    try:
        base_ts = 1_700_000_000_000
        price = 100_000.0
        # 1. Warm up z_sorted with 45 calm bars
        for i in range(45):
            ts = base_ts + i * 60_000
            op = price
            cl = price * (1.0005 if i % 2 == 0 else 0.9995)
            lo = min(op, cl) * 0.9992
            hi = max(op, cl) * 1.0004
            b = Bar1m(ts, op, hi, lo, cl, 10.0)
            rt.ingest_closed_bar("BTC/USDT", (op - lo) / op, (cl - op) / op, ts, bar=b)
            price = cl

        # 2. Inject a sharp rebound wick that pierces theoretical ladder rungs
        t_wick = base_ts + 45 * 60_000
        op = price
        lo = op * 0.975  # -2.5% wick pierces tier 0/1
        cl = op * 0.995
        wick_bar = Bar1m(t_wick, op, op * 1.001, lo, cl, 120.0)
        rt.ingest_closed_bar("BTC/USDT", (op - lo) / op, (cl - op) / op, t_wick, bar=wick_bar)
        assert rt.shadow_settler.snapshot_summary(rt.state, rt.cfg)["fills_total"] >= 1
        assert rt.shadow_settler.snapshot_summary(rt.state, rt.cfg)["settled_total"] == 0

        # 3. Feed horizon_bars - 1 subsequent bars: must NOT settle prematurely (strict causality)
        for k in range(1, horizon_bars):
            ts = t_wick + k * 60_000
            mid = lo + rebound_frac * (op - lo)
            b = Bar1m(ts, mid, mid * 1.001, mid * 0.999, mid, 20.0)
            rt.ingest_closed_bar("BTC/USDT", (b.open - b.low) / b.open, 0.0, ts, bar=b)
        assert rt.shadow_settler.snapshot_summary(rt.state, rt.cfg)["settled_total"] == 0

        # 4. Feed final horizon bar -> must settle rebound lot(s) and emit LABEL event
        ts_end = t_wick + horizon_bars * 60_000
        end_px = lo + rebound_frac * (op - lo)
        end_bar = Bar1m(ts_end, end_px, end_px * 1.002, end_px * 0.999, end_px, 25.0)
        rt.ingest_closed_bar(
            "BTC/USDT",
            (end_bar.open - end_bar.low) / end_bar.open,
            0.0,
            ts_end,
            bar=end_bar,
        )

        summary = rt.shadow_settler.snapshot_summary(rt.state, rt.cfg)
        assert summary["settled_total"] >= 1
        assert summary["settled_rebound"] >= 1
        assert summary["active_count"] == 0

        # 5. Inject an adverse non-recovering wick so loss_adverse is also populated
        t_adv = ts_end + 60_000
        op2 = end_px
        lo2 = op2 * 0.970
        cl2 = op2 * 0.972
        rt.ingest_closed_bar(
            "BTC/USDT",
            (op2 - lo2) / op2,
            (cl2 - op2) / op2,
            t_adv,
            bar=Bar1m(t_adv, op2, op2, lo2, cl2, 150.0),
        )
        for k in range(1, horizon_bars + 1):
            ts = t_adv + k * 60_000
            px = cl2 * (1.0 - 0.002 * k)
            b = Bar1m(ts, px, px * 1.0005, px * 0.998, px * 0.999, 30.0)
            rt.ingest_closed_bar("BTC/USDT", (b.open - b.low) / b.open, -0.001, ts, bar=b)

        summary2 = rt.shadow_settler.snapshot_summary(rt.state, rt.cfg)
        assert summary2["settled_adverse"] >= 1
        # Posterior stats updated on at least one tier
        assert any(t.mu_count > 0 and t.loss_count > 0 for t in rt.state.tiers)

        rt.tick(
            equity=10_000.0,
            observations={},
            ref_prices={"BTC/USDT": cl2 * 0.98},
            dp_candle_age_ms=100.0,
            now_ms=t_adv + (horizon_bars + 1) * 60_000,
        )
    finally:
        rt.close()

    # 6. Verify bit-exact replay over BAR_CLOSED + LABEL + DECISION
    init_state, init_cfg, recs = read_ledger(db_path)
    rep = replay(recs, init_state, init_cfg)
    assert rep.ok
    assert rep.decisions >= 1
    assert rep.matched == rep.decisions


def test_shadow_settler_disabled_under_approval_required() -> None:
    """Invariant: ObserveShadowSettler never fires virtual fills outside OBSERVE_ONLY."""
    settler = ObserveShadowSettler(execution_policy=ExecutionPolicy.APPROVAL_REQUIRED)
    assert settler.enabled is False
    cfg = EngineConfig()
    st0 = initial_state("r1", cfg)
    res = settler.on_closed_bar(
        symbol="BTC/USDT",
        bar=Bar1m(1_700_000_000_000, 100.0, 100.0, 90.0, 98.0, 5.0),
        pre_state=st0,
        cfg=cfg,
    )
    assert res == []
    stage, tiers = compute_graduation_stage(st0, cfg)
    assert stage is GraduationStage.WARMING_Z
    assert tiers == []


@settings(
    max_examples=40,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    offsets_min=st.lists(st.integers(min_value=0, max_value=200), min_size=5, max_size=40),
    window_start=st.integers(min_value=0, max_value=120),
    window_len=st.integers(min_value=1, max_value=100),
)
def test_pbt_dual_venue_history_store_idempotent_upsert_and_range(
    tmp_path: Path,
    offsets_min: list[int],
    window_start: int,
    window_len: int,
) -> None:
    """Invariant: idempotent upserts deduplicate by (venue, symbol, ts_ms) and sort range reads."""
    db_path = tmp_path / f"hist_{uuid4().hex[:10]}.sqlite"
    store = DualVenueHistoryStore(db_path)
    try:
        base_ms = 1_700_000_000_000
        bars = [
            Bar1m(base_ms + m * 60_000, 100.0 + m, 101.0 + m, 99.0 + m, 100.5 + m, 12.0)
            for m in offsets_min
        ]
        # Bug-regression PBT invariant: coerce_bars must preserve Bar1m instances idempotently.
        assert [b.ts_ms for b in coerce_bars(bars)] == sorted({b.ts_ms for b in bars})
        # Upsert twice in reversed order to prove idempotency
        store.upsert_bars(VENUE_BINANCE, "BTC/USDT", bars)
        store.upsert_bars(VENUE_BINANCE, "BTC/USDT", list(reversed(bars)))
        store.upsert_bars(VENUE_OKX, "BTC/USDT", bars[: max(1, len(bars) // 2)])

        unique_ts = sorted({b.ts_ms for b in bars})
        s_ms = base_ms + window_start * 60_000
        e_ms = s_ms + window_len * 60_000
        loaded = store.load_bars(VENUE_BINANCE, "BTC/USDT", since_ms=s_ms, until_ms=e_ms)
        loaded_ts = [b.ts_ms for b in loaded]
        expected_ts = [t for t in unique_ts if s_ms <= t <= e_ms]
        assert loaded_ts == expected_ts

        cov = store.coverage_summary(["BTC/USDT"])
        assert cov["symbols"]["BTC/USDT"]["binance_bars"] == len(unique_ts)
        assert cov["total_binance_bars"] == len(unique_ts)
    finally:
        store.close()


def test_history_store_multi_week_scan_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Persisted multi-day Binance + OKX 1m bars flow into _scan_history_for_request with cache."""
    monkeypatch.setattr(api_wick, "_fetch_okx_ref_bars_cached", lambda *a, **kw: ({}, 0))
    hist_path = tmp_path / "wick_history_1m.sqlite"
    store = DualVenueHistoryStore(hist_path)
    now_ms = (int(time.time() * 1000) // 60_000) * 60_000
    # Seed 48 hours ago -> 40 hours ago (outside 24h window, inside 72h window)
    start_ms = now_ms - 48 * 3_600_000
    b_bars: list[Bar1m] = []
    o_bars: list[Bar1m] = []
    px = 90_000.0
    for i in range(180):
        ts = start_ms + i * 60_000
        op = px
        if i == 80:
            lo = op * 0.975  # sharp cross-venue panic wick
            cl = op * 0.994
        else:
            lo = op * 0.9992
            cl = op * (1.0004 if i % 2 == 0 else 0.9996)
        hi = max(op, cl) * 1.0004
        b_bars.append(Bar1m(ts, op, hi, lo, cl, 25.0))
        o_bars.append(Bar1m(ts, op, hi, lo * 1.001, cl, 20.0))
        px = cl
    store.upsert_bars(VENUE_BINANCE, "BTC/USDT", b_bars)
    store.upsert_bars(VENUE_OKX, "BTC/USDT", o_bars)
    store.close()

    cfg: dict[str, Any] = {
        "user_data_dir": str(tmp_path),
        "exchange": {"pair_whitelist": ["BTC/USDT"]},
    }
    res1 = api_wick._scan_history_for_request(
        config=cfg,
        rpc=None,
        symbols=["BTC/USDT"],
        hours=72,
        min_z=2.0,
        min_dd=0.005,
        limit=50,
        include_okx=True,
    )
    assert res1["cache_hit"] is False
    assert res1["hours"] == 72
    assert res1["okx_aligned"] is True
    assert res1["bars_per_symbol"]["BTC/USDT"] == 180
    assert res1["summary"]["total_wicks"] >= 1
    assert res1["coverage"]["symbols"]["BTC/USDT"]["binance_bars"] == 180
    assert res1["coverage"]["symbols"]["BTC/USDT"]["okx_bars"] == 180

    res2 = api_wick._scan_history_for_request(
        config=cfg,
        rpc=None,
        symbols=["BTC/USDT"],
        hours=72,
        min_z=2.0,
        min_dd=0.005,
        limit=50,
        include_okx=True,
    )
    assert res2["cache_hit"] is True

    # Backfill manager exposes explicit closed BackfillState
    s2 = DualVenueHistoryStore(hist_path)
    try:
        mgr = DualVenueBackfillManager(s2)
        assert mgr.status().state is BackfillState.IDLE
        started, st_empty = mgr.start([], days=7)
        assert started is False
        assert st_empty.state is BackfillState.IDLE
    finally:
        s2.close()
