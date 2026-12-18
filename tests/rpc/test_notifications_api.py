"""Tests for Notification Configuration API, encrypted store, Discord Bot App v10 & hot-reload."""

from __future__ import annotations

import stat
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from requests.auth import _basic_auth_str

from freqtrade.enums import ExitType, RPCMessageType, RunMode
from freqtrade.rpc import RPC, RPCManager
from freqtrade.rpc.api_server import ApiServer
from freqtrade.rpc.discord import DISCORD_USER_AGENT, Discord
from freqtrade.rpc.notifications_store import (
    NOTIFICATIONS_STORE_FILENAME,
    save_discord_config,
    validate_discord_snowflake,
    validate_discord_webhook_url,
    validate_generic_webhook_url,
)
from tests.conftest import get_patched_freqtradebot


BASE_URI = "/api/v1/notifications"
_TEST_USER = "FreqTrader"
_TEST_PASS = "SuperSecurePassword1!"
_JWT_SECRET_KEY = "99980ff8fcf77f21ef610adb46b788c505b8483897bc26203b5591eefe0d15"


def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": _basic_auth_str(_TEST_USER, _TEST_PASS),
        "content-type": "application/json",
    }


def _make_api_config(default_conf, tmp_path, *, runmode: RunMode = RunMode.DRY_RUN):
    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["runmode"] = runmode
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
    return conf


@pytest.fixture
def live_notif_client(default_conf, tmp_path, mocker):
    """Trading-mode TestClient wired with a real RPCManager (supports hot-reload)."""
    conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.DRY_RUN)
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())
    ftbot = get_patched_freqtradebot(mocker, conf)
    rpc_manager = RPCManager(ftbot)
    ftbot.rpc = rpc_manager
    apiserver = next(mod for mod in rpc_manager.registered_modules if mod.name == "apiserver")
    try:
        with TestClient(apiserver.app) as client:
            yield ftbot, rpc_manager, client, tmp_path
    finally:
        rpc_manager.cleanup()
        ApiServer.shutdown()


@pytest.fixture
def webserver_notif_client(default_conf, tmp_path, mocker):
    """Webserver-mode TestClient (no live RPC handler -> can_hot_reload=False)."""
    conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.WEBSERVER)
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())
    apiserver = None
    try:
        apiserver = ApiServer(conf, standalone=True)
        with TestClient(apiserver.app) as client:
            yield conf, client, tmp_path
    finally:
        if apiserver:
            ApiServer._rpc = None  # type: ignore[assignment]
            apiserver.cleanup()
        ApiServer.shutdown()


# --- Discord Bot App REST v10 & Webhook Compatibility ---


def test_discord_bot_app_primary_and_alert_routing(default_conf, mocker):
    default_conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "bot_token": "FAKE_DISCORD_BOT_TOKEN_123456",
        "channel_id": "123456789012345678",
        "alert_channel_id": "987654321098765432",
        "entry_fill": True,
        "warning": True,
        "exception": True,
        "protection_trigger": True,
        "liquidation_warning": True,
        "startup": True,
        "strategy_msg": True,
    }
    post_mock = MagicMock()
    post_mock.return_value.raise_for_status = MagicMock()
    mocker.patch("freqtrade.rpc.discord.post", post_mock)

    discord = Discord(RPC(get_patched_freqtradebot(mocker, default_conf)), default_conf)

    # 1. Primary trade message -> channel_id
    discord.send_msg(
        {
            "type": RPCMessageType.ENTRY_FILL,
            "trade_id": 7,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "open_rate": 65000.0,
            "amount": 0.01,
            "open_date": datetime.now(UTC),
            "enter_tag": "qwen_long",
        }
    )
    assert post_mock.call_count == 1
    args, kwargs = post_mock.call_args
    assert args[0] == "https://discord.com/api/v10/channels/123456789012345678/messages"
    assert kwargs["headers"]["Authorization"] == "Bot FAKE_DISCORD_BOT_TOKEN_123456"
    assert kwargs["headers"]["User-Agent"] == DISCORD_USER_AGENT
    assert "embeds" in kwargs["json"]
    assert "BTC/USDT:USDT" in kwargs["json"]["embeds"][0]["title"]

    # 2. Alert message types -> alert_channel_id
    alert_msgs = [
        {"type": RPCMessageType.WARNING, "status": "High slippage warning"},
        {"type": RPCMessageType.EXCEPTION, "status": "Exchange timeout"},
        {
            "type": RPCMessageType.PROTECTION_TRIGGER,
            "pair": "ETH/USDT:USDT",
            "reason": "StoplossGuard",
            "lock_end_time": "2026-12-16 12:00:00",
        },
        {
            "type": RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
            "pair": "*",
            "reason": "MaxDrawdown",
            "lock_end_time": "2026-12-16 14:00:00",
        },
        {
            "type": RPCMessageType.LIQUIDATION_WARNING,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "current_rate": 61000.0,
            "liquidation_price": 60000.0,
            "remaining_ratio": 0.15,
        },
    ]
    for msg in alert_msgs:
        post_mock.reset_mock()
        discord.send_msg(msg)
        assert post_mock.call_count == 1
        assert (
            post_mock.call_args[0][0]
            == "https://discord.com/api/v10/channels/987654321098765432/messages"
        )

    # 3. Startup & strategy_msg -> primary channel_id
    for msg in (
        {"type": RPCMessageType.STARTUP, "status": "Bot started"},
        {"type": RPCMessageType.STRATEGY_MSG, "msg": "Signal confirmed"},
    ):
        post_mock.reset_mock()
        discord.send_msg(msg)
        assert post_mock.call_count == 1
        assert (
            post_mock.call_args[0][0]
            == "https://discord.com/api/v10/channels/123456789012345678/messages"
        )


def test_discord_bot_app_alert_falls_back_to_primary_channel(default_conf, mocker):
    default_conf["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "bot_token": "FAKE_DISCORD_BOT_TOKEN_123456",
        "channel_id": "123456789012345678",
        "alert_channel_id": "",
        "warning": True,
    }
    post_mock = MagicMock()
    post_mock.return_value.raise_for_status = MagicMock()
    mocker.patch("freqtrade.rpc.discord.post", post_mock)

    discord = Discord(RPC(get_patched_freqtradebot(mocker, default_conf)), default_conf)
    discord.send_msg({"type": RPCMessageType.WARNING, "status": "Fallback test"})
    assert post_mock.call_count == 1
    assert (
        post_mock.call_args[0][0]
        == "https://discord.com/api/v10/channels/123456789012345678/messages"
    )


