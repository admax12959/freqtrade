"""Comprehensive tests for Human-in-the-Loop Manual Approval Gate, Pentagon BLUF Protocol,
4-Tier Position Sizing, PriorityQueue P0 Preemption, and Persistent Discord Keep-Alive Pool.
"""

from __future__ import annotations

import importlib.util
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from requests.auth import _basic_auth_str
from telegram import CallbackQuery, Chat, Message, Update, User
from telegram.constants import ParseMode

from freqtrade.configuration.config_validation import validate_config_schema
from freqtrade.enums import ExitCheckTuple, ExitType, RPCMessageType, RunMode, SignalDirection
from freqtrade.llm.types import ErrorClass, LLMDecision
from freqtrade.rpc import RPC, RPCException, RPCHandler, RPCManager
from freqtrade.rpc.api_server import ApiServer
from freqtrade.rpc.api_server.api_notifications import _build_discord_test_embed
from freqtrade.rpc.approval import (
    PENTAGON_COLOR_ALERT,
    PENTAGON_COLOR_EXIT,
    PENTAGON_COLOR_LONG,
    PENTAGON_COLOR_SHORT,
    PENTAGON_COLOR_SYSTEM,
    BriefMetric,
    PendingSignal,
    SignalApprovalManager,
    build_decision_brief,
    compute_sizing_options,
    contains_emoji,
    format_pentagon_brief,
    format_pentagon_notification,
    parse_position_size_arg,
    render_discord_brief_embed,
    render_plain_brief,
    render_telegram_brief,
    strip_emojis,
)
from freqtrade.rpc.brief_protocol import (
    DISCORD_FIELD_MAX,
    DISCORD_TOTAL_EMBED_MAX,
    TELEGRAM_HTML_MAX,
    _embed_char_length,
)
from freqtrade.rpc.discord import Discord
from freqtrade.rpc.notifications_store import (
    apply_stored_notifications_to_config,
    save_discord_config,
    save_telegram_config,
)
from tests.conftest import get_patched_freqtradebot
from tests.rpc.test_rpc_telegram import get_telegram_testobject


_TEST_USER = "FreqTrader"
_TEST_PASS = "SuperSecurePassword1!"
_JWT_SECRET_KEY = "99980ff8fcf77f21ef610adb46b788c505b8483897bc26203b5591eefe0d15"

_CONTRACT_SIGNAL_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "kind",
        "pair",
        "side",
        "trade_id",
        "ref_price",
        "stake_amount",
        "leverage",
        "notional",
        "stoploss_price",
        "take_profit_price",
        "timeframe",
        "entry_tag",
        "confidence",
        "risk_scale",
        "reasoning",
        "trace_id",
        "ta_summary",
        "account_summary",
        "risk_note",
        "brief_text",
        "created_at",
        "expires_at",
        "ttl_remaining_secs",
        "available_margin",
        "min_notional",
        "sizing_options",
        "retreat_plan",
        "bluf",
        "strategy_name",
        "status",
        "decision_note",
        "decision_channel",
        "decided_at",
        "executed_trade_id",
        "limit_price",
    }
)


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": _basic_auth_str(_TEST_USER, _TEST_PASS),
        "content-type": "application/json",
    }


def _load_qwen_strategy_class():
    strat_path = (
        Path(__file__).resolve().parents[2]
        / "user_data"
        / "strategies"
        / "QwenBinancePerpsStrategy.py"
    )
    spec = importlib.util.spec_from_file_location("qwen_perps_strategy_mod", strat_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.QwenBinancePerpsStrategy


def _make_sample_signal(
    *,
    kind: str = "entry",
    side: str = "long",
    trade_id: int | None = None,
    reasoning: str = "🔥 均线多头排列, RSI 处于健康区间 ✅",
) -> PendingSignal:
    now = datetime(2026, 12, 16, 9, 15, 0, tzinfo=UTC)
    sizing = compute_sizing_options(37.03, 3.0, min_notional=50.0) if kind == "entry" else []
    sig = PendingSignal(
        id="SIG-7F2A",
        kind=kind,  # type: ignore[arg-type]
        pair="BTC/USDT:USDT",
        side=side,
        trade_id=trade_id,
        ref_price=87420.5,
        stake_amount=18.0,
        leverage=3.0,
        notional=54.0,
        stoploss_price=84797.89,
        take_profit_price=90043.12,
        timeframe="5m",
        entry_tag="ta_ema_momentum_long" if kind == "entry" else "llm_risk_exit",
        confidence=0.74,
        risk_scale=0.8,
        reasoning=strip_emojis(reasoning),
        trace_id="093b2873",
        ta_summary="EMA9 > EMA21 | RSI(14)=61.4 | ADX(14)=28.7 | ATR=312.4",
        account_summary="可用保证金 37.03 USDT | 当前持仓 0/2",
        risk_note="硬止损 -3.0% (STOP_MARKET) | 人工批准前严禁自动建仓。",
        brief_text="",
        created_at=now,
        expires_at=now + timedelta(seconds=300),
        available_margin=37.03,
        min_notional=50.0,
        sizing_options=sizing,
        strategy_name="QwenBinancePerpsStrategy",
    )
    sig.brief_text = format_pentagon_brief(sig)
    return sig


# --- 1. Emoji Stripping, Pentagon Chinese Structure & Strategy-Agnostic Protocol ---


def test_strip_and_contains_emoji_comprehensive():
    samples = [
        "🔥 BTC/USDT:USDT 📈",
        "✅ <b>Binance:</b> New Trade",
        "⚠️ *Warning:* `margin low` 🚨",
        "🔵 Entry 💰 1️⃣ 🚀 ✳️ ❌ \uFE0F",
        "👨‍👩‍👧‍👦 family zwj test",
    ]
    for s in samples:
        assert contains_emoji(s) is True
        cleaned = strip_emojis(s)
        assert contains_emoji(cleaned) is False
        assert "\uFE0F" not in cleaned
        assert "\u200D" not in cleaned

    assert strip_emojis("\N{WARNING SIGN} *Warning:* `foo`") == "*Warning:* `foo`"
    assert strip_emojis("\N{CHECK MARK} <b>Binance:</b> New Trade") == "<b>Binance:</b> New Trade"
    clean_zh = "BTC/USDT:USDT — 拟议做多 | EMA9 > EMA21 | STOP_MARKET"
    assert contains_emoji(clean_zh) is False
    assert strip_emojis(clean_zh) == clean_zh


@pytest.mark.parametrize(
    "kind,side,trade_id,expected_header",
    [
        ("entry", "long", None, "做多 BTC/USDT:USDT · 5m"),
        ("entry", "short", None, "做空 BTC/USDT:USDT · 5m"),
        ("exit", "long", 42, "平仓 BTC/USDT:USDT #42 · 5m"),
    ],
)
def test_pentagon_brief_chinese_structure_and_retreat_plan(kind, side, trade_id, expected_header):
    sig = _make_sample_signal(kind=kind, side=side, trade_id=trade_id)
    brief = format_pentagon_brief(sig)

    assert expected_header in brief
    assert "止损与后退策略" in brief
    assert "硬止损" in brief
    assert "失效撤退" in brief
    assert "盈利保护" in brief
    assert "超时撤退" in brief
    assert "BLUF" not in brief
    assert "零 Emoji" not in brief
    assert "五角大楼" not in brief
    assert "2026-12-16 " in brief
    assert "/approve SIG-7F2A" in brief
    assert "/reject SIG-7F2A" in brief
    assert "STOP_MARKET" in brief
    if kind == "entry":
        assert "全仓 100%" in brief
        assert "3/4 仓" in brief
        assert "半仓 50%" in brief
        assert "1/4 仓" in brief
        assert "最大亏" in brief
    # Explicit disable_emoji=True strips all emoji cleanly
    brief_no_emoji = format_pentagon_brief(sig, disable_emoji=True)
    assert contains_emoji(brief_no_emoji) is False


def test_strategy_agnostic_protocol_and_platform_clamping():
    # Simulate a completely different strategy (Funding-Rate Arbitrage) with oversized text
    oversized_reason = "资金费率套利研判: " + ("高正资金费率维持区间 " * 400)
    brief = build_decision_brief(
        strategy_name="FundingRateArbStrategy",
        signal_id="SIG-ARB1",
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        timeframe="15m",
        ref_price=3150.0,
        leverage=2.0,
        available_margin=100.0,
        min_notional=20.0,
        stoploss_price=3213.0,
        take_profit_price=3024.0,
        situation_metrics=[
            BriefMetric("8h资金费率", "+0.045%", group="market"),
            BriefMetric("期现基差", "+0.22%", group="indicator"),
            BriefMetric("可用保证金", "100.00 USDT", group="account"),
        ],
        assessment_points=[oversized_reason, "历史 95 分位套利窗口"],
        risk_warnings=["最大杠杆 2.0x", "硬止损 STOP_MARKET +2.0%"],
    )

    assert brief.retreat_plan is not None
    assert brief.retreat_plan.risk_reward_ratio == pytest.approx(2.0, abs=0.05)
    assert brief.retreat_plan.breakeven_price == pytest.approx(3087.0, abs=0.01)
    assert brief.sizing_options[0]["max_loss_usdt"] > 0

    plain = render_plain_brief(brief)
    assert "8h资金费率 +0.045%" in plain
    assert "BLUF" not in plain
    assert "零 Emoji" not in plain

    # Telegram HTML clamping <= 4000 chars, mobile 2x2 + 1 keyboard, full YYYY-MM-DD HH:MM:SS
    tg_html, tg_buttons = render_telegram_brief(brief)
    assert len(tg_html) <= TELEGRAM_HTML_MAX
    assert "BLUF" not in tg_html
    assert "零 Emoji" not in tg_html
    assert "止损与后退策略" in tg_html
    assert "<blockquote expandable>" in tg_html
    assert "</blockquote>" in tg_html
    assert len(tg_buttons) == 3
    assert [cb for row in tg_buttons[:2] for _, cb in row] == [
        "approve_sig__SIG-ARB1__100",
        "approve_sig__SIG-ARB1__75",
        "approve_sig__SIG-ARB1__50",
        "approve_sig__SIG-ARB1__25",
    ]
    assert tg_buttons[2][0][1] == "reject_sig__SIG-ARB1"
    # Optional disable_emoji=True strips emojis when explicitly requested
    tg_html_plain, tg_btns_plain = render_telegram_brief(brief, disable_emoji=True)
    assert contains_emoji(tg_html_plain) is False
    assert all(not contains_emoji(lbl) for row in tg_btns_plain for lbl, _ in row)

    # Discord Embed clamping: <= 1024/field, <= 5800 total, crimson for SHORT, interactive buttons!
    dc_payload = render_discord_brief_embed(brief)
    embed = dc_payload["embeds"][0]
    assert embed["color"] == PENTAGON_COLOR_SHORT
    assert "BLUF" not in embed["description"]
    assert "零 Emoji" not in embed["footer"]["text"]
    assert "止损与后退策略" in [f["name"] for f in embed["fields"]]
    assert _embed_char_length(embed) <= DISCORD_TOTAL_EMBED_MAX
    for f in embed["fields"]:
        assert len(f["value"]) <= DISCORD_FIELD_MAX
    assert len(dc_payload["components"]) == 2
    assert len(dc_payload["components"][0]["components"]) == 4
    assert dc_payload["components"][0]["components"][0]["custom_id"] == "ft_ap:SIG-ARB1:100"
    assert dc_payload["components"][1]["components"][0]["custom_id"] == "ft_rj:SIG-ARB1"
    assert dc_payload["components"][1]["components"][1]["custom_id"] == "ft_rf:SIG-ARB1"


def test_parse_position_size_aliases_and_notification():
    assert parse_position_size_arg("100%") == (1.0, None)
    assert parse_position_size_arg("all") == (1.0, None)
    assert parse_position_size_arg("75%") == (0.75, None)
    assert parse_position_size_arg("3/4") == (0.75, None)
    assert parse_position_size_arg("4/3") == (0.75, None)
    assert parse_position_size_arg("50%") == (0.5, None)
    assert parse_position_size_arg("1/2") == (0.5, None)
    assert parse_position_size_arg("25%") == (0.25, None)
    assert parse_position_size_arg("1/4") == (0.25, None)
    assert parse_position_size_arg("25") == (None, 25.0)
    with pytest.raises(ValueError):
        parse_position_size_arg("-5")
    with pytest.raises(ValueError):
        parse_position_size_arg("invalid")

    msg = format_pentagon_notification(
        title="🚀 SIG-7F2A 执行回报",
        bluf="✅ 订单已提交至交易所 💰",
        fields={"交易对": "BTC/USDT:USDT", "状态": "🔥 已批准"},
        risk="⚠️ 硬止损 STOP_MARKET 生效",
        action="无后续操作",
        disable_emoji=True,
    )
    assert contains_emoji(msg) is False
    assert "BLUF" not in msg
    assert "时间:" in msg
    assert "风控提示:" in msg


# --- 2. SignalApprovalManager Lifecycle, 4-Tier Sizing & Min-Notional Guard ---


def test_approval_manager_dedup_cooldown_ttl_and_min_notional_preserves_pending():
    cfg = {
        "manual_approval_required": True,
        "approval_ttl_secs": 120,
        "approval_cooldown_secs": 300,
        "tradable_balance_ratio": 0.99,  # Clamped to 0.95 safety cushion
        "timeframe": "5m",
    }
    mock_rpc_mgr = MagicMock()
    mgr = SignalApprovalManager(cfg, rpc_manager=mock_rpc_mgr)
    t0 = datetime(2026, 12, 16, 9, 0, 0, tzinfo=UTC)

    sig1, created1 = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87000.0,
        stake_amount=18.0,
        leverage=3.0,
        available_margin=37.03,
        min_notional=50.0,
        reasoning="🔥 突破信号 ✅",
        now=t0,
    )
    assert created1 is True and sig1 is not None
    assert len(sig1.sizing_options) == 4
    # 37.03 * 0.95 * 0.25 = 8.79 USDT -> notional 26.37 < 50.0 min_notional
    assert sig1.sizing_options[0]["meets_min_notional"] is True
    assert sig1.sizing_options[3]["meets_min_notional"] is False
    assert "止损与后退策略" in sig1.brief_text
    assert "BLUF" not in sig1.brief_text

    # Undersized 1/4 tier MUST fail min-notional check AND KEEP signal pending!
    fake_rpc = MagicMock()
    fake_rpc._freqtrade = SimpleNamespace(
        wallets=SimpleNamespace(get_free=lambda _: 37.03),
        exchange=SimpleNamespace(markets={"BTC/USDT:USDT": {"limits": {"cost": {"min": 50.0}}}}),
    )
    ok_small, sig_still_pending, detail_small = mgr.approve_and_execute(
        sig1.id,
        rpc=fake_rpc,
        position_fraction=0.25,
        now=t0 + timedelta(seconds=10),
    )
    assert ok_small is False
    assert sig_still_pending is sig1
    assert sig1.status == "pending"
    assert len(mgr.get_pending(now=t0 + timedelta(seconds=10))) == 1
    assert "低于" in detail_small
    assert fake_rpc._rpc_force_entry.call_count == 0

    # Immediately approve SAME signal with 50% tier -> succeeds (17.59*3 = 52.77 >= 50)
    fake_rpc._rpc_force_entry.return_value = SimpleNamespace(id=88)
    ok_half, sig_done, detail_half = mgr.approve_and_execute(
        sig1.id,
        rpc=fake_rpc,
        position_fraction=0.5,
        now=t0 + timedelta(seconds=15),
    )
    assert ok_half is True
    assert sig_done is not None and sig_done.status == "approved"
    assert sig_done.executed_trade_id == 88
    assert sig_done.stake_amount == pytest.approx(17.59, abs=0.01)
    assert contains_emoji(detail_half) is False

    # Cooldown suppresses duplicate submission until 300s elapsed
    suppressed, created_sup = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87100.0,
        now=t0 + timedelta(seconds=100),
    )
    assert created_sup is False and suppressed is None

    # After cooldown expires (301s), fresh signal created and expires after TTL
    sig_new, created_new = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87200.0,
        now=t0 + timedelta(seconds=301),
    )
    assert created_new is True and sig_new is not None
    state = mgr.list_state(now=t0 + timedelta(seconds=500))
    assert state["pending"] == []
    assert any(r["id"] == sig_new.id and r["status"] == "expired" for r in state["recent"])


