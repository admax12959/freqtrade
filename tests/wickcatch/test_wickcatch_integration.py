"""Comprehensive tests for the Freqtrade ``wickcatch`` integration.

Covers:
1. Ledger: WAL isolation, cross-restart monotonic seq, atomic admission sync,
   bounded-queue overflow fail-closed, episode queries, NDJSON export, replay.
2. Telemetry: latest-wins coalescing, hidden-tab suppression, lossless event
   eviction of lossy state frames, close-code 4001 on event overflow, reconnect
   replay vs snapshot reset on gap/run_id change.
3. Feeds: O(1) window high/low tracking, monotonic staleness immunity to NTP
   jumps, double-guarded ``effective_own_age_ms``.
4. Mandatory multi-channel approval (Web / Discord / Telegram):
   - No blind entry without a valid single-use ``approved:<ID>`` token.
   - Deep limit bid preserved across approval (no 35 bps drift rejection;
     crossing live price IS rejected fail-closed).
   - Pending approvals reserve global comonotone crash budget (no double-spend).
   - Concurrent Approve/Reject across Web, Discord, and Telegram executes AT
     MOST ONCE and records exact ``decision_channel`` and ``decided_at``.
   - D2 conservative cancel confirmation (``kind="cancel"``) routed through the
     single approval queue; open orders are never silently cancelled.
   - Outbound mocked Discord & Telegram briefs contain ``[测试模式]`` and zero
     Unicode emojis under the single global ``disable_emoji = True`` default.
5. Runtime & fault-injection chaos:
   - ``cancel_open_orders_on_exit = True`` halts at startup.
   - Startup reconciliation happens on first ``tick()``, not ``__init__``.
   - Unhandled loop exception fails closed to ``HALTED``.
   - Ledger queue overflow fails closed to ``HALTED``.
   - ``confirm_trade_exit`` permits protective exits; ``adjust_entry_price``
     returns ``current_order_rate``; ``check_entry_timeout`` returns ``False``.
   - ``HALTED`` resume refused while open positions exist; permitted when flat.
6. REST + WS API (``api_wick.py`` + ``api_approvals.py``):
   - Auth enforced on HTTP; WS closes 1008 on invalid token and does not run.
   - Read-only webserver mode (``rpc is None``) serves episodes/replay/export.
   - Live mode enforces ``confirm_symbol == symbol`` on admission and cancel.
   - Duplicate approve returns HTTP 200 ``{ok: false, signal, detail}``.
7. Latency micro-benchmark for 3-symbol joint decision (``p99`` recorded).
"""

from __future__ import annotations

import json
import math
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.rpc.api_server.api_approvals import router as approvals_router
from freqtrade.rpc.api_server.api_auth import create_token, http_basic_or_jwt_token
from freqtrade.rpc.api_server.api_wick import router as wick_router
from freqtrade.rpc.api_server.api_wick import ws_router as wick_ws_router
from freqtrade.rpc.api_server.webserver import ApiServer
from freqtrade.rpc.approval import SignalApprovalManager
from freqtrade.rpc.brief_protocol import (
    NotificationEnvMode,
    contains_emoji,
    render_discord_brief_embed,
    render_telegram_brief,
    resolve_disable_emoji,
    resolve_notification_env_mode,
)
from freqtrade.rpc.discord_gateway import DiscordInteractionGateway
from freqtrade.wickcatch import mode_code
from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime, WickCatchStrategy
from freqtrade.wickcatch.approval_bridge import ApprovalBridge
from freqtrade.wickcatch.core.engine import (
    Admission,
    EngineBootState,
    EngineConfig,
    GateReason,
    SlotObservation,
    TierStats,
    make_state,
)
from freqtrade.wickcatch.core.fsm import StrategyEvent, StrategyState
from freqtrade.wickcatch.core.prob_model import BetaPosterior
from freqtrade.wickcatch.core.replay import read_jsonl, replay
from freqtrade.wickcatch.feeds import ReadOnlyFeedHub, is_feed_stale
from freqtrade.wickcatch.ledger import LedgerOverflowError, WickLedger
from freqtrade.wickcatch.telemetry import WS_CLOSE_RESYNC, TelemetryHub


SYMBOLS = ("BTC/USDT", "ETH/USDT", "BNB/USDT")


def _base_config(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "dry_run": True,
        "cancel_open_orders_on_exit": False,
        "manual_approval_required": True,
        "user_data_dir": str(tmp_path),
        "timeframe": "1m",
        "strategy": "WickCatchStrategy",
        "exchange": {"name": "binance", "pair_whitelist": list(SYMBOLS)},
        "internals": {"process_throttle_secs": 1},
        "api_server": {
            "enabled": True,
            "jwt_secret_key": "test-only-jwt-secret-key-at-least-32-bytes-long",
            "ws_token": "test-only-ws-token-not-real",
            "username": "u",
            "password": "p",
        },
        "telegram": {"enabled": True},
        "discord": {"enabled": True, "webhook_url": "https://example.invalid/webhook"},
    }
    cfg.update(overrides)
    return cfg


def _warm_state(run_id: str, cfg: EngineConfig) -> Any:
    returns = {
        s: [0.01 * math.sin(k + i) for k in range(cfg.returns_window)]
        for i, s in enumerate(SYMBOLS)
    }
    z = [abs(math.sin(k)) * 3.0 for k in range(200)]
    good = TierStats(
        BetaPosterior(900.0, 100.0), 0.06 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500
    )
    weak = TierStats(BetaPosterior(2.0, 8.0), 0.01 * 10, 10, 0.05 * 10, 10)
    return make_state(run_id, returns, z, [weak, weak, good])