def test_discord_webhook_compat_and_alert_webhook_routing(default_conf, mocker):
    default_conf["discord"] = {
        "enabled": True,
        "webhook_url": "https://discord.com/api/webhooks/111111111111111111/primary-token",
        "alert_webhook_url": "https://discord.com/api/webhooks/222222222222222222/alert-token",
        "warning": True,
    }
    webhook_send_mock = MagicMock()
    mocker.patch("freqtrade.rpc.webhook.Webhook._send_msg", webhook_send_mock)
    alert_post_mock = MagicMock()
    alert_post_mock.return_value.raise_for_status = MagicMock()
    mocker.patch("freqtrade.rpc.discord.post", alert_post_mock)

    discord = Discord(RPC(get_patched_freqtradebot(mocker, default_conf)), default_conf)
    assert discord._mode == "webhook"

    # Primary exit_fill uses upstream Webhook._send_msg
    discord.send_msg(
        {
            "type": RPCMessageType.EXIT_FILL,
            "trade_id": 1,
            "exchange": "Binance",
            "pair": "ETH/BTC",
            "direction": "Long",
            "close_rate": 0.005,
            "amount": 0.8,
            "open_date": datetime.now(UTC) - timedelta(hours=1),
            "close_date": datetime.now(UTC),
            "open_rate": 0.004,
            "profit_amount": 0.001,
            "profit_ratio": 0.2,
            "stake_currency": "BTC",
            "enter_tag": "tag1",
            "exit_reason": ExitType.ROI.value,
        }
    )
    assert webhook_send_mock.call_count == 1
    assert alert_post_mock.call_count == 0

    # Alert routes to alert_webhook_url
    discord.send_msg({"type": RPCMessageType.WARNING, "status": "Margin alert"})
    assert alert_post_mock.call_count == 1
    assert (
        alert_post_mock.call_args[0][0]
        == "https://discord.com/api/webhooks/222222222222222222/alert-token"
    )


# --- Validation & SSRF Unit Tests ---


def test_validation_snowflakes_and_ssrf(default_conf):
    assert validate_discord_snowflake("123456789012345678", "channel_id") == "123456789012345678"
    assert validate_discord_snowflake("", "channel_id") == ""
    with pytest.raises(ValueError, match="snowflake"):
        validate_discord_snowflake("not-a-snowflake", "channel_id")
    with pytest.raises(ValueError, match="snowflake"):
        validate_discord_snowflake("12345", "channel_id")

    # Discord webhook URLs
    for host in ("discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com"):
        url = f"https://{host}/api/webhooks/123456789012345678/abcdef123456"
        assert validate_discord_webhook_url(url) == url

    for bad_discord_url in (
        "http://discord.com/api/webhooks/123456789012345678/tok",
        "https://evil.example.com/api/webhooks/123456789012345678/tok",
        "https://user:pass@discord.com/api/webhooks/123456789012345678/tok",
        "https://discord.com/api/v10/channels/123/messages",
    ):
        with pytest.raises(ValueError):
            validate_discord_webhook_url(bad_discord_url)

    # Generic webhook SSRF blocking
    assert (
        validate_generic_webhook_url("https://hooks.example.com/notify", default_conf)
        == "https://hooks.example.com/notify"
    )
    for blocked in (
        "http://127.0.0.1:8080/hook",
        "https://127.0.0.1/hook",
        "https://localhost/hook",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/hook",
        "https://192.168.1.50/hook",
        "https://[::1]/hook",
        "https://user:secret@hooks.example.com/notify",
        "http://hooks.example.com/notify",
    ):
        with pytest.raises(ValueError):
            validate_generic_webhook_url(blocked, default_conf)

    # Explicitly allowing private URLs
    priv_conf = default_conf.copy()
    priv_conf["webhook"] = {"allow_private_urls": True}
    assert (
        validate_generic_webhook_url("http://192.168.1.50:9000/hook", priv_conf)
        == "http://192.168.1.50:9000/hook"
    )


# --- REST API, Fernet Encryption, Secret Masking & Preservation ---


def test_notifications_api_requires_auth(live_notif_client):
    _, _, client, _ = live_notif_client
    resp = client.get(BASE_URI)
    assert resp.status_code == 401