def test_approval_manager_single_use_tokens_and_reject():
    cfg = {"manual_approval_required": True, "approval_ttl_secs": 300}
    mock_rpc_mgr = MagicMock()
    mgr = SignalApprovalManager(cfg, rpc_manager=mock_rpc_mgr)
    t0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)

    tok = mgr.authorize_token("SIG-ABCD", pair="BTC/USDT:USDT", side="long", ttl_secs=30, now=t0)
    assert tok == "approved:SIG-ABCD"
    assert mgr.consume_token(tok, pair="ETH/USDT:USDT", side="long", now=t0) is False
    assert mgr.consume_token(tok, pair="BTC/USDT:USDT", side="short", now=t0) is False
    assert mgr.consume_token(tok, pair="BTC/USDT:USDT", side="long", now=t0) is True
    assert mgr.consume_token(tok, pair="BTC/USDT:USDT", side="long", now=t0) is False

    tok_exp = mgr.authorize_token("SIG-DEAD", pair="BTC/USDT:USDT", side="long", ttl_secs=5, now=t0)
    assert (
        mgr.consume_token(
            tok_exp, pair="BTC/USDT:USDT", side="long", now=t0 + timedelta(seconds=10)
        )
        is False
    )

    sig_exit, _ = mgr.submit_signal(
        kind="exit",
        pair="ETH/USDT:USDT",
        side="short",
        trade_id=12,
        ref_price=3100.0,
        now=t0,
    )
    assert sig_exit is not None
    ok_rej, rej_sig, rej_detail = mgr.reject_signal(sig_exit.id, note="继续持有", now=t0)
    assert ok_rej is True
    assert rej_sig is not None and rej_sig.status == "rejected"
    assert contains_emoji(rej_detail) is False
    assert contains_emoji(mock_rpc_mgr.send_msg.call_args[0][0]["msg"]) is False


# --- 3. Fail-Closed Strategy Entry & Exit Gates (QwenBinancePerpsStrategy) ---


def _build_strategy(
    *,
    manual_approval_required: bool = True,
    llm_enabled: bool = True,
    runmode: RunMode = RunMode.DRY_RUN,
    decision: LLMDecision | None = None,
):
    StrategyCls = _load_qwen_strategy_class()
    config = {
        "manual_approval_required": manual_approval_required,
        "approval_ttl_secs": 300,
        "approval_cooldown_secs": 300,
        "stake_currency": "USDT",
        "max_open_trades": 2,
        "timeframe": "5m",
        "llm": {"enabled": llm_enabled},
    }
    strat = StrategyCls(config)
    mgr = SignalApprovalManager(config)

    dp = MagicMock()
    dp.runmode = runmode
    dp.get_approval_manager.return_value = mgr
    dp._exchange = SimpleNamespace(
        markets={"BTC/USDT:USDT": {"limits": {"cost": {"min": 50.0}}}}
    )
    df = pd.DataFrame(
        [{"ema_fast": 87500.0, "ema_slow": 87100.0, "rsi": 61.4, "adx": 28.7, "atr": 312.4}]
    )
    dp.get_analyzed_dataframe.return_value = (df, datetime.now(UTC))
    if decision is None:
        decision = LLMDecision(
            pair="BTC/USDT:USDT",
            action="long",
            confidence=0.78,
            risk_scale=0.8,
            reason="🔥 顺势突破, 动量延续 ✅",
            trace_id="trace-001",
            timestamp_utc=datetime.now(UTC),
            candle_ts=1700000000,
            prompt_version="v1",
            prompt_hash="abcd1234",
            provider_id="qwen-g4",
            error_class=ErrorClass.NONE,
            is_actionable=True,
        )
    dp.get_llm_decision.return_value = decision
    strat.dp = dp
    strat.wallets = MagicMock()
    strat.wallets.get_free.return_value = 37.03
    return strat, mgr, dp