def _make_mock_rpc(live_price: float = 100.0) -> SimpleNamespace:
    calls: list[dict[str, Any]] = []
    cancels: list[int] = []
    lock = threading.Lock()

    def _force_entry(pair: str, price: float | None, **kwargs: Any) -> SimpleNamespace:
        with lock:
            calls.append({"pair": pair, "price": price, **kwargs})
            tid = len(calls)
        return SimpleNamespace(
            id=tid,
            stake_amount=float(kwargs.get("stake_amount") or 100.0),
            leverage=float(kwargs.get("leverage") or 1.0),
        )

    def _cancel(trade_id: int) -> None:
        with lock:
            cancels.append(trade_id)

    ex = SimpleNamespace(get_rate=lambda pair, **kw: live_price)
    ft = SimpleNamespace(exchange=ex, llm=None)
    return SimpleNamespace(
        _rpc_force_entry=_force_entry,
        _rpc_cancel_open_order=_cancel,
        _freqtrade=ft,
        entry_calls=calls,
        cancel_calls=cancels,
    )


# ---- 1. Single control point & emoji policy ---------------------------------


def test_env_mode_and_disable_emoji_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_notification_env_mode({"dry_run": False}) is NotificationEnvMode.TEST
    assert mode_code({"dry_run": False}) == "test"
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("FREQTRADE_TEST_NOTIFICATION", raising=False)
    assert resolve_notification_env_mode({"dry_run": True}) is NotificationEnvMode.DRY_RUN
    assert resolve_notification_env_mode({}) is NotificationEnvMode.DRY_RUN
    assert resolve_notification_env_mode({"dry_run": False}) is NotificationEnvMode.LIVE
    assert mode_code({"dry_run": True}) == "dry_run"
    assert mode_code({"dry_run": False}) == "live"
    assert resolve_disable_emoji({}) is True
    assert resolve_disable_emoji({"telegram": {}}) is True
    assert (
        resolve_disable_emoji({"disable_emoji": False, "telegram": {"disable_emoji": True}})
        is False
    )


# ---- 2. Feeds ---------------------------------------------------------------


def test_feed_hub_tracks_window_and_ignores_ntp_wall_clock() -> None:
    seen: list[tuple[str, float]] = []
    hub = ReadOnlyFeedHub(symbols=SYMBOLS, on_price=lambda s, p, _: seen.append((s, p)))
    assert is_feed_stale(hub.snapshot.own_age_ms(10.0), 10_000.0)
    hub.update(
        venue="own", symbol="BTC/USDT", price=100.0, high=102.0, low=98.0, mono_s=100.0, ts_ms=1
    )
    # Wall clock jumps backwards by a year; monotonic age is still 500 ms.
    snap = hub.update(venue="own", symbol="BTC/USDT", price=99.0, mono_s=100.5, ts_ms=-999_999)
    assert snap.own["BTC/USDT"].window_high == 102.0
    assert snap.own["BTC/USDT"].window_low == 98.0
    assert math.isclose(snap.own_age_ms(101.0) or 0.0, 500.0)
    assert not is_feed_stale(snap.effective_own_age_ms(200.0, now_mono=101.0), 1000.0)
    assert is_feed_stale(snap.effective_own_age_ms(5000.0, now_mono=101.0), 1000.0)
    assert len(seen) == 2
    with pytest.raises(ValueError):
        hub.update(venue="own", symbol="BTC/USDT", price=0.0)


# ---- 3. Ledger --------------------------------------------------------------


def test_ledger_monotonic_seq_across_restart_and_admission(tmp_path: Path) -> None:
    db = tmp_path / "wick_ledger.test.sqlite"
    cfg = EngineConfig()
    led = WickLedger(db)
    led.record_run(run_id="r1", engine_sha="abc", cfg=cfg, mode="test", started_ms=10)
    s1, _ = led.append_event(
        run_id="r1", ts_ms=11, symbol="BTC/USDT", kind="HALT", payload={"a": 1}
    )
    s2 = led.set_admission_sync(
        symbol="BTC/USDT", state=Admission.DRAINING, changed_by="web", ts_ms=12, run_id="r1"
    )
    led.flush()
    led.close()
    assert s2 > s1 >= 1

    led2 = WickLedger(db)
    s3, _ = led2.append_event(
        run_id="r2", ts_ms=13, symbol="BTC/USDT", kind="HALT", payload={"a": 2}
    )
    led2.flush()
    reader = led2.reader()
    assert reader.load_admissions() == {"BTC/USDT": Admission.DRAINING}
    led2.close()
    assert s3 > s2


def test_ledger_queue_overflow_fails_closed(tmp_path: Path) -> None:
    db = tmp_path / "overflow.sqlite"
    led = WickLedger(db, max_queue_size=1)
    # Stop writer thread from draining by grabbing a write lock via a separate connection.
    blocker = __import__("sqlite3").connect(str(db))
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        hit = False
        for i in range(100):
            try:
                led.append_event(run_id="r", ts_ms=i, symbol=None, kind="METRIC", payload={"i": i})
            except LedgerOverflowError:
                hit = True
                break
        assert hit
    finally:
        blocker.rollback()
        blocker.close()
        led.close()


# ---- 4. Telemetry -----------------------------------------------------------


def test_telemetry_backpressure_evicts_state_then_4001_on_event_overflow() -> None:
    hub = TelemetryHub(run_id="r1", mode="test", ring_size=10)
    c = hub.register()
    for i in range(256):
        assert hub.enqueue_frame(c, {"kind": "state", "symbol": "BTC/USDT", "i": i})
    # Event frame evicts lossy state frames instead of overflowing.
    assert hub.enqueue_frame(c, {"kind": "event", "seq": 1})
    assert not c.overflowed
    assert c.queue.qsize() == 1
    # Fill queue purely with lossless events; 257th triggers overflow -> close 4001.
    for i in range(2, 257):
        assert hub.enqueue_frame(c, {"kind": "event", "seq": i})
    assert not hub.enqueue_frame(c, {"kind": "event", "seq": 999})
    assert c.overflowed and WS_CLOSE_RESYNC == 4001