def test_notifications_get_and_put_encryption_masking_and_preservation(
    live_notif_client, monkeypatch
):
    ftbot, rpc_manager, client, tmp_path = live_notif_client
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "ENV_SEEDED_TOKEN_ABCDEF1234")
    monkeypatch.setenv("DISCORD_CHANNEL_ID", "123456789012345678")

    # GET seeds from env without leaking raw token
    resp = client.get(BASE_URI, headers=_auth_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["can_hot_reload"] is True
    assert data["discord"]["mode"] == "bot_app"
    assert data["discord"]["has_bot_token"] is True
    assert data["discord"]["bot_token_masked"].endswith("1234")
    assert "ENV_SEEDED_TOKEN_ABCDEF1234" not in resp.text

    # PUT Discord with new token + snowflakes
    raw_token = "MTIxMjM0NTY3ODkwMTIzNDU2.GhIjKl.SuperSecretDiscordToken9876"
    raw_webhook = "https://discord.com/api/webhooks/123456789012345678/SecretWebhookPath9999"
    put_body = {
        "enabled": True,
        "mode": "bot_app",
        "application_id": "111222333444555666",
        "bot_token": raw_token,
        "guild_id": "222333444555666777",
        "channel_id": "333444555666777888",
        "alert_channel_id": "444555666777888999",
        "owner_id": "555666777888999000",
        "webhook_url": raw_webhook,
        "timeout": 12,
        "allow_custom_messages": True,
        "events": {
            "entry_fill": True,
            "exit_fill": True,
            "protection_trigger": True,
            "liquidation_warning": True,
            "warning": True,
            "exception": True,
            "startup": False,
            "strategy_msg": True,
        },
    }
    resp = client.put(f"{BASE_URI}/discord", json=put_body, headers=_auth_headers())
    assert resp.status_code == 200
    updated = resp.json()
    assert updated["reloaded"] is True
    assert updated["can_hot_reload"] is True
    assert "discord" in updated["active_channels"]
    assert updated["discord"]["has_bot_token"] is True
    assert updated["discord"]["bot_token_masked"].endswith("9876")
    assert raw_token not in resp.text
    assert raw_webhook not in resp.text

    # Verify encrypted store file on disk (0600 permissions, no plaintext secrets)
    store_path = tmp_path / NOTIFICATIONS_STORE_FILENAME
    assert store_path.exists()
    mode_bits = stat.S_IMODE(store_path.stat().st_mode)
    assert mode_bits == 0o600
    disk_text = store_path.read_text(encoding="utf-8")
    assert raw_token not in disk_text
    assert raw_webhook not in disk_text
    assert "bot_token_enc" in disk_text

    # PUT Discord again with empty/whitespace secret -> preserves existing encrypted secret
    put_body_preserve = {
        **put_body,
        "bot_token": "   ",
        "webhook_url": "",
        "timeout": 15,
    }
    resp2 = client.put(f"{BASE_URI}/discord", json=put_body_preserve, headers=_auth_headers())
    assert resp2.status_code == 200
    assert resp2.json()["discord"]["has_bot_token"] is True
    assert resp2.json()["discord"]["bot_token_masked"].endswith("9876")
    assert resp2.json()["discord"]["has_webhook_url"] is True
    assert resp2.json()["discord"]["timeout"] == 15

    # PUT Discord with clear_bot_token=True -> clears token permanently (does not re-seed env)
    put_body_clear = {
        **put_body,
        "bot_token": "",
        "clear_bot_token": True,
    }
    resp3 = client.put(f"{BASE_URI}/discord", json=put_body_clear, headers=_auth_headers())
    assert resp3.status_code == 200
    assert resp3.json()["discord"]["has_bot_token"] is False
    assert resp3.json()["discord"]["bot_token_masked"] == ""

    # Confirm runtime config updated too
    assert ftbot.config["discord"]["bot_token"] == ""
    assert any(mod.name == "discord" for mod in rpc_manager.registered_modules)


def test_notifications_put_telegram_and_webhook_and_validation_errors(
    webserver_notif_client, mocker
):
    conf, client, _ = webserver_notif_client

    # Invalid Discord snowflake -> 400
    bad_discord = client.put(
        f"{BASE_URI}/discord",
        json={"enabled": True, "mode": "bot_app", "channel_id": "invalid-id"},
        headers=_auth_headers(),
    )
    assert bad_discord.status_code == 400

    # SSRF-blocked generic webhook -> 400
    bad_wh = client.put(
        f"{BASE_URI}/webhook",
        json={"enabled": True, "url": "https://169.254.169.254/latest/meta-data/"},
        headers=_auth_headers(),
    )
    assert bad_wh.status_code == 400

    # Valid Telegram update in webserver mode -> reloaded=False, can_hot_reload=False
    tg_token = "123456789:AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPP"
    resp_tg = client.put(
        f"{BASE_URI}/telegram",
        json={
            "enabled": True,
            "token": tg_token,
            "chat_id": "-1001234567890",
            "topic_id": "42",
            "authorized_users": ["10001", "10002"],
            "allow_custom_messages": True,
            "balance_dust_level": 0.05,
            "reload": False,
            "notification_settings": {
                "status": "silent",
                "warning": "on",
                "startup": "on",
                "entry": "off",
                "entry_fill": "on",
                "entry_cancel": "off",
                "exit": "off",
                "exit_fill": "on",
                "exit_cancel": "off",
                "protection_trigger": "on",
                "protection_trigger_global": "on",
                "liquidation_warning": "on",
            },
        },
        headers=_auth_headers(),
    )
    assert resp_tg.status_code == 200
    tg_data = resp_tg.json()
    assert tg_data["reloaded"] is False
    assert tg_data["can_hot_reload"] is False
    assert tg_data["telegram"]["has_token"] is True
    assert tg_data["telegram"]["topic_id"] == "42"
    assert tg_data["telegram"]["notification_settings"]["status"] == "silent"
    assert tg_token not in resp_tg.text

    # Valid Webhook update
    wh_url = "https://hooks.example.com/freqtrade/secret-path-9999"
    resp_wh = client.put(
        f"{BASE_URI}/webhook",
        json={
            "enabled": True,
            "url": wh_url,
            "format": "json",
            "retries": 2,
            "retry_delay": 0.5,
            "timeout": 15,
            "allow_custom_messages": True,
            "events": {
                "entry_fill": True,
                "exit_fill": True,
                "warning": True,
                "exception": True,
                "startup": True,
            },
        },
        headers=_auth_headers(),
    )
    assert resp_wh.status_code == 200
    assert resp_wh.json()["webhook"]["has_url"] is True
    assert wh_url not in resp_wh.text
    assert conf["webhook"]["url"] == wh_url


# --- RPCManager Startup Override & Safe Hot-Reload ---


def test_rpc_manager_loads_encrypted_store_and_reloads_without_touching_apiserver(
    default_conf, tmp_path, mocker
):
    conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.DRY_RUN)
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())

    # Pre-persist encrypted Discord config
    save_discord_config(
        conf,
        {
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "PERSISTED_BOT_TOKEN_999999",
            "channel_id": "123456789012345678",
            "alert_channel_id": "987654321098765432",
        },
    )

    # Fresh config dict (without discord section) pointing at same user_data_dir
    fresh_conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.DRY_RUN)
    fresh_conf["webhook"] = {"enabled": True, "url": "https://hooks.example.com/a"}
    ftbot = get_patched_freqtradebot(mocker, fresh_conf)
    rpc_manager = RPCManager(ftbot)
    try:
        names = [mod.name for mod in rpc_manager.registered_modules]
        assert "apiserver" in names
        assert "discord" in names
        assert "webhook" in names

        apiserver_mod = next(m for m in rpc_manager.registered_modules if m.name == "apiserver")
        apiserver_cleanup_spy = mocker.spy(apiserver_mod, "cleanup")

        # Disable webhook and reload notifications
        fresh_conf["webhook"]["enabled"] = False
        active = rpc_manager.reload_notifications(fresh_conf)
        assert active == ["discord"]
        assert apiserver_cleanup_spy.call_count == 0
        assert any(mod is apiserver_mod for mod in rpc_manager.registered_modules)
        assert not any(mod.name == "webhook" for mod in rpc_manager.registered_modules)
        assert "webhook" not in rpc_manager._queues
        assert "webhook" not in rpc_manager._workers
        assert "discord" in rpc_manager._workers
    finally:
        rpc_manager.cleanup()
        ApiServer.shutdown()


