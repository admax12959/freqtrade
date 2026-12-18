"""Property-based & integration tests for WickCatch opportunity bypass notifications."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from freqtrade.enums import RPCMessageType
from freqtrade.rpc.api_server.api_notifications import (
    _build_discord_test_embed,
    _build_telegram_test_text,
)
from freqtrade.rpc.brief_protocol import NotificationEnvMode, strip_emojis
from freqtrade.rpc.discord import DISCORD_ALERT_MESSAGE_TYPES, Discord
from freqtrade.rpc.notifications_store import (
    apply_stored_notifications_to_config,
    get_effective_runtime,
    save_discord_config,
    save_notifications_global_config,
    save_telegram_config,
    save_webhook_config,
)
from freqtrade.rpc.rpc_manager import _message_priority
from freqtrade.rpc.webhook import Webhook
from freqtrade.wickcatch.adapter_strategy import WickCatchRuntime
from freqtrade.wickcatch.core.engine import (
    ExecutionPolicy,
    GateReason,
    WickActivityLevel,
)
from freqtrade.wickcatch.opportunity_notifier import (
    OpportunityCandidate,
    OpportunityDispatchOutcome,
    WickOpportunityLevel,
    WickOpportunityNotifier,
    WickOpportunityPolicy,
    build_sample_wick_opportunity_msg,
    build_wick_opportunity_message,
    evaluate_candidate_matches_policy,
)


_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0000fe0f]",
)


class _RecordingRPC:
    def __init__(self, *, fail: bool = False) -> None:
        self.messages: list[dict[str, Any]] = []
        self.fail = fail

    def send_msg(self, msg: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("simulated discord/telegram outage")
        self.messages.append(dict(msg))


def _make_candidate(
    symbol: str = "BTC/USDT",
    *,
    activity: WickActivityLevel = WickActivityLevel.MARKET_PANIC_SPIKE,
    candle_ts_ms: int = 1_700_000_040_000,
    own_wick_dd: float = 0.021,
    ref_wick_dd: float | None = 0.020,
    own_wick_z: float = 4.2,
    rho_venue: float | None = 0.95,
    basket_dropping: int = 3,
    basket_total: int = 3,
    basket_breadth: float | None = 1.0,
    gate_reason: GateReason = GateReason.COLD_START,
    suggested_limit_price: float | None = 90_000.0,
) -> OpportunityCandidate:
    return OpportunityCandidate(
        symbol=symbol,
        activity=activity,
        candle_ts_ms=candle_ts_ms,
        own_price=92_000.0,
        ref_price=92_050.0,
        own_wick_dd=own_wick_dd,
        ref_wick_dd=ref_wick_dd,
        own_wick_z=own_wick_z,
        rho_venue=rho_venue,
        basket_dropping=basket_dropping,
        basket_total=basket_total,
        basket_breadth=basket_breadth,
        gate_reason=gate_reason,
        suggested_limit_price=suggested_limit_price,
        tier=0,
        is_new_spike=activity
        in (
            WickActivityLevel.ISOLATED_PROBE,
            WickActivityLevel.CROSS_VENUE_SPIKE,
            WickActivityLevel.MARKET_PANIC_SPIKE,
        ),
    )


@settings(max_examples=80, deadline=None)
@given(
    cooldown_sec=st.integers(min_value=30, max_value=900),
    deltas_sec=st.lists(st.integers(min_value=0, max_value=400), min_size=2, max_size=25),
    candle_steps=st.lists(st.integers(min_value=0, max_value=3), min_size=2, max_size=25),
)
def test_pbt_cooldown_and_candle_dedup_monotonic(
    cooldown_sec: int,
    deltas_sec: list[int],
    candle_steps: list[int],
) -> None:
    """Invariant: never send twice for same candle or within cooldown_sec for the same symbol."""
    rpc = _RecordingRPC()
    cfg: dict[str, Any] = {
        "dry_run": False,
        "disable_emoji": True,
        "wick_opportunity": {
            "level": WickOpportunityLevel.MARKET_PANIC_ONLY.value,
            "cooldown_sec": cooldown_sec,
            "notify_in_observe_only": True,
        },
    }
    notifier = WickOpportunityNotifier(
        config=cfg,
        execution_policy=ExecutionPolicy.OBSERVE_ONLY,
        rpc_manager=rpc,
    )

    ts_ms = 1_700_000_000_000
    candle_ms = (ts_ms // 60_000) * 60_000
    sent_ts: list[int] = []
    sent_candles: list[int] = []

    for dt_s, c_step in zip(deltas_sec, candle_steps, strict=False):
        ts_ms += dt_s * 1000
        candle_ms += c_step * 60_000
        cand = _make_candidate("BTC/USDT", candle_ts_ms=candle_ms)
        dec = notifier.process_tick([cand], ts_ms=ts_ms)
        if dec.outcome in (
            OpportunityDispatchOutcome.SEND_SINGLE,
            OpportunityDispatchOutcome.SEND_BASKET_COALESCED,
        ):
            if sent_ts:
                assert ts_ms - sent_ts[-1] >= cooldown_sec * 1000
            if sent_candles:
                assert candle_ms > sent_candles[-1]
            sent_ts.append(ts_ms)
            sent_candles.append(candle_ms)

    assert len(rpc.messages) == len(sent_ts)


@settings(max_examples=60, deadline=None)
@given(
    activity=st.sampled_from(list(WickActivityLevel)),
    gate=st.sampled_from(list(GateReason)),
)
def test_pbt_filter_policy_strict_containment(
    activity: WickActivityLevel,
    gate: GateReason,
) -> None:
    """Invariant: MARKET_PANIC_ONLY never admits isolated probes; both subsets sit in ALL_SPIKES."""
    cand = _make_candidate(activity=activity, gate_reason=gate)
    p_panic = WickOpportunityPolicy(level=WickOpportunityLevel.MARKET_PANIC_ONLY)
    p_all = WickOpportunityPolicy(level=WickOpportunityLevel.ALL_SPIKES)
    p_elig = WickOpportunityPolicy(level=WickOpportunityLevel.ELIGIBLE_ONLY)

    m_panic = evaluate_candidate_matches_policy(cand, p_panic)
    m_all = evaluate_candidate_matches_policy(cand, p_all)
    m_elig = evaluate_candidate_matches_policy(cand, p_elig)

    if activity in (
        WickActivityLevel.ISOLATED_PROBE,
        WickActivityLevel.CALM,
        WickActivityLevel.RIPPLE,
    ):
        assert m_panic is False
    if m_panic:
        assert m_all is True
    if m_elig:
        assert gate is GateReason.ELIGIBLE
        assert m_all is True


@settings(max_examples=50, deadline=None)
@given(
    symbols=st.lists(
        st.sampled_from(
            ["BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT"]
        ),
        min_size=2,
        max_size=6,
        unique=True,
    )
)
def test_pbt_same_tick_basket_coalescing_conserves_symbols(symbols: list[str]) -> None:
    """Invariant: N symbols firing on the same tick coalesce into 1 RPC message conserving all N."""
    rpc = _RecordingRPC()
    cfg: dict[str, Any] = {
        "dry_run": False,
        "disable_emoji": True,
        "wick_opportunity": {
            "level": WickOpportunityLevel.MARKET_PANIC_ONLY.value,
            "cooldown_sec": 300,
            "notify_in_observe_only": True,
        },
    }
    notifier = WickOpportunityNotifier(
        config=cfg,
        execution_policy=ExecutionPolicy.OBSERVE_ONLY,
        rpc_manager=rpc,
    )
    ts_ms = 1_700_000_120_000
    cands = [
        _make_candidate(sym, candle_ts_ms=ts_ms, own_wick_dd=0.015 + idx * 0.003)
        for idx, sym in enumerate(symbols)
    ]
    dec = notifier.process_tick(cands, ts_ms=ts_ms)
    assert dec.outcome is OpportunityDispatchOutcome.SEND_BASKET_COALESCED
    assert len(rpc.messages) == 1
    assert set(dec.sent_symbols) == set(symbols)
    assert set(rpc.messages[0]["symbols"]) == set(symbols)


@settings(max_examples=60, deadline=None)
@given(
    env_mode=st.sampled_from(list(NotificationEnvMode)),
    exec_policy=st.sampled_from(list(ExecutionPolicy)),
    own_dd=st.floats(min_value=0.005, max_value=0.25, allow_nan=False, allow_infinity=False),
)
def test_pbt_observe_only_safety_zero_emoji_and_env_tag(
    env_mode: NotificationEnvMode,
    exec_policy: ExecutionPolicy,
    own_dd: float,
) -> None:
    """Invariant: zero emojis when disable_emoji=True, mandatory 3-state tag, no approval signal."""
    msg = build_wick_opportunity_message(
        [_make_candidate("BTC/USDT", own_wick_dd=own_dd)],
        execution_policy=exec_policy,
        env_mode=env_mode,
        disable_emoji=True,
    )
    assert msg["type"] == RPCMessageType.WICK_OPPORTUNITY
    assert "approval_signal" not in msg
    expected_tag = f"[{env_mode.value}]"
    assert msg["title"].startswith(expected_tag)
    assert msg["msg"].startswith(expected_tag)
    assert not _EMOJI_RE.search(msg["title"])
    assert not _EMOJI_RE.search(msg["summary"])
    assert not _EMOJI_RE.search(msg["msg"])
    if exec_policy is ExecutionPolicy.OBSERVE_ONLY:
        assert "仅观察-未下单" in msg["summary"]
        assert "仅观察-未下单" in msg["msg"]


def test_observe_only_suppression_switch() -> None:
    """When notify_in_observe_only=False, observe_only mode suppresses all bypass notifications."""
    rpc = _RecordingRPC()
    cfg: dict[str, Any] = {
        "dry_run": False,
        "disable_emoji": True,
        "wick_opportunity": {
            "level": "all_spikes",
            "cooldown_sec": 60,
            "notify_in_observe_only": False,
        },
    }
    notifier = WickOpportunityNotifier(
        config=cfg,
        execution_policy=ExecutionPolicy.OBSERVE_ONLY,
        rpc_manager=rpc,
    )
    dec = notifier.process_tick([_make_candidate("BTC/USDT")], ts_ms=1_700_000_040_000)
    assert dec.outcome is OpportunityDispatchOutcome.SUPPRESSED_OBSERVE_ONLY
    assert rpc.messages == []


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(dd=st.floats(min_value=0.015, max_value=0.08, allow_nan=False, allow_infinity=False))
def test_pbt_rpc_exception_isolation_on_hot_path(tmp_path: Path, dd: float) -> None:
    """Invariant: failing RPC dispatch never raises or blocks WickCatchRuntime.on_tick()."""
    failing_rpc = _RecordingRPC(fail=True)
    cfg: dict[str, Any] = {
        "dry_run": False,
        "user_data_dir": str(tmp_path),
        "disable_emoji": True,
        "exchange": {"pair_whitelist": ["BTC/USDT"]},
        "wick_catch": {"execution_policy": "observe_only", "observe_equity": 10_000.0},
        "wick_opportunity": {
            "level": "market_panic_only",
            "cooldown_sec": 30,
            "notify_in_observe_only": True,
        },
    }
    rt = WickCatchRuntime(
        config=cfg,
        rpc_manager=failing_rpc,
        ledger_path=tmp_path / f"ledger_{int(dd * 100000)}.sqlite",
        start_feeds=False,
    )
    try:
        ts_ms = 1_700_000_120_000
        # Seed baseline volatility so z_score triggers panic spike classification
        for i in range(60):
            rt.ingest_closed_bar(
                "BTC/USDT",
                0.001,
                0.0005 if i % 2 == 0 else -0.0005,
                ts_ms - (65 - i) * 60_000,
            )
        now_mono = time.monotonic()
        rt.feeds.update(
            venue="own",
            symbol="BTC/USDT",
            price=90_000.0 * (1.0 - dd * 0.5),
            high=90_000.0,
            low=90_000.0 * (1.0 - dd),
            mono_s=now_mono,
            ts_ms=ts_ms,
            candle_open=90_000.0,
            candle_ts_ms=ts_ms,
        )
        rt.feeds.update(
            venue="ref",
            symbol="BTC/USDT",
            price=90_000.0 * (1.0 - dd * 0.5),
            high=90_000.0,
            low=90_000.0 * (1.0 - dd * 0.95),
            mono_s=now_mono,
            ts_ms=ts_ms,
            candle_open=90_000.0,
            candle_ts_ms=ts_ms,
        )

        decision = rt.tick(
            equity=10_000.0,
            observations={},
            ref_prices={"BTC/USDT": 90_000.0},
            min_notional={"BTC/USDT": 10.0},
            dp_candle_age_ms=100.0,
            now_ms=ts_ms,
            now_mono=now_mono,
        )
        assert decision is not None
        stats = rt.opportunity_notifier.snapshot_stats()
        assert stats["error_count"] >= 1
    finally:
        rt.close()


def test_store_hot_reload_and_channel_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single control point persists in encrypted store and routes alerts."""
    cfg: dict[str, Any] = {
        "dry_run": False,
        "user_data_dir": str(tmp_path),
        "bot_name": "WickBot",
        "strategy": "WickCatchStrategy",
        "timeframe": "1m",
        "discord": {"enabled": False},
        "telegram": {"enabled": False},
        "webhook": {"enabled": False},
    }
    save_notifications_global_config(
        cfg,
        {
            "disable_emoji": True,
            "brief_style": "decision",
            "wick_opportunity": {
                "level": "all_spikes",
                "cooldown_sec": 120,
                "notify_in_observe_only": False,
            },
        },
    )
    assert cfg["wick_opportunity"] == {
        "level": "all_spikes",
        "cooldown_sec": 120,
        "notify_in_observe_only": False,
    }

    save_discord_config(
        cfg,
        {
            "enabled": True,
            "mode": "webhook",
            "webhook_url": "https://discord.com/api/webhooks/111111111111111111/primary_tok",
            "alert_webhook_url": "https://discord.com/api/webhooks/222222222222222222/alert_tok",
            "events": {"wick_opportunity": True},
        },
    )
    save_telegram_config(
        cfg,
        {
            "enabled": True,
            "token": "123456:ABC-DEF",
            "chat_id": "999999",
            "notification_settings": {"wick_opportunity": "silent"},
        },
    )
    save_webhook_config(
        cfg,
        {
            "enabled": True,
            "url": "https://example.com/hook",
            "format": "json",
            "events": {"wick_opportunity": True},
        },
    )

    # Fresh config reload from encrypted store reproduces identical single-control-point state
    reloaded_cfg: dict[str, Any] = {
        "dry_run": False,
        "user_data_dir": str(tmp_path),
        "discord": {"enabled": False},
        "telegram": {"enabled": False},
        "webhook": {"enabled": False},
    }
    apply_stored_notifications_to_config(reloaded_cfg)
    eff = get_effective_runtime(reloaded_cfg)
    assert eff["wick_opportunity"] == {
        "level": "all_spikes",
        "cooldown_sec": 120,
        "notify_in_observe_only": False,
    }
    assert eff["discord"]["events"]["wick_opportunity"] is True
    assert eff["telegram"]["notification_settings"]["wick_opportunity"] == "silent"
    assert eff["webhook"]["events"]["wick_opportunity"] is True
    assert "wick_opportunity" in reloaded_cfg["webhook"]

    # Priority queue assigns P1 to WICK_OPPORTUNITY
    sample = build_sample_wick_opportunity_msg(bot_name="WickBot", disable_emoji=True)
    assert _message_priority(sample) == 1  # type: ignore[arg-type]
    assert RPCMessageType.WICK_OPPORTUNITY in DISCORD_ALERT_MESSAGE_TYPES

    # Discord routes WICK_OPPORTUNITY to alert_webhook_url (decision 1A)
    posted: list[tuple[str, dict[str, Any]]] = []
    discord_mod = Discord(rpc=None, config=reloaded_cfg)  # type: ignore[arg-type]
    monkeypatch.setattr(
        discord_mod,
        "_post_with_retry",
        lambda url, payload, **kw: posted.append((url, payload)),
    )
    discord_mod.send_msg(sample)
    assert len(posted) == 1
    assert posted[0][0].endswith("/alert_tok")
    embed_title = posted[0][1]["embeds"][0]["title"]
    assert embed_title.startswith("[测试模式]")
    assert not _EMOJI_RE.search(embed_title)

    # Webhook formats WICK_OPPORTUNITY payload cleanly
    wh_sent: list[dict[str, Any]] = []
    wh_mod = Webhook(rpc=None, config=reloaded_cfg)  # type: ignore[arg-type]
    monkeypatch.setattr(wh_mod, "_send_msg", lambda payload: wh_sent.append(payload))
    wh_mod.send_msg(sample)  # type: ignore[arg-type]
    assert len(wh_sent) == 1
    assert wh_sent[0]["type"] == "wick_opportunity"
    assert wh_sent[0]["execution_policy"] == "observe_only"

    # Test-endpoint builders produce [测试模式] with zero emoji
    disc_embed = _build_discord_test_embed(
        "alert",
        None,
        "WickBot",
        disable_emoji=True,
        brief_style="decision",
        sample_type="wick_opportunity",
    )
    assert disc_embed["embeds"][0]["title"].startswith("[测试模式]")
    assert not _EMOJI_RE.search(disc_embed["embeds"][0]["title"])

    tg_text = _build_telegram_test_text(
        "primary",
        None,
        "WickBot",
        disable_emoji=True,
        brief_style="decision",
        sample_type="wick_opportunity",
    )
    assert "[测试模式]" in tg_text
    assert not _EMOJI_RE.search(strip_emojis(tg_text))

    # Telegram compose_message and pentagon renderer both support WICK_OPPORTUNITY cleanly
    from freqtrade.rpc.telegram import Telegram

    tg_stub = Telegram.__new__(Telegram)
    tg_stub._config = reloaded_cfg
    assert tg_stub._message_loudness(sample) == "silent"  # type: ignore[arg-type]
    tg_default = tg_stub.compose_message(sample)  # type: ignore[arg-type]
    assert tg_default is not None and "[测试模式]" in tg_default
    tg_pentagon = tg_stub._format_pentagon_standard_event(sample)  # type: ignore[arg-type]
    assert tg_pentagon is not None and "接针机会预警" in tg_pentagon
    assert "仅观察模式 (未下单)" in tg_pentagon
    assert not _EMOJI_RE.search(tg_pentagon)