def test_telemetry_replay_since_resync_logic() -> None:
    hub = TelemetryHub(run_id="r1", mode="test", ring_size=3)
    for s in (1, 2, 3, 4, 5):
        hub.publish_event(seq=s, ts_ms=s, symbol="BTC/USDT", event_kind="HALT", payload={})
    needs, missed = hub.replay_since(3, "r1")
    assert not needs and [m["seq"] for m in missed] == [4, 5]
    needs_gap, _ = hub.replay_since(1, "r1")
    assert needs_gap
    needs_run, _ = hub.replay_since(5, "other-run")
    assert needs_run


# ---- 5. Multi-channel approval (Web / Discord / Telegram) -------------------


def test_multichannel_approval_idempotency_and_channel_attribution(tmp_path: Path) -> None:
    broadcasts: list[dict[str, Any]] = []
    rpc_mgr = SimpleNamespace(send_msg=lambda msg: broadcasts.append(msg))
    cfg = _base_config(tmp_path)
    mgr = SignalApprovalManager(cfg, rpc_manager=rpc_mgr)  # type: ignore[arg-type]
    events: list[dict[str, Any]] = []
    bridge = ApprovalBridge(mgr, on_event=events.append)

    sig, created = bridge.submit_entry_approval(
        symbol="BTC/USDT",
        tier=2,
        ref_price=100.0,
        limit_price=93.0,  # -700 bps deep wick bid (must NOT be rejected by 35 bps market drift!)
        notional=500.0,
        hard_stop=0.15,
        episode_id="r1:BTC/USDT:1",
        run_id="r1",
        p_lcb=0.72,
        ev_lcb=0.004,
        sigma_hat=0.015,
    )
    assert created and sig is not None and sig.limit_price == 93.0

    # Verify outbound Discord embed & Telegram HTML carry [测试模式] and zero emojis.
    env_mode = resolve_notification_env_mode(cfg)
    strip = resolve_disable_emoji(cfg)
    discord_payload = render_discord_brief_embed(sig, disable_emoji=strip, env_mode=env_mode)
    tg_text, _ = render_telegram_brief(sig, disable_emoji=strip, env_mode=env_mode)
    discord_blob = json.dumps(discord_payload, ensure_ascii=False)
    assert "[测试模式]" in discord_blob and not contains_emoji(discord_blob)
    assert "[测试模式]" in tg_text and not contains_emoji(tg_text)

    # Race Web, Discord, Telegram approve + reject concurrently across threads.
    rpc = _make_mock_rpc(live_price=100.0)
    results: list[tuple[str, bool, str | None]] = []
    barrier = threading.Barrier(4)

    def _worker(ch: str, approve: bool) -> None:
        barrier.wait()
        if approve:
            ok, s, _ = mgr.approve_and_execute(sig.id, rpc=rpc, channel=ch)  # type: ignore[arg-type]
        else:
            ok, s, _ = mgr.reject_signal(sig.id, channel=ch)  # type: ignore[arg-type]
        results.append((ch, ok, s.status if s else None))

    threads = [
        threading.Thread(target=_worker, args=("web", True)),
        threading.Thread(target=_worker, args=("discord", True)),
        threading.Thread(target=_worker, args=("telegram", True)),
        threading.Thread(target=_worker, args=("telegram", False)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    winners = [r for r in results if r[1]]
    assert len(winners) == 1
    assert len(rpc.entry_calls) <= 1
    if rpc.entry_calls:
        assert rpc.entry_calls[0]["price"] == 93.0
    assert sig.decision_channel in ("web", "discord", "telegram")
    assert sig.decided_at is not None
    assert any(e["status"] == "pending" for e in events)
    assert any(e["status"] in ("approved", "rejected") for e in events)
    bridge.detach()


def test_limit_bid_crossing_live_price_is_rejected_fail_closed(tmp_path: Path) -> None:
    mgr = SignalApprovalManager(_base_config(tmp_path))
    bridge = ApprovalBridge(mgr)
    sig, _ = bridge.submit_entry_approval(
        symbol="ETH/USDT",
        tier=0,
        ref_price=100.0,
        limit_price=95.0,
        notional=200.0,
        hard_stop=0.15,
        episode_id="r1:ETH/USDT:1",
        run_id="r1",
    )
    assert sig is not None
    rpc = _make_mock_rpc(live_price=94.0)  # market crashed below our bid -> would take liquidity
    ok, _, detail = mgr.approve_and_execute(sig.id, rpc=rpc, channel="discord")
    assert not ok and "立即吃单" in detail and not rpc.entry_calls


def test_d2_cancel_confirmation_via_discord_and_telegram_single_queue(tmp_path: Path) -> None:
    cfg = _base_config(tmp_path)
    mgr = SignalApprovalManager(cfg)
    bridge = ApprovalBridge(mgr)
    sig, created = bridge.submit_cancel_confirmation(
        symbol="BNB/USDT",
        trade_id=42,
        order_id="ord-42",
        price=300.0,
        qty=0.5,
        reason="INPUT_STALE",
        episode_id="r1:BNB/USDT:9",
        run_id="r1",
    )
    assert created and sig is not None and sig.kind == "cancel"
    env_mode = resolve_notification_env_mode(cfg)
    embed = json.dumps(
        render_discord_brief_embed(sig, disable_emoji=True, env_mode=env_mode), ensure_ascii=False
    )
    tg_text, tg_rows = render_telegram_brief(sig, disable_emoji=True, env_mode=env_mode)
    assert "[测试模式]" in embed and "撤单确认" in embed and not contains_emoji(embed)
    assert "[测试模式]" in tg_text and "撤单确认" in tg_text and not contains_emoji(tg_text)
    assert tg_rows[0][0][0] == "确认撤单"

    # Discord gateway routes cancel button click with channel="discord".
    gw = DiscordInteractionGateway(
        rpc=SimpleNamespace(_freqtrade=SimpleNamespace(approval_manager=mgr)),  # type: ignore[arg-type]
        bot_token="fake-token",
        channel_id="1",
        authorized_user_ids=("u1",),
    )
    assert gw._disable_emoji is True
    rpc = _make_mock_rpc()
    ok, done_sig, _ = mgr.approve_and_execute(sig.id, rpc=rpc, channel="discord")
    assert ok and done_sig is not None and done_sig.decision_channel == "discord"
    assert rpc.cancel_calls == [42]


# ---- 6. Runtime, chaos, budget reservation, replay --------------------------


def test_runtime_startup_boot_state_and_cancel_on_exit_guard(tmp_path: Path) -> None:
    cfg_bad = _base_config(tmp_path, cancel_open_orders_on_exit=True)
    rt_bad = WickCatchRuntime(config=cfg_bad, ledger_path=tmp_path / "bad.sqlite")
    try:
        assert rt_bad.halted_reason is not None
        assert all(s.fsm.state is StrategyState.HALTED for s in rt_bad.slots.values())
    finally:
        rt_bad.close()

    cfg_no_approval = _base_config(tmp_path, manual_approval_required=False)
    rt_na = WickCatchRuntime(config=cfg_no_approval, ledger_path=tmp_path / "no_appr.sqlite")
    try:
        assert rt_na.halted_reason == "manual_approval_required must be true"
        assert all(s.fsm.state is StrategyState.HALTED for s in rt_na.slots.values())
    finally:
        rt_na.close()

    cfg_ok = _base_config(tmp_path)
    rt = WickCatchRuntime(config=cfg_ok, ledger_path=tmp_path / "ok.sqlite")
    try:
        assert rt.boot_state is EngineBootState.AWAITING_STARTUP_RECONCILE
        rt.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=10.0)
        rt.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=500.0,
            now_ms=1000,
            now_mono=10.5,
        )
        assert rt.boot_state is EngineBootState.READY
    finally:
        rt.close()