# --- Test Endpoints (Discord Bot App / Webhook, Telegram, Generic Webhook) ---


def test_notification_test_endpoints(live_notif_client, mocker):
    _, _, client, _ = live_notif_client

    # Configure Discord Bot App + Telegram + Webhook
    bot_token = "TEST_DISCORD_SECRET_TOKEN_XYZ123"
    tg_token = "987654321:SECRET_TELEGRAM_TOKEN_ABC999"
    wh_url = "https://hooks.example.com/super-secret-hook-path"

    client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "bot_token": bot_token,
            "channel_id": "111111111111111111",
            "alert_channel_id": "222222222222222222",
        },
        headers=_auth_headers(),
    )
    client.put(
        f"{BASE_URI}/telegram",
        json={
            "enabled": False,
            "token": tg_token,
            "chat_id": "-100999888777",
            "topic_id": "77",
        },
        headers=_auth_headers(),
    )
    client.put(
        f"{BASE_URI}/webhook",
        json={
            "enabled": False,
            "url": wh_url,
            "format": "json",
        },
        headers=_auth_headers(),
    )

    captured_calls: list[dict] = []

    async def fake_post(self, url, **kwargs):
        captured_calls.append({"url": str(url), **kwargs})
        req = httpx.Request("POST", str(url))
        if "api.telegram.org" in str(url):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}, request=req)
        return httpx.Response(200, json={"id": "msg-1"}, request=req)

    mocker.patch("httpx.AsyncClient.post", fake_post)

    # 1. Discord bot_app primary test
    r1 = client.post(
        f"{BASE_URI}/discord/test",
        json={"target": "primary"},
        headers=_auth_headers(),
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["channel"] == "discord"
    assert d1["mode"] == "bot_app"
    assert d1["target"] == "primary"
    assert d1["http_status"] == 200
    assert bot_token not in d1["detail"]
    assert captured_calls[-1]["url"] == "https://discord.com/api/v10/channels/111111111111111111/messages"
    assert captured_calls[-1]["headers"]["Authorization"] == f"Bot {bot_token}"
    assert captured_calls[-1]["headers"]["User-Agent"] == DISCORD_USER_AGENT

    # 2. Discord bot_app alert test
    r2 = client.post(
        f"{BASE_URI}/discord/test",
        json={"target": "alert", "message": "Alert ping"},
        headers=_auth_headers(),
    )
    assert r2.status_code == 200
    assert r2.json()["ok"] is True
    assert r2.json()["target"] == "alert"
    assert captured_calls[-1]["url"] == "https://discord.com/api/v10/channels/222222222222222222/messages"

    # 3. Telegram test (includes message_thread_id, never leaks token)
    r3 = client.post(f"{BASE_URI}/telegram/test", json={}, headers=_auth_headers())
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["ok"] is True
    assert d3["channel"] == "telegram"
    assert tg_token not in d3["detail"]
    assert captured_calls[-1]["json"]["chat_id"] == "-100999888777"
    assert captured_calls[-1]["json"]["message_thread_id"] == 77

    # 4. Webhook test
    r4 = client.post(f"{BASE_URI}/webhook/test", headers=_auth_headers())
    assert r4.status_code == 200
    d4 = r4.json()
    assert d4["ok"] is True
    assert d4["channel"] == "webhook"
    assert d4["mode"] == "json"
    assert wh_url not in d4["detail"]

    # 5. Telegram error never leaks raw bot token in detail
    async def failing_post(self, url, **kwargs):
        raise httpx.ConnectError(f"Failed connecting to {url}")

    mocker.patch("httpx.AsyncClient.post", failing_post)
    r5 = client.post(f"{BASE_URI}/telegram/test", json={}, headers=_auth_headers())
    assert r5.status_code == 200
    d5 = r5.json()
    assert d5["ok"] is False
    assert d5["http_status"] is None
    assert tg_token not in d5["detail"]


# --- Carbon Audit Round 1 Regression Tests ---


def test_telegram_empty_topic_and_authorized_users_omitted_and_incomplete_skipped(
    default_conf, tmp_path, mocker, caplog
):
    from freqtrade.rpc.notifications_store import save_telegram_config

    conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.DRY_RUN)
    conf["telegram"] = {
        "enabled": True,
        "token": "123456:ValidToken",
        "chat_id": "-100123",
        "topic_id": "99",
        "authorized_users": ["10001"],
    }

    # Saving empty topic_id and empty authorized_users removes keys (avoids Telegram lockout)
    save_telegram_config(
        conf,
        {
            "enabled": True,
            "token": "123456:ValidToken",
            "chat_id": "-100123",
            "topic_id": "",
            "authorized_users": [],
        },
    )
    assert "topic_id" not in conf["telegram"]
    assert "authorized_users" not in conf["telegram"]

    # Missing token or chat_id skips instantiating Telegram in RPCManager
    conf_incomplete = _make_api_config(default_conf, tmp_path / "inc", runmode=RunMode.DRY_RUN)
    conf_incomplete["telegram"] = {"enabled": True, "token": "", "chat_id": ""}
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())
    tg_init_spy = mocker.patch("freqtrade.rpc.telegram.Telegram._init")
    ftbot = get_patched_freqtradebot(mocker, conf_incomplete)
    mgr = RPCManager(ftbot)
    try:
        assert not any(mod.name == "telegram" for mod in mgr.registered_modules)
        assert tg_init_spy.call_count == 0

        # Also skipped on reload_notifications
        active = mgr.reload_notifications(conf_incomplete)
        assert "telegram" not in active
        assert tg_init_spy.call_count == 0
    finally:
        mgr.cleanup()
        ApiServer.shutdown()


