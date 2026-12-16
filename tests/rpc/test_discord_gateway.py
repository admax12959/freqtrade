"""Tests for Discord Gateway v10 Interactive Approval Buttons (`INTERACTION_CREATE`)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from freqtrade.enums import RPCMessageType
from freqtrade.rpc.approval import SignalApprovalManager
from freqtrade.rpc.discord import Discord
from freqtrade.rpc.discord_gateway import (
    DiscordInteractionGateway,
    parse_discord_custom_id,
)


def test_parse_discord_custom_id():
    assert parse_discord_custom_id("ft_ap:SIG-1234:100") == ("approve", "SIG-1234", "100")
    assert parse_discord_custom_id("ft_ap:sig-ab12:75") == ("approve", "SIG-AB12", "75")
    assert parse_discord_custom_id("ft_ap:SIG-1234:min") == ("approve", "SIG-1234", "min")
    assert parse_discord_custom_id("ft_rj:SIG-1234") == ("reject", "SIG-1234", None)
    assert parse_discord_custom_id("ft_rf:SIG-1234") == ("refresh", "SIG-1234", None)
    assert parse_discord_custom_id("other:SIG-1234") is None
    assert parse_discord_custom_id("ft_ap:") is None
    assert parse_discord_custom_id("") is None


def _make_gateway(
    mgr: SignalApprovalManager,
    *,
    owner_id: str = "111222333444555666",
    channel_id: str = "999888777666555444",
    rpc_mock: MagicMock | None = None,
) -> DiscordInteractionGateway:
    rpc = rpc_mock or MagicMock()
    rpc._freqtrade = SimpleNamespace(
        approval_manager=mgr,
        wallets=SimpleNamespace(get_free=lambda _: 40.0),
        exchange=SimpleNamespace(markets={"ETH/USDT:USDT": {"limits": {"cost": {"min": 20.0}}}}),
    )
    gw = DiscordInteractionGateway(
        rpc=rpc,
        bot_token="bot-test-token",
        application_id="777666555444333222",
        channel_id=channel_id,
        owner_id=owner_id,
    )
    gw._send_interaction_callback = AsyncMock(return_value=True)  # type: ignore[method-assign]
    gw._edit_original_response = AsyncMock()  # type: ignore[method-assign]
    gw._send_ephemeral_followup = AsyncMock()  # type: ignore[method-assign]
    return gw


def _make_interaction(
    custom_id: str,
    *,
    user_id: str = "111222333444555666",
    channel_id: str = "999888777666555444",
) -> dict:
    return {
        "id": "inter-1",
        "token": "tok-1",
        "application_id": "777666555444333222",
        "type": 3,
        "channel_id": channel_id,
        "member": {"user": {"id": user_id}},
        "data": {"custom_id": custom_id, "component_type": 2},
    }


@pytest.mark.asyncio
async def test_discord_gateway_fail_closed_authorization():
    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry", pair="ETH/USDT:USDT", side="short", ref_price=1372.5, leverage=2.0
    )
    assert sig is not None

    # 1. Wrong user rejected with ephemeral flags=64
    gw = _make_gateway(mgr)
    await gw._handle_interaction(
        MagicMock(),
        _make_interaction(f"ft_ap:{sig.id}:100", user_id="000000000000000000"),
    )
    gw._send_interaction_callback.assert_awaited_once()
    cb_payload = gw._send_interaction_callback.call_args.args[3]
    assert cb_payload["type"] == 4
    assert cb_payload["data"]["flags"] == 64
    assert "权限不足" in cb_payload["data"]["content"]
    assert sig.status == "pending"

    # 2. Wrong channel rejected
    gw2 = _make_gateway(mgr)
    await gw2._handle_interaction(
        MagicMock(),
        _make_interaction(f"ft_ap:{sig.id}:100", channel_id="123123123123123123"),
    )
    cb2 = gw2._send_interaction_callback.call_args.args[3]
    assert cb2["type"] == 4 and cb2["data"]["flags"] == 64
    assert "未授权" in cb2["data"]["content"]

    # 3. Missing owner_id fails closed
    gw3 = _make_gateway(mgr, owner_id="")
    await gw3._handle_interaction(
        MagicMock(),
        _make_interaction(f"ft_ap:{sig.id}:100"),
    )
    cb3 = gw3._send_interaction_callback.call_args.args[3]
    assert cb3["type"] == 4 and cb3["data"]["flags"] == 64
    assert "Owner ID" in cb3["data"]["content"]
    assert sig.status == "pending"


@pytest.mark.asyncio
async def test_discord_gateway_approve_undersized_keeps_buttons_and_full_executes():
    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        ref_price=1372.5,
        stake_amount=18.0,
        leverage=2.0,
        available_margin=40.0,
        min_notional=20.0,
        stoploss_price=1393.09,
        take_profit_price=1331.33,
    )
    assert sig is not None
    rpc_mock = MagicMock()
    rpc_mock._rpc_force_entry.return_value = SimpleNamespace(
        id=88, stake_amount=38.0, leverage=2.0
    )
    gw = _make_gateway(mgr, rpc_mock=rpc_mock)

    # 1. Undersized 1/4 tier (40 * 0.95 * 0.25 = 9.5 * 2 = 19.0 < 20.0) -> keeps signal pending!
    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_ap:{sig.id}:25"))
    # First ACK must be type=6 DEFERRED_UPDATE_MESSAGE
    assert gw._send_interaction_callback.call_args.args[3] == {"type": 6}
    gw._edit_original_response.assert_not_awaited()
    gw._send_ephemeral_followup.assert_awaited_once()
    assert "仓位校验未通过" in gw._send_ephemeral_followup.call_args.args[3]
    assert sig.status == "pending"

    # 2. Refresh button updates original card with active buttons
    gw._send_interaction_callback.reset_mock()
    gw._send_ephemeral_followup.reset_mock()
    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_rf:{sig.id}"))
    gw._edit_original_response.assert_awaited_once()
    refreshed = gw._edit_original_response.call_args.args[3]
    assert refreshed["components"][0]["components"][0]["disabled"] is False

    # 3. Full-size 100% approve executes short & disables all Discord buttons
    gw._edit_original_response.reset_mock()
    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_ap:{sig.id}:100"))
    assert rpc_mock._rpc_force_entry.call_count == 1
    assert sig.status == "approved"
    gw._edit_original_response.assert_awaited_once()
    settled = gw._edit_original_response.call_args.args[3]
    assert "已批准" in settled["embeds"][0]["title"]
    assert all(
        btn["disabled"] is True
        for row in settled["components"]
        for btn in row["components"]
    )


@pytest.mark.asyncio
async def test_discord_gateway_reject_updates_card_and_disables_buttons():
    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry", pair="ETH/USDT:USDT", side="short", ref_price=1372.5, leverage=2.0
    )
    assert sig is not None
    gw = _make_gateway(mgr)

    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_rj:{sig.id}"))
    assert sig.status == "rejected"
    gw._edit_original_response.assert_awaited_once()
    settled = gw._edit_original_response.call_args.args[3]
    assert "已驳回" in settled["embeds"][0]["title"]
    assert all(
        btn["disabled"] is True
        for row in settled["components"]
        for btn in row["components"]
    )


def test_discord_bot_app_attaches_buttons_and_cleans_up_gateway(default_conf, mocker):
    conf = default_conf.copy()
    conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "bot_token": "tok-live-test",
        "channel_id": "123456789012345678",
        "owner_id": "111222333444555666",
        "brief_style": "decision",
        "enable_interactions": True,
        "strategy_msg": True,
    }
    start_mock = mocker.patch.object(DiscordInteractionGateway, "start")
    stop_mock = mocker.patch.object(DiscordInteractionGateway, "stop")
    ok_resp = MagicMock(status_code=200, headers={})
    ok_resp.raise_for_status.return_value = None
    discord = Discord(MagicMock(), conf)
    assert start_mock.call_count == 1
    post_mock = mocker.patch.object(discord._session, "post", return_value=ok_resp)

    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        ref_price=1372.5,
        leverage=2.0,
        available_margin=40.0,
        min_notional=20.0,
        stoploss_price=1393.09,
        take_profit_price=1331.33,
    )
    assert sig is not None
    discord.send_msg(
        {
            "type": RPCMessageType.STRATEGY_MSG,
            "msg": sig.brief_text,
            "approval_signal": sig.to_dict(),
        }
    )
    sent_json = post_mock.call_args.kwargs["json"]
    assert "components" in sent_json
    assert len(sent_json["components"]) == 2
    row1 = sent_json["components"][0]["components"]
    # 1/4 tier (19.0 < 20.0) is disabled; 5th button offers explicit one-click min stake (10.00U)
    assert len(row1) == 5
    assert row1[0]["custom_id"] == f"ft_ap:{sig.id}:100"
    assert row1[0]["style"] == 4  # Danger red for short
    assert row1[0]["disabled"] is False
    assert row1[3]["custom_id"] == f"ft_ap:{sig.id}:25"
    assert row1[3]["disabled"] is True
    assert row1[4]["custom_id"] == f"ft_ap:{sig.id}:min"
    assert row1[4]["disabled"] is False
    assert "10.00U" in row1[4]["label"]
    assert sent_json["components"][1]["components"][0]["custom_id"] == f"ft_rj:{sig.id}"
    assert sent_json["components"][1]["components"][1]["custom_id"] == f"ft_rf:{sig.id}"

    discord.cleanup()
    assert stop_mock.call_count == 1


@pytest.mark.asyncio
async def test_discord_gateway_min_button_executes_exact_min_stake():
    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry",
        pair="ETH/USDT:USDT",
        side="long",
        ref_price=1374.6,
        stake_amount=18.0,
        leverage=2.0,
        available_margin=37.23,
        min_notional=20.0,
    )
    assert sig is not None
    rpc_mock = MagicMock()
    rpc_mock._rpc_force_entry.return_value = SimpleNamespace(
        id=91, stake_amount=10.0, leverage=2.0
    )
    gw = _make_gateway(mgr, rpc_mock=rpc_mock)

    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_ap:{sig.id}:min"))
    assert rpc_mock._rpc_force_entry.call_count == 1
    assert rpc_mock._rpc_force_entry.call_args.kwargs["stake_amount"] == pytest.approx(
        10.0, abs=0.01
    )
    assert sig.status == "approved"
    assert "最小可下" in sig.decision_note


@pytest.mark.asyncio
async def test_carbon_r6_gateway_channel_fail_closed_and_executing_race():
    mgr = SignalApprovalManager({"manual_approval_required": True})
    sig, _ = mgr.submit_signal(
        kind="entry", pair="ETH/USDT:USDT", side="short", ref_price=1372.5, leverage=2.0
    )
    assert sig is not None

    # 1. Empty channel_id / alert_channel_id MUST fail closed even when owner_id matches
    gw_no_chan = _make_gateway(mgr, channel_id="")
    await gw_no_chan._handle_interaction(
        MagicMock(),
        _make_interaction(f"ft_ap:{sig.id}:100", channel_id="999888777666555444"),
    )
    cb = gw_no_chan._send_interaction_callback.call_args.args[3]
    assert cb["type"] == 4 and cb["data"]["flags"] == 64
    assert "未授权" in cb["data"]["content"]

    # 2. Concurrent click while status=='executing' MUST NOT overwrite original card
    gw = _make_gateway(mgr)
    sig.status = "executing"
    mgr._executing[sig.id] = mgr._pending.pop(sig.id)
    await gw._handle_interaction(MagicMock(), _make_interaction(f"ft_ap:{sig.id}:100"))
    gw._edit_original_response.assert_not_awaited()
    gw._send_ephemeral_followup.assert_awaited_once()
    assert "执行中" in gw._send_ephemeral_followup.call_args.args[3]

    # 3. _edit_original_response returning False falls back to ephemeral followup
    mgr._pending[sig.id] = mgr._executing.pop(sig.id)
    sig.status = "pending"
    gw2 = _make_gateway(mgr)
    gw2._edit_original_response = AsyncMock(return_value=False)  # type: ignore[method-assign]
    await gw2._handle_interaction(MagicMock(), _make_interaction(f"ft_rj:{sig.id}"))
    gw2._edit_original_response.assert_awaited_once()
    gw2._send_ephemeral_followup.assert_awaited_once()


def test_carbon_r6_protocol_html_balance_embed_limit_no_sl_subpenny_and_tz():
    from datetime import UTC, datetime, timedelta

    from freqtrade.rpc.brief_protocol import (
        DISCORD_TOTAL_EMBED_MAX,
        TELEGRAM_HTML_MAX,
        _embed_char_length,
        _enforce_discord_embed_limits,
        build_decision_brief,
        format_local_datetime,
        render_discord_brief_embed,
        render_telegram_brief,
        render_telegram_pentagon_event,
    )

    # 1. Single huge exception trace in Telegram event stays <= 4000 with balanced HTML tags
    huge_trace = 'Traceback <File "x.py"> & ' + ("RuntimeError: <bad & quote>\n" * 400)
    tg_ev = render_telegram_pentagon_event(
        title="系统异常告警",
        bluf="发生严重异常",
        fields=[("异常详情", huge_trace)],
        action="请核查日志",
    )
    assert len(tg_ev) <= TELEGRAM_HTML_MAX
    assert tg_ev.count("<code>") == tg_ev.count("</code>")
    assert tg_ev.count("<b>") == tg_ev.count("</b>")

    # 2. Oversized retreat_plan in Telegram brief keeps balanced <blockquote> & <code>
    t0 = datetime(2026, 12, 16, 10, 0, 0, tzinfo=UTC)
    exp = t0 + timedelta(seconds=300)
    brief = build_decision_brief(
        strategy_name="TestStrat",
        signal_id="SIG-HUGE",
        kind="entry",
        pair="PEPE/USDT:USDT",
        side="short",
        timeframe="5m",
        ref_price=0.00001234,
        leverage=2.0,
        available_margin=100.0,
        stoploss_price=0.00001253,
        take_profit_price=0.00001196,
        created_at=t0,
        expires_at=exp,
        retreat_plan={
            "hard_stop": "硬止损 " * 300,
            "invalidation_exit": "失效撤退 " * 300,
            "profit_protection": "盈利保护 " * 300,
            "time_and_fallback": "超时撤退 " * 300,
        },
    )
    tg_html, _ = render_telegram_brief(brief)
    assert len(tg_html) <= TELEGRAM_HTML_MAX
    assert tg_html.count("<blockquote expandable>") == tg_html.count("</blockquote>") == 1
    assert tg_html.count("<code>") == tg_html.count("</code>")

    # 3. Missing SL -> max_loss_usdt is None (no fabricated 3% loss)
    no_sl_brief = build_decision_brief(
        strategy_name="NoSL",
        signal_id="SIG-NOSL",
        kind="entry",
        pair="ETH/USDT:USDT",
        side="short",
        timeframe="5m",
        ref_price=1400.0,
        leverage=2.0,
        available_margin=100.0,
        stoploss_price=None,
        created_at=t0,
        expires_at=exp,
    )
    assert all(opt["max_loss_usdt"] is None for opt in no_sl_brief.sizing_options)
    dc_no_sl = render_discord_brief_embed(no_sl_brief)
    assert "未设硬止损" in dc_no_sl["embeds"][0]["fields"][4]["value"]

    # 4. Dict coercion MUST NOT double-shift expires_at timezone!
    expected_exp_local = format_local_datetime(exp)
    dict_sig = {
        "id": "SIG-TZ01",
        "kind": "entry",
        "pair": "ETH/USDT:USDT",
        "side": "short",
        "ref_price": 1400.0,
        "leverage": 2.0,
        "stoploss_price": 1421.0,
        "take_profit_price": 1358.0,
        "created_at": t0.isoformat(),
        "expires_at": exp.isoformat(),
    }
    dc_tz = render_discord_brief_embed(dict_sig)["embeds"][0]
    assert f"有效至 {expected_exp_local}" in dc_tz["footer"]["text"]
    assert expected_exp_local in dc_tz["fields"][3]["value"]

    # 5. Discord embed hard cap <= 5800 even with 25 fields of long names & footer
    bloated = {
        "title": "T" * 250,
        "description": "D" * 2000,
        "footer": {"text": "F" * 1800},
        "fields": [{"name": "N" * 240, "value": "V" * 80, "inline": False} for _ in range(25)],
    }
    clamped = _enforce_discord_embed_limits(bloated)
    assert _embed_char_length(clamped) <= DISCORD_TOTAL_EMBED_MAX