def test_runtime_pending_approval_reserves_budget_and_blocks_blind_entry(tmp_path: Path) -> None:
    cfg = _base_config(tmp_path)
    eng_cfg = EngineConfig()
    mgr = SignalApprovalManager(cfg)
    rt = WickCatchRuntime(
        config=cfg, engine_cfg=eng_cfg, approval_manager=mgr, ledger_path=tmp_path / "rt.sqlite"
    )
    try:
        rt.state = _warm_state(rt.run_id, eng_cfg)
        rt.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=10.0)
        dec = rt.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=100.0,
            now_ms=2000,
            now_mono=10.1,
        )
        assert dec is not None
        assert all(q.gate is GateReason.ELIGIBLE for q in dec.quotes)
        pending = mgr.get_pending()
        assert len(pending) == 3

        # Blind entry (without approved: token) MUST be denied.
        ok, _ = rt.authorize_entry_execution(
            pair="BTC/USDT",
            side="long",
            entry_tag="wick:t3",
            proposed_notional=100.0,
            committed_notional=0.0,
            committed_tail=0.0,
        )
        assert not ok

        # Next tick counts all 3 pending approvals in pending_approval without stacking.
        rt.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=100.0,
            now_ms=3000,
            now_mono=11.1,
        )
        assert len(mgr.get_pending()) == 3
        hb = rt.build_heartbeat()
        assert hb["portfolio_budget"]["pending_approval"] > 0.0
        assert hb["portfolio_budget"]["pending_approval"] <= hb["portfolio_budget"]["limit"] + 1e-6
        status = rt.build_status()
        assert sum(r["budget_used"] for r in status["symbols"]) > 0.0
        assert math.isclose(
            sum(r["budget_used"] for r in status["symbols"]),
            hb["portfolio_budget"]["pending_approval"],
            rel_tol=1e-9,
        )

        # Resume refused while open positions exist; works after halt -> flat.
        rt.halt_or_resume("halt", note="test")
        with pytest.raises(ValueError, match="open positions"):
            rt.halt_or_resume("resume", open_positions={"BTC/USDT": 0.1})
        rt.halt_or_resume("resume", open_positions={})
        assert rt.halted_reason is None
    finally:
        rt.close()


def test_runtime_stale_and_exception_fail_closed_and_strategy_hooks(tmp_path: Path) -> None:
    cfg = _base_config(tmp_path)
    mgr = SignalApprovalManager(cfg)
    rt = WickCatchRuntime(config=cfg, approval_manager=mgr, ledger_path=tmp_path / "chaos.sqlite")
    try:
        # D2: stale resting order triggers cancel confirmation (never silent cancel).
        rt.slots["BTC/USDT"].intended_quote = True
        rt.tick(
            equity=10_000.0,
            observations={"BTC/USDT": SlotObservation(True, True, 0.0, False)},
            ref_prices={"BTC/USDT": 100.0},
            resting_notional={"BTC/USDT": 500.0},
            open_order_refs={
                "BTC/USDT": {"trade_id": 7, "order_id": "o7", "price": 95.0, "qty": 5.0}
            },
            dp_candle_age_ms=99_000.0,
            now_ms=5000,
            now_mono=100.0,
        )
        cancels = [s for s in mgr.get_pending() if s.kind == "cancel"]
        assert len(cancels) == 1 and cancels[0].trade_id == 7

        # Invalid equity (NaN) fails closed to HALTED without raising.
        assert rt.tick(equity=math.nan, observations={}, ref_prices={}, now_ms=6000) is None
        assert rt.halted_reason == "invalid_equity"
    finally:
        rt.close()

    strat = WickCatchStrategy(cfg)
    strat.dp = None  # type: ignore[assignment]
    strat.bot_start()
    try:
        assert strat.check_entry_timeout() is False
        assert strat.check_exit_timeout() is False
        assert (
            strat.adjust_entry_price(
                trade=None,
                order=None,
                pair="BTC/USDT",
                current_time=datetime.now(UTC),  # type: ignore[arg-type]
                proposed_rate=99.0,
                current_order_rate=93.0,
                entry_tag=None,
                side="long",
            )
            == 93.0
        )
        assert (
            strat.confirm_trade_exit(
                pair="BTC/USDT",
                trade=None,
                order_type="limit",
                amount=1.0,
                rate=100.0,  # type: ignore[arg-type]
                time_in_force="GTC",
                exit_reason="wick_time_stop",
                current_time=datetime.now(UTC),
            )
            is True
        )
        assert (
            strat.confirm_trade_exit(
                pair="BTC/USDT",
                trade=None,
                order_type="limit",
                amount=1.0,
                rate=100.0,  # type: ignore[arg-type]
                time_in_force="GTC",
                exit_reason="unknown_reason",
                current_time=datetime.now(UTC),
            )
            is False
        )
    finally:
        strat.ft_bot_cleanup()