def test_rpc_manager_reload_does_not_deadlock_send_msg_or_sync_deliver_queued(
    default_conf, tmp_path, mocker
):
    import threading

    conf = _make_api_config(default_conf, tmp_path, runmode=RunMode.DRY_RUN)
    conf["webhook"] = {"enabled": True, "url": "https://hooks.example.com/a"}
    mocker.patch("freqtrade.rpc.api_server.ApiServer.start_api", MagicMock())
    ftbot = get_patched_freqtradebot(mocker, conf)
    mgr = RPCManager(ftbot)
    try:
        wh_mod = next(m for m in mgr.registered_modules if m.name == "webhook")
        cleanup_entered = threading.Event()
        allow_cleanup_exit = threading.Event()
        send_completed = threading.Event()

        def slow_cleanup():
            cleanup_entered.set()
            allow_cleanup_exit.wait(5)

        mocker.patch.object(wh_mod, "cleanup", side_effect=slow_cleanup)
        wh_send_spy = mocker.patch.object(wh_mod, "send_msg")

        # Start reload in background thread; it will block in slow_cleanup outside self._lock
        conf["webhook"]["enabled"] = False
        reload_thread = threading.Thread(target=mgr.reload_notifications, args=(conf,))
        reload_thread.start()
        assert cleanup_entered.wait(5)

        # send_msg from another thread must NOT block on slow_cleanup (no deadlock!)
        def call_send():
            mgr.send_msg({"type": RPCMessageType.STATUS, "status": "during-reload"})
            send_completed.set()

        sender = threading.Thread(target=call_send)
        sender.start()
        assert send_completed.wait(2), "send_msg stalled while reload_notifications was cleaning up"
        sender.join(2)

        allow_cleanup_exit.set()
        reload_thread.join(5)

        # Detached queued module must never be called synchronously via _dispatch_snapshot
        mgr._dispatch_snapshot(wh_mod, None, {"type": RPCMessageType.STATUS, "status": "detached"})
        assert wh_send_spy.call_count == 0
    finally:
        mgr.cleanup()
        ApiServer.shutdown()


def test_sanitize_config_redacts_discord_bot_token_and_alert_webhook():
    from freqtrade.configuration.config_secrets import sanitize_config

    cfg = {
        "discord": {
            "enabled": True,
            "bot_token": "SUPER_SECRET_BOT_TOKEN",
            "webhook_url": "https://discord.com/api/webhooks/1/primary",
            "alert_webhook_url": "https://discord.com/api/webhooks/2/alert",
        }
    }
    sanitized = sanitize_config(cfg)
    assert sanitized["discord"]["bot_token"] == "REDACTED"
    assert sanitized["discord"]["webhook_url"] == "REDACTED"
    assert sanitized["discord"]["alert_webhook_url"] == "REDACTED"


def test_webhook_error_log_redacts_secret_url_path_and_query(default_conf, mocker, caplog):
    from requests import RequestException

    from freqtrade.rpc.webhook import Webhook

    secret_path = "/api/webhooks/123456789012345678/UltraSecretWebhookToken"
    secret_query = "auth_key=TopSecretQuery999"
    secret_url = f"https://discord.com{secret_path}?{secret_query}"
    default_conf["webhook"] = {"enabled": True, "url": secret_url, "retries": 0}
    wh = Webhook(RPC(get_patched_freqtradebot(mocker, default_conf)), default_conf)

    mocker.patch(
        "freqtrade.rpc.webhook.post",
        side_effect=RequestException(
            f"404 Client Error for url: {secret_url} (path={secret_path}, q={secret_query})"
        ),
    )
    wh._send_msg({"value1": "hello"})

    logs = caplog.text
    assert secret_url not in logs
    assert secret_path not in logs
    assert secret_query not in logs
    assert "[REDACTED]" in logs


def test_ssrf_nonstandard_ipv4_bad_port_telegram_token_and_invalid_url(
    live_notif_client, default_conf, mocker
):
    from freqtrade.rpc.api_server.api_notifications import _sanitize_detail
    from freqtrade.rpc.notifications_store import validate_telegram_token

    _, _, client, _ = live_notif_client

    # Non-standard IPv4 SSRF bypasses blocked
    for sneaky in (
        "https://2130706433/hook",
        "https://0177.0.0.1/hook",
        "https://127.1/hook",
        "https://0xa9fea9fe/hook",
    ):
        with pytest.raises(ValueError):
            validate_generic_webhook_url(sneaky, default_conf)

    # Out-of-range port in Discord webhook returns SSRFBlockedError (not unhandled ValueError)
    with pytest.raises(ValueError, match="port"):
        validate_discord_webhook_url("https://discord.com:99999/api/webhooks/123456789012345/tok")

    # Telegram token rejects URL control characters
    for bad_token in (
        "123456:abc/evil",
        "123456:abc?x=1",
        "123456:abc#frag",
        "123456:abc@host",
        "123456:abc def",
        r"123456:abc\def",
    ):
        with pytest.raises(ValueError):
            validate_telegram_token(bad_token)

    bad_tg_resp = client.put(
        f"{BASE_URI}/telegram",
        json={"enabled": True, "token": "123456:abc/evil", "chat_id": "-1001"},
        headers=_auth_headers(),
    )
    assert bad_tg_resp.status_code == 400

    # Partial URL path & query redaction in _sanitize_detail
    secret_url = "https://hooks.example.com/secret/webhook/token123?api_key=XYZ9876"
    redacted = _sanitize_detail(
        "Failed on /secret/webhook/token123 with api_key=XYZ9876",
        (secret_url,),
    )
    assert "/secret/webhook/token123" not in redacted
    assert "api_key=XYZ9876" not in redacted
    assert "[REDACTED]" in redacted

    # httpx.InvalidURL caught cleanly (200 ok=False, never 500)
    client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "SAFE_TOKEN_123456",
            "channel_id": "111111111111111111",
        },
        headers=_auth_headers(),
    )

    async def raise_invalid_url(self, url, **kwargs):
        raise httpx.InvalidURL(f"Bad URL {url}")

    mocker.patch("httpx.AsyncClient.post", raise_invalid_url)
    r_inv = client.post(f"{BASE_URI}/discord/test", json={}, headers=_auth_headers())
    assert r_inv.status_code == 200
    assert r_inv.json()["ok"] is False
    assert "InvalidURL" in r_inv.json()["detail"]