def test_strategy_confirm_trade_entry_fail_closed():
    now = datetime.now(UTC)
    strat, mgr, dp = _build_strategy(manual_approval_required=True, llm_enabled=True)

    # 1. Automatic signal -> MUST return False and emit protocol-backed Pentagon brief
    allowed = strat.confirm_trade_entry(
        pair="BTC/USDT:USDT",
        order_type="limit",
        amount=0.0006,
        rate=87420.5,
        time_in_force="GTC",
        current_time=now,
        entry_tag="ta_ema_momentum_long",
        side="long",
    )
    assert allowed is False
    pending = mgr.get_pending()
    assert len(pending) == 1
    sig = pending[0]
    assert sig.strategy_name == "QwenBinancePerpsStrategy"
    assert sig.available_margin == pytest.approx(37.03, abs=0.01)
    assert len(sig.sizing_options) == 4
    assert len(sig.situation_metrics) >= 4
    assert "EMA9 > EMA21" in sig.ta_summary
    assert "37.03 USDT" in sig.account_summary
    assert "止损与后退策略" in sig.brief_text
    assert sig.retreat_plan is not None
    assert "EMA21" in sig.retreat_plan.invalidation_exit
    dp.record_llm_gate_outcome.assert_called_once()
    assert dp.record_llm_gate_outcome.call_args.kwargs["gate_outcome"] == "pending_approval"

    # 2. Forged token -> MUST return False and NOT create another brief
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag="approved:SIG-FAKE",
            side="long",
        )
        is False
    )
    assert len(mgr.get_pending()) == 1

    # 3. Valid authorized token -> returns True ONCE, then reuse MUST return False
    token = mgr.authorize_token(sig.id, pair="BTC/USDT:USDT", side="long")
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag=token,
            side="long",
        )
        is True
    )
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag=token,
            side="long",
        )
        is False
    )

    # 4. Bare entry_tag="force_entry" WITHOUT an RPC permit MUST fail closed!
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag="force_entry",
            side="long",
        )
        is False
    )

    # 4b. Scoped RPC force-entry permit works ONCE, then reuse MUST return False!
    fe_permit = mgr.authorize_force_entry("BTC/USDT:USDT", "long")
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag="force_entry",
            side="long",
        )
        is True
    )
    assert (
        strat.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.0006,
            rate=87420.5,
            time_in_force="GTC",
            current_time=now,
            entry_tag="force_entry",
            side="long",
        )
        is False
    )
    mgr.revoke_force_entry(fe_permit)

    # 4c. custom_stake_amount preserves exact operator stake for approved:* and RPC force_entry
    tok_stake = mgr.authorize_token(sig.id, pair="BTC/USDT:USDT", side="long")
    assert (
        strat.custom_stake_amount(
            pair="BTC/USDT:USDT",
            current_time=now,
            current_rate=87420.5,
            proposed_stake=28.5,
            min_stake=5.0,
            max_stake=100.0,
            leverage=3.0,
            entry_tag=tok_stake,
            side="long",
        )
        == 28.5
    )
    mgr.revoke_token(tok_stake)
    # Normal auto signal IS scaled by dec.risk_scale (0.8)
    assert strat.custom_stake_amount(
        pair="BTC/USDT:USDT",
        current_time=now,
        current_rate=87420.5,
        proposed_stake=28.5,
        min_stake=5.0,
        max_stake=100.0,
        leverage=3.0,
        entry_tag="ta_ema_momentum_long",
        side="long",
    ) == pytest.approx(22.8, abs=0.01)

    # 5. Even with LLM disabled, automatic signal MUST still return False
    strat_nollm, mgr_nollm, _ = _build_strategy(manual_approval_required=True, llm_enabled=False)
    assert (
        strat_nollm.confirm_trade_entry(
            pair="ETH/USDT:USDT",
            order_type="limit",
            amount=0.01,
            rate=3100.0,
            time_in_force="GTC",
            current_time=now,
            entry_tag="ta_ema_momentum_long",
            side="long",
        )
        is False
    )
    assert len(mgr_nollm.get_pending()) == 1

    # 6. Backtesting mode is unaffected
    strat_bt, _, _ = _build_strategy(manual_approval_required=True, runmode=RunMode.BACKTEST)
    assert (
        strat_bt.confirm_trade_entry(
            pair="BTC/USDT:USDT",
            order_type="limit",
            amount=0.001,
            rate=87000.0,
            time_in_force="GTC",
            current_time=now,
            entry_tag="ta_ema_momentum_long",
            side="long",
        )
        is True
    )


def test_strategy_confirm_trade_exit_blocks_auto_and_preserves_stoploss():
    now = datetime.now(UTC)
    strat, mgr, _ = _build_strategy(manual_approval_required=True, llm_enabled=True)
    fake_trade = SimpleNamespace(
        id=9,
        pair="BTC/USDT:USDT",
        is_short=False,
        stake_amount=18.0,
        leverage=3.0,
        stop_loss=84797.89,
    )

    for allowed_reason in (
        "stop_loss",
        "stoploss_on_exchange",
        "trailing_stop_loss",
        "emergency_exit",
        "liquidation",
    ):
        assert (
            strat.confirm_trade_exit(
                pair="BTC/USDT:USDT",
                trade=fake_trade,  # type: ignore[arg-type]
                order_type="market",
                amount=0.0006,
                rate=85000.0,
                time_in_force="GTC",
                exit_reason=allowed_reason,
                current_time=now,
            )
            is True
        )
    assert len(mgr.get_pending()) == 0

    # Bare/spoofed "force_exit" WITHOUT an RPC exit permit MUST fail closed!
    assert (
        strat.confirm_trade_exit(
            pair="BTC/USDT:USDT",
            trade=fake_trade,  # type: ignore[arg-type]
            order_type="market",
            amount=0.0006,
            rate=85000.0,
            time_in_force="GTC",
            exit_reason="force_exit",
            current_time=now,
        )
        is False
    )
    assert len(mgr.get_pending()) == 1
    mgr._pending.clear()
    mgr._cooldowns.clear()

    # Scoped RPC force_exit permit succeeds ONCE, then reuse fails closed
    fx_permit = mgr.authorize_force_exit(9)
    assert (
        strat.confirm_trade_exit(
            pair="BTC/USDT:USDT",
            trade=fake_trade,  # type: ignore[arg-type]
            order_type="market",
            amount=0.0006,
            rate=85000.0,
            time_in_force="GTC",
            exit_reason="force_exit",
            current_time=now,
        )
        is True
    )
    mgr.revoke_force_exit(fx_permit)
    assert len(mgr.get_pending()) == 0

    for blocked_reason in ("exit_signal", "roi", "custom_exit", "llm_risk_exit"):
        assert (
            strat.confirm_trade_exit(
                pair="BTC/USDT:USDT",
                trade=fake_trade,  # type: ignore[arg-type]
                order_type="limit",
                amount=0.0006,
                rate=89000.0,
                time_in_force="GTC",
                exit_reason=blocked_reason,
                current_time=now,
            )
            is False
        )
    pending = mgr.get_pending()
    assert len(pending) == 1
    assert pending[0].kind == "exit" and pending[0].trade_id == 9
    assert "止损与后退策略" in pending[0].brief_text

    exit_tok = mgr.authorize_token(pending[0].id, kind="exit", pair="BTC/USDT:USDT", trade_id=9)
    assert (
        strat.confirm_trade_exit(
            pair="BTC/USDT:USDT",
            trade=fake_trade,  # type: ignore[arg-type]
            order_type="limit",
            amount=0.0006,
            rate=89000.0,
            time_in_force="GTC",
            exit_reason=exit_tok,
            current_time=now,
        )
        is True
    )
    assert (
        strat.confirm_trade_exit(
            pair="BTC/USDT:USDT",
            trade=fake_trade,  # type: ignore[arg-type]
            order_type="limit",
            amount=0.0006,
            rate=89000.0,
            time_in_force="GTC",
            exit_reason=exit_tok,
            current_time=now,
        )
        is False
    )


# --- 4. Discord Embed 2.0, Persistent Keep-Alive Session Pool & HTTP 429 Handling ---


def test_discord_pentagon_embed2_session_reuse_429_and_cleanup(default_conf, mocker):
    conf = default_conf.copy()
    conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "bot_token": "test-bot-token",
        "channel_id": "123456789012345678",
        "alert_channel_id": "987654321098765432",
        "disable_emoji": True,
        "brief_style": "pentagon",
        "strategy_msg": True,
        "warning": True,
    }
    discord = Discord(MagicMock(spec=RPC), conf)
    session_obj = discord._session
    ok_resp = MagicMock(status_code=200)
    ok_resp.raise_for_status = MagicMock()
    rate_limit_resp = MagicMock(status_code=429, headers={"Retry-After": "0.01"})

    session_post = mocker.patch.object(
        session_obj, "post", side_effect=[rate_limit_resp, ok_resp, ok_resp]
    )
    session_close = mocker.patch.object(session_obj, "close")

    # 1. Approval brief uses persistent Session, recovers from HTTP 429, sends Embed 2.0
    sig = _make_sample_signal(kind="entry", side="long")
    discord.send_msg(
        {
            "type": RPCMessageType.STRATEGY_MSG,
            "msg": sig.brief_text,
            "approval_signal": sig.to_dict(),
        }
    )
    assert session_post.call_count == 2  # 429 + retry succeeded
    assert session_post.call_args.kwargs["timeout"] == (3.0, 10.0)
    sent_payload = session_post.call_args.kwargs["json"]
    embed = sent_payload["embeds"][0]
    assert embed["color"] == PENTAGON_COLOR_LONG
    assert "做多 BTC/USDT:USDT · 5m" in embed["title"]
    assert "BLUF" not in embed["description"]
    assert embed["fields"][0]["inline"] is True
    assert embed["fields"][1]["inline"] is True
    assert embed["fields"][2]["inline"] is True
    assert embed["fields"][3]["name"] == "止损与后退策略"
    assert "四档仓位" in embed["fields"][4]["name"]
    assert "编号 SIG-7F2A" in embed["footer"]["text"]
    assert "有效至 2026-12-16 " in embed["footer"]["text"]
    assert "零 Emoji" not in embed["footer"]["text"]
    assert len(sent_payload["components"]) == 2
    assert contains_emoji(embed["title"]) is False
    assert contains_emoji(embed["description"]) is False
    assert all(
        not contains_emoji(f["name"]) and not contains_emoji(f["value"]) for f in embed["fields"]
    )

    # 2. Second send reuses the exact same Session instance & routes WARNING to alert channel
    discord.send_msg({"type": RPCMessageType.WARNING, "status": "🚨 🔥 保证金预警 ⚠️"})
    assert discord._session is session_obj
    assert session_post.call_count == 3
    assert "987654321098765432" in session_post.call_args.args[0]
    warn_embed = session_post.call_args.kwargs["json"]["embeds"][0]
    assert warn_embed["color"] == PENTAGON_COLOR_ALERT
    assert "BLUF" not in warn_embed["description"]
    assert "零 Emoji" not in warn_embed["footer"]["text"]
    assert contains_emoji(warn_embed["title"]) is False
    assert all(not contains_emoji(f["value"]) for f in warn_embed["fields"])

    # 3. cleanup() closes persistent Keep-Alive session
    discord.cleanup()
    session_close.assert_called_once()

    # 4. Exit brief uses amber color; Pentagon test embed uses navy blue & zero emoji
    exit_embed = render_discord_brief_embed(_make_sample_signal(kind="exit", trade_id=5))["embeds"][
        0
    ]
    assert exit_embed["color"] == PENTAGON_COLOR_EXIT
    test_embed = _build_discord_test_embed(
        "primary",
        "🔥 测试连通性 ✅",
        "BinanceBot",
        disable_emoji=True,
        brief_style="pentagon",
    )["embeds"][0]
    assert test_embed["color"] == PENTAGON_COLOR_SYSTEM
    assert contains_emoji(test_embed["title"]) is False
    assert contains_emoji(test_embed["description"]) is False


# --- 5. RPCManager PriorityQueue P0 Preemption ---