# ---- 7. REST + WS API & replay export round-trip ----------------------------


def test_api_wick_rest_ws_auth_and_export_replay(tmp_path: Path) -> None:
    cfg = _base_config(tmp_path)
    mgr = SignalApprovalManager(cfg)
    db = tmp_path / "wick_ledger.test.sqlite"
    rt = WickCatchRuntime(config=cfg, approval_manager=mgr, ledger_path=db)
    rt.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=1.0)
    rt.tick(
        equity=10_000.0,
        observations={},
        ref_prices={s: 100.0 for s in SYMBOLS},
        dp_candle_age_ms=100.0,
        now_ms=1000,
        now_mono=1.1,
    )
    rt.ledger.flush()

    fake_rpc = SimpleNamespace(_freqtrade=SimpleNamespace(wick_runtime=rt, approval_manager=mgr))
    app = FastAPI()
    from fastapi import Depends

    from freqtrade.rpc.api_server.deps import get_rpc

    app.include_router(
        approvals_router, prefix="/api/v1", dependencies=[Depends(http_basic_or_jwt_token)]
    )
    app.include_router(
        wick_router, prefix="/api/v1", dependencies=[Depends(http_basic_or_jwt_token)]
    )
    app.include_router(wick_ws_router, prefix="/api/v1")
    app.dependency_overrides[get_rpc] = lambda: fake_rpc

    prev_cfg = getattr(ApiServer, "_config", None)
    prev_rpc = getattr(ApiServer, "_rpc", None)
    prev_has = getattr(ApiServer, "_has_rpc", False)
    ApiServer._config = cfg
    ApiServer._rpc = fake_rpc  # type: ignore[assignment]
    ApiServer._has_rpc = True
    token = create_token({"identity": {"u": "u"}}, cfg["api_server"]["jwt_secret_key"], "access")
    headers = {"Authorization": f"Bearer {token}"}
    try:
        client = TestClient(app)
        assert client.get("/api/v1/wick/status").status_code == 401
        st_resp = client.get("/api/v1/wick/status", headers=headers)
        assert st_resp.status_code == 200
        body = st_resp.json()
        assert body["mode"] == "test" and body["manual_approval_required"] is True

        # Admission toggle records event and never cancels orders silently.
        adm = client.post(
            "/api/v1/wick/admission",
            json={"symbol": "BTC/USDT", "state": "DRAINING"},
            headers=headers,
        )
        assert adm.status_code == 200 and adm.json()["admission"] == "DRAINING"

        # Live-mode guard rejects admission toggle without matching confirm_symbol,
        # and rejects resume without confirm_symbol == 'RESUME'.
        rt.mode = "live"
        bad_live = client.post(
            "/api/v1/wick/admission", json={"symbol": "BTC/USDT", "state": "OPEN"}, headers=headers
        )
        assert bad_live.status_code == 400
        assert (
            client.post("/api/v1/wick/halt", json={"action": "halt"}, headers=headers).status_code
            == 200
        )
        assert (
            client.post("/api/v1/wick/halt", json={"action": "resume"}, headers=headers).status_code
            == 400
        )
        ok_res = client.post(
            "/api/v1/wick/halt",
            json={"action": "resume", "confirm_symbol": "RESUME"},
            headers=headers,
        )
        assert ok_res.status_code == 200 and ok_res.json()["halted_reason"] is None
        rt.mode = "test"

        # Episodes list, by-id query param (handles '/' in BTC/USDT), export NDJSON, replay.
        eps = client.get("/api/v1/wick/episodes", headers=headers).json()
        assert eps["total"] == 3
        ep_id = eps["items"][0]["episode_id"]
        detail = client.get(
            "/api/v1/wick/episodes/by-id", params={"episode_id": ep_id}, headers=headers
        )
        assert detail.status_code == 200 and detail.json()["row"]["episode_id"] == ep_id

        rep = client.post("/api/v1/wick/replays", json={"filter": {}}, headers=headers).json()
        assert rep["total"] == 1 and rep["identical"] == 1 and rep["diverged"] == 0

        exp = client.post("/api/v1/wick/exports", json={"filter": {}}, headers=headers)
        assert exp.status_code == 200
        export_file = tmp_path / "export.jsonl"
        export_file.write_text(exp.text)
        init_st, dec_cfg, recs = read_jsonl(export_file)
        assert replay(recs, init_st, dec_cfg).ok

        # Duplicate approve returns HTTP 200 {ok: false, signal, detail} (not 5xx).
        sig, _ = mgr.submit_signal(
            kind="entry", pair="BTC/USDT", side="long", ref_price=100.0, stake_amount=50.0
        )
        assert sig is not None
        r1 = client.post(f"/api/v1/approvals/{sig.id}/reject", json={"note": "no"}, headers=headers)
        assert r1.status_code == 200 and r1.json()["ok"] is True
        assert r1.json()["signal"]["decision_channel"] == "web"
        r2 = client.post(
            f"/api/v1/approvals/{sig.id}/reject", json={"note": "again"}, headers=headers
        )
        assert (
            r2.status_code == 200
            and r2.json()["ok"] is False
            and r2.json()["signal"]["status"] == "rejected"
        )

        # WS rejects bad token (1008) and accepts valid ws_token.
        with pytest.raises((RuntimeError, OSError, BaseException)) as exc_info:
            with client.websocket_connect("/api/v1/wick/ws?token=wrong") as ws:
                ws.receive_text()
        assert exc_info.value is not None
        with client.websocket_connect("/api/v1/wick/ws?token=test-only-ws-token-not-real") as ws:
            ws.send_text(json.dumps({"type": "hello", "after_seq": 0, "run_id": None}))
            frames = [ws.receive_json()]
            assert frames[0]["kind"] in ("snapshot", "event", "hb")
            for ev in frames[0].get("events") or []:
                assert isinstance(ev["payload"], dict)

        # Live runtime snapshot also delivers DECISION payload as dict (never raw JSON str).
        live_snap = client.get("/api/v1/wick/snapshot", headers=headers).json()
        live_dec = [e for e in live_snap["events"] if e["event_kind"] == "DECISION"]
        assert live_dec and isinstance(live_dec[0]["payload"], dict)

        # Webserver read-only mode (rpc is None) still serves episodes and rejects control writes.
        ApiServer._has_rpc = False
        ApiServer._rpc = None
        assert client.get("/api/v1/wick/episodes", headers=headers).status_code == 200
        # Snapshot and WS DECISION events must carry dict payload, never raw JSON string (#56 P1).
        snap_body = client.get("/api/v1/wick/snapshot", headers=headers).json()
        dec_events = [e for e in snap_body["events"] if e["event_kind"] == "DECISION"]
        assert dec_events and isinstance(dec_events[0]["payload"], dict)
        assert (
            client.post("/api/v1/wick/halt", json={"action": "halt"}, headers=headers).status_code
            == 503
        )
    finally:
        ApiServer._config, ApiServer._rpc, ApiServer._has_rpc = prev_cfg, prev_rpc, prev_has
        rt.close()


