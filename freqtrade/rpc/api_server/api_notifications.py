"""FastAPI REST endpoints for Notification Configuration & Testing (/api/v1/notifications/*).

Works in BOTH trading mode (with live hot-reload) and webserver mode (persists encrypted store).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field

from freqtrade.constants import Config
from freqtrade.llm.ssrf import PinnedAsyncHTTPTransport, SSRFBlockedError
from freqtrade.rpc.api_server.deps import get_config, get_rpc_optional
from freqtrade.rpc.approval import (
    format_discord_pentagon_event_embed,
    format_local_datetime,
    format_pentagon_notification,
    strip_emojis,
)
from freqtrade.rpc.discord import DISCORD_API_V10_BASE, DISCORD_USER_AGENT
from freqtrade.rpc.notifications_store import (
    build_webhook_ssrf_policy,
    get_effective_runtime,
    runtime_to_public,
    save_discord_config,
    save_notifications_global_config,
    save_telegram_config,
    save_webhook_config,
    validate_discord_snowflake,
    validate_discord_webhook_url,
    validate_generic_webhook_url,
    validate_telegram_token,
)
from freqtrade.rpc.rpc_manager import NOTIFICATION_MODULE_NAMES, RPCManager
from freqtrade.wickcatch.opportunity_notifier import (
    DEFAULT_COOLDOWN_SEC,
    MAX_COOLDOWN_SEC,
    MIN_COOLDOWN_SEC,
    build_sample_wick_opportunity_msg,
)


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["Notifications"])

TelegramSettingValue = Literal["on", "silent", "off"]
BriefStyleCanonical = Literal["default", "decision"]
BriefStyleInput = Literal["default", "decision", "pentagon"]
WickOpportunityLevelLiteral = Literal["market_panic_only", "all_spikes", "eligible_only"]
NotificationTestSampleType = Literal["connectivity", "wick_opportunity"]


# --- Pydantic Schemas ---


class DiscordEventsModel(BaseModel):
    entry: bool = False
    entry_fill: bool = True
    entry_cancel: bool = False
    exit: bool = False
    exit_fill: bool = True
    exit_cancel: bool = False
    protection_trigger: bool = True
    protection_trigger_global: bool = True
    liquidation_warning: bool = True
    warning: bool = True
    exception: bool = True
    startup: bool = True
    status: bool = False
    strategy_msg: bool = True
    wick_opportunity: bool = True


class DiscordNotificationOut(BaseModel):
    enabled: bool
    mode: Literal["bot_app", "webhook"]
    application_id: str
    has_bot_token: bool
    bot_token_masked: str
    guild_id: str
    channel_id: str
    alert_channel_id: str
    owner_id: str
    authorized_user_ids: list[str]
    enable_interactions: bool
    has_webhook_url: bool
    webhook_url_masked: str
    has_alert_webhook_url: bool
    alert_webhook_url_masked: str
    timeout: int
    events: DiscordEventsModel


class DiscordNotificationUpdate(BaseModel):
    enabled: bool
    mode: Literal["bot_app", "webhook"] = "webhook"
    application_id: str = ""
    bot_token: str | None = None
    clear_bot_token: bool = False
    guild_id: str = ""
    channel_id: str = ""
    alert_channel_id: str = ""
    owner_id: str = ""
    authorized_user_ids: list[str] | None = None
    enable_interactions: bool | None = None
    webhook_url: str | None = None
    clear_webhook_url: bool = False
    alert_webhook_url: str | None = None
    clear_alert_webhook_url: bool = False
    timeout: int = Field(default=10, ge=1, le=60)
    events: DiscordEventsModel = Field(default_factory=DiscordEventsModel)


class TelegramNotificationSettingsModel(BaseModel):
    entry: TelegramSettingValue = "on"
    entry_fill: TelegramSettingValue = "on"
    entry_cancel: TelegramSettingValue = "on"
    exit: TelegramSettingValue = "on"
    exit_fill: TelegramSettingValue = "on"
    exit_cancel: TelegramSettingValue = "on"
    protection_trigger: TelegramSettingValue = "on"
    protection_trigger_global: TelegramSettingValue = "on"
    liquidation_warning: TelegramSettingValue = "on"
    warning: TelegramSettingValue = "on"
    exception: TelegramSettingValue = "on"
    startup: TelegramSettingValue = "on"
    status: TelegramSettingValue = "on"
    strategy_msg: TelegramSettingValue = "on"
    wick_opportunity: TelegramSettingValue = "on"


class TelegramNotificationOut(BaseModel):
    enabled: bool
    has_token: bool
    token_masked: str
    chat_id: str
    topic_id: str
    authorized_users: list[str]
    balance_dust_level: float
    reload: bool
    notification_settings: TelegramNotificationSettingsModel


class TelegramNotificationUpdate(BaseModel):
    enabled: bool
    token: str | None = None
    clear_token: bool = False
    chat_id: str = ""
    topic_id: str = ""
    authorized_users: list[str] | None = None
    balance_dust_level: float = Field(default=0.01, ge=0.0)
    reload: bool = True
    notification_settings: TelegramNotificationSettingsModel = Field(
        default_factory=TelegramNotificationSettingsModel
    )


class WebhookEventsModel(BaseModel):
    entry_fill: bool = True
    exit_fill: bool = True
    warning: bool = True
    exception: bool = True
    startup: bool = False
    wick_opportunity: bool = True


class WebhookNotificationOut(BaseModel):
    enabled: bool
    has_url: bool
    url_masked: str
    format: Literal["json", "form", "raw"]
    retries: int
    retry_delay: float
    timeout: int
    events: WebhookEventsModel


class WebhookNotificationUpdate(BaseModel):
    enabled: bool
    url: str | None = None
    clear_url: bool = False
    format: Literal["json", "form", "raw"] = "json"
    retries: int = Field(default=1, ge=0, le=10)
    retry_delay: float = Field(default=0.1, ge=0.0, le=60.0)
    timeout: int = Field(default=10, ge=1, le=60)
    events: WebhookEventsModel = Field(default_factory=WebhookEventsModel)


class WickOpportunityPolicyOut(BaseModel):
    level: WickOpportunityLevelLiteral = "market_panic_only"
    cooldown_sec: int = Field(
        default=DEFAULT_COOLDOWN_SEC, ge=MIN_COOLDOWN_SEC, le=MAX_COOLDOWN_SEC
    )
    notify_in_observe_only: bool = True


class WickOpportunityPolicyUpdate(BaseModel):
    level: WickOpportunityLevelLiteral | None = None
    cooldown_sec: int | None = Field(default=None, ge=MIN_COOLDOWN_SEC, le=MAX_COOLDOWN_SEC)
    notify_in_observe_only: bool | None = None


class NotificationsGlobalUpdate(BaseModel):
    disable_emoji: bool | None = None
    brief_style: BriefStyleInput | None = None
    wick_opportunity: WickOpportunityPolicyUpdate | None = None


class NotificationsConfigOut(BaseModel):
    can_hot_reload: bool
    active_channels: list[str]
    disable_emoji: bool
    brief_style: BriefStyleCanonical
    wick_opportunity: WickOpportunityPolicyOut
    discord: DiscordNotificationOut
    telegram: TelegramNotificationOut
    webhook: WebhookNotificationOut


class NotificationsUpdateOut(NotificationsConfigOut):
    reloaded: bool


class NotificationTestRequest(BaseModel):
    target: Literal["primary", "alert"] = "primary"
    message: str | None = None
    sample_type: NotificationTestSampleType = "connectivity"


class NotificationTestOut(BaseModel):
    ok: bool
    channel: str
    mode: str
    target: str
    http_status: int | None = None
    latency_ms: float
    detail: str


# --- Helpers ---


def _get_live_rpc_manager() -> RPCManager | Any | None:
    rpc = get_rpc_optional()
    if rpc is None:
        return None
    ft = getattr(rpc, "_freqtrade", None)
    if ft is None:
        return None
    mgr = getattr(ft, "rpc", None)
    if mgr is None:
        return None
    if isinstance(mgr, RPCManager):
        return mgr
    if callable(getattr(mgr, "reload_notifications", None)) and isinstance(
        getattr(mgr, "registered_modules", None), list
    ):
        return mgr
    return None


def _active_channels_for_response(
    mgr: Any | None,
    effective: dict[str, dict[str, Any]],
) -> list[str]:
    if mgr is not None:
        if callable(getattr(mgr, "get_active_notification_channels", None)):
            channels = mgr.get_active_notification_channels()
            if isinstance(channels, list):
                return [str(ch) for ch in channels if ch in NOTIFICATION_MODULE_NAMES]
        mods = getattr(mgr, "registered_modules", None)
        if isinstance(mods, list):
            return [
                mod.name
                for mod in mods
                if getattr(mod, "name", None) in NOTIFICATION_MODULE_NAMES
            ]
    return [ch for ch in ("discord", "telegram", "webhook") if effective[ch]["enabled"]]


def _build_config_response(
    effective: dict[str, Any],
    *,
    mgr: Any | None,
    active_channels: list[str] | None = None,
) -> NotificationsConfigOut:
    public = runtime_to_public(effective)
    return NotificationsConfigOut(
        can_hot_reload=mgr is not None,
        active_channels=(
            active_channels
            if active_channels is not None
            else _active_channels_for_response(mgr, effective)
        ),
        disable_emoji=bool(public["disable_emoji"]),
        brief_style=public["brief_style"],
        wick_opportunity=WickOpportunityPolicyOut(**public["wick_opportunity"]),
        discord=DiscordNotificationOut(**public["discord"]),
        telegram=TelegramNotificationOut(**public["telegram"]),
        webhook=WebhookNotificationOut(**public["webhook"]),
    )


def _apply_and_build_update(
    config: Config,
    effective: dict[str, Any],
) -> NotificationsUpdateOut:
    mgr = _get_live_rpc_manager()
    reloaded = False
    active_channels: list[str] | None = None
    if mgr is not None:
        reloaded_channels = mgr.reload_notifications(config)
        reloaded = True
        if isinstance(reloaded_channels, list):
            active_channels = [str(ch) for ch in reloaded_channels]

    base = _build_config_response(effective, mgr=mgr, active_channels=active_channels)
    return NotificationsUpdateOut(
        reloaded=reloaded,
        **base.model_dump(),
    )


def _sanitize_detail(detail: str, secrets: Iterable[str]) -> str:
    needles: list[str] = []
    for secret in secrets:
        s = (secret or "").strip()
        if not s or len(s) < 4:
            continue
        needles.append(s)
        if "://" in s:
            parsed = urlparse(s)
            if parsed.path and parsed.path != "/" and len(parsed.path) >= 4:
                needles.append(parsed.path)
            if parsed.query and len(parsed.query) >= 4:
                needles.append(parsed.query)
    sanitized = detail
    for needle in sorted(set(needles), key=len, reverse=True):
        sanitized = sanitized.replace(needle, "[REDACTED]")
    return sanitized[:500]


def _build_discord_test_embed(
    target: str,
    message: str | None,
    bot_name: str,
    *,
    disable_emoji: bool = True,
    brief_style: str = "default",
    sample_type: NotificationTestSampleType = "connectivity",
) -> dict[str, Any]:
    now_str = format_local_datetime()
    is_alert = target == "alert"
    style = str(brief_style or "default").strip().lower()
    strip = bool(disable_emoji)

    if sample_type == "wick_opportunity":
        sample = build_sample_wick_opportunity_msg(bot_name=bot_name, disable_emoji=strip)
        bluf = (message or "").strip() or str(sample["summary"])
        rows: list[tuple[str, Any]] = [
            ("交易对", sample["pair"]),
            ("插针定性", sample["activity_label"]),
            ("执行策略", sample["execution_label"]),
            ("风控门控", sample["gate_label"]),
            ("全市场下跌广度", f"{sample['basket_dropping']}/{sample['basket_total']} (100%)"),
            ("发送时间", now_str),
        ]
        if bot_name:
            rows.insert(0, ("实例名称", bot_name))
        if style in ("pentagon", "decision"):
            return format_discord_pentagon_event_embed(
                category="alert",
                title=str(sample["title"]),
                bluf=bluf,
                fields=rows,
                pair=str(sample["pair"]),
                action="仅观察模式 (未下单), 此消息为连通与样式模拟。",
                footer_text=f"测试模式 · 接针机会模拟 · {now_str}",
                disable_emoji=strip,
            )
        fields = [{"name": k, "value": str(v), "inline": True} for k, v in rows]
        return {
            "embeds": [
                {
                    "title": str(sample["title"]),
                    "description": str(sample["msg"])[:2048],
                    "color": 0xF59E0B,
                    "fields": fields,
                }
            ]
        }

    if style in ("pentagon", "decision"):
        channel_label = "告警频道" if is_alert else "主频道"
        icon = (
            ""
            if strip
            else ("\N{WARNING SIGN}\uFE0F " if is_alert else "\N{WHITE HEAVY CHECK MARK} ")
        )
        title = f"[测试模式] {icon}Discord {channel_label}连通测试"
        bluf = (message or "").strip() or (
            f"Discord {channel_label} 推送与交互按钮链路正常。"
        )
        rows: list[tuple[str, Any]] = [
            ("目标通道", channel_label),
            ("发送时间", now_str),
        ]
        if bot_name:
            rows.insert(0, ("实例名称", bot_name))
        return format_discord_pentagon_event_embed(
            category="alert" if is_alert else "system",
            title=title,
            bluf=bluf,
            fields=rows,
            footer_text=f"连通测试 · {now_str}",
            disable_emoji=strip,
        )

    title = (
        "[测试模式] Freqtrade Alert Channel Test"
        if is_alert
        else "[测试模式] Freqtrade Notification Test"
    )
    text = (message or "").strip() or (
        "Alert channel connectivity test succeeded."
        if is_alert
        else "Primary channel connectivity test succeeded."
    )
    fields = [
        {"name": "Target", "value": target, "inline": True},
        {"name": "Time", "value": now_str, "inline": True},
    ]
    if bot_name:
        fields.insert(0, {"name": "Bot", "value": bot_name, "inline": True})
    if strip:
        title = strip_emojis(title)
        text = strip_emojis(text)
        fields = [
            {
                "name": strip_emojis(f["name"]),
                "value": strip_emojis(f["value"]),
                "inline": f["inline"],
            }
            for f in fields
        ]
    return {
        "embeds": [
            {
                "title": title,
                "description": text[:2048],
                "color": 0xF59E0B if is_alert else 0x22C55E,
                "fields": fields,
            }
        ]
    }


# --- Routes ---


@router.get("", response_model=NotificationsConfigOut)
def get_notifications(config: Config = Depends(get_config)) -> NotificationsConfigOut:
    effective = get_effective_runtime(config)
    mgr = _get_live_rpc_manager()
    return _build_config_response(effective, mgr=mgr)


@router.put("", response_model=NotificationsUpdateOut)
def update_notifications_global(
    payload: NotificationsGlobalUpdate,
    config: Config = Depends(get_config),
) -> NotificationsUpdateOut:
    effective = save_notifications_global_config(config, payload.model_dump(exclude_none=True))
    return _apply_and_build_update(config, effective)


@router.put("/discord", response_model=NotificationsUpdateOut)
def update_discord_notifications(
    payload: DiscordNotificationUpdate,
    config: Config = Depends(get_config),
) -> NotificationsUpdateOut:
    try:
        data = payload.model_dump(exclude_none=True)
        if "events" in payload.model_fields_set:
            data["events"] = payload.events.model_dump(exclude_unset=True)
        else:
            data.pop("events", None)
        effective = save_discord_config(config, data)
    except (SSRFBlockedError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _apply_and_build_update(config, effective)


@router.put("/telegram", response_model=NotificationsUpdateOut)
def update_telegram_notifications(
    payload: TelegramNotificationUpdate,
    config: Config = Depends(get_config),
) -> NotificationsUpdateOut:
    try:
        data = payload.model_dump(exclude_none=True)
        if "notification_settings" in payload.model_fields_set:
            data["notification_settings"] = payload.notification_settings.model_dump(
                exclude_unset=True
            )
        else:
            data.pop("notification_settings", None)
        effective = save_telegram_config(config, data)
    except (SSRFBlockedError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _apply_and_build_update(config, effective)


@router.put("/webhook", response_model=NotificationsUpdateOut)
def update_webhook_notifications(
    payload: WebhookNotificationUpdate,
    config: Config = Depends(get_config),
) -> NotificationsUpdateOut:
    try:
        data = payload.model_dump(exclude_none=True)
        if "events" in payload.model_fields_set:
            data["events"] = payload.events.model_dump(exclude_unset=True)
        else:
            data.pop("events", None)
        effective = save_webhook_config(config, data)
    except (SSRFBlockedError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _apply_and_build_update(config, effective)


@router.post("/{channel}/test", response_model=NotificationTestOut)
async def test_notification_channel(
    channel: Literal["discord", "telegram", "webhook"],
    payload: Annotated[NotificationTestRequest | None, Body()] = None,
    config: Config = Depends(get_config),
) -> NotificationTestOut:
    req = payload or NotificationTestRequest()
    target = req.target
    custom_message = req.message
    sample_type = req.sample_type
    effective = get_effective_runtime(config)
    bot_name = str(config.get("bot_name") or "")

    global_disable_emoji = bool(effective.get("disable_emoji", True))
    global_brief_style = str(effective.get("brief_style") or "default")
    if channel == "discord":
        d_eff = effective["discord"]
        return await _test_discord(
            d_eff,
            target,
            custom_message,
            bot_name,
            disable_emoji=global_disable_emoji,
            brief_style=global_brief_style,
            sample_type=sample_type,
        )
    if channel == "telegram":
        t_eff = effective["telegram"]
        return await _test_telegram(
            t_eff,
            target,
            custom_message,
            bot_name,
            disable_emoji=global_disable_emoji,
            brief_style=global_brief_style,
            sample_type=sample_type,
        )
    return await _test_webhook(
        effective["webhook"],
        config,
        target,
        custom_message,
        bot_name,
        disable_emoji=global_disable_emoji,
        sample_type=sample_type,
    )


async def _test_discord(
    d: dict[str, Any],
    target: str,
    custom_message: str | None,
    bot_name: str,
    *,
    disable_emoji: bool = True,
    brief_style: str = "default",
    sample_type: NotificationTestSampleType = "connectivity",
) -> NotificationTestOut:
    mode = d["mode"]
    timeout = float(d.get("timeout", 10))
    secrets = (d.get("bot_token", ""), d.get("webhook_url", ""), d.get("alert_webhook_url", ""))
    embed_payload = _build_discord_test_embed(
        target,
        custom_message,
        bot_name,
        disable_emoji=disable_emoji,
        brief_style=brief_style,
        sample_type=sample_type,
    )

    if mode == "bot_app":
        bot_token = d.get("bot_token", "")
        channel_id = d.get("alert_channel_id", "") if target == "alert" else d.get("channel_id", "")
        if not bot_token:
            return NotificationTestOut(
                ok=False,
                channel="discord",
                mode=mode,
                target=target,
                http_status=None,
                latency_ms=0.0,
                detail="Discord Bot Token is not configured.",
            )
        if not channel_id:
            return NotificationTestOut(
                ok=False,
                channel="discord",
                mode=mode,
                target=target,
                http_status=None,
                latency_ms=0.0,
                detail=f"Discord {target} channel_id is not configured.",
            )
        try:
            channel_id = validate_discord_snowflake(channel_id, "channel_id")
        except ValueError as exc:
            return NotificationTestOut(
                ok=False,
                channel="discord",
                mode=mode,
                target=target,
                http_status=None,
                latency_ms=0.0,
                detail=str(exc),
            )

        url = f"{DISCORD_API_V10_BASE}/channels/{channel_id}/messages"
        headers = {
            "Authorization": f"Bot {bot_token}",
            "User-Agent": DISCORD_USER_AGENT,
            "Content-Type": "application/json",
        }
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                resp = await client.post(url, json=embed_payload, headers=headers)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            ok = 200 <= resp.status_code < 300
            if ok:
                detail = f"Discord Bot App message delivered to channel {channel_id}."
            else:
                err_msg = ""
                try:
                    err_msg = str(resp.json().get("message") or "")
                except Exception:
                    err_msg = ""
                detail = _sanitize_detail(
                    f"Discord API returned HTTP {resp.status_code}"
                    + (f": {err_msg}" if err_msg else "."),
                    secrets,
                )
            return NotificationTestOut(
                ok=ok,
                channel="discord",
                mode=mode,
                target=target,
                http_status=resp.status_code,
                latency_ms=latency_ms,
                detail=detail,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return NotificationTestOut(
                ok=False,
                channel="discord",
                mode=mode,
                target=target,
                http_status=None,
                latency_ms=latency_ms,
                detail=_sanitize_detail(f"Discord request failed: {type(exc).__name__}", secrets),
            )

    # Discord webhook mode
    webhook_url = d.get("alert_webhook_url", "") if target == "alert" else d.get("webhook_url", "")
    if not webhook_url:
        return NotificationTestOut(
            ok=False,
            channel="discord",
            mode=mode,
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail=f"Discord {target} webhook URL is not configured.",
        )
    try:
        webhook_url = validate_discord_webhook_url(webhook_url, "webhook_url")
    except SSRFBlockedError as exc:
        return NotificationTestOut(
            ok=False,
            channel="discord",
            mode=mode,
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail=_sanitize_detail(str(exc), secrets),
        )

    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            resp = await client.post(webhook_url, json=embed_payload)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = 200 <= resp.status_code < 300
        detail = (
            f"Discord {target} webhook delivered."
            if ok
            else f"Discord webhook returned HTTP {resp.status_code}."
        )
        return NotificationTestOut(
            ok=ok,
            channel="discord",
            mode=mode,
            target=target,
            http_status=resp.status_code,
            latency_ms=latency_ms,
            detail=_sanitize_detail(detail, secrets),
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return NotificationTestOut(
            ok=False,
            channel="discord",
            mode=mode,
            target=target,
            http_status=None,
            latency_ms=latency_ms,
            detail=_sanitize_detail(
                f"Discord webhook request failed: {type(exc).__name__}", secrets
            ),
        )


def _build_telegram_test_text(
    target: str,
    custom_message: str | None,
    bot_name: str,
    *,
    disable_emoji: bool,
    brief_style: str,
    sample_type: NotificationTestSampleType,
) -> str:
    style = str(brief_style or "default").strip().lower()
    if sample_type == "wick_opportunity":
        sample = build_sample_wick_opportunity_msg(bot_name=bot_name, disable_emoji=disable_emoji)
        if style in ("pentagon", "decision"):
            return format_pentagon_notification(
                title=str(sample["title"]),
                bluf=(custom_message or "").strip() or str(sample["summary"]),
                fields={
                    "实例名称": bot_name or "Freqtrade",
                    "交易对": sample["pair"],
                    "插针定性": sample["activity_label"],
                    "执行策略": sample["execution_label"],
                    "风控门控": sample["gate_label"],
                },
                disable_emoji=disable_emoji,
            )
        text = (custom_message or "").strip() or str(sample["msg"])
        return strip_emojis(text) if disable_emoji else text
    if style in ("pentagon", "decision"):
        bluf = (custom_message or "").strip() or (
            "Telegram 推送与审批指令 (/pending, /approve, /reject) 连通正常。"
        )
        icon = "" if disable_emoji else "\N{WHITE HEAVY CHECK MARK} "
        return format_pentagon_notification(
            title=f"[测试模式] {icon}Telegram 连通测试",
            bluf=bluf,
            fields={
                "实例名称": bot_name or "Freqtrade",
                "目标通道": target,
            },
            disable_emoji=disable_emoji,
        )
    prefix = f"[测试模式] [{bot_name}] " if bot_name else "[测试模式] "
    text = (custom_message or "").strip() or (
        f"{prefix}Freqtrade Telegram notification test succeeded."
    )
    return strip_emojis(text) if disable_emoji else text


async def _test_telegram(
    t: dict[str, Any],
    target: str,
    custom_message: str | None,
    bot_name: str,
    *,
    disable_emoji: bool = True,
    brief_style: str = "default",
    sample_type: NotificationTestSampleType = "connectivity",
) -> NotificationTestOut:
    token = t.get("token", "")
    chat_id = t.get("chat_id", "")
    topic_id = t.get("topic_id", "")
    secrets = (token,)

    if not token or not chat_id:
        return NotificationTestOut(
            ok=False,
            channel="telegram",
            mode="bot_api",
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail="Telegram Bot Token or Chat ID is not configured.",
        )

    try:
        token = validate_telegram_token(token)
    except ValueError as exc:
        return NotificationTestOut(
            ok=False,
            channel="telegram",
            mode="bot_api",
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail=_sanitize_detail(str(exc), secrets),
        )

    text = _build_telegram_test_text(
        target,
        custom_message,
        bot_name,
        disable_emoji=disable_emoji,
        brief_style=brief_style,
        sample_type=sample_type,
    )
    body: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
    }
    if topic_id:
        try:
            body["message_thread_id"] = int(topic_id)
        except ValueError:
            body["message_thread_id"] = topic_id

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            resp = await client.post(url, json=body)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        api_ok = False
        api_desc = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                api_ok = bool(data.get("ok"))
                api_desc = str(data.get("description") or "")
        except Exception:
            api_ok = 200 <= resp.status_code < 300
        ok = (200 <= resp.status_code < 300) and api_ok
        detail = (
            "Telegram test message delivered."
            if ok
            else _sanitize_detail(
                f"Telegram API error (HTTP {resp.status_code})"
                + (f": {api_desc}" if api_desc else "."),
                secrets,
            )
        )
        return NotificationTestOut(
            ok=ok,
            channel="telegram",
            mode="bot_api",
            target=target,
            http_status=resp.status_code,
            latency_ms=latency_ms,
            detail=detail,
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return NotificationTestOut(
            ok=False,
            channel="telegram",
            mode="bot_api",
            target=target,
            http_status=None,
            latency_ms=latency_ms,
            detail=_sanitize_detail(f"Telegram request failed: {type(exc).__name__}", secrets),
        )


async def _test_webhook(
    w: dict[str, Any],
    config: Config,
    target: str,
    custom_message: str | None,
    bot_name: str,
    *,
    disable_emoji: bool = True,
    sample_type: NotificationTestSampleType = "connectivity",
) -> NotificationTestOut:
    fmt = w.get("format", "json")
    url = w.get("url", "")
    timeout = float(w.get("timeout", 10))
    secrets = (url,)

    if not url:
        return NotificationTestOut(
            ok=False,
            channel="webhook",
            mode=fmt,
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail="Webhook URL is not configured.",
        )

    try:
        validated_url = validate_generic_webhook_url(url, config)
    except SSRFBlockedError as exc:
        return NotificationTestOut(
            ok=False,
            channel="webhook",
            mode=fmt,
            target=target,
            http_status=None,
            latency_ms=0.0,
            detail=_sanitize_detail(str(exc), secrets),
        )

    if sample_type == "wick_opportunity":
        sample = build_sample_wick_opportunity_msg(bot_name=bot_name, disable_emoji=disable_emoji)
        text = (custom_message or "").strip() or f"{sample['title']} | {sample['summary']}"
        payload_dict = {
            "type": "wick_opportunity",
            "target": target,
            "bot_name": bot_name,
            "env_mode": sample["env_mode"],
            "pair": sample["pair"],
            "symbols": sample["symbols"],
            "activity": sample["activity"],
            "execution_policy": sample["execution_policy"],
            "title": sample["title"],
            "summary": sample["summary"],
            "message": text,
        }
    else:
        text = (custom_message or "").strip() or "Freqtrade webhook notification test."
        payload_dict = {
            "type": "test",
            "target": target,
            "bot_name": bot_name,
            "message": text,
        }
    policy = build_webhook_ssrf_policy(config)
    transport = PinnedAsyncHTTPTransport(policy)
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
        ) as client:
            if fmt == "form":
                resp = await client.post(validated_url, data=payload_dict)
            elif fmt == "raw":
                resp = await client.post(
                    validated_url,
                    content=text.encode("utf-8"),
                    headers={"Content-Type": "text/plain"},
                )
            else:
                resp = await client.post(validated_url, json=payload_dict)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ok = 200 <= resp.status_code < 300
        detail = (
            f"Webhook test delivered ({fmt})."
            if ok
            else f"Webhook endpoint returned HTTP {resp.status_code}."
        )
        return NotificationTestOut(
            ok=ok,
            channel="webhook",
            mode=fmt,
            target=target,
            http_status=resp.status_code,
            latency_ms=latency_ms,
            detail=_sanitize_detail(detail, secrets),
        )
    except SSRFBlockedError as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return NotificationTestOut(
            ok=False,
            channel="webhook",
            mode=fmt,
            target=target,
            http_status=None,
            latency_ms=latency_ms,
            detail=_sanitize_detail(str(exc), secrets),
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return NotificationTestOut(
            ok=False,
            channel="webhook",
            mode=fmt,
            target=target,
            http_status=None,
            latency_ms=latency_ms,
            detail=_sanitize_detail(f"Webhook request failed: {type(exc).__name__}", secrets),
        )