def test_rpc_manager_priority_queue_delivers_p0_ahead_of_p2(default_conf, tmp_path, mocker):
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["telegram"] = {"enabled": False, "token": "", "chat_id": ""}
    conf["discord"] = {"enabled": False}
    conf["webhook"] = {"enabled": False}
    conf.pop("api_server", None)

    ftbot = get_patched_freqtradebot(mocker, conf)
    rpc_mgr = RPCManager(ftbot)

    gate = threading.Event()
    started = threading.Event()
    received: list[str] = []

    class _OrderedProbeHandler(RPCHandler):
        _use_queue = True

        def __init__(self, rpc_obj, cfg):
            super().__init__(rpc_obj, cfg)

        def cleanup(self) -> None:
            pass

        def send_msg(self, msg) -> None:
            label = str(msg.get("label") or msg["type"].value)
            if label == "blocker":
                started.set()
                gate.wait(timeout=5.0)
                return
            received.append(label)

    probe = _OrderedProbeHandler(rpc_mgr._rpc, conf)
    rpc_mgr._register(probe)
    try:
        # Hold worker thread busy while we enqueue P2, P1, and P0 messages
        rpc_mgr.send_msg({"type": RPCMessageType.STATUS, "status": "hold", "label": "blocker"})  # type: ignore[typeddict-unknown-key]
        assert started.wait(timeout=3.0)

        rpc_mgr.send_msg({"type": RPCMessageType.STATUS, "status": "routine", "label": "p2_status"})  # type: ignore[typeddict-unknown-key]
        rpc_mgr.send_msg(
            {
                "type": RPCMessageType.WARNING,
                "status": "warn",
                "label": "p1_warning",
            }  # type: ignore[typeddict-unknown-key]
        )
        rpc_mgr.send_msg(
            {
                "type": RPCMessageType.STRATEGY_MSG,
                "msg": "brief",
                "approval_signal": {"id": "SIG-FAST"},
                "label": "p0_approval",
            }  # type: ignore[typeddict-unknown-key]
        )
        rpc_mgr.send_msg(
            {
                "type": RPCMessageType.LIQUIDATION_WARNING,
                "status": "liq",
                "label": "p0_liquidation",
            }  # type: ignore[typeddict-unknown-key]
        )

        gate.set()
        rpc_mgr.flush()
    finally:
        rpc_mgr.cleanup()

    assert received == ["p0_approval", "p0_liquidation", "p1_warning", "p2_status"]


# --- 6. Telegram Native HTML Brief, 4-Tier Inline Buttons, Instant Ack & Commands ---


async def test_telegram_pentagon_html_4tier_buttons_and_instant_ack(default_conf, mocker):
    conf = default_conf.copy()
    conf["manual_approval_required"] = True
    conf["telegram"]["disable_emoji"] = True
    conf["telegram"]["brief_style"] = "pentagon"

    telegram, ftbot, _ = get_telegram_testobject(mocker, conf)
    mgr = ftbot.approval_manager

    # 1. Existing formatted messages contain ZERO emoji when disable_emoji=True
    entry_msg = telegram.compose_message(
        {
            "type": RPCMessageType.ENTRY_FILL,
            "trade_id": 1,
            "buy_tag": None,
            "enter_tag": "ta_ema_momentum_long",
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "base_currency": "BTC",
            "quote_currency": "USDT",
            "leverage": 3.0,
            "direction": "Long",
            "limit": 87420.5,
            "order_rate": 87420.5,
            "open_rate": 87420.5,
            "order_type": "limit",
            "stake_amount": 18.0,
            "stake_currency": "USDT",
            "fiat_currency": None,
            "amount": 0.0006,
            "open_date": datetime.now(UTC),
            "current_rate": 87420.5,
            "sub_trade": False,
        }
    )
    assert entry_msg is not None and contains_emoji(entry_msg) is False

    # 2. Approval brief renders native Telegram HTML + 2-row 4-tier inline keyboard
    sig, created = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87420.5,
        stake_amount=18.0,
        leverage=3.0,
        available_margin=40.0,
        min_notional=50.0,
        entry_tag="ta_ema_momentum_long",
        ta_summary="EMA9 > EMA21 | RSI(14)=61.4",
    )
    assert created is True and sig is not None

    send_mock = mocker.patch.object(telegram, "_send_msg", new=AsyncMock())
    mocker.patch(
        "freqtrade.rpc.telegram.asyncio.run_coroutine_threadsafe",
        side_effect=lambda coro, loop: coro.close(),
    )
    telegram.send_msg(
        {
            "type": RPCMessageType.STRATEGY_MSG,
            "msg": sig.brief_text,
            "approval_signal": sig.to_dict(),
        }
    )
    assert send_mock.call_count == 1
    sent_text = send_mock.call_args.args[0]
    sent_kwargs = send_mock.call_args.kwargs
    assert sent_kwargs["parse_mode"] == ParseMode.HTML
    assert "<blockquote expandable>" in sent_text
    assert "止损与后退策略" in sent_text
    assert "BLUF" not in sent_text
    assert "EMA9 &gt; EMA21" in sent_text
    assert contains_emoji(sent_text) is False
    kb = sent_kwargs["keyboard"]
    assert len(kb) == 3
    # 1/4 tier (28.50 < 50.0) is omitted and replaced with explicit min executable option
    assert [btn.callback_data for row in kb[:2] for btn in row] == [
        f"approve_sig__{sig.id}__100",
        f"approve_sig__{sig.id}__75",
        f"approve_sig__{sig.id}__50",
        f"approve_sig__{sig.id}__min",
    ]
    assert "最小 16.67U" in kb[1][1].text
    assert kb[2][0].callback_data == f"reject_sig__{sig.id}"
    assert all(not contains_emoji(btn.text) for row in kb for btn in row)

    # 3. Inline 1/4 button fails min_notional, instantly answers query, keeps signal pending
    chat = Chat(id=int(conf["telegram"]["chat_id"]), type="private")
    user = User(id=12345, first_name="Ops", is_bot=False)
    send_mock.reset_mock()
    mocker.patch.object(ftbot.wallets, "get_free", return_value=40.0)
    query_small = MagicMock(spec=CallbackQuery)
    query_small.data = f"approve_sig__{sig.id}__25"
    query_small.message = Message(message_id=2, date=datetime.now(UTC), chat=chat)
    query_small.answer = AsyncMock()
    query_small.edit_message_text = AsyncMock()
    await telegram._approve_signal_inline(
        Update(update_id=2, callback_query=query_small), SimpleNamespace(args=[])
    )
    query_small.answer.assert_awaited_once_with("已收到指令, 正在校验并执行...")
    query_small.edit_message_text.assert_not_awaited()
    assert sig.status == "pending"
    assert send_mock.call_count == 1
    assert "仓位校验未通过" in send_mock.call_args.args[0]

    # 4. /approve SIG-XXXX 4/3 (alias for 3/4 = 75%) succeeds!
    send_mock.reset_mock()
    force_entry_mock = mocker.patch.object(
        telegram._rpc, "_rpc_force_entry", return_value=SimpleNamespace(id=55)
    )
    update = Update(
        update_id=3,
        message=Message(message_id=3, date=datetime.now(UTC), chat=chat, from_user=user),
    )
    await telegram._approve_signal(update, SimpleNamespace(args=[sig.id, "4/3"]))
    assert force_entry_mock.call_count == 1
    assert force_entry_mock.call_args.kwargs["stake_amount"] == pytest.approx(28.5, abs=0.01)
    assert force_entry_mock.call_args.kwargs["enter_tag"] == f"approved:{sig.id}"
    assert "[已批准]" in send_mock.call_args.args[0]
    assert contains_emoji(send_mock.call_args.args[0]) is False

    # 5. Inline reject callback answers immediately & edits message
    sig2, _ = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        ref_price=3100.0,
        stake_amount=15.0,
        leverage=2.0,
    )
    assert sig2 is not None
    query_rej = MagicMock(spec=CallbackQuery)
    query_rej.data = f"reject_sig__{sig2.id}"
    query_rej.message = Message(message_id=4, date=datetime.now(UTC), chat=chat)
    query_rej.answer = AsyncMock()
    query_rej.edit_message_text = AsyncMock()
    await telegram._reject_signal_inline(
        Update(update_id=4, callback_query=query_rej), SimpleNamespace(args=[])
    )
    query_rej.answer.assert_awaited_once_with("已收到驳回指令, 正在处理...")
    query_rej.edit_message_text.assert_awaited_once()
    edited_txt = query_rej.edit_message_text.call_args.kwargs["text"]
    assert "[已驳回]" in edited_txt
    assert contains_emoji(edited_txt) is False


# --- 7. REST API Endpoints (/api/v1/approvals), Config Schema & Spec Doc ---


@pytest.fixture
def approval_api_client(default_conf, tmp_path, mocker):
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["runmode"] = RunMode.DRY_RUN
    conf["manual_approval_required"] = True
    conf["approval_ttl_secs"] = 300
    conf["approval_cooldown_secs"] = 300
    conf["telegram"] = {"enabled": False, "token": "", "chat_id": ""}
    conf["api_server"] = {
        "enabled": True,
        "listen_ip_address": "127.0.0.1",
        "listen_port": 8080,
        "CORS_origins": ["http://example.com"],
        "jwt_secret_key": _JWT_SECRET_KEY,
        "username": _TEST_USER,
        "password": _TEST_PASS,
    }
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())
    ftbot = get_patched_freqtradebot(mocker, conf)
    rpc_manager = RPCManager(ftbot)
    ftbot.rpc = rpc_manager
    ftbot.approval_manager.attach_rpc_manager(rpc_manager)
    apiserver = next(mod for mod in rpc_manager.registered_modules if mod.name == "apiserver")
    try:
        with TestClient(apiserver.app) as client:
            yield ftbot, rpc_manager, client
    finally:
        rpc_manager.cleanup()
        ApiServer.shutdown()