def test_master_key_rotation_does_not_brick_store_or_api(live_notif_client):
    _, _, client, tmp_path = live_notif_client

    r_put = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "OLD_KEY_SECRET_TOKEN_1234",
            "channel_id": "111111111111111111",
        },
        headers=_auth_headers(),
    )
    assert r_put.status_code == 200

    # Rotate master key file on disk -> previously encrypted secret cannot be decrypted
    key_file = tmp_path / ".llm_master.key"
    assert key_file.exists()
    key_file.write_bytes(b"rotated-brand-new-master-key-material-for-test")

    # GET must succeed (not 500) with empty secret instead of crashing
    r_get = client.get(BASE_URI, headers=_auth_headers())
    assert r_get.status_code == 200
    assert r_get.json()["discord"]["has_bot_token"] is False
    assert r_get.json()["discord"]["channel_id"] == "111111111111111111"

    # Re-saving new secret recovers cleanly
    r_recover = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "NEW_KEY_SECRET_TOKEN_5678",
            "channel_id": "111111111111111111",
        },
        headers=_auth_headers(),
    )
    assert r_recover.status_code == 200
    assert r_recover.json()["discord"]["has_bot_token"] is True
    assert r_recover.json()["discord"]["bot_token_masked"].endswith("5678")


def test_discord_rpchandler_init_redirects_disabled_and_env_mode_inference(
    default_conf, tmp_path, mocker, monkeypatch
):
    from freqtrade.rpc.notifications_store import apply_stored_notifications_to_config

    monkeypatch.setenv("DISCORD_BOT_TOKEN", "ENV_BOT_TOKEN_123456")
    monkeypatch.setenv("DISCORD_CHANNEL_ID", "123456789012345678")
    monkeypatch.setenv(
        "DISCORD_ALERT_WEBHOOK_URL",
        "https://discord.com/api/webhooks/123456789012345678/alert-env-tok",
    )

    conf = default_conf.copy()
    conf["user_data_dir"] = tmp_path
    conf["discord"] = {"enabled": True, "warning": True}
    apply_stored_notifications_to_config(conf)
    assert conf["discord"]["bot_token"] == "ENV_BOT_TOKEN_123456"
    assert conf["discord"]["channel_id"] == "123456789012345678"
    assert conf["discord"]["alert_webhook_url"].endswith("/alert-env-tok")

    post_mock = MagicMock()
    post_mock.return_value.raise_for_status = MagicMock()
    mocker.patch("freqtrade.rpc.discord.post", post_mock)

    rpc = RPC(get_patched_freqtradebot(mocker, conf))
    discord = Discord(rpc, conf)
    assert discord._rpc is rpc
    assert discord._mode == "bot_app"

    discord.send_msg({"type": RPCMessageType.WARNING, "status": "redirect check"})
    assert post_mock.call_count == 1
    assert post_mock.call_args[1]["allow_redirects"] is False


