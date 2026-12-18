"""Encrypted persistence, secret masking, validation, and runtime config merge for notifications."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from freqtrade.constants import Config
from freqtrade.llm.crypto import SecretBox, mask_secret
from freqtrade.llm.ssrf import SSRFBlockedError, SSRFPolicy, is_ip_allowed, validate_url_static
from freqtrade.wickcatch.opportunity_notifier import (
    DEFAULT_COOLDOWN_SEC,
    WickOpportunityLevel,
    clamp_cooldown_sec,
    normalize_wick_opportunity_level,
)


logger = logging.getLogger(__name__)

NOTIFICATIONS_STORE_FILENAME = "notifications.enc.json"
_STORE_VERSION = 1
_STORE_LOCK = threading.RLock()

DISCORD_SNOWFLAKE_RE = re.compile(r"^\d{15,22}$")
DISCORD_WEBHOOK_HOSTS = frozenset(
    {
        "discord.com",
        "discordapp.com",
        "canary.discord.com",
        "ptb.discord.com",
    }
)
DISCORD_WEBHOOK_PATH_RE = re.compile(r"^/api/webhooks/[^/\s]+/[^/\s]+/?$")
TELEGRAM_TOKEN_FORBIDDEN_RE = re.compile(r"[\s/?#@\\]")
TELEGRAM_CHAT_ID_RE = re.compile(r"^-?\d+$")
TELEGRAM_NUMERIC_ID_RE = re.compile(r"^\d+$")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

DISCORD_EVENT_KEYS: tuple[str, ...] = (
    "entry",
    "entry_fill",
    "entry_cancel",
    "exit",
    "exit_fill",
    "exit_cancel",
    "protection_trigger",
    "protection_trigger_global",
    "liquidation_warning",
    "warning",
    "exception",
    "startup",
    "status",
    "strategy_msg",
    "wick_opportunity",
)

DISCORD_EVENT_DEFAULTS: dict[str, bool] = {
    "entry": False,
    "entry_fill": True,
    "entry_cancel": False,
    "exit": False,
    "exit_fill": True,
    "exit_cancel": False,
    "protection_trigger": True,
    "protection_trigger_global": True,
    "liquidation_warning": True,
    "warning": True,
    "exception": True,
    "startup": True,
    "status": False,
    "strategy_msg": True,
    "wick_opportunity": True,
}

TELEGRAM_SETTING_KEYS: tuple[str, ...] = (
    "entry",
    "entry_fill",
    "entry_cancel",
    "exit",
    "exit_fill",
    "exit_cancel",
    "protection_trigger",
    "protection_trigger_global",
    "liquidation_warning",
    "warning",
    "exception",
    "startup",
    "status",
    "strategy_msg",
    "wick_opportunity",
)

BRIEF_STYLE_OPTIONS: frozenset[str] = frozenset({"default", "decision", "pentagon"})

WEBHOOK_EVENT_KEYS: tuple[str, ...] = (
    "entry_fill",
    "exit_fill",
    "warning",
    "exception",
    "startup",
    "wick_opportunity",
)

DEFAULT_WEBHOOK_EVENT_TEMPLATES: dict[str, dict[str, str]] = {
    "entry_fill": {
        "type": "{type}",
        "pair": "{pair}",
        "direction": "{direction}",
        "open_rate": "{open_rate}",
        "amount": "{amount}",
    },
    "exit_fill": {
        "type": "{type}",
        "pair": "{pair}",
        "direction": "{direction}",
        "close_rate": "{close_rate}",
        "profit_ratio": "{profit_ratio}",
    },
    "warning": {"type": "{type}", "status": "{status}"},
    "exception": {"type": "{type}", "status": "{status}"},
    "startup": {"type": "{type}", "status": "{status}"},
    "wick_opportunity": {
        "type": "{type}",
        "pair": "{pair}",
        "activity": "{activity}",
        "execution_policy": "{execution_policy}",
        "env_mode": "{env_mode}",
        "title": "{title}",
        "summary": "{summary}",
    },
}

DEFAULT_WEBHOOK_RAW_TEMPLATES: dict[str, dict[str, str]] = {
    "entry_fill": {"data": "[{type}] {pair} {direction} @ {open_rate}"},
    "exit_fill": {"data": "[{type}] {pair} {direction} @ {close_rate} ({profit_ratio})"},
    "warning": {"data": "[{type}] {status}"},
    "exception": {"data": "[{type}] {status}"},
    "startup": {"data": "[{type}] {status}"},
    "wick_opportunity": {"data": "{title} | {summary}"},
}


def resolve_notifications_paths(config: Config) -> tuple[Path, Path, str]:
    user_data_dir = Path(config.get("user_data_dir") or "user_data")
    llm_cfg = config.get("llm", {})
    store_path = user_data_dir / NOTIFICATIONS_STORE_FILENAME
    key_path = Path(llm_cfg.get("master_key_path") or (user_data_dir / ".llm_master.key"))
    master_key_env = str(llm_cfg.get("master_key_env") or "FREQTRADE_LLM_MASTER_KEY")
    return store_path, key_path, master_key_env


def _get_secret_box(config: Config) -> SecretBox:
    _, key_path, master_key_env = resolve_notifications_paths(config)
    return SecretBox(key_file=key_path, master_key_env=master_key_env)


def _env_first(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return ""


def _cfg_or_env(cfg: dict[str, Any], key: str, *env_names: str) -> str:
    raw = cfg.get(key)
    if raw is not None:
        text = str(raw).strip()
        if text:
            return text
    return _env_first(*env_names)


def _cfg_list_or_env(cfg: dict[str, Any], key: str, *env_names: str) -> list[str]:
    raw = cfg.get(key)
    if isinstance(raw, list):
        items = list(dict.fromkeys(str(item).strip() for item in raw if str(item).strip()))
        if items:
            return items
    env_val = _env_first(*env_names)
    if not env_val:
        return []
    parts = re.split(r"[\s,;]+", env_val)
    return list(dict.fromkeys(p.strip() for p in parts if p.strip()))


def _normalize_brief_style(raw: Any, default: str = "default") -> str:
    val = str(raw or "").strip().lower()
    if val in ("decision", "pentagon"):
        return "decision"
    if val == "default":
        return "default"
    return "decision" if str(default).strip().lower() in ("decision", "pentagon") else "default"


def validate_discord_snowflake(value: str | None, field_name: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    if not DISCORD_SNOWFLAKE_RE.match(cleaned):
        raise ValueError(f"{field_name} must be a numeric Discord snowflake (15-22 digits).")
    return cleaned


def validate_telegram_token(token: str | None) -> str:
    cleaned = str(token or "").strip()
    if not cleaned:
        return ""
    if TELEGRAM_TOKEN_FORBIDDEN_RE.search(cleaned):
        raise ValueError("Telegram bot token contains invalid URL control characters.")
    return cleaned


def validate_telegram_chat_id(chat_id: str | None) -> str:
    cleaned = str(chat_id or "").strip()
    if not cleaned:
        return ""
    if not TELEGRAM_CHAT_ID_RE.match(cleaned):
        raise ValueError("Telegram chat_id must be a numeric integer (optional leading '-').")
    return cleaned


def validate_telegram_topic_id(topic_id: str | None) -> str:
    cleaned = str(topic_id or "").strip()
    if not cleaned:
        return ""
    if not TELEGRAM_NUMERIC_ID_RE.match(cleaned):
        raise ValueError("Telegram topic_id must be a positive integer.")
    return cleaned


def validate_telegram_user_id(user_id: str | None) -> str:
    cleaned = str(user_id or "").strip()
    if not cleaned:
        return ""
    if not TELEGRAM_NUMERIC_ID_RE.match(cleaned):
        raise ValueError("Telegram authorized_users entries must be numeric user IDs.")
    return cleaned


def validate_discord_webhook_url(url: str | None, field_name: str = "webhook_url") -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme != "https":
        raise SSRFBlockedError(f"{field_name} must use https://.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError(f"{field_name} must not contain embedded credentials.")
    if host not in DISCORD_WEBHOOK_HOSTS:
        raise SSRFBlockedError(
            f"{field_name} must target an official Discord webhook host "
            "(discord.com, discordapp.com, canary.discord.com, or ptb.discord.com)."
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFBlockedError(f"{field_name} contains an invalid port.") from exc
    if port is not None and port != 443:
        raise SSRFBlockedError(f"{field_name} must use standard HTTPS port 443.")
    if not DISCORD_WEBHOOK_PATH_RE.match(parsed.path or ""):
        raise SSRFBlockedError(f"{field_name} must be a valid /api/webhooks/<id>/<token> URL.")
    return cleaned


def build_webhook_ssrf_policy(config: Config) -> SSRFPolicy:
    allow_private = bool(
        config.get("webhook", {}).get("allow_private_urls", False)
        or config.get("llm", {}).get("allow_private_urls", False)
    )
    return SSRFPolicy(allowed_url_patterns=(), allow_private_urls=allow_private)


def _check_non_public_ip_literal(host: str) -> None:
    """Reject standard and non-standard (decimal/octal/hex/shorthand) non-public IP literals."""
    normalized: str | None = None
    try:
        ipaddress.ip_address(host)
        normalized = host
    except ValueError:
        try:
            packed = socket.inet_aton(host)
        except OSError:
            return
        normalized = str(ipaddress.IPv4Address(packed))

    if not is_ip_allowed(normalized, allow_private_urls=False, allow_loopback=False):
        raise SSRFBlockedError(f"Webhook IP address blocked by SSRF policy: {host}.")


def validate_generic_webhook_url(url: str | None, config: Config) -> str:
    cleaned = str(url or "").strip()
    if not cleaned:
        return ""
    policy = build_webhook_ssrf_policy(config)
    scheme, host, _port = validate_url_static(cleaned, policy)
    if not policy.allow_private_urls:
        if scheme != "https":
            raise SSRFBlockedError(
                "Webhook URL must use https:// unless allow_private_urls is explicitly enabled."
            )
        if host in _LOOPBACK_HOSTS or host.endswith(".localhost"):
            raise SSRFBlockedError(f"Webhook loopback host blocked by SSRF policy: {host}.")
        _check_non_public_ip_literal(host)
    return cleaned


def _normalize_telegram_setting(raw: Any, default: str = "on") -> str:
    if isinstance(raw, str) and raw in ("on", "silent", "off"):
        return raw
    if isinstance(raw, dict):
        vals = {str(v) for v in raw.values()}
        if "on" in vals:
            return "on"
        if "silent" in vals:
            return "silent"
        if "off" in vals:
            return "off"
    return default


def _read_raw_store(store_path: Path) -> dict[str, Any]:
    if not store_path.exists():
        return {}
    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        logger.warning("Failed to parse encrypted notifications store; falling back to defaults.")
    return {}


def _atomic_write_json(store_path: Path, data: dict[str, Any]) -> None:
    store_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, sort_keys=True).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        prefix=".notifications.",
        suffix=".tmp",
        dir=str(store_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        tmp_path.chmod(0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        tmp_path.replace(store_path)
        store_path.chmod(0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _seed_discord_runtime(config: Config) -> dict[str, Any]:
    cfg = config.get("discord", {}) if isinstance(config.get("discord"), dict) else {}
    application_id = _cfg_or_env(
        cfg, "application_id", "DISCORD_APPLICATION_ID", "FREQTRADE__DISCORD__APPLICATION_ID"
    )
    bot_token = _cfg_or_env(
        cfg, "bot_token", "DISCORD_BOT_TOKEN", "FREQTRADE__DISCORD__BOT_TOKEN"
    )
    guild_id = _cfg_or_env(cfg, "guild_id", "DISCORD_GUILD_ID", "FREQTRADE__DISCORD__GUILD_ID")
    channel_id = _cfg_or_env(
        cfg, "channel_id", "DISCORD_CHANNEL_ID", "FREQTRADE__DISCORD__CHANNEL_ID"
    )
    alert_channel_id = _cfg_or_env(
        cfg,
        "alert_channel_id",
        "DISCORD_ALERT_CHANNEL_ID",
        "FREQTRADE__DISCORD__ALERT_CHANNEL_ID",
    )
    owner_id = _cfg_or_env(cfg, "owner_id", "DISCORD_OWNER_ID", "FREQTRADE__DISCORD__OWNER_ID")
    authorized_user_ids = _cfg_list_or_env(
        cfg,
        "authorized_user_ids",
        "DISCORD_AUTHORIZED_USER_IDS",
        "FREQTRADE__DISCORD__AUTHORIZED_USER_IDS",
    )
    webhook_url = _cfg_or_env(
        cfg, "webhook_url", "DISCORD_WEBHOOK_URL", "FREQTRADE__DISCORD__WEBHOOK_URL"
    )
    alert_webhook_url = _cfg_or_env(
        cfg,
        "alert_webhook_url",
        "DISCORD_ALERT_WEBHOOK_URL",
        "FREQTRADE__DISCORD__ALERT_WEBHOOK_URL",
    )

    explicit_mode = str(cfg.get("mode") or "").strip().lower()
    webhook_active = bool(cfg.get("enabled")) and bool(cfg.get("webhook_url"))
    if explicit_mode in ("bot_app", "webhook"):
        mode = explicit_mode
    elif bot_token and channel_id and not webhook_active:
        mode = "bot_app"
    else:
        mode = "webhook"

    events: dict[str, bool] = {}
    for key in DISCORD_EVENT_KEYS:
        if key in cfg:
            events[key] = bool(cfg[key])
        elif key == "protection_trigger_global" and "protection_trigger" in cfg:
            events[key] = bool(cfg["protection_trigger"])
        else:
            events[key] = DISCORD_EVENT_DEFAULTS[key]

    return {
        "enabled": bool(cfg.get("enabled", False)),
        "mode": mode,
        "application_id": application_id,
        "bot_token": bot_token,
        "guild_id": guild_id,
        "channel_id": channel_id,
        "alert_channel_id": alert_channel_id,
        "owner_id": owner_id,
        "authorized_user_ids": authorized_user_ids,
        "enable_interactions": bool(cfg.get("enable_interactions", True)),
        "webhook_url": webhook_url,
        "alert_webhook_url": alert_webhook_url,
        "timeout": max(1, min(60, int(cfg.get("timeout", 10)))),
        "allow_custom_messages": bool(events["strategy_msg"]),
        "disable_emoji": bool(cfg.get("disable_emoji", True)),
        "brief_style": _normalize_brief_style(cfg.get("brief_style"), "default"),
        "events": events,
    }


def _seed_telegram_runtime(config: Config) -> dict[str, Any]:
    cfg = config.get("telegram", {}) if isinstance(config.get("telegram"), dict) else {}
    raw_settings = (
        cfg.get("notification_settings", {})
        if isinstance(cfg.get("notification_settings"), dict)
        else {}
    )
    notification_settings = {
        key: _normalize_telegram_setting(raw_settings.get(key), "on")
        for key in TELEGRAM_SETTING_KEYS
    }
    authorized_users = _cfg_list_or_env(
        cfg,
        "authorized_users",
        "FREQTRADE__TELEGRAM__AUTHORIZED_USERS",
        "TELEGRAM_AUTHORIZED_USERS",
    )
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "token": _cfg_or_env(
            cfg, "token", "FREQTRADE__TELEGRAM__TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN"
        ),
        "chat_id": _cfg_or_env(cfg, "chat_id", "FREQTRADE__TELEGRAM__CHAT_ID", "TELEGRAM_CHAT_ID"),
        "topic_id": _cfg_or_env(
            cfg, "topic_id", "FREQTRADE__TELEGRAM__TOPIC_ID", "TELEGRAM_TOPIC_ID"
        ),
        "authorized_users": authorized_users,
        "allow_custom_messages": notification_settings["strategy_msg"] != "off",
        "disable_emoji": bool(cfg.get("disable_emoji", True)),
        "brief_style": _normalize_brief_style(cfg.get("brief_style"), "default"),
        "balance_dust_level": float(cfg.get("balance_dust_level", 0.01)),
        "reload": bool(cfg.get("reload", True)),
        "notification_settings": notification_settings,
    }


def _seed_webhook_runtime(config: Config) -> dict[str, Any]:
    cfg = config.get("webhook", {}) if isinstance(config.get("webhook"), dict) else {}
    fmt = str(cfg.get("format", "json") or "json").strip().lower()
    if fmt not in ("json", "form", "raw"):
        fmt = "json"
    default_events = {
        "entry_fill": True,
        "exit_fill": True,
        "warning": True,
        "exception": True,
        "startup": False,
        "wick_opportunity": True,
    }
    events = {key: bool(cfg.get(key, default_events[key])) for key in WEBHOOK_EVENT_KEYS}
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "url": _cfg_or_env(cfg, "url", "FREQTRADE__WEBHOOK__URL"),
        "format": fmt,
        "retries": max(0, int(cfg.get("retries", 1))),
        "retry_delay": max(0.0, float(cfg.get("retry_delay", 0.1))),
        "timeout": max(1, min(60, int(cfg.get("timeout", 10)))),
        "allow_custom_messages": False,
        "events": events,
    }


def _safe_decrypt(box: SecretBox, ciphertext: str | None) -> str:
    """Decrypt secret safely so master-key rotation never bricks startup or API reads."""
    try:
        return box.decrypt(ciphertext)
    except ValueError:
        logger.warning(
            "Failed to decrypt stored notification secret (master key mismatch or corrupted data); "
            "treating secret as empty."
        )
        return ""


def _decrypt_discord(
    stored: dict[str, Any],
    box: SecretBox,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_events = stored.get("events", {}) if isinstance(stored.get("events"), dict) else {}
    fb_events = fallback.get("events", {}) if isinstance(fallback, dict) else {}
    events: dict[str, bool] = {}
    for key in DISCORD_EVENT_KEYS:
        if key in raw_events:
            events[key] = bool(raw_events[key])
        elif key == "protection_trigger_global" and "protection_trigger" in raw_events:
            events[key] = bool(raw_events["protection_trigger"])
        elif key in fb_events:
            events[key] = bool(fb_events[key])
        else:
            events[key] = DISCORD_EVENT_DEFAULTS[key]

    mode = str(stored.get("mode") or "webhook").strip().lower()
    if mode not in ("bot_app", "webhook"):
        mode = "webhook"

    if "authorized_user_ids" in stored:
        raw_auth = stored.get("authorized_user_ids") or []
        authorized_user_ids = list(
            dict.fromkeys(str(u).strip() for u in raw_auth if str(u).strip())
        )
    else:
        authorized_user_ids = list(fallback.get("authorized_user_ids", [])) if fallback else []

    enable_interactions = (
        bool(stored["enable_interactions"])
        if "enable_interactions" in stored
        else bool(fallback.get("enable_interactions", True) if fallback else True)
    )
    disable_emoji = (
        bool(stored["disable_emoji"])
        if "disable_emoji" in stored
        else bool(fallback.get("disable_emoji", True) if fallback else True)
    )
    brief_style = (
        _normalize_brief_style(stored.get("brief_style"), "default")
        if "brief_style" in stored
        else _normalize_brief_style(fallback.get("brief_style") if fallback else None, "default")
    )

    return {
        "enabled": bool(stored.get("enabled", False)),
        "mode": mode,
        "application_id": str(stored.get("application_id") or ""),
        "bot_token": _safe_decrypt(box, stored.get("bot_token_enc")),
        "guild_id": str(stored.get("guild_id") or ""),
        "channel_id": str(stored.get("channel_id") or ""),
        "alert_channel_id": str(stored.get("alert_channel_id") or ""),
        "owner_id": str(stored.get("owner_id") or ""),
        "authorized_user_ids": authorized_user_ids,
        "enable_interactions": enable_interactions,
        "webhook_url": _safe_decrypt(box, stored.get("webhook_url_enc")),
        "alert_webhook_url": _safe_decrypt(box, stored.get("alert_webhook_url_enc")),
        "timeout": max(1, min(60, int(stored.get("timeout", 10)))),
        "allow_custom_messages": bool(events["strategy_msg"]),
        "disable_emoji": disable_emoji,
        "brief_style": brief_style,
        "events": events,
    }


def _decrypt_telegram(
    stored: dict[str, Any],
    box: SecretBox,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_settings = (
        stored.get("notification_settings", {})
        if isinstance(stored.get("notification_settings"), dict)
        else {}
    )
    fb_settings = fallback.get("notification_settings", {}) if isinstance(fallback, dict) else {}
    notification_settings = {
        key: _normalize_telegram_setting(
            raw_settings[key] if key in raw_settings else fb_settings.get(key),
            "on",
        )
        for key in TELEGRAM_SETTING_KEYS
    }
    if "authorized_users" in stored:
        raw_users = stored.get("authorized_users") or []
        authorized_users = list(dict.fromkeys(str(u).strip() for u in raw_users if str(u).strip()))
    else:
        authorized_users = list(fallback.get("authorized_users", [])) if fallback else []
    disable_emoji = (
        bool(stored["disable_emoji"])
        if "disable_emoji" in stored
        else bool(fallback.get("disable_emoji", True) if fallback else True)
    )
    brief_style = (
        _normalize_brief_style(stored.get("brief_style"), "default")
        if "brief_style" in stored
        else _normalize_brief_style(fallback.get("brief_style") if fallback else None, "default")
    )
    return {
        "enabled": bool(stored.get("enabled", False)),
        "token": _safe_decrypt(box, stored.get("token_enc")),
        "chat_id": str(stored.get("chat_id") or ""),
        "topic_id": str(stored.get("topic_id") or ""),
        "authorized_users": authorized_users,
        "allow_custom_messages": notification_settings["strategy_msg"] != "off",
        "disable_emoji": disable_emoji,
        "brief_style": brief_style,
        "balance_dust_level": float(stored.get("balance_dust_level", 0.01)),
        "reload": bool(stored.get("reload", True)),
        "notification_settings": notification_settings,
    }


def _decrypt_webhook(stored: dict[str, Any], box: SecretBox) -> dict[str, Any]:
    raw_events = stored.get("events", {}) if isinstance(stored.get("events"), dict) else {}
    default_events = {
        "entry_fill": True,
        "exit_fill": True,
        "warning": True,
        "exception": True,
        "startup": False,
        "wick_opportunity": True,
    }
    events = {key: bool(raw_events.get(key, default_events[key])) for key in WEBHOOK_EVENT_KEYS}
    fmt = str(stored.get("format") or "json").strip().lower()
    if fmt not in ("json", "form", "raw"):
        fmt = "json"
    return {
        "enabled": bool(stored.get("enabled", False)),
        "url": _safe_decrypt(box, stored.get("url_enc")),
        "format": fmt,
        "retries": max(0, int(stored.get("retries", 1))),
        "retry_delay": max(0.0, float(stored.get("retry_delay", 0.1))),
        "timeout": max(1, min(60, int(stored.get("timeout", 10)))),
        "allow_custom_messages": False,
        "events": events,
    }


def _resolve_global_disable_emoji(raw: dict[str, Any], config: Config) -> bool:
    """Resolve the single global disable_emoji switch (top-level store > legacy config > True)."""
    if "disable_emoji" in raw:
        return bool(raw["disable_emoji"])
    for ch in ("discord", "telegram"):
        stored_ch = raw.get(ch)
        if isinstance(stored_ch, dict) and "disable_emoji" in stored_ch:
            return bool(stored_ch["disable_emoji"])
    for ch in ("discord", "telegram"):
        cfg_ch = config.get(ch)
        if isinstance(cfg_ch, dict) and "disable_emoji" in cfg_ch:
            return bool(cfg_ch["disable_emoji"])
    return True


def _apply_global_disable_emoji_to_config(config: Config, disable_emoji: bool) -> None:
    """Propagate the single global disable_emoji setting to active channel configs in memory."""
    for ch in ("discord", "telegram"):
        ch_cfg = config.get(ch)
        if isinstance(ch_cfg, dict):
            ch_cfg["disable_emoji"] = bool(disable_emoji)


def _resolve_global_brief_style(raw: dict[str, Any], config: Config) -> str:
    """Resolve global brief_style (top-level store > legacy channel > config > default)."""
    if "brief_style" in raw:
        return _normalize_brief_style(raw["brief_style"], "default")
    for ch in ("discord", "telegram"):
        stored_ch = raw.get(ch)
        if isinstance(stored_ch, dict) and "brief_style" in stored_ch:
            return _normalize_brief_style(stored_ch["brief_style"], "default")
    for ch in ("discord", "telegram"):
        cfg_ch = config.get(ch)
        if isinstance(cfg_ch, dict) and "brief_style" in cfg_ch:
            return _normalize_brief_style(cfg_ch["brief_style"], "default")
    return "default"


def _apply_global_brief_style_to_config(config: Config, brief_style: str) -> None:
    """Propagate the single global brief_style setting to active channel configs in memory."""
    normalized = _normalize_brief_style(brief_style, "default")
    for ch in ("discord", "telegram"):
        ch_cfg = config.get(ch)
        if isinstance(ch_cfg, dict):
            ch_cfg["brief_style"] = normalized


def _normalize_wick_opportunity_cfg(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    return {
        "level": normalize_wick_opportunity_level(
            src.get("level", WickOpportunityLevel.MARKET_PANIC_ONLY.value)
        ).value,
        "cooldown_sec": clamp_cooldown_sec(src.get("cooldown_sec", DEFAULT_COOLDOWN_SEC)),
        "notify_in_observe_only": bool(src.get("notify_in_observe_only", True)),
    }


def _resolve_global_wick_opportunity(raw: dict[str, Any], config: Config) -> dict[str, Any]:
    """Resolve the single global wick_opportunity bypass policy (store > config > default)."""
    if isinstance(raw.get("wick_opportunity"), dict):
        return _normalize_wick_opportunity_cfg(raw["wick_opportunity"])
    if isinstance(config.get("wick_opportunity"), dict):
        return _normalize_wick_opportunity_cfg(config["wick_opportunity"])
    return _normalize_wick_opportunity_cfg(None)


def _apply_global_wick_opportunity_to_config(
    config: Config, wick_opportunity: dict[str, Any]
) -> None:
    """Apply the single global wick_opportunity policy into runtime config in memory."""
    config["wick_opportunity"] = _normalize_wick_opportunity_cfg(wick_opportunity)


def get_effective_runtime(config: Config) -> dict[str, Any]:
    """Return decrypted effective config for global settings, discord, telegram, and webhook."""
    with _STORE_LOCK:
        store_path, _, _ = resolve_notifications_paths(config)
        raw = _read_raw_store(store_path)
        box = _get_secret_box(config) if raw else None
        disable_emoji = _resolve_global_disable_emoji(raw, config)
        brief_style = _resolve_global_brief_style(raw, config)
        wick_opportunity = _resolve_global_wick_opportunity(raw, config)

        seeded_discord = _seed_discord_runtime(config)
        if box is not None and isinstance(raw.get("discord"), dict):
            discord = _decrypt_discord(raw["discord"], box, fallback=seeded_discord)
        else:
            discord = seeded_discord
        discord["disable_emoji"] = disable_emoji
        discord["brief_style"] = brief_style

        seeded_telegram = _seed_telegram_runtime(config)
        if box is not None and isinstance(raw.get("telegram"), dict):
            telegram = _decrypt_telegram(raw["telegram"], box, fallback=seeded_telegram)
        else:
            telegram = seeded_telegram
        telegram["disable_emoji"] = disable_emoji
        telegram["brief_style"] = brief_style

        if box is not None and isinstance(raw.get("webhook"), dict):
            webhook = _decrypt_webhook(raw["webhook"], box)
        else:
            webhook = _seed_webhook_runtime(config)

        return {
            "disable_emoji": disable_emoji,
            "brief_style": brief_style,
            "wick_opportunity": wick_opportunity,
            "discord": discord,
            "telegram": telegram,
            "webhook": webhook,
        }


def runtime_to_public(effective: dict[str, Any]) -> dict[str, Any]:
    """Convert decrypted runtime dicts to secret-masked API contract dicts."""
    d = effective["discord"]
    t = effective["telegram"]
    w = effective["webhook"]

    return {
        "disable_emoji": bool(effective.get("disable_emoji", True)),
        "brief_style": _normalize_brief_style(effective.get("brief_style"), "default"),
        "wick_opportunity": _normalize_wick_opportunity_cfg(effective.get("wick_opportunity")),
        "discord": {
            "enabled": bool(d["enabled"]),
            "mode": d["mode"],
            "application_id": d["application_id"],
            "has_bot_token": bool(d["bot_token"]),
            "bot_token_masked": mask_secret(d["bot_token"]),
            "guild_id": d["guild_id"],
            "channel_id": d["channel_id"],
            "alert_channel_id": d["alert_channel_id"],
            "owner_id": d["owner_id"],
            "authorized_user_ids": list(d.get("authorized_user_ids", [])),
            "enable_interactions": bool(d.get("enable_interactions", True)),
            "has_webhook_url": bool(d["webhook_url"]),
            "webhook_url_masked": mask_secret(d["webhook_url"]),
            "has_alert_webhook_url": bool(d["alert_webhook_url"]),
            "alert_webhook_url_masked": mask_secret(d["alert_webhook_url"]),
            "timeout": int(d["timeout"]),
            "events": {
                k: bool(d["events"].get(k, DISCORD_EVENT_DEFAULTS[k])) for k in DISCORD_EVENT_KEYS
            },
        },
        "telegram": {
            "enabled": bool(t["enabled"]),
            "has_token": bool(t["token"]),
            "token_masked": mask_secret(t["token"]),
            "chat_id": t["chat_id"],
            "topic_id": t["topic_id"],
            "authorized_users": list(t["authorized_users"]),
            "balance_dust_level": float(t["balance_dust_level"]),
            "reload": bool(t["reload"]),
            "notification_settings": {
                k: _normalize_telegram_setting(t["notification_settings"].get(k), "on")
                for k in TELEGRAM_SETTING_KEYS
            },
        },
        "webhook": {
            "enabled": bool(w["enabled"]),
            "has_url": bool(w["url"]),
            "url_masked": mask_secret(w["url"]),
            "format": w["format"],
            "retries": int(w["retries"]),
            "retry_delay": float(w["retry_delay"]),
            "timeout": int(w["timeout"]),
            "events": {k: bool(w["events"].get(k, False)) for k in WEBHOOK_EVENT_KEYS},
        },
    }


def _apply_discord_to_config(config: Config, discord: dict[str, Any]) -> None:
    target = config.setdefault("discord", {})
    target["enabled"] = bool(discord["enabled"])
    target["mode"] = discord["mode"]
    target["application_id"] = discord["application_id"]
    target["bot_token"] = discord["bot_token"]
    target["guild_id"] = discord["guild_id"]
    target["channel_id"] = discord["channel_id"]
    target["alert_channel_id"] = discord["alert_channel_id"]
    target["owner_id"] = discord["owner_id"]
    if discord.get("authorized_user_ids"):
        target["authorized_user_ids"] = list(discord["authorized_user_ids"])
    else:
        target.pop("authorized_user_ids", None)
    target["enable_interactions"] = bool(discord.get("enable_interactions", True))
    target["webhook_url"] = discord["webhook_url"]
    target["alert_webhook_url"] = discord["alert_webhook_url"]
    target["timeout"] = int(discord["timeout"])
    events = discord["events"]
    target["allow_custom_messages"] = bool(
        events.get("strategy_msg", DISCORD_EVENT_DEFAULTS["strategy_msg"])
    )
    target["disable_emoji"] = bool(discord.get("disable_emoji", True))
    target["brief_style"] = _normalize_brief_style(discord.get("brief_style"), "default")

    for key in DISCORD_EVENT_KEYS:
        enabled = bool(events.get(key, DISCORD_EVENT_DEFAULTS[key]))
        if enabled:
            existing = target.get(key)
            if not (isinstance(existing, list) and existing):
                target[key] = True
        else:
            target[key] = False


def _apply_telegram_to_config(config: Config, telegram: dict[str, Any]) -> None:
    target = config.setdefault("telegram", {})
    target["enabled"] = bool(telegram["enabled"])
    target["token"] = telegram["token"]
    target["chat_id"] = telegram["chat_id"]
    if telegram["topic_id"]:
        target["topic_id"] = telegram["topic_id"]
    else:
        target.pop("topic_id", None)
    if telegram["authorized_users"]:
        target["authorized_users"] = list(telegram["authorized_users"])
    else:
        target.pop("authorized_users", None)
    target["allow_custom_messages"] = (
        telegram["notification_settings"].get("strategy_msg", "on") != "off"
    )
    target["disable_emoji"] = bool(telegram.get("disable_emoji", True))
    target["brief_style"] = _normalize_brief_style(telegram.get("brief_style"), "default")
    target["balance_dust_level"] = float(telegram["balance_dust_level"])
    target["reload"] = bool(telegram["reload"])
    target["notification_settings"] = dict(telegram["notification_settings"])


def _apply_webhook_to_config(config: Config, webhook: dict[str, Any]) -> None:
    target = config.setdefault("webhook", {})
    target["enabled"] = bool(webhook["enabled"])
    target["url"] = webhook["url"]
    target["format"] = webhook["format"]
    target["retries"] = int(webhook["retries"])
    target["retry_delay"] = float(webhook["retry_delay"])
    target["timeout"] = int(webhook["timeout"])
    target["allow_custom_messages"] = False

    templates = (
        DEFAULT_WEBHOOK_RAW_TEMPLATES
        if webhook["format"] == "raw"
        else DEFAULT_WEBHOOK_EVENT_TEMPLATES
    )
    events = webhook["events"]
    for key in WEBHOOK_EVENT_KEYS:
        if bool(events.get(key, False)):
            existing = target.get(key)
            if not (isinstance(existing, dict) and existing):
                target[key] = dict(templates[key])
        else:
            target.pop(key, None)


def _fill_discord_env_defaults(config: Config) -> None:
    """Fill missing Discord env secrets only when Discord is already explicitly enabled."""
    discord_cfg = config.get("discord")
    if not (isinstance(discord_cfg, dict) and discord_cfg.get("enabled", False)):
        return
    for key, env_names in (
        ("application_id", ("DISCORD_APPLICATION_ID", "FREQTRADE__DISCORD__APPLICATION_ID")),
        ("bot_token", ("DISCORD_BOT_TOKEN", "FREQTRADE__DISCORD__BOT_TOKEN")),
        ("guild_id", ("DISCORD_GUILD_ID", "FREQTRADE__DISCORD__GUILD_ID")),
        ("channel_id", ("DISCORD_CHANNEL_ID", "FREQTRADE__DISCORD__CHANNEL_ID")),
        (
            "alert_channel_id",
            ("DISCORD_ALERT_CHANNEL_ID", "FREQTRADE__DISCORD__ALERT_CHANNEL_ID"),
        ),
        ("owner_id", ("DISCORD_OWNER_ID", "FREQTRADE__DISCORD__OWNER_ID")),
        ("webhook_url", ("DISCORD_WEBHOOK_URL", "FREQTRADE__DISCORD__WEBHOOK_URL")),
        (
            "alert_webhook_url",
            ("DISCORD_ALERT_WEBHOOK_URL", "FREQTRADE__DISCORD__ALERT_WEBHOOK_URL"),
        ),
    ):
        if not discord_cfg.get(key):
            env_val = _env_first(*env_names)
            if env_val:
                discord_cfg[key] = env_val
    if not discord_cfg.get("authorized_user_ids"):
        auth_ids = _cfg_list_or_env(
            discord_cfg,
            "authorized_user_ids",
            "DISCORD_AUTHORIZED_USER_IDS",
            "FREQTRADE__DISCORD__AUTHORIZED_USER_IDS",
        )
        if auth_ids:
            discord_cfg["authorized_user_ids"] = auth_ids


def _fill_telegram_env_defaults(config: Config) -> None:
    """Fill missing Telegram env secrets only when Telegram is already explicitly enabled."""
    tg_cfg = config.get("telegram")
    if not (isinstance(tg_cfg, dict) and tg_cfg.get("enabled", False)):
        return
    for key, env_names in (
        ("token", ("FREQTRADE__TELEGRAM__TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN")),
        ("chat_id", ("FREQTRADE__TELEGRAM__CHAT_ID", "TELEGRAM_CHAT_ID")),
        ("topic_id", ("FREQTRADE__TELEGRAM__TOPIC_ID", "TELEGRAM_TOPIC_ID")),
    ):
        if not tg_cfg.get(key):
            env_val = _env_first(*env_names)
            if env_val:
                tg_cfg[key] = env_val
    if not tg_cfg.get("authorized_users"):
        auth_users = _cfg_list_or_env(
            tg_cfg,
            "authorized_users",
            "FREQTRADE__TELEGRAM__AUTHORIZED_USERS",
            "TELEGRAM_AUTHORIZED_USERS",
        )
        if auth_users:
            tg_cfg["authorized_users"] = auth_users


def apply_stored_notifications_to_config(config: Config) -> None:
    """Apply persisted encrypted notification overrides to runtime config at RPCManager startup."""
    # Isolate unit tests using relative default_conf `user_data` from live disk notifications store
    if "PYTEST_CURRENT_TEST" in os.environ:
        raw_user_data_dir = config.get("user_data_dir")
        if not raw_user_data_dir or not Path(raw_user_data_dir).is_absolute():
            return

    with _STORE_LOCK:
        store_path, _, _ = resolve_notifications_paths(config)
        if not store_path.exists():
            _fill_discord_env_defaults(config)
            _fill_telegram_env_defaults(config)
            return

        raw = _read_raw_store(store_path)
        if not raw:
            _fill_discord_env_defaults(config)
            _fill_telegram_env_defaults(config)
            return
        box = _get_secret_box(config)
        disable_emoji = _resolve_global_disable_emoji(raw, config)
        brief_style = _resolve_global_brief_style(raw, config)
        wick_opportunity = _resolve_global_wick_opportunity(raw, config)

        if isinstance(raw.get("discord"), dict):
            discord_rt = _decrypt_discord(
                raw["discord"], box, fallback=_seed_discord_runtime(config)
            )
            discord_rt["disable_emoji"] = disable_emoji
            discord_rt["brief_style"] = brief_style
            _apply_discord_to_config(config, discord_rt)
        else:
            _fill_discord_env_defaults(config)

        if isinstance(raw.get("telegram"), dict):
            telegram_rt = _decrypt_telegram(
                raw["telegram"], box, fallback=_seed_telegram_runtime(config)
            )
            telegram_rt["disable_emoji"] = disable_emoji
            telegram_rt["brief_style"] = brief_style
            _apply_telegram_to_config(config, telegram_rt)
        else:
            _fill_telegram_env_defaults(config)

        if isinstance(raw.get("webhook"), dict):
            _apply_webhook_to_config(config, _decrypt_webhook(raw["webhook"], box))

        _apply_global_disable_emoji_to_config(config, disable_emoji)
        _apply_global_brief_style_to_config(config, brief_style)
        _apply_global_wick_opportunity_to_config(config, wick_opportunity)


def save_notifications_global_config(config: Config, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist and apply single global notification controls."""
    with _STORE_LOCK:
        effective = get_effective_runtime(config)
        disable_emoji = (
            bool(payload["disable_emoji"])
            if "disable_emoji" in payload and payload["disable_emoji"] is not None
            else bool(effective.get("disable_emoji", True))
        )
        brief_style = (
            _normalize_brief_style(payload["brief_style"], "default")
            if "brief_style" in payload and payload["brief_style"] is not None
            else _normalize_brief_style(effective.get("brief_style"), "default")
        )
        cur_wick = _normalize_wick_opportunity_cfg(effective.get("wick_opportunity"))
        raw_wick_patch = payload.get("wick_opportunity")
        if isinstance(raw_wick_patch, dict):
            merged_wick = {
                "level": raw_wick_patch.get("level", cur_wick["level"]),
                "cooldown_sec": raw_wick_patch.get("cooldown_sec", cur_wick["cooldown_sec"]),
                "notify_in_observe_only": raw_wick_patch.get(
                    "notify_in_observe_only", cur_wick["notify_in_observe_only"]
                ),
            }
            wick_opportunity = _normalize_wick_opportunity_cfg(merged_wick)
        else:
            wick_opportunity = cur_wick

        store_path, _, _ = resolve_notifications_paths(config)
        raw_store = _read_raw_store(store_path)
        raw_store["version"] = _STORE_VERSION
        raw_store["disable_emoji"] = disable_emoji
        raw_store["brief_style"] = brief_style
        raw_store["wick_opportunity"] = wick_opportunity
        for ch in ("discord", "telegram"):
            if isinstance(raw_store.get(ch), dict):
                raw_store[ch].pop("disable_emoji", None)
                raw_store[ch].pop("brief_style", None)
        _atomic_write_json(store_path, raw_store)

        effective["disable_emoji"] = disable_emoji
        effective["brief_style"] = brief_style
        effective["wick_opportunity"] = wick_opportunity
        effective["discord"]["disable_emoji"] = disable_emoji
        effective["discord"]["brief_style"] = brief_style
        effective["telegram"]["disable_emoji"] = disable_emoji
        effective["telegram"]["brief_style"] = brief_style
        _apply_global_disable_emoji_to_config(config, disable_emoji)
        _apply_global_brief_style_to_config(config, brief_style)
        _apply_global_wick_opportunity_to_config(config, wick_opportunity)
        return effective