def test_approvals_rest_api_contract_and_4tier_actions(approval_api_client, mocker):
    ftbot, rpc_manager, client = approval_api_client
    mgr = ftbot.approval_manager

    assert client.get("/api/v1/approvals").status_code == 401

    sig, created = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87420.5,
        stake_amount=18.0,
        leverage=3.0,
        available_margin=40.0,
        min_notional=50.0,
        stoploss_price=84797.89,
        take_profit_price=90043.12,
        entry_tag="ta_ema_momentum_long",
        confidence=0.74,
        risk_scale=0.8,
        reasoning="🔥 突破确认 ✅",
        trace_id="093b2873",
        ta_summary="EMA9 > EMA21 | RSI(14)=61.4 | ADX(14)=28.7 | ATR=312.4",
        account_summary="可用保证金 40.00 USDT | 当前持仓 0/2",
    )
    assert created is True and sig is not None

    resp = client.get("/api/v1/approvals", headers=_auth_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["manual_approval_required"] is True
    assert len(body["pending"]) == 1
    item = body["pending"][0]
    assert set(item.keys()) == _CONTRACT_SIGNAL_KEYS
    assert item["available_margin"] == 40.0
    assert len(item["sizing_options"]) == 4
    assert item["retreat_plan"] is not None
    assert "止损与后退策略" in item["brief_text"]

    # POST approve with position_fraction=0.75 computes live stake & executes
    mocker.patch.object(ftbot.wallets, "get_free", return_value=40.0)
    force_entry_mock = mocker.patch.object(
        rpc_manager._rpc, "_rpc_force_entry", return_value=SimpleNamespace(id=101)
    )
    app_resp = client.post(
        f"/api/v1/approvals/{sig.id}/approve",
        headers=_auth_headers(),
        json={"position_fraction": 0.75, "note": "web_ui"},
    )
    assert app_resp.status_code == 200
    app_body = app_resp.json()
    assert app_body["ok"] is True
    assert app_body["signal"]["status"] == "approved"
    assert app_body["signal"]["executed_trade_id"] == 101
    assert app_body["signal"]["stake_amount"] == pytest.approx(28.5, abs=0.01)
    assert contains_emoji(app_body["detail"]) is False
    assert force_entry_mock.call_args.kwargs["order_side"] == SignalDirection.LONG
    assert force_entry_mock.call_args.kwargs["enter_tag"] == f"approved:{sig.id}"

    # Re-approving returns ok=False; unknown returns 404
    assert (
        client.post(f"/api/v1/approvals/{sig.id}/approve", headers=_auth_headers()).json()["ok"]
        is False
    )
    assert (
        client.post("/api/v1/approvals/SIG-0000/reject", headers=_auth_headers()).status_code == 404
    )

    # Reject exit signal
    sig_exit, _ = mgr.submit_signal(
        kind="exit", pair="SOL/USDT:USDT", side="long", trade_id=8, ref_price=180.5
    )
    assert sig_exit is not None
    rej_resp = client.post(
        f"/api/v1/approvals/{sig_exit.id}/reject",
        headers=_auth_headers(),
        json={"note": "继续持有"},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["ok"] is True
    assert rej_resp.json()["signal"]["status"] == "rejected"

    # RPC._force_entry_validations allows human-approved token even if force_entry_enable=False
    ftbot.config["force_entry_enable"] = False
    ftbot.state = ftbot.state.RUNNING
    tok = mgr.authorize_token("SIG-LIVE", pair="ETH/BTC", side="long")
    with pytest.raises(RPCException, match="Force_entry not enabled"):
        rpc_manager._rpc._force_entry_validations("ETH/BTC", enter_tag="force_entry")
    rpc_manager._rpc._force_entry_validations("ETH/BTC", enter_tag=tok)


def test_config_schema_and_formal_spec_doc_zero_emoji(default_conf):
    conf = default_conf.copy()
    conf["manual_approval_required"] = True
    conf["approval_ttl_secs"] = 300
    conf["approval_cooldown_secs"] = 180
    conf["telegram"] = {
        "enabled": True,
        "token": "123:abc",
        "chat_id": "12345",
        "disable_emoji": True,
        "brief_style": "pentagon",
    }
    conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "disable_emoji": True,
        "brief_style": "pentagon",
    }
    validated = validate_config_schema(conf)
    assert validated["manual_approval_required"] is True
    assert validated["telegram"]["brief_style"] == "pentagon"
    assert validated["discord"]["brief_style"] == "pentagon"

    spec_path = Path(__file__).resolve().parents[2] / "docs" / "PENTAGON_NOTIFICATION_SPEC.md"
    assert spec_path.exists()
    spec_text = spec_path.read_text(encoding="utf-8")
    assert "零 Emoji 规范" not in spec_text
    assert "BLUF" not in spec_text
    assert "YYYY-MM-DD HH:MM:SS" in spec_text
    assert "RetreatPlan" in spec_text
    assert "PriorityQueue" in spec_text
    assert "DecisionBriefPayload" in spec_text


# --- 8. Hostile Carbon Adversarial Audit Regression Tests ---


def test_audit_freqtradebot_fail_closed_pos_adjust_and_stoploss_ordering(
    default_conf, tmp_path, mocker
):
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["runmode"] = RunMode.DRY_RUN
    conf["manual_approval_required"] = True
    ftbot = get_patched_freqtradebot(mocker, conf)

    # 1. Unhandled exception in confirm_trade_entry MUST fail closed (default_retval=False)
    mocker.patch.object(
        ftbot.strategy, "confirm_trade_entry", side_effect=RuntimeError("boom")
    )
    create_order_mock = mocker.patch.object(ftbot.exchange, "create_order")
    mocker.patch.object(
        ftbot, "get_valid_enter_price_and_stake", return_value=(100.0, 10.0, 1.0)
    )
    assert (
        ftbot.execute_entry("ETH/BTC", 10.0, 100.0, mode="pos_adjust", enter_tag="auto")
        is False
    )
    assert create_order_mock.call_count == 0

    # 2. execute_trade_exit: confirm_trade_exit runs BEFORE cancel_stoploss_on_exchange,
    #    blocks sub_trade_amt, and neutralizes spoofed custom_exit="stop_loss"
    cancel_sl_mock = mocker.patch.object(ftbot, "cancel_stoploss_on_exchange")
    seen_reasons: list[str] = []

    def _deny_exit(**kwargs):
        seen_reasons.append(str(kwargs["exit_reason"]))
        return False

    mocker.patch.object(ftbot.strategy, "confirm_trade_exit", side_effect=_deny_exit)
    fake_trade = SimpleNamespace(
        id=5,
        pair="ETH/BTC",
        amount=1.0,
        is_short=False,
        exit_side="sell",
        leverage=1.0,
        open_rate=100.0,
        open_date_utc=datetime.now(UTC),
        date_last_filled_utc=datetime.now(UTC),
        has_open_orders=False,
        calc_profit_ratio=lambda r: 0.01,
        set_funding_fees=lambda *a, **kw: None,
    )
    mocker.patch.object(ftbot, "_safe_exit_amount", return_value=0.5)
    res = ftbot.execute_trade_exit(
        fake_trade,  # type: ignore[arg-type]
        101.0,
        ExitCheckTuple(exit_type=ExitType.CUSTOM_EXIT, exit_reason="stop_loss"),
        sub_trade_amt=0.5,
    )
    assert res is False
    assert seen_reasons == ["strategy_signal:stop_loss"]
    assert cancel_sl_mock.call_count == 0


def test_audit_inflight_double_click_trade_sync_and_rollback(mocker):
    cfg = {"manual_approval_required": True, "approval_ttl_secs": 300}
    mgr = SignalApprovalManager(cfg)
    sig, _ = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=87000.0,
        stake_amount=18.0,
        leverage=3.0,
        available_margin=40.0,
    )
    assert sig is not None

    entered = threading.Event()
    release = threading.Event()
    fake_rpc = MagicMock()
    fake_rpc._freqtrade = SimpleNamespace(
        wallets=SimpleNamespace(
            get_free=lambda _: 40.0,
            get_available_stake_amount=lambda: 30.0,  # Caps live free margin at 30.0!
        ),
        exchange=SimpleNamespace(markets={}),
    )

    def _slow_entry(*args, **kwargs):
        entered.set()
        release.wait(timeout=3.0)
        return SimpleNamespace(id=99, stake_amount=27.5, leverage=2.5)

    fake_rpc._rpc_force_entry.side_effect = _slow_entry
    result_box: list[tuple] = []

    t = threading.Thread(
        target=lambda: result_box.append(
            mgr.approve_and_execute(sig.id, rpc=fake_rpc, position_fraction=1.0)
        )
    )
    t.start()
    assert entered.wait(timeout=3.0)

    # Concurrent double-click & reject while in-flight -> NOT missing (returns executing signal)
    ok_dup, sig_dup, msg_dup = mgr.approve_and_execute(sig.id, rpc=fake_rpc)
    assert ok_dup is False
    assert sig_dup is sig and sig_dup.status == "executing"
    assert "正在执行中" in msg_dup

    ok_rej, sig_rej, _ = mgr.reject_signal(sig.id)
    assert ok_rej is False and sig_rej is sig

    # list_state exposes in-flight executing signal; submit_signal deduplicates against it
    pending_list = mgr.list_state()["pending"]
    assert any(s["id"] == sig.id and s["status"] == "executing" for s in pending_list)
    dup_sub, created_sub = mgr.submit_signal(
        kind="entry", pair="BTC/USDT:USDT", side="long", ref_price=87050.0
    )
    assert created_sub is False and dup_sub is sig

    release.set()
    t.join(timeout=3.0)
    ok_main, sig_done, _ = result_box[0]
    assert ok_main is True and sig_done is not None
    # Capped by available_stake_amount=30.0 (<= 40.0*0.95=38.0), synced to actual trade 27.5
    sent_stake = fake_rpc._rpc_force_entry.call_args.kwargs["stake_amount"]
    assert sent_stake == pytest.approx(30.0, abs=0.01)
    assert sig_done.stake_amount == 27.5
    assert sig_done.leverage == 2.5
    assert sig_done.notional == 68.75

    # Failed execution triggers Trade.rollback()
    rollback_mock = mocker.patch("freqtrade.rpc.approval.Trade.rollback")
    sig_fail, _ = mgr.submit_signal(
        kind="entry", pair="SOL/USDT:USDT", side="short", ref_price=180.0, stake_amount=15.0
    )
    assert sig_fail is not None
    fake_rpc._rpc_force_entry.side_effect = RuntimeError("exchange down")
    ok_fail, _, _ = mgr.approve_and_execute(sig_fail.id, rpc=fake_rpc)
    assert ok_fail is False
    assert rollback_mock.call_count == 1


def test_audit_notifications_store_preserves_pentagon_and_emoji_flags(default_conf, tmp_path):
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "disable_emoji": True,
        "brief_style": "pentagon",
    }
    conf["telegram"] = {
        "enabled": True,
        "token": "123456:ABC-DEF",
        "chat_id": "999999",
        "disable_emoji": True,
        "brief_style": "pentagon",
    }
    save_discord_config(
        conf,
        {
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "tok-abc",
            "channel_id": "123456789012345678",
        },
    )
    save_telegram_config(
        conf,
        {
            "enabled": True,
            "token": "123456:ABC-DEF",
            "chat_id": "999999",
        },
    )
    apply_stored_notifications_to_config(conf)
    assert conf["discord"]["disable_emoji"] is True
    assert conf["discord"]["brief_style"] == "decision"
    assert conf["telegram"]["disable_emoji"] is True
    assert conf["telegram"]["brief_style"] == "decision"