def test_unified_fields_echo_back_legacy_store_fallback_and_validation(
    live_notif_client, mocker, monkeypatch
):
    """Verify brief_style, disable_emoji, interactions, auth users, and all 14 unified events."""
    import json

    ftbot, _, client, tmp_path = live_notif_client
    ftbot.config["discord"] = {
        "enabled": True,
        "mode": "bot_app",
        "brief_style": "decision",
        "disable_emoji": True,
        "enable_interactions": False,
        "authorized_user_ids": ["111222333444555666"],
    }
    ftbot.config["telegram"] = {
        "enabled": True,
        "token": "",
        "chat_id": "",
        "brief_style": "pentagon",
        "disable_emoji": True,
        "notification_settings": {
            "status": "silent",
            "strategy_msg": "off",
            "exception": "silent",
        },
    }
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "111222333:ENV_TG_FALLBACK_TOKEN")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "998877665")

    # Simulate an older notifications.enc.json lacking new fields
    store_path = tmp_path / NOTIFICATIONS_STORE_FILENAME
    store_path.write_text(
        json.dumps(
            {
                "version": 1,
                "discord": {
                    "enabled": True,
                    "mode": "bot_app",
                    "application_id": "",
                    "bot_token_enc": "",
                    "guild_id": "100000000000000001",
                    "channel_id": "100000000000000002",
                    "alert_channel_id": "",
                    "owner_id": "100000000000000003",
                    "webhook_url_enc": "",
                    "alert_webhook_url_enc": "",
                    "timeout": 10,
                    "allow_custom_messages": True,
                    "events": {"entry_fill": True, "protection_trigger": False},
                },
            }
        ),
        encoding="utf-8",
    )

    resp = client.get(BASE_URI, headers=_auth_headers())
    assert resp.status_code == 200
    data = resp.json()

    # Legacy Discord store inherits missing fields from config & mirrors protection_trigger_global
    assert data["disable_emoji"] is True
    assert data["brief_style"] == "decision"
    assert "disable_emoji" not in data["discord"]
    assert "disable_emoji" not in data["telegram"]
    assert "brief_style" not in data["discord"]
    assert "brief_style" not in data["telegram"]
    assert "allow_custom_messages" not in data["discord"]
    assert "allow_custom_messages" not in data["telegram"]
    assert "allow_custom_messages" not in data["webhook"]
    assert data["discord"]["enable_interactions"] is False
    assert data["discord"]["authorized_user_ids"] == ["111222333444555666"]
    assert data["discord"]["events"]["protection_trigger"] is False
    assert data["discord"]["events"]["protection_trigger_global"] is False
    assert data["discord"]["events"]["entry"] is False
    assert data["discord"]["events"]["wick_opportunity"] is True
    assert len(data["discord"]["events"]) == 15
    assert data["wick_opportunity"] == {
        "level": "market_panic_only",
        "cooldown_sec": 300,
        "notify_in_observe_only": True,
    }

    # Telegram echoes env fallback + all 15 settings
    assert data["telegram"]["has_token"] is True
    assert data["telegram"]["chat_id"] == "998877665"
    assert data["telegram"]["notification_settings"]["status"] == "silent"
    assert data["telegram"]["notification_settings"]["strategy_msg"] == "off"
    assert data["telegram"]["notification_settings"]["exception"] == "silent"
    assert data["telegram"]["notification_settings"]["wick_opportunity"] == "on"
    assert len(data["telegram"]["notification_settings"]) == 15

    # Reject non-snowflake in Discord authorized_user_ids
    bad_auth = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "authorized_user_ids": ["admin"],
        },
        headers=_auth_headers(),
    )
    assert bad_auth.status_code == 400

    # Toggle single global disable_emoji & brief_style controls -> lockstep across Discord/Telegram
    put_global_off = client.put(
        BASE_URI,
        json={"disable_emoji": False},
        headers=_auth_headers(),
    )
    assert put_global_off.status_code == 200
    assert put_global_off.json()["disable_emoji"] is False
    assert put_global_off.json()["brief_style"] == "decision"
    assert ftbot.config["discord"]["disable_emoji"] is False
    assert ftbot.config["telegram"]["disable_emoji"] is False

    put_style_default = client.put(
        BASE_URI,
        json={"brief_style": "default"},
        headers=_auth_headers(),
    )
    assert put_style_default.status_code == 200
    assert put_style_default.json()["brief_style"] == "default"
    assert put_style_default.json()["disable_emoji"] is False
    assert ftbot.config["discord"]["brief_style"] == "default"
    assert ftbot.config["telegram"]["brief_style"] == "default"

    # Legacy "pentagon" input normalizes cleanly to canonical "decision"
    put_style_pentagon = client.put(
        BASE_URI,
        json={"brief_style": "pentagon"},
        headers=_auth_headers(),
    )
    assert put_style_pentagon.status_code == 200
    assert put_style_pentagon.json()["brief_style"] == "decision"
    assert ftbot.config["discord"]["brief_style"] == "decision"
    assert ftbot.config["telegram"]["brief_style"] == "decision"

    # Save valid unified Discord & Telegram settings and verify strategy_msg single control point
    put_d = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "application_id": "123456789012345678",
            "authorized_user_ids": ["222333444555666777", "222333444555666777"],
            "enable_interactions": True,
            "events": {
                "entry": True,
                "entry_fill": True,
                "entry_cancel": False,
                "exit": True,
                "exit_fill": True,
                "exit_cancel": False,
                "protection_trigger": True,
                "protection_trigger_global": False,
                "liquidation_warning": True,
                "warning": True,
                "exception": True,
                "startup": True,
                "status": True,
                "strategy_msg": False,
            },
        },
        headers=_auth_headers(),
    )
    assert put_d.status_code == 200
    d_out = put_d.json()["discord"]
    assert d_out["application_id"] == "123456789012345678"
    assert d_out["authorized_user_ids"] == ["222333444555666777"]
    assert d_out["enable_interactions"] is True
    assert put_d.json()["brief_style"] == "decision"
    assert put_d.json()["disable_emoji"] is False
    assert d_out["events"]["entry"] is True
    assert d_out["events"]["status"] is True
    assert d_out["events"]["protection_trigger_global"] is False
    assert d_out["events"]["strategy_msg"] is False
    assert ftbot.config["discord"]["allow_custom_messages"] is False
    assert ftbot.config["discord"]["brief_style"] == "decision"
    assert ftbot.config["discord"]["authorized_user_ids"] == ["222333444555666777"]

    put_t = client.put(
        f"{BASE_URI}/telegram",
        json={
            "enabled": False,
            "chat_id": "998877665",
            "notification_settings": {
                "entry": "on",
                "entry_fill": "on",
                "entry_cancel": "silent",
                "exit": "on",
                "exit_fill": "on",
                "exit_cancel": "silent",
                "protection_trigger": "on",
                "protection_trigger_global": "on",
                "liquidation_warning": "on",
                "warning": "on",
                "exception": "on",
                "startup": "on",
                "status": "silent",
                "strategy_msg": "silent",
            },
        },
        headers=_auth_headers(),
    )
    assert put_t.status_code == 200
    t_out = put_t.json()["telegram"]
    assert put_t.json()["brief_style"] == "decision"
    assert put_t.json()["disable_emoji"] is False
    assert t_out["notification_settings"]["strategy_msg"] == "silent"
    assert t_out["notification_settings"]["exception"] == "on"
    assert ftbot.config["telegram"]["allow_custom_messages"] is True
    assert ftbot.config["telegram"]["brief_style"] == "decision"
    assert ftbot.config["telegram"]["notification_settings"]["strategy_msg"] == "silent"

    # Verify /test uses the single global disable_emoji switch (strips emojis when True)
    assert (
        client.put(BASE_URI, json={"disable_emoji": True}, headers=_auth_headers()).status_code
        == 200
    )
    assert ftbot.config["discord"]["disable_emoji"] is True
    assert ftbot.config["telegram"]["disable_emoji"] is True
    client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "bot_token": "TEST_STYLE_TOKEN_123456",
            "channel_id": "100000000000000002",
            "brief_style": "decision",
        },
        headers=_auth_headers(),
    )
    captured: list[dict] = []

    async def fake_style_post(self, url, **kwargs):
        captured.append({"url": str(url), **kwargs})
        req = httpx.Request("POST", str(url))
        return httpx.Response(200, json={"id": "msg-style"}, request=req)

    mocker.patch("httpx.AsyncClient.post", fake_style_post)
    r_test = client.post(f"{BASE_URI}/discord/test", json={}, headers=_auth_headers())
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is True
    embed_title = captured[-1]["json"]["embeds"][0]["title"]
    assert "Discord 主频道连通测试" in embed_title
    assert "✅" not in embed_title