def _resolve_secret(
    new_val: str | None,
    clear: bool,
    existing_val: str,
) -> str:
    if clear:
        return ""
    if new_val is not None:
        stripped = new_val.strip()
        if stripped:
            return stripped
    return existing_val


def save_discord_config(config: Config, payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Validate, encrypt, persist, and apply Discord notification settings."""
    with _STORE_LOCK:
        effective = get_effective_runtime(config)
        cur = effective["discord"]

        application_id = validate_discord_snowflake(
            payload.get("application_id", ""), "application_id"
        )
        guild_id = validate_discord_snowflake(payload.get("guild_id", ""), "guild_id")
        channel_id = validate_discord_snowflake(payload.get("channel_id", ""), "channel_id")
        alert_channel_id = validate_discord_snowflake(
            payload.get("alert_channel_id", ""), "alert_channel_id"
        )
        owner_id = validate_discord_snowflake(payload.get("owner_id", ""), "owner_id")

        if "authorized_user_ids" in payload:
            raw_auth_users = payload.get("authorized_user_ids") or []
            authorized_user_ids = list(
                dict.fromkeys(
                    validate_discord_snowflake(u, "authorized_user_ids")
                    for u in raw_auth_users
                    if str(u or "").strip()
                )
            )
        else:
            authorized_user_ids = list(cur.get("authorized_user_ids", []))

        enable_interactions = (
            bool(payload["enable_interactions"])
            if "enable_interactions" in payload
            else bool(cur.get("enable_interactions", True))
        )
        disable_emoji = bool(effective.get("disable_emoji", True))
        brief_style = _normalize_brief_style(effective.get("brief_style"), "default")

        bot_token = _resolve_secret(
            payload.get("bot_token"),
            bool(payload.get("clear_bot_token", False)),
            cur["bot_token"],
        )

        raw_webhook = payload.get("webhook_url")
        if raw_webhook is not None and raw_webhook.strip() and not payload.get("clear_webhook_url"):
            validate_discord_webhook_url(raw_webhook, "webhook_url")
        webhook_url = _resolve_secret(
            raw_webhook,
            bool(payload.get("clear_webhook_url", False)),
            cur["webhook_url"],
        )

        raw_alert_webhook = payload.get("alert_webhook_url")
        if (
            raw_alert_webhook is not None
            and raw_alert_webhook.strip()
            and not payload.get("clear_alert_webhook_url")
        ):
            validate_discord_webhook_url(raw_alert_webhook, "alert_webhook_url")
        alert_webhook_url = _resolve_secret(
            raw_alert_webhook,
            bool(payload.get("clear_alert_webhook_url", False)),
            cur["alert_webhook_url"],
        )

        mode = str(payload.get("mode") or "webhook").strip().lower()
        if mode not in ("bot_app", "webhook"):
            raise ValueError("Discord mode must be 'bot_app' or 'webhook'.")

        raw_events = payload.get("events") or {}
        events: dict[str, bool] = {}
        for key in DISCORD_EVENT_KEYS:
            if key in raw_events:
                events[key] = bool(raw_events[key])
            elif key == "protection_trigger_global" and "protection_trigger" in raw_events:
                events[key] = bool(raw_events["protection_trigger"])
            else:
                events[key] = bool(cur["events"].get(key, DISCORD_EVENT_DEFAULTS[key]))

        updated_runtime = {
            "enabled": bool(payload.get("enabled", False)),
            "mode": mode,
            "application_id": application_id,
            "bot_token": bot_token,
            "guild_id": guild_id,
            "channel_id": channel_id,
            "alert_channel_id": alert_channel_id,
            "owner_id": owner_id,
            "authorized_user_ids": authorized_user_ids,
            "enable_interactions": enable_interactions,
            "webhook_url": webhook_url,
            "alert_webhook_url": alert_webhook_url,
            "timeout": max(1, min(60, int(payload.get("timeout", 10)))),
            "allow_custom_messages": bool(events["strategy_msg"]),
            "disable_emoji": disable_emoji,
            "brief_style": brief_style,
            "events": events,
        }

        store_path, _, _ = resolve_notifications_paths(config)
        box = _get_secret_box(config)
        raw_store = _read_raw_store(store_path)
        raw_store["version"] = _STORE_VERSION
        raw_store["discord"] = {
            "enabled": updated_runtime["enabled"],
            "mode": updated_runtime["mode"],
            "application_id": updated_runtime["application_id"],
            "bot_token_enc": box.encrypt(updated_runtime["bot_token"]),
            "guild_id": updated_runtime["guild_id"],
            "channel_id": updated_runtime["channel_id"],
            "alert_channel_id": updated_runtime["alert_channel_id"],
            "owner_id": updated_runtime["owner_id"],
            "authorized_user_ids": updated_runtime["authorized_user_ids"],
            "enable_interactions": updated_runtime["enable_interactions"],
            "webhook_url_enc": box.encrypt(updated_runtime["webhook_url"]),
            "alert_webhook_url_enc": box.encrypt(updated_runtime["alert_webhook_url"]),
            "timeout": updated_runtime["timeout"],
            "events": updated_runtime["events"],
        }
        _atomic_write_json(store_path, raw_store)
        _apply_discord_to_config(config, updated_runtime)

        effective["discord"] = updated_runtime
        return effective


def save_telegram_config(config: Config, payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Validate, encrypt, persist, and apply Telegram notification settings."""
    with _STORE_LOCK:
        effective = get_effective_runtime(config)
        cur = effective["telegram"]

        raw_token = payload.get("token")
        if raw_token is not None and raw_token.strip() and not payload.get("clear_token"):
            validate_telegram_token(raw_token)
        token = _resolve_secret(
            raw_token,
            bool(payload.get("clear_token", False)),
            cur["token"],
        )
        chat_id = validate_telegram_chat_id(payload.get("chat_id", ""))
        topic_id = validate_telegram_topic_id(payload.get("topic_id", ""))
        raw_settings = payload.get("notification_settings") or {}
        notification_settings = {
            key: _normalize_telegram_setting(
                raw_settings[key] if key in raw_settings else cur["notification_settings"].get(key),
                "on",
            )
            for key in TELEGRAM_SETTING_KEYS
        }
        if "authorized_users" in payload:
            raw_users = payload.get("authorized_users") or []
            authorized_users = list(
                dict.fromkeys(
                    validate_telegram_user_id(u) for u in raw_users if str(u or "").strip()
                )
            )
        else:
            authorized_users = list(cur.get("authorized_users", []))
        disable_emoji = bool(effective.get("disable_emoji", True))
        brief_style = _normalize_brief_style(effective.get("brief_style"), "default")

        updated_runtime = {
            "enabled": bool(payload.get("enabled", False)),
            "token": token,
            "chat_id": chat_id,
            "topic_id": topic_id,
            "authorized_users": authorized_users,
            "allow_custom_messages": notification_settings["strategy_msg"] != "off",
            "disable_emoji": disable_emoji,
            "brief_style": brief_style,
            "balance_dust_level": max(0.0, float(payload.get("balance_dust_level", 0.01))),
            "reload": bool(payload.get("reload", True)),
            "notification_settings": notification_settings,
        }

        store_path, _, _ = resolve_notifications_paths(config)
        box = _get_secret_box(config)
        raw_store = _read_raw_store(store_path)
        raw_store["version"] = _STORE_VERSION
        raw_store["telegram"] = {
            "enabled": updated_runtime["enabled"],
            "token_enc": box.encrypt(updated_runtime["token"]),
            "chat_id": updated_runtime["chat_id"],
            "topic_id": updated_runtime["topic_id"],
            "authorized_users": updated_runtime["authorized_users"],
            "balance_dust_level": updated_runtime["balance_dust_level"],
            "reload": updated_runtime["reload"],
            "notification_settings": updated_runtime["notification_settings"],
        }
        _atomic_write_json(store_path, raw_store)
        _apply_telegram_to_config(config, updated_runtime)

        effective["telegram"] = updated_runtime
        return effective


def save_webhook_config(config: Config, payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Validate, encrypt, persist, and apply Webhook notification settings."""
    with _STORE_LOCK:
        effective = get_effective_runtime(config)
        cur = effective["webhook"]

        raw_url = payload.get("url")
        if raw_url is not None and raw_url.strip() and not payload.get("clear_url"):
            validate_generic_webhook_url(raw_url, config)
        url = _resolve_secret(
            raw_url,
            bool(payload.get("clear_url", False)),
            cur["url"],
        )

        fmt = str(payload.get("format") or "json").strip().lower()
        if fmt not in ("json", "form", "raw"):
            raise ValueError("Webhook format must be 'json', 'form', or 'raw'.")

        raw_events = payload.get("events") or {}
        events = {
            key: bool(raw_events[key] if key in raw_events else cur["events"].get(key, False))
            for key in WEBHOOK_EVENT_KEYS
        }

        updated_runtime = {
            "enabled": bool(payload.get("enabled", False)),
            "url": url,
            "format": fmt,
            "retries": max(0, int(payload.get("retries", 1))),
            "retry_delay": max(0.0, float(payload.get("retry_delay", 0.1))),
            "timeout": max(1, min(60, int(payload.get("timeout", 10)))),
            "allow_custom_messages": False,
            "events": events,
        }

        store_path, _, _ = resolve_notifications_paths(config)
        box = _get_secret_box(config)
        raw_store = _read_raw_store(store_path)
        raw_store["version"] = _STORE_VERSION
        raw_store["webhook"] = {
            "enabled": updated_runtime["enabled"],
            "url_enc": box.encrypt(updated_runtime["url"]),
            "format": updated_runtime["format"],
            "retries": updated_runtime["retries"],
            "retry_delay": updated_runtime["retry_delay"],
            "timeout": updated_runtime["timeout"],
            "events": updated_runtime["events"],
        }
        _atomic_write_json(store_path, raw_store)
        _apply_webhook_to_config(config, updated_runtime)

        effective["webhook"] = updated_runtime
        return effective