async def test_audit_telegram_html_escape_overflow_pentagon_events_and_discord_429(
    default_conf, mocker
):
    # 1. Adversarial HTML entity expansion (6x via quotes/angle brackets) MUST stay <= 4000 chars
    heavy_entities = 'EMA9 < EMA21 & RSI < 30 ' + ('<"&>' * 500)
    brief = build_decision_brief(
        strategy_name="AdversarialStrategy",
        signal_id="SIG-HTML",
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        timeframe="5m",
        ref_price=87000.0,
        leverage=3.0,
        available_margin=50.0,
        bluf=heavy_entities,
        situation_metrics=[BriefMetric("信号", "EMA9 < EMA21 & RSI < 30", group="indicator")],
        assessment_points=[heavy_entities],
    )
    tg_html, _ = render_telegram_brief(brief, disable_emoji=True)
    assert len(tg_html) <= TELEGRAM_HTML_MAX
    assert contains_emoji(tg_html) is False
    assert "EMA9 &lt; EMA21 &amp; RSI &lt; 30" in tg_html

    # 2. Telegram brief_style="pentagon" formats standard events in clean Chinese HTML
    conf = default_conf.copy()
    conf["telegram"]["disable_emoji"] = True
    conf["telegram"]["brief_style"] = "pentagon"
    telegram, _, _ = get_telegram_testobject(mocker, conf)
    send_mock = mocker.patch.object(telegram, "_send_msg", new=AsyncMock())
    mocker.patch(
        "freqtrade.rpc.telegram.asyncio.run_coroutine_threadsafe",
        side_effect=lambda coro, loop: coro.close(),
    )
    telegram.send_msg({"type": RPCMessageType.WARNING, "status": "🚨 Margin < 10% & dropping"})
    assert send_mock.call_count == 1
    warn_html = send_mock.call_args.args[0]
    assert send_mock.call_args.kwargs["parse_mode"] == ParseMode.HTML
    assert "BLUF" not in warn_html
    assert "Margin &lt; 10% &amp; dropping" in warn_html
    assert contains_emoji(warn_html) is False

    # 2b. Telegram STRATEGY_MSG with STOP_MARKET renders via safe HTML (never raw Markdown)
    send_mock.reset_mock()
    exec_report = format_pentagon_notification(
        title="SIG-C97C 执行回报 — BNB/USDT:USDT",
        bluf="操作员已批准 SIG-C97C (平仓), 委托已提交至交易所 (持仓 #2)。",
        fields={"信号编号": "SIG-C97C", "交易对": "BNB/USDT:USDT"},
        risk="单次审批令牌已核销; 后续仓位受交易所原生 STOP_MARKET 硬止损保护。",
    )
    telegram.send_msg({"type": RPCMessageType.STRATEGY_MSG, "msg": exec_report})
    assert send_mock.call_count == 1
    assert send_mock.call_args.kwargs["parse_mode"] == ParseMode.HTML
    assert "STOP_MARKET" in send_mock.call_args.args[0]
    assert "<b>[测试模式] SIG-C97C 执行回报" in send_mock.call_args.args[0]

    # Even in default brief_style, structured operational reports stay on ParseMode.HTML
    send_mock.reset_mock()
    conf["telegram"]["brief_style"] = "default"
    telegram.send_msg({"type": RPCMessageType.STRATEGY_MSG, "msg": exec_report})
    assert send_mock.call_count == 1
    assert send_mock.call_args.kwargs["parse_mode"] == ParseMode.HTML
    assert "STOP_MARKET" in send_mock.call_args.args[0]

    # 2c. Telegram decision style extracts order_rate for ENTRY signals
    send_mock.reset_mock()
    conf["telegram"]["brief_style"] = "decision"
    telegram.send_msg(
        {
            "type": RPCMessageType.ENTRY,
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "leverage": 2.0,
            "order_rate": 87250.5,
            "amount": 0.001,
        }
    )
    assert send_mock.call_count == 1
    assert send_mock.call_args.kwargs["parse_mode"] == ParseMode.HTML
    assert "委托价格" in send_mock.call_args.args[0]
    assert "87250.5" in send_mock.call_args.args[0]

    # 3. Invalid callback pct_token rejected without executing
    send_mock.reset_mock()
    chat = Chat(id=int(conf["telegram"]["chat_id"]), type="private")
    q_bad = MagicMock(spec=CallbackQuery)
    q_bad.data = "approve_sig__SIG-XXXX__999"
    q_bad.message = Message(message_id=10, date=datetime.now(UTC), chat=chat)
    q_bad.answer = AsyncMock()
    await telegram._approve_signal_inline(
        Update(update_id=10, callback_query=q_bad), SimpleNamespace(args=[])
    )
    q_bad.answer.assert_awaited_once_with("无效的仓位档位参数。")
    assert send_mock.call_count == 1 and "参数错误" in send_mock.call_args.args[0]

    # 4. Discord malformed 429 Retry-After ("nan" / None headers) degrades safely
    assert Discord._parse_retry_after(SimpleNamespace(headers={"Retry-After": "nan"}), 0.1) == 0.25
    assert Discord._parse_retry_after(SimpleNamespace(headers={"Retry-After": "inf"}), 0.1) == 0.25
    assert Discord._parse_retry_after(SimpleNamespace(headers=None), 0.1) == 0.25


def test_zero_emoji_default_policy_and_source_guard(default_conf, tmp_path):
    """Enforce zero-emoji defaults across renderers, store defaults, and source files."""
    from pathlib import Path

    from freqtrade.rpc.api_server.api_notifications import _build_discord_test_embed
    from freqtrade.rpc.discord_gateway import DiscordInteractionGateway
    from freqtrade.rpc.notifications_store import get_effective_runtime

    sig = _make_sample_signal(reasoning="突破确认, 顺势做多")
    sig.reasoning = "\N{FIRE} 突破确认 \N{WHITE HEAVY CHECK MARK}"

    # 1. All custom brief/event renderers default to zero emoji without explicit disable_emoji=True
    plain = render_plain_brief(sig)
    assert contains_emoji(plain) is False

    tg_html, tg_buttons = render_telegram_brief(sig)
    assert contains_emoji(tg_html) is False
    assert all(not contains_emoji(lbl) for row in tg_buttons for lbl, _ in row)

    dc_payload = render_discord_brief_embed(sig, include_components=True)
    dc_embed = dc_payload["embeds"][0]
    assert contains_emoji(dc_embed["title"]) is False
    assert contains_emoji(dc_embed["description"]) is False
    assert all(
        not contains_emoji(f["name"]) and not contains_emoji(f["value"])
        for f in dc_embed["fields"]
    )
    assert all(
        not contains_emoji(btn["label"])
        for row in dc_payload["components"]
        for btn in row["components"]
    )

    test_embed = _build_discord_test_embed(
        "alert",
        "\N{WARNING SIGN} 连通测试 \N{WHITE HEAVY CHECK MARK}",
        "bot",
        brief_style="decision",
    )["embeds"][0]
    assert contains_emoji(test_embed["title"]) is False
    assert contains_emoji(test_embed["description"]) is False

    # 1b. Explicit disable_emoji=False honors the notification config switch bidirectionally
    tg_html_emoji, tg_btns_emoji = render_telegram_brief(sig, disable_emoji=False)
    assert contains_emoji(tg_html_emoji) is True
    assert any(contains_emoji(lbl) for row in tg_btns_emoji for lbl, _ in row)

    dc_emoji = render_discord_brief_embed(sig, include_components=True, disable_emoji=False)
    assert contains_emoji(dc_emoji["embeds"][0]["title"]) is True
    assert any(
        contains_emoji(btn["label"])
        for row in dc_emoji["components"]
        for btn in row["components"]
    )

    test_embed_emoji = _build_discord_test_embed(
        "alert",
        "连通测试",
        "bot",
        disable_emoji=False,
        brief_style="decision",
    )["embeds"][0]
    assert contains_emoji(test_embed_emoji["title"]) is True

    # 2. Store & Gateway defaults enforce disable_emoji=True
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["discord"] = {"enabled": False}
    conf["telegram"] = {"enabled": False, "token": "", "chat_id": ""}
    eff = get_effective_runtime(conf)
    assert eff["disable_emoji"] is True
    assert eff["discord"]["disable_emoji"] is True
    assert eff["telegram"]["disable_emoji"] is True

    gw = DiscordInteractionGateway(rpc=MagicMock(), bot_token="tok")
    assert gw._disable_emoji is True

    # 3. Mechanical source guard: custom notification modules & LLM prompt contain zero emoji
    repo_root = Path(__file__).resolve().parents[2]
    guarded_files = [
        "freqtrade/rpc/brief_protocol.py",
        "freqtrade/rpc/discord.py",
        "freqtrade/rpc/discord_gateway.py",
        "freqtrade/rpc/approval.py",
        "freqtrade/rpc/notifications_store.py",
        "freqtrade/rpc/api_server/api_notifications.py",
        "user_data/llm_prompts/binance_perps_v1/system.md",
    ]
    for rel in guarded_files:
        content = (repo_root / rel).read_text(encoding="utf-8")
        assert contains_emoji(content) is False, f"Unexpected Unicode emoji found in {rel}"