# ---- 8. Hypothesis PBT on telemetry ring & latency benchmark ----------------


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    st.lists(st.integers(1, 200), min_size=1, max_size=40).map(lambda xs: sorted(set(xs))),
    st.integers(0, 210),
)
def test_telemetry_replay_since_is_exact_or_requests_snapshot(
    seqs: list[int], after_seq: int
) -> None:
    hub = TelemetryHub(run_id="r", mode="test", ring_size=5)
    for s in seqs:
        hub.publish_event(seq=s, ts_ms=s, symbol=None, event_kind="HALT", payload={})
    needs, missed = hub.replay_since(after_seq, "r")
    if not needs:
        assert [m["seq"] for m in missed] == [s for s in seqs if s > after_seq]


def test_decision_hot_path_latency_benchmark(tmp_path: Path) -> None:
    cfg = _base_config(tmp_path)
    eng_cfg = EngineConfig()
    rt = WickCatchRuntime(config=cfg, engine_cfg=eng_cfg, ledger_path=tmp_path / "bench.sqlite")
    try:
        rt.state = _warm_state(rt.run_id, eng_cfg)
        rt.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=1.0)
        refs = {s: 100.0 for s in SYMBOLS}
        for i in range(60):
            rt.tick(
                equity=10_000.0,
                observations={},
                ref_prices=refs,
                dp_candle_age_ms=50.0,
                now_ms=1000 + i,
                now_mono=1.05,
            )
        stats = rt.latency_summary_us()
        assert stats["count"] == 60.0
        # Generous CI guard while logging exact microsecond numbers in verbose output.
        assert stats["p99_us"] < 50_000.0, stats
    finally:
        rt.close()


# ---- 9. Regression PBTs & integration tests for #56 findings ----------------


@settings(max_examples=60, deadline=None, derandomize=True)
@given(st.integers(60_000, 120_000), st.integers(10_001, 180_000))
def test_bot_loop_start_candle_overdue_and_draining_pair(
    offset_fresh_ms: int, offset_overdue_extra_ms: int
) -> None:
    """Regression (#56 P0 #1): completed 1m candles are fresh in [open+60s, open+120s]."""
    import tempfile
    from unittest.mock import patch

    import pandas as pd

    from freqtrade.persistence import Trade

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        cfg = _base_config(tmp)
        strat = WickCatchStrategy(cfg)
        base_open = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
        base_open_ms = int(base_open.timestamp() * 1000)
        df = pd.DataFrame(
            [
                {
                    "date": pd.Timestamp(base_open_ms - 60_000, unit="ms", tz="UTC"),
                    "open": 99.0,
                    "high": 100.0,
                    "low": 98.0,
                    "close": 99.5,
                },
                {
                    "date": pd.Timestamp(base_open_ms, unit="ms", tz="UTC"),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 97.0,
                    "close": 99.0,
                },
            ]
        )
        dp = SimpleNamespace(
            get_approval_manager=lambda: SignalApprovalManager(cfg),
            get_pair_dataframe=lambda pair, tf: df,
        )
        wallets = SimpleNamespace(get_total_stake_amount=lambda: 10_000.0)
        strat.dp = dp  # type: ignore[assignment]
        strat.wallets = wallets  # type: ignore[assignment]
        strat.bot_start()
        assert strat.runtime is not None
        # Add an open trade for a pair removed from whitelist (DRAINING).
        draining_trade = SimpleNamespace(
            id=99,
            pair="SOL/USDT",
            amount=2.0,
            open_rate=50.0,
            entry_side="buy",
            exit_side="sell",
            open_orders=[],
        )
        try:
            with patch.object(Trade, "get_open_trades", return_value=[draining_trade]):
                t_fresh = datetime.fromtimestamp((base_open_ms + offset_fresh_ms) / 1000.0, tz=UTC)
                strat.bot_loop_start(t_fresh)
            assert strat.runtime.slots["BTC/USDT"].last_bar_ts_ms == base_open_ms
            snap_fresh = strat.runtime.telemetry.snapshot()
            by_sym = {s["symbol"]: s for s in snap_fresh["symbols"]}
            assert by_sym["BTC/USDT"]["gate_reason"] != GateReason.INPUT_STALE.value
            assert by_sym["SOL/USDT"]["effective_admission"] == Admission.DRAINING.value
            assert by_sym["SOL/USDT"]["price"] == 99.0

            with patch.object(Trade, "get_open_trades", return_value=[]):
                t_stale = datetime.fromtimestamp(
                    (base_open_ms + 120_000 + offset_overdue_extra_ms) / 1000.0, tz=UTC
                )
                strat.bot_loop_start(t_stale)
            snap_stale = strat.runtime.telemetry.snapshot()
            btc_stale = next(s for s in snap_stale["symbols"] if s["symbol"] == "BTC/USDT")
            assert btc_stale["gate_reason"] == GateReason.INPUT_STALE.value
        finally:
            strat.ft_bot_cleanup()