def test_partial_put_preserves_omitted_fields_telegram_validation_and_env_auth_users(
    live_notif_client, default_conf, tmp_path, mocker, monkeypatch
):
    """Cover partial PUT preservation, Telegram ID validation, legacy auth, and env fill."""
    import json

    from freqtrade.rpc.notifications_store import apply_stored_notifications_to_config

    ftbot, _, client, live_tmp = live_notif_client

    # 1. Telegram rejects autofilled/non-numeric chat_id, topic_id, authorized_users -> 400
    for bad_payload in (
        {"enabled": True, "chat_id": "admin"},
        {"enabled": True, "chat_id": "-100123", "topic_id": "abc"},
        {"enabled": True, "chat_id": "-100123", "authorized_users": ["admin"]},
    ):
        r_bad = client.put(f"{BASE_URI}/telegram", json=bad_payload, headers=_auth_headers())
        assert r_bad.status_code == 400

    # 2. Seed full Telegram & Discord state, then send partial/legacy PUTs and confirm no clobber
    assert (
        client.put(
            f"{BASE_URI}/discord",
            json={
                "enabled": True,
                "mode": "bot_app",
                "channel_id": "100000000000000002",
                "authorized_user_ids": ["111222333444555666"],
                "brief_style": "pentagon",
                "events": {
                    "entry": True,
                    "status": True,
                    "protection_trigger": True,
                    "protection_trigger_global": True,
                },
            },
            headers=_auth_headers(),
        ).status_code
        == 200
    )

    # Partial PUT omitting `events` and `authorized_user_ids` preserves them
    r_d_partial = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "channel_id": "100000000000000002",
        },
        headers=_auth_headers(),
    )
    assert r_d_partial.status_code == 200
    d_part = r_d_partial.json()["discord"]
    assert d_part["authorized_user_ids"] == ["111222333444555666"]
    assert d_part["events"]["entry"] is True
    assert d_part["events"]["status"] is True

    # Legacy Discord PUT sets protection_trigger=False without protection_trigger_global
    # -> mirrors to protection_trigger_global while preserving entry=True and status=True
    r_d_legacy = client.put(
        f"{BASE_URI}/discord",
        json={
            "enabled": True,
            "mode": "bot_app",
            "channel_id": "100000000000000002",
            "events": {"protection_trigger": False},
        },
        headers=_auth_headers(),
    )
    assert r_d_legacy.status_code == 200
    d_leg = r_d_legacy.json()["discord"]
    assert d_leg["events"]["protection_trigger"] is False
    assert d_leg["events"]["protection_trigger_global"] is False
    assert d_leg["events"]["entry"] is True
    assert d_leg["events"]["status"] is True

    # Telegram full save, then partial legacy PUT (omits authorized_users/strategy_msg/exception)
    assert (
        client.put(
            f"{BASE_URI}/telegram",
            json={
                "enabled": False,
                "chat_id": "100000001",
                "authorized_users": ["100000001"],
                "notification_settings": {
                    "status": "silent",
                    "strategy_msg": "off",
                    "exception": "silent",
                },
            },
            headers=_auth_headers(),
        ).status_code
        == 200
    )
    r_t_partial = client.put(
        f"{BASE_URI}/telegram",
        json={
            "enabled": False,
            "chat_id": "100000001",
            "notification_settings": {"warning": "silent"},
        },
        headers=_auth_headers(),
    )
    assert r_t_partial.status_code == 200
    t_part = r_t_partial.json()["telegram"]
    assert t_part["authorized_users"] == ["100000001"]
    assert t_part["notification_settings"]["warning"] == "silent"
    assert t_part["notification_settings"]["status"] == "silent"
    assert t_part["notification_settings"]["strategy_msg"] == "off"
    assert t_part["notification_settings"]["exception"] == "silent"

    # 3. Legacy telegram store lacking authorized_users falls back to config
    store_path = live_tmp / NOTIFICATIONS_STORE_FILENAME
    raw_store = json.loads(store_path.read_text(encoding="utf-8"))
    raw_store["telegram"].pop("authorized_users", None)
    store_path.write_text(json.dumps(raw_store), encoding="utf-8")
    ftbot.config["telegram"]["authorized_users"] = ["777888999"]
    r_get = client.get(BASE_URI, headers=_auth_headers())
    assert r_get.status_code == 200
    assert r_get.json()["telegram"]["authorized_users"] == ["777888999"]

    # 4. Startup env defaults fill authorized_users & authorized_user_ids for unstored channels
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:ENV_TOK")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "100000001")
    monkeypatch.setenv("TELEGRAM_AUTHORIZED_USERS", "100000001, 999888")
    monkeypatch.setenv("DISCORD_AUTHORIZED_USER_IDS", "111222333444555666")
    startup_conf = default_conf.copy()
    startup_conf["user_data_dir"] = tmp_path / "env_auth"
    startup_conf["telegram"] = {"enabled": True, "token": "", "chat_id": ""}
    startup_conf["discord"] = {"enabled": True}
    apply_stored_notifications_to_config(startup_conf)
    assert startup_conf["telegram"]["authorized_users"] == ["100000001", "999888"]
    assert startup_conf["discord"]["authorized_user_ids"] == ["111222333444555666"]


def test_discord_renders_five_newly_exposed_events_in_default_and_decision_styles(
    default_conf, mocker
):
    """Verify Discord.send_msg renders entry, entry_cancel, exit, exit_cancel, and status."""
    from datetime import UTC, datetime

    post_mock = MagicMock()
    post_mock.return_value.status_code = 200
    post_mock.return_value.raise_for_status = MagicMock()
    mocker.patch("freqtrade.rpc.discord.post", post_mock)

    base_events = {
        "enabled": True,
        "mode": "bot_app",
        "bot_token": "TEST_TOKEN_123456",
        "channel_id": "100000000000000002",
        "entry": True,
        "entry_cancel": True,
        "exit": True,
        "exit_cancel": True,
        "status": True,
    }
    sample_messages = [
        {
            "type": RPCMessageType.ENTRY,
            "trade_id": 10,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "order_rate": 65000.5,
            "limit": 65000.5,
            "amount": 0.01,
            "enter_tag": "qwen_long",
            "open_date": datetime(2026, 1, 1, tzinfo=UTC),
        },
        {
            "type": RPCMessageType.ENTRY_CANCEL,
            "trade_id": 10,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "reason": "timeout",
        },
        {
            "type": RPCMessageType.EXIT,
            "trade_id": 10,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "order_rate": 66000.0,
            "limit": 66000.0,
            "amount": 0.01,
            "profit_ratio": 0.015,
            "exit_reason": "roi",
            "close_date": datetime(2026, 1, 1, tzinfo=UTC),
        },
        {
            "type": RPCMessageType.EXIT_CANCEL,
            "trade_id": 10,
            "exchange": "Binance",
            "pair": "BTC/USDT:USDT",
            "direction": "Long",
            "reason": "cancelled on exchange",
        },
        {
            "type": RPCMessageType.STATUS,
            "status": "running",
        },
    ]

    for style in ("default", "decision"):
        post_mock.reset_mock()
        conf = default_conf.copy()
        conf["discord"] = {**base_events, "brief_style": style}
        rpc = RPC(get_patched_freqtradebot(mocker, conf))
        discord = Discord(rpc, conf)
        try:
            for msg in sample_messages:
                discord.send_msg(msg)
            assert post_mock.call_count == 5
            for call in post_mock.call_args_list:
                embeds = call.kwargs["json"]["embeds"]
                assert len(embeds) == 1
                assert embeds[0]["title"]
        finally:
            discord.cleanup()