def test_unified_min_notional_resolver_all_pairs_and_min_stake_execution(
    approval_api_client, mocker
):
    """End-to-end regression for Issue #2 across ETH, BTC, high-lot, and coarse-step pairs."""
    import math

    from freqtrade.rpc.approval import (
        ceil_usdt,
        compute_min_executable_option,
        is_min_size_token,
        resolve_pair_min_notional,
    )

    assert ceil_usdt(20.0 / 3.0) == pytest.approx(6.67)
    assert ceil_usdt(10.0 / 3.0) == pytest.approx(3.34)
    assert is_min_size_token("min") is True
    assert is_min_size_token("最小") is True
    assert is_min_size_token("1/4") is False

    # 1. Exchange with get_min_pair_stake_amount (Freqtrade reserve + SL math: ETH 20 * 1.05 / 0.97)
    eth_exchange = SimpleNamespace(
        markets={
            "ETH/USDT:USDT": {
                "contractSize": 1.0,
                "limits": {"cost": {"min": 20.0}, "amount": {"min": 0.001}},
                "precision": {"amount": 0.001},
            }
        },
        precisionMode=4,
        _config={"amount_reserve_percent": 0.05},
        get_min_pair_stake_amount=lambda pair, price, sl, lev: (20.0 * 1.05 / (1 - abs(sl))) / lev,
        amount_to_precision=lambda pair, amt: math.floor(amt * 1000) / 1000.0,
    )
    eth_min = resolve_pair_min_notional(
        eth_exchange, "ETH/USDT:USDT", ref_price=1374.6, leverage=2.0, stoploss=-0.03
    )
    assert eth_min == pytest.approx(21.65, abs=0.01)

    # 2. High-lot-size pair where limits.amount.min * price > limits.cost.min
    lot_exchange = SimpleNamespace(
        markets={
            "MKR/USDT:USDT": {
                "contractSize": 1.0,
                "limits": {"cost": {"min": 5.0}, "amount": {"min": 0.01}},
            }
        }
    )
    mkr_min = resolve_pair_min_notional(
        lot_exchange, "MKR/USDT:USDT", ref_price=3500.0, leverage=2.0
    )
    assert mkr_min == pytest.approx(35.0, abs=0.01)

    # 3. Coarse step-size pair where amount_to_precision truncates below raw cost.min
    coarse_exchange = SimpleNamespace(
        markets={
            "XYZ/USDT:USDT": {
                "contractSize": 1.0,
                "limits": {"cost": {"min": 20.0}, "amount": {"min": 1.0}},
                "precision": {"amount": 1.0},
            }
        },
        precisionMode=4,
        _config={"amount_reserve_percent": 0.05},
        get_min_pair_stake_amount=lambda pair, price, sl, lev: (20.0 * 1.05) / lev,
        amount_to_precision=lambda pair, amt: float(math.floor(amt)),
    )
    xyz_min = resolve_pair_min_notional(
        coarse_exchange, "XYZ/USDT:USDT", ref_price=18.0, leverage=2.0
    )
    # 1 token = 18 < 20, so 2 tokens = 36 * 1.05 = 37.80 USDT
    assert xyz_min == pytest.approx(37.80, abs=0.01)

    # 4. Exact SIG-DA23 scenario: wallets.get_free=37.72, get_available_stake_amount=35.37
    ftbot, rpc_manager, client = approval_api_client
    mgr = ftbot.approval_manager
    sig, created = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="long",
        ref_price=1374.6,
        stake_amount=18.0,
        leverage=2.0,
        available_margin=round(35.37 / 0.95, 4),
        min_notional=eth_min,
        stoploss_price=1353.98,
        take_profit_price=1415.84,
    )
    assert created is True and sig is not None
    assert sig.sizing_options[3]["meets_min_notional"] is False
    min_opt = compute_min_executable_option(
        sig.sizing_options,
        sig.leverage,
        min_notional=sig.min_notional,
        stop_loss_margin_ratio=0.03,
    )
    assert min_opt is not None
    assert min_opt["stake_amount"] == pytest.approx(10.83, abs=0.01)
    assert min_opt["notional"] == pytest.approx(21.66, abs=0.01)

    # Discord components disable 1/4 tier and expose 5th button ft_ap:<id>:min
    dc = render_discord_brief_embed(sig, include_components=True)
    row1 = dc["components"][0]["components"]
    assert len(row1) == 5
    assert row1[3]["custom_id"] == f"ft_ap:{sig.id}:25"
    assert row1[3]["disabled"] is True
    assert row1[4]["custom_id"] == f"ft_ap:{sig.id}:min"
    assert row1[4]["disabled"] is False
    assert "10.83U" in row1[4]["label"]

    # When all 4 tiers are executable (e.g. BNB min=5U), NO 5th min button is added
    sig_bnb, _ = mgr.submit_signal(
        kind="entry",
        pair="BNB/USDT:USDT",
        side="long",
        ref_price=427.4,
        stake_amount=18.0,
        leverage=2.0,
        available_margin=37.72,
        min_notional=5.42,
    )
    assert sig_bnb is not None
    dc_bnb = render_discord_brief_embed(sig_bnb, include_components=True)
    assert len(dc_bnb["components"][0]["components"]) == 4
    assert all(btn["disabled"] is False for btn in dc_bnb["components"][0]["components"])

    # REST API approve with use_min_stake=True executes exact live min stake (10.83 USDT)
    mocker.patch.object(ftbot, "exchange", eth_exchange)
    mocker.patch.object(ftbot.strategy, "stoploss", -0.03)
    mocker.patch.object(ftbot.wallets, "get_free", return_value=37.72)
    mocker.patch.object(ftbot.wallets, "get_available_stake_amount", return_value=35.37)
    force_entry_mock = mocker.patch.object(
        rpc_manager._rpc,
        "_rpc_force_entry",
        return_value=SimpleNamespace(id=202, stake_amount=10.83, leverage=2.0),
    )
    resp = client.post(
        f"/api/v1/approvals/{sig.id}/approve",
        headers=_auth_headers(),
        json={"use_min_stake": True, "note": "web_ui_min"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["signal"]["status"] == "approved"
    assert body["signal"]["executed_trade_id"] == 202
    assert force_entry_mock.call_args.kwargs["stake_amount"] == pytest.approx(10.83, abs=0.01)

    # BTC at $43,972 (step 0.001): 0.001*43972 = 43.97 < 50 -> step guard bumps to 2 steps (92.35U)
    btc_exchange = SimpleNamespace(
        markets={
            "BTC/USDT:USDT": {
                "contractSize": 1.0,
                "limits": {"cost": {"min": 50.0}, "amount": {"min": 0.001}},
                "precision": {"amount": 0.001},
            }
        },
        precisionMode=4,
        _config={"amount_reserve_percent": 0.05},
        get_min_pair_stake_amount=lambda pair, price, sl, lev: (50.0 * 1.05 / (1 - abs(sl))) / lev,
        amount_to_precision=lambda pair, amt: math.floor(amt * 1000) / 1000.0,
    )
    btc_min = resolve_pair_min_notional(
        btc_exchange, "BTC/USDT:USDT", ref_price=43972.0, leverage=2.0, stoploss=-0.03
    )
    assert btc_min == pytest.approx(92.35, abs=0.01)

    # Pair with 50U min_notional and fine step (0.01): 75%/50%/25% disabled, min executes at 27.07U
    sol_exchange = SimpleNamespace(
        markets={
            "SOL/USDT:USDT": {
                "contractSize": 1.0,
                "limits": {"cost": {"min": 50.0}, "amount": {"min": 0.01}},
                "precision": {"amount": 0.01},
            }
        },
        precisionMode=4,
        _config={"amount_reserve_percent": 0.05},
        get_min_pair_stake_amount=lambda pair, price, sl, lev: (50.0 * 1.05 / (1 - abs(sl))) / lev,
        amount_to_precision=lambda pair, amt: math.floor(amt * 100) / 100.0,
    )
    mocker.patch.object(ftbot, "exchange", sol_exchange)
    sol_min = resolve_pair_min_notional(
        sol_exchange, "SOL/USDT:USDT", ref_price=180.0, leverage=2.0, stoploss=-0.03
    )
    assert sol_min == pytest.approx(54.13, abs=0.01)
    sig_sol, _ = mgr.submit_signal(
        kind="entry",
        pair="SOL/USDT:USDT",
        side="long",
        ref_price=180.0,
        stake_amount=27.07,
        leverage=2.0,
        available_margin=round(35.37 / 0.95, 4),
        min_notional=sol_min,
    )
    assert sig_sol is not None
    assert [opt["meets_min_notional"] for opt in sig_sol.sizing_options] == [
        True,
        False,
        False,
        False,
    ]
    dc_sol = render_discord_brief_embed(sig_sol, include_components=True)
    sol_row1 = dc_sol["components"][0]["components"]
    assert [btn["disabled"] for btn in sol_row1] == [False, True, True, True, False]
    assert sol_row1[4]["custom_id"] == f"ft_ap:{sig_sol.id}:min"
    assert "27.07U" in sol_row1[4]["label"]
    ok_sol, sig_sol_done, _ = mgr.approve_and_execute(
        sig_sol.id, rpc=rpc_manager._rpc, use_min_stake=True
    )
    assert ok_sol is True and sig_sol_done is not None
    assert force_entry_mock.call_args.kwargs["stake_amount"] == pytest.approx(27.07, abs=0.01)

    # Strategy pre-flight suppresses dead-on-arrival entry brief when balance < min_notional
    strat, strat_mgr, _ = _build_strategy(manual_approval_required=True, llm_enabled=True)
    strat.wallets.get_free.return_value = 15.0
    strat.wallets.get_available_stake_amount.return_value = 14.25
    strat.dp._exchange = SimpleNamespace(
        markets={"BTC/USDT:USDT": {"limits": {"cost": {"min": 100.0}}}}
    )
    allowed = strat.confirm_trade_entry(
        pair="BTC/USDT:USDT",
        order_type="limit",
        amount=0.0005,
        rate=87000.0,
        time_in_force="GTC",
        current_time=datetime.now(UTC),
        entry_tag="ta_ema_momentum_long",
        side="long",
    )
    assert allowed is False
    assert strat_mgr.get_pending() == []


def test_approval_halt_cas_epoch_drift_void_and_exit_propagation():
    cfg = {
        "manual_approval_required": True,
        "approval_ttl_secs": 300,
        "approval_cooldown_secs": 60,
        "timeframe": "5m",
        "llm": {"max_entry_drift_bps": 35.0},
    }
    mgr = SignalApprovalManager(cfg)
    submitted_calls: list[tuple[str, str]] = []
    terminal_calls: list[tuple[str, str, str | None]] = []
    mgr.attach_decision_run_callbacks(
        on_submitted=lambda r, s: submitted_calls.append((r, s)),
        on_terminal=lambda r, d, s: terminal_calls.append((r, d, s)),
    )

    sig_entry, created = mgr.submit_signal(
        kind="entry",
        pair="BTC/USDT:USDT",
        side="long",
        ref_price=10000.0,
        stake_amount=20.0,
        leverage=2.0,
        trace_id="tr-entry",
        run_id="run-entry-1",
        binding_epoch=2,
    )
    assert created is True and sig_entry is not None
    assert submitted_calls == [("run-entry-1", sig_entry.id)]

    sig_exit, created_ex = mgr.submit_signal(
        kind="exit",
        pair="BTC/USDT:USDT",
        side="long",
        trade_id=77,
        ref_price=10050.0,
        stake_amount=20.0,
        leverage=2.0,
        trace_id="tr-exit",
        run_id="run-exit-1",
        binding_epoch=2,
    )
    assert created_ex is True and sig_exit is not None

    fake_llm = SimpleNamespace(
        halt_lock=threading.RLock(),
        current_binding_epoch=2,
        is_entry_halted=lambda: True,
    )
    fake_rpc = MagicMock()
    fake_rpc._freqtrade = SimpleNamespace(
        llm=fake_llm,
        wallets=SimpleNamespace(get_free=lambda _: 100.0),
        exchange=SimpleNamespace(
            markets={"BTC/USDT:USDT": {"limits": {"cost": {"min": 10.0}}}},
            get_rate=lambda *a, **kw: 10005.0,
        ),
    )

    # Entry approval blocked when halted
    ok_halted, _, msg_halted = mgr.approve_and_execute(sig_entry.id, rpc=fake_rpc)
    assert ok_halted is False
    assert "停机锁存" in msg_halted
    assert fake_rpc._rpc_force_entry.call_count == 0

    # Exit approval STILL succeeds even while halted and propagates run_id/trace_id
    ok_exit, done_exit, _ = mgr.approve_and_execute(sig_exit.id, rpc=fake_rpc)
    assert ok_exit is True and done_exit is not None
    fake_rpc._rpc_force_exit.assert_called_once_with(
        "77", run_id="run-exit-1", trace_id="tr-exit"
    )
    assert ("run-exit-1", "approved", sig_exit.id) in terminal_calls

    # Unhalt -> drift > 35 bps rejected
    fake_llm.is_entry_halted = lambda: False
    fake_rpc._freqtrade.exchange.get_rate = lambda *a, **kw: 10100.0  # 100 bps drift
    ok_drift, _, msg_drift = mgr.approve_and_execute(sig_entry.id, rpc=fake_rpc)
    assert ok_drift is False
    assert "漂移" in msg_drift

    # Epoch mismatch expires entry signal
    fake_rpc._freqtrade.exchange.get_rate = lambda *a, **kw: 10005.0
    fake_llm.current_binding_epoch = 3
    ok_epoch, exp_sig, msg_epoch = mgr.approve_and_execute(sig_entry.id, rpc=fake_rpc)
    assert ok_epoch is False and exp_sig is sig_entry and exp_sig.status == "expired"
    assert "纪元" in msg_epoch
    assert ("run-entry-1", "expired", sig_entry.id) in terminal_calls

    # void_pending_entries_on_halt voids pending entries but preserves pending exits
    sig_e2, _ = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        ref_price=3000.0,
        stake_amount=20.0,
        leverage=2.0,
        run_id="run-entry-2",
        binding_epoch=3,
    )
    sig_x2, _ = mgr.submit_signal(
        kind="exit",
        pair="ETH/USDT:USDT",
        side="short",
        trade_id=88,
        ref_price=2990.0,
        stake_amount=20.0,
        leverage=2.0,
        run_id="run-exit-2",
        binding_epoch=3,
    )
    assert sig_e2 is not None and sig_x2 is not None
    voided = mgr.void_pending_entries_on_halt()
    assert voided == [{"signal_id": sig_e2.id, "run_id": "run-entry-2"}]
    assert ("run-entry-2", "voided_by_halt", sig_e2.id) in terminal_calls
    remaining_ids = [s.id for s in mgr.get_pending()]
    assert sig_x2.id in remaining_ids and sig_e2.id not in remaining_ids

    # _ForceExitPermit preserves run_id/trace_id
    pid = mgr.authorize_force_exit(99, run_id="run-fx", trace_id="tr-fx")
    assert mgr.get_force_exit_context(99) == ("run-fx", "tr-fx")
    mgr.revoke_force_exit(pid)
    assert mgr.get_force_exit_context(99) == (None, None)


# --- 16. Property-Based Tests: NotificationEnvMode (Issue #7) & Exit Leverage Preservation ---


def test_pbt_notification_env_mode_tags_across_discord_and_telegram(default_conf, mocker):
    """Property: Every outbound Discord & Telegram notification carries the exact
    3-state mode tag ([测试模式] / [模拟盘模式] / [实战模式]), is idempotent, never leaks
    live wording in non-live modes, and remains zero-emoji by default."""
    import os

    from hypothesis import given, settings
    from hypothesis import strategies as st

    from freqtrade.rpc.brief_protocol import (
        NotificationEnvMode,
        prefix_notification_env_tag,
        resolve_notification_env_mode,
    )

    msg_types = [
        RPCMessageType.ENTRY,
        RPCMessageType.ENTRY_FILL,
        RPCMessageType.EXIT,
        RPCMessageType.EXIT_FILL,
        RPCMessageType.WARNING,
        RPCMessageType.EXCEPTION,
        RPCMessageType.STRATEGY_MSG,
    ]

    @settings(max_examples=25, deadline=None)
    @given(
        dry_run=st.booleans(),
        in_pytest=st.booleans(),
        msg_type=st.sampled_from(msg_types),
        brief_style=st.sampled_from(["decision", "default"]),
        kind=st.sampled_from(["entry", "exit"]),
        raw_title=st.text(
            alphabet=st.characters(whitelist_categories=("L", "N", "Zs")),
            min_size=1,
            max_size=24,
        ),
    )
    def _prop(
        dry_run: bool,
        in_pytest: bool,
        msg_type: RPCMessageType,
        brief_style: str,
        kind: str,
        raw_title: str,
    ) -> None:
        orig_pytest_env = os.environ.get("PYTEST_CURRENT_TEST")
        orig_test_flag = os.environ.get("FREQTRADE_TEST_NOTIFICATION")
        try:
            if in_pytest:
                os.environ["PYTEST_CURRENT_TEST"] = "tests/rpc/test_approval_pentagon.py::pbt"
            else:
                os.environ.pop("PYTEST_CURRENT_TEST", None)
                os.environ.pop("FREQTRADE_TEST_NOTIFICATION", None)

            cfg = {
                "dry_run": dry_run,
                "strategy": "QwenBinancePerpsStrategy",
                "timeframe": "5m",
                "bot_name": "test-bot",
                "discord": {
                    "enabled": True,
                    "mode": "webhook",
                    "webhook_url": "https://example.invalid/webhook",
                    "disable_emoji": True,
                    "brief_style": brief_style,
                    "entry": [{"Pair": "{pair}"}],
                    "entry_fill": [{"Pair": "{pair}"}],
                    "exit": [{"Pair": "{pair}"}],
                    "exit_fill": [{"Pair": "{pair}"}],
                    "warning": [{"Status": "{status}"}],
                    "exception": [{"Error": "{status}"}],
                    "strategy_msg": [{"Message": "{msg}"}],
                },
            }
            expected_mode = (
                NotificationEnvMode.TEST
                if in_pytest
                else (NotificationEnvMode.DRY_RUN if dry_run else NotificationEnvMode.LIVE)
            )
            expected_tag = f"[{expected_mode.value}]"
            assert resolve_notification_env_mode(cfg) is expected_mode

            # Idempotency invariant
            once = prefix_notification_env_tag(raw_title, expected_mode)
            twice = prefix_notification_env_tag(once, expected_mode)
            assert once.startswith(expected_tag)
            assert twice == once

            # Discord standard / pentagon / classic event embed
            dc = Discord(MagicMock(spec=RPC), cfg)
            try:
                sample_msg: dict = {
                    "type": msg_type,
                    "pair": "BTC/USDT:USDT",
                    "direction": "Long",
                    "order_rate": 44500.0,
                    "open_rate": 44500.0,
                    "close_rate": 44600.0,
                    "amount": 0.001,
                    "profit_ratio": 0.01,
                    "status": "risk alert check",
                    "msg": "strategy notice",
                    "trade_id": 1,
                }
                fields = dc._resolve_fields(msg_type)
                payload = dc._build_embed_payload(sample_msg, fields)
                embed = payload["embeds"][0]
                assert embed["title"].startswith(expected_tag)
                assert contains_emoji(embed["title"]) is False
                if expected_mode is not NotificationEnvMode.LIVE:
                    full_text = embed["title"] + " " + " ".join(
                        str(f.get("value", "")) for f in embed.get("fields", [])
                    )
                    assert "实盘" not in full_text
                    assert "实战模式" not in full_text

                # Discord approval brief embed
                sig = _make_sample_signal(kind=kind, trade_id=7 if kind == "exit" else None)
                brief_payload = dc._build_embed_payload(
                    {
                        "type": RPCMessageType.STRATEGY_MSG,
                        "msg": sig.brief_text,
                        "approval_signal": sig.to_dict(),
                    },
                    fields,
                )
                brief_embed = brief_payload["embeds"][0]
                assert brief_embed["title"].startswith(expected_tag)
                assert expected_mode.value in brief_embed["footer"]["text"]
                assert contains_emoji(brief_embed["title"]) is False
            finally:
                dc.cleanup()

            # Telegram brief renderer respects env_mode
            sig_tg = _make_sample_signal(kind=kind, trade_id=7 if kind == "exit" else None)
            tg_html, _ = render_telegram_brief(
                sig_tg,
                env_mode=expected_mode,
                disable_emoji=True,
            )
            assert expected_tag in tg_html
            assert f"{expected_mode.value}审批" in tg_html
            assert contains_emoji(tg_html) is False
        finally:
            if orig_pytest_env is not None:
                os.environ["PYTEST_CURRENT_TEST"] = orig_pytest_env
            else:
                os.environ.pop("PYTEST_CURRENT_TEST", None)
            if orig_test_flag is not None:
                os.environ["FREQTRADE_TEST_NOTIFICATION"] = orig_test_flag
            else:
                os.environ.pop("FREQTRADE_TEST_NOTIFICATION", None)

    _prop()


def test_pbt_discord_gateway_and_telegram_pentagon_preserve_env_mode(default_conf, mocker):
    """Property: Both DiscordInteractionGateway settled updates and Telegram Pentagon
    standard/strategy events strictly preserve the 3-state env mode tag and never label
    non-live alerts as live."""
    import os

    from hypothesis import given, settings
    from hypothesis import strategies as st

    from freqtrade.rpc.brief_protocol import NotificationEnvMode
    from freqtrade.rpc.discord_gateway import DiscordInteractionGateway
    from freqtrade.rpc.telegram import Telegram

    @settings(max_examples=20, deadline=None)
    @given(
        dry_run=st.booleans(),
        in_pytest=st.booleans(),
        is_alert=st.booleans(),
        settled_status=st.sampled_from(["executed", "rejected", "expired", "failed"]),
    )
    def _prop(dry_run: bool, in_pytest: bool, is_alert: bool, settled_status: str) -> None:
        orig_pytest_env = os.environ.get("PYTEST_CURRENT_TEST")
        orig_test_flag = os.environ.get("FREQTRADE_TEST_NOTIFICATION")
        try:
            if in_pytest:
                os.environ["PYTEST_CURRENT_TEST"] = "tests/rpc/test_approval_pentagon.py::gw_pbt"
            else:
                os.environ.pop("PYTEST_CURRENT_TEST", None)
                os.environ.pop("FREQTRADE_TEST_NOTIFICATION", None)

            expected_mode = (
                NotificationEnvMode.TEST
                if in_pytest
                else (NotificationEnvMode.DRY_RUN if dry_run else NotificationEnvMode.LIVE)
            )
            expected_tag = f"[{expected_mode.value}]"

            cfg = {"dry_run": dry_run}
            gw = DiscordInteractionGateway(
                rpc=MagicMock(spec=RPC),
                bot_token="fake-token",
                disable_emoji=True,
                config=cfg,
            )
            assert gw._resolve_env_mode() is expected_mode

            sig = _make_sample_signal(kind="exit", trade_id=1)
            updated = render_discord_brief_embed(
                sig,
                include_components=True,
                disable_emoji=True,
                settled_status=settled_status,
                settled_detail="done",
                env_mode=gw._resolve_env_mode(),
            )
            embed = updated["embeds"][0]
            assert embed["title"].startswith(expected_tag)
            assert expected_mode.value in embed["footer"]["text"]
            assert contains_emoji(embed["title"]) is False

            # Telegram Pentagon standard event formatting (alert vs non-alert)
            tg_stub = SimpleNamespace(
                _config=cfg,
                _disable_emoji=True,
                _event_icon=Telegram._event_icon,
                _extract_event_rows=Telegram._extract_event_rows,
            )
            msg_payload: dict = (
                {"type": RPCMessageType.WARNING, "status": "margin alert"}
                if is_alert
                else {
                    "type": RPCMessageType.ENTRY_FILL,
                    "pair": "BTC/USDT:USDT",
                    "direction": "Long",
                    "open_rate": 44500.0,
                    "amount": 0.001,
                }
            )
            html = Telegram._format_pentagon_standard_event(tg_stub, msg_payload)
            assert html is not None
            assert expected_tag in html
            assert expected_mode.value in html
            assert contains_emoji(html) is False
            if expected_mode is not NotificationEnvMode.LIVE:
                assert "实盘" not in html
                assert "实战模式" not in html
        finally:
            if orig_pytest_env is not None:
                os.environ["PYTEST_CURRENT_TEST"] = orig_pytest_env
            else:
                os.environ.pop("PYTEST_CURRENT_TEST", None)
            if orig_test_flag is not None:
                os.environ["FREQTRADE_TEST_NOTIFICATION"] = orig_test_flag
            else:
                os.environ.pop("FREQTRADE_TEST_NOTIFICATION", None)

    _prop()