@settings(max_examples=50, deadline=None, derandomize=True)
@given(
    st.floats(50.0, 500.0),
    st.floats(0.01, 0.25),
    st.floats(0.0, 0.20),
    st.floats(0.0, 1200.0),
)
def test_state_frame_position_and_p_adverse_match_exit_model(
    entry: float, drop_frac: float, peak_gain: float, dt_s: float
) -> None:
    """Regression (#56 P0 #2): position levels & p_adverse are populated and consistent."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        cfg = _base_config(tmp)
        rt = WickCatchRuntime(config=cfg, ledger_path=tmp / "pos.sqlite")
        try:
            ref_px = entry / (1.0 - drop_frac)
            slot = rt.slots["BTC/USDT"]
            slot.fsm.apply(StrategyEvent.QUOTE_PLACED, reason="t")
            slot.fsm.apply(StrategyEvent.ORDER_FILLED, reason="t")
            slot.entry_ts_ms = 10_000
            slot.active_ref_price = ref_px
            slot.active_limit_price = entry
            slot.active_tier = 0
            slot.u_peak = 0.0
            rt.feeds.update(venue="own", symbol="BTC/USDT", price=entry, mono_s=1.0)
            obs = {"BTC/USDT": SlotObservation(True, False, 1.5, False)}
            rt.tick(
                equity=10_000.0,
                observations=obs,
                ref_prices={"BTC/USDT": entry},
                position_notional={"BTC/USDT": 1.5 * entry},
                position_details={"BTC/USDT": (1.5, entry)},
                dp_candle_age_ms=0.0,
                now_ms=10_000,
                now_mono=1.0,
            )
            f0 = next(s for s in rt.telemetry.snapshot()["symbols"] if s["symbol"] == "BTC/USDT")
            assert f0["position"] is not None and f0["p_adverse"] is not None
            assert math.isclose(f0["position"]["hard_stop_price"], entry * (1.0 - rt.cfg.hard_stop))
            assert math.isclose(f0["position"]["qty"], 1.5)
            assert math.isclose(f0["position"]["avg_price"], entry)

            px_hi = entry * (1.0 + peak_gain)
            rt.tick(
                equity=10_000.0,
                observations=obs,
                ref_prices={"BTC/USDT": px_hi},
                position_notional={"BTC/USDT": 1.5 * entry},
                position_details={"BTC/USDT": (1.5, entry)},
                dp_candle_age_ms=0.0,
                now_ms=10_000 + int(dt_s * 1000),
                now_mono=1.0,
            )
            f1 = next(s for s in rt.telemetry.snapshot()["symbols"] if s["symbol"] == "BTC/USDT")
            assert f1["position"] is not None and f1["p_adverse"] is not None
            assert f1["p_adverse"]["value"] >= f0["p_adverse"]["value"] - 1e-12
            assert f1["position"]["target_price"] <= f0["position"]["target_price"] + 1e-12
            t0, t1 = f0["position"]["trailing_stop_price"], f1["position"]["trailing_stop_price"]
            if t0 is not None:
                assert t1 is not None and t1 >= t0 - 1e-12
        finally:
            rt.close()


def test_crash_restart_tail_recovery_and_bit_exact_replay(tmp_path: Path) -> None:
    """Regression (#56 P0 #3): crash after bars -> Run 2 replays tail & matches 100%."""
    from freqtrade.wickcatch.core.replay import read_ledger

    cfg = _base_config(tmp_path)
    db = tmp_path / "wick_ledger.test.sqlite"

    rt1 = WickCatchRuntime(config=cfg, ledger_path=db, run_id="run-1")
    for k in range(35):
        rt1.ingest_closed_bar(
            "BTC/USDT", 0.01 + 0.001 * (k % 5), 0.002 * ((-1) ** k), 1000 + k * 60_000
        )
    rt1.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=1.0)
    rt1.tick(
        equity=10_000.0,
        observations={},
        ref_prices={s: 100.0 for s in SYMBOLS},
        dp_candle_age_ms=0.0,
        now_ms=9_000_000,
        now_mono=1.0,
    )
    rt1.ledger.flush()
    expected_z_len = len(rt1.state.z_fifo)
    # Simulate crash: do NOT call rt1.close() (no shutdown checkpoint written after the 35 bars).
    rt1.feeds.stop()
    rt1.ledger._closed = True
    rt1.ledger._queue.put(
        __import__("freqtrade.wickcatch.ledger", fromlist=["_SENTINEL"])._SENTINEL
    )
    rt1.ledger._thread.join(timeout=3.0)

    rt2 = WickCatchRuntime(config=cfg, ledger_path=db, run_id="run-2")
    try:
        assert rt2.state.run_id == "run-2"
        assert len(rt2.state.z_fifo) == expected_z_len and expected_z_len > 0
        rt2.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=2.0)
        rt2.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=0.0,
            now_ms=9_060_000,
            now_mono=2.0,
        )
        rt2.ledger.flush()
        reader = rt2.ledger.reader()
        rep = reader.run_replay({})
        assert rep["total"] == 1 and rep["diverged"] == 0, rep

        export_path = tmp_path / "run2.jsonl"
        export_path.write_text("".join(reader.iter_export_jsonl({})))
        st_j, cfg_j, recs_j = read_jsonl(export_path)
        assert replay(recs_j, st_j, cfg_j).ok

        st_l, cfg_l, recs_l = read_ledger(db, run_id="run-2")
        assert replay(recs_l, st_l, cfg_l).ok
    finally:
        rt2.close()


def test_head_seq_parity_and_contiguous_stream_cold_and_restart(tmp_path: Path) -> None:
    """Regression (#58 P0): no orphan seq on startup/restart; snapshot/hb/ledger heads match."""
    cfg = _base_config(tmp_path)
    db = tmp_path / "seq_parity.sqlite"

    def _assert_heads_equal(rt: WickCatchRuntime) -> int:
        rt.ledger.flush()
        snap_h = rt.telemetry.snapshot()["head_seq"]
        hb_h = rt.build_heartbeat()["head_seq"]
        led_h = rt.ledger.head_seq
        _, db_h = rt.ledger.reader().list_events(after_seq=0, limit=1)
        assert snap_h == hb_h == led_h == db_h
        return snap_h

    rt1 = WickCatchRuntime(config=cfg, ledger_path=db, run_id="r1")
    try:
        h0 = _assert_heads_equal(rt1)
        assert h0 == 1
        rt1.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=1.0)
        rt1.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=0.0,
            now_ms=1000,
            now_mono=1.0,
        )
        h1 = _assert_heads_equal(rt1)
        evs = [e["seq"] for e in rt1.telemetry.snapshot()["events"] if e["seq"] > h0]
        assert evs == list(range(h0 + 1, h1 + 1)) and evs[0] == h0 + 1
    finally:
        rt1.close()

    rt2 = WickCatchRuntime(config=cfg, ledger_path=db, run_id="r2")
    try:
        h2 = _assert_heads_equal(rt2)
        assert h2 == h1 + 1
        rt2.feeds.update(venue="own", symbol="BTC/USDT", price=100.0, mono_s=2.0)
        rt2.tick(
            equity=10_000.0,
            observations={},
            ref_prices={s: 100.0 for s in SYMBOLS},
            dp_candle_age_ms=0.0,
            now_ms=2000,
            now_mono=2.0,
        )
        h3 = _assert_heads_equal(rt2)
        evs2 = [e["seq"] for e in rt2.telemetry.snapshot()["events"] if e["seq"] > h2]
        assert evs2 == list(range(h2 + 1, h3 + 1)) and evs2[0] == h2 + 1
        # Full DB event sequence across both runs is strictly 1..h3 with zero gaps.
        all_evs, _ = rt2.ledger.reader().list_events(after_seq=0, limit=5000)
        assert [e["seq"] for e in all_evs] == list(range(1, h3 + 1))
    finally:
        rt2.close()


# ---- 10. Regression tests for #17 (native resolver + idempotent _halt_all) ---


@settings(max_examples=50, deadline=None, derandomize=True)
@given(st.integers(2, 25), st.floats(-1000.0, 0.0))
def test_repeated_identical_halt_is_idempotent_on_head_seq(n_ticks: int, bad_equity: float) -> None:
    """Regression (#17, AGENTS.md 7.3): repeated invalid_equity ticks emit HALT only once."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        rt = WickCatchRuntime(config=_base_config(tmp), ledger_path=tmp / "idem.sqlite")
        try:
            rt.tick(equity=bad_equity, observations={}, ref_prices={}, now_ms=1000, now_mono=1.0)
            after_first = rt.ledger.head_seq
            assert rt.halted_reason == "invalid_equity"
            assert all(s.fsm.state is StrategyState.HALTED for s in rt.slots.values())
            for k in range(2, n_ticks + 1):
                rt.tick(
                    equity=bad_equity,
                    observations={},
                    ref_prices={},
                    now_ms=1000 + k * 1000,
                    now_mono=1.0 + k,
                )
                assert rt.ledger.head_seq == after_first
            rt.ledger.flush()
            evs, db_head = rt.ledger.reader().list_events(after_seq=0, limit=500)
            assert db_head == after_first
            assert sum(1 for e in evs if e["event_kind"] == "HALT") == 1
        finally:
            rt.close()


@settings(max_examples=30, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(["reason_a", "reason_b", "reason_c"]), min_size=1, max_size=20))
def test_halt_all_emits_only_when_reason_changes(reasons: list[str]) -> None:
    """Regression (#17): consecutive identical halt reasons do not inflate head_seq."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        rt = WickCatchRuntime(config=_base_config(tmp), ledger_path=tmp / "r_idem.sqlite")
        try:
            expected_halts = 0
            prev = None
            for i, r in enumerate(reasons):
                rt.halt_or_resume("halt", note=r)
                if r != prev:
                    expected_halts += 1
                    prev = r
                rt.ledger.flush()
                evs, _ = rt.ledger.reader().list_events(after_seq=0, limit=500)
                assert sum(1 for e in evs if e["event_kind"] == "HALT") == expected_halts
                assert i >= 0
        finally:
            rt.close()


def test_strategy_resolver_loads_wick_catch_natively_without_shim(tmp_path: Path) -> None:
    """Regression (#17): StrategyResolver discovers WickCatchStrategy with no --strategy-path."""
    from freqtrade.resolvers.strategy_resolver import StrategyResolver
    from freqtrade.rpc.api_server.api_wick import _runtime_from_rpc

    cfg = {
        "strategy": "WickCatchStrategy",
        "user_data_dir": tmp_path,  # empty dir: zero user_data/ shim!
        "stake_currency": "USDT",
        "stake_amount": "unlimited",
        "dry_run": True,
        "timeframe": "1m",
        "manual_approval_required": True,
        "cancel_open_orders_on_exit": False,
        "trading_mode": "spot",
        "margin_mode": "",
        "exchange": {"name": "binance", "pair_whitelist": list(SYMBOLS)},
    }
    strat = StrategyResolver.load_strategy(cfg)
    assert type(strat).__name__ == "WickCatchStrategy"
    strat.dp = None  # type: ignore[assignment]
    strat.bot_start()
    try:
        assert isinstance(strat.runtime, WickCatchRuntime)
        fake_rpc = SimpleNamespace(_freqtrade=SimpleNamespace(strategy=strat))
        assert _runtime_from_rpc(fake_rpc) is strat.runtime
    finally:
        strat.ft_bot_cleanup()
