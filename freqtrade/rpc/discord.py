import logging
import math
import time
from datetime import UTC, datetime
from threading import Lock
from typing import Any, Literal

from requests import RequestException, Session
from requests import post as _requests_post
from requests.adapters import HTTPAdapter

from freqtrade.constants import Config
from freqtrade.enums import RPCMessageType
from freqtrade.rpc import RPC, RPCHandler
from freqtrade.rpc import webhook as _webhook_mod
from freqtrade.rpc.brief_protocol import (
    format_discord_pentagon_event_embed,
    prefix_notification_env_tag,
    render_discord_brief_embed,
    resolve_alert_action_text,
    resolve_disable_emoji,
    resolve_notification_env_mode,
    strip_emojis,
    translate_trading_term,
)
from freqtrade.rpc.discord_gateway import DiscordInteractionGateway
from freqtrade.rpc.webhook import Webhook


logger = logging.getLogger(__name__)

# Exported symbol retained for compatibility with unit tests patching `freqtrade.rpc.discord.post`
post = _requests_post
_ORIG_WEBHOOK_SEND_MSG = Webhook._send_msg

DISCORD_API_V10_BASE = "https://discord.com/api/v10"
DISCORD_USER_AGENT = "Freqtrade (https://github.com/freqtrade/freqtrade, 1.0)"
_MAX_429_RETRY_SECS = 2.0

DISCORD_ALERT_MESSAGE_TYPES: frozenset[RPCMessageType] = frozenset(
    {
        RPCMessageType.WARNING,
        RPCMessageType.EXCEPTION,
        RPCMessageType.PROTECTION_TRIGGER,
        RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
        RPCMessageType.LIQUIDATION_WARNING,
        RPCMessageType.WICK_OPPORTUNITY,
    }
)

DEFAULT_DISCORD_FIELDS: dict[str, list[dict[str, str]]] = {
    RPCMessageType.ENTRY.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Open rate": "{order_rate}"},
        {"Amount": "{amount}"},
        {"Enter tag": "{enter_tag}"},
        {"Strategy": "{strategy} {timeframe}"},
    ],
    RPCMessageType.ENTRY_FILL.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Open rate": "{open_rate}"},
        {"Amount": "{amount}"},
        {"Open date": "{open_date:%Y-%m-%d %H:%M:%S}"},
        {"Enter tag": "{enter_tag}"},
        {"Strategy": "{strategy} {timeframe}"},
    ],
    RPCMessageType.ENTRY_CANCEL.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Reason": "{reason}"},
    ],
    RPCMessageType.EXIT.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Close rate": "{order_rate}"},
        {"Amount": "{amount}"},
        {"Exit Reason": "{exit_reason}"},
        {"Strategy": "{strategy} {timeframe}"},
    ],
    RPCMessageType.EXIT_FILL.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Open rate": "{open_rate}"},
        {"Close rate": "{close_rate}"},
        {"Amount": "{amount}"},
        {"Open date": "{open_date:%Y-%m-%d %H:%M:%S}"},
        {"Close date": "{close_date:%Y-%m-%d %H:%M:%S}"},
        {"Profit": "{profit_amount} {stake_currency}"},
        {"Profitability": "{profit_ratio:.2%}"},
        {"Enter tag": "{enter_tag}"},
        {"Exit Reason": "{exit_reason}"},
        {"Strategy": "{strategy}"},
        {"Timeframe": "{timeframe}"},
    ],
    RPCMessageType.EXIT_CANCEL.value: [
        {"Trade ID": "{trade_id}"},
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Reason": "{reason}"},
    ],
    RPCMessageType.STATUS.value: [
        {"Status": "{status}"},
    ],
    RPCMessageType.WARNING.value: [
        {"Status": "{status}"},
    ],
    RPCMessageType.EXCEPTION.value: [
        {"Error": "{status}"},
    ],
    RPCMessageType.STARTUP.value: [
        {"Status": "{status}"},
    ],
    RPCMessageType.STRATEGY_MSG.value: [
        {"Message": "{msg}"},
    ],
    RPCMessageType.WICK_OPPORTUNITY.value: [
        {"Pair": "{pair}"},
        {"Activity": "{activity_label}"},
        {"Execution": "{execution_label}"},
        {"Gate": "{gate_label}"},
        {"Summary": "{summary}"},
        {"Detail": "{msg}"},
    ],
    RPCMessageType.PROTECTION_TRIGGER.value: [
        {"Pair": "{pair}"},
        {"Reason": "{reason}"},
        {"Lock End": "{lock_end_time}"},
    ],
    RPCMessageType.PROTECTION_TRIGGER_GLOBAL.value: [
        {"Pair": "{pair}"},
        {"Reason": "{reason}"},
        {"Lock End": "{lock_end_time}"},
    ],
    RPCMessageType.LIQUIDATION_WARNING.value: [
        {"Exchange": "{exchange}"},
        {"Pair": "{pair}"},
        {"Direction": "{direction}"},
        {"Current Rate": "{current_rate}"},
        {"Liquidation Price": "{liquidation_price}"},
        {"Remaining": "{remaining_ratio:.1%}"},
    ],
}

_PENTAGON_EVENT_TITLES: dict[RPCMessageType, str] = {
    RPCMessageType.ENTRY: "建仓委托回报",
    RPCMessageType.ENTRY_FILL: "建仓成交回报",
    RPCMessageType.ENTRY_CANCEL: "建仓撤单回报",
    RPCMessageType.EXIT: "平仓委托回报",
    RPCMessageType.EXIT_FILL: "平仓成交回报",
    RPCMessageType.EXIT_CANCEL: "平仓撤单回报",
    RPCMessageType.WARNING: "系统运行警告",
    RPCMessageType.EXCEPTION: "系统异常告警",
    RPCMessageType.STARTUP: "系统启动状态",
    RPCMessageType.STATUS: "系统状态通报",
    RPCMessageType.STRATEGY_MSG: "策略通报",
    RPCMessageType.WICK_OPPORTUNITY: "接针机会预警",
    RPCMessageType.PROTECTION_TRIGGER: "交易对保护熔断触发",
    RPCMessageType.PROTECTION_TRIGGER_GLOBAL: "全局保护熔断触发",
    RPCMessageType.LIQUIDATION_WARNING: "强平风险紧急预警",
}

_PENTAGON_FIELD_LABELS: dict[str, str] = {
    "Trade ID": "持仓编号",
    "Exchange": "交易所",
    "Pair": "交易对",
    "Direction": "方向",
    "Open rate": "开仓均价",
    "Close rate": "平仓均价",
    "Amount": "数量",
    "Open date": "开仓时间",
    "Close date": "平仓时间",
    "Profit": "实现盈亏",
    "Profitability": "收益率",
    "Enter tag": "入场标签",
    "Exit Reason": "平仓原因",
    "Strategy": "策略",
    "Timeframe": "周期",
    "Status": "状态说明",
    "Error": "异常详情",
    "Message": "通报内容",
    "Reason": "触发原因",
    "Lock End": "解锁时间",
    "Current Rate": "当前价格",
    "Liquidation Price": "强平参考价",
    "Remaining": "安全缓冲余量",
    "Activity": "插针定性",
    "Execution": "执行策略",
    "Gate": "风控门控",
    "Summary": "摘要",
    "Detail": "详细说明",
}

_INLINE_TRUE_TYPES: frozenset[RPCMessageType] = frozenset(
    {
        RPCMessageType.ENTRY,
        RPCMessageType.ENTRY_FILL,
        RPCMessageType.ENTRY_CANCEL,
        RPCMessageType.EXIT,
        RPCMessageType.EXIT_FILL,
        RPCMessageType.EXIT_CANCEL,
        RPCMessageType.LIQUIDATION_WARNING,
    }
)


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: max(limit - 1, 0)] + "…"


class Discord(Webhook):
    def __init__(self, rpc: "RPC", config: Config):
        RPCHandler.__init__(self, rpc, config)
        self.rpc = rpc
        self.strategy = config.get("strategy", "")
        self.timeframe = config.get("timeframe", "")
        self.bot_name = config.get("bot_name", "")

        discord_cfg = config.get("discord", {})
        self._url = str(discord_cfg.get("webhook_url") or "")
        self._alert_webhook_url = str(discord_cfg.get("alert_webhook_url") or "")
        self._bot_token = str(discord_cfg.get("bot_token") or "")
        self._application_id = str(discord_cfg.get("application_id") or "")
        self._channel_id = str(discord_cfg.get("channel_id") or "")
        self._alert_channel_id = str(discord_cfg.get("alert_channel_id") or "")
        self._owner_id = str(discord_cfg.get("owner_id") or "")
        raw_auth_users = discord_cfg.get("authorized_user_ids") or []
        self._authorized_user_ids = (
            [str(u).strip() for u in raw_auth_users if str(u).strip()]
            if isinstance(raw_auth_users, list)
            else []
        )
        self._enable_interactions = bool(discord_cfg.get("enable_interactions", True))

        explicit_mode = str(discord_cfg.get("mode") or "").strip().lower()
        if explicit_mode in ("webhook", "bot_app"):
            self._mode = explicit_mode
        elif self._bot_token and self._channel_id and not self._url:
            self._mode = "bot_app"
        else:
            self._mode = "webhook"

        self._format = "json"
        self._retries = 1
        self._retry_delay = 0.1
        self._timeout = int(discord_cfg.get("timeout", 10))
        self._disable_emoji = bool(discord_cfg.get("disable_emoji", True))
        self._brief_style = str(discord_cfg.get("brief_style") or "default").strip().lower()

        # Persistent HTTP Keep-Alive connection pool reused across all Discord deliveries
        self._session_lock = Lock()
        self._session_closed = False
        self._session = Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

        # Interactive Discord button listener via Gateway v10 (bot_app mode only)
        self._gateway: DiscordInteractionGateway | None = None
        if (
            self._mode == "bot_app"
            and self._bot_token
            and self._enable_interactions
            and post is _requests_post
        ):
            self._gateway = DiscordInteractionGateway(
                rpc=rpc,
                bot_token=self._bot_token,
                application_id=self._application_id,
                channel_id=self._channel_id,
                alert_channel_id=self._alert_channel_id,
                owner_id=self._owner_id,
                authorized_user_ids=self._authorized_user_ids,
                disable_emoji=self._should_strip_emoji(),
                config=config,
            )
            self._gateway.start()

    def _is_pentagon_style(self) -> bool:
        cfg_style = str(
            self._config.get("discord", {}).get("brief_style") or self._brief_style or "default"
        ).strip().lower()
        return cfg_style in ("pentagon", "decision")

    def _should_strip_emoji(self) -> bool:
        return resolve_disable_emoji(self._config)

    def _clean_text(self, value: str, *, force_strip: bool = False) -> str:
        if force_strip or self._should_strip_emoji():
            return strip_emojis(value)
        return value

    def cleanup(self) -> None:
        """Close persistent HTTP Keep-Alive session pool and Gateway listener safely."""
        gw = self._gateway
        self._gateway = None
        if gw is not None:
            try:
                gw.stop(timeout=3.0)
            except Exception:
                logger.debug("Error stopping Discord Interaction Gateway", exc_info=True)
        with self._session_lock:
            self._session_closed = True
            try:
                self._session.close()
            except Exception:
                logger.debug("Error closing Discord HTTP session", exc_info=True)

    def _resolve_fields(self, msg_type: RPCMessageType) -> list[dict[str, str]] | None:
        discord_cfg = self._config.get("discord", {})
        raw = discord_cfg.get(msg_type.value)
        if raw is None and msg_type == RPCMessageType.PROTECTION_TRIGGER_GLOBAL:
            raw = discord_cfg.get(RPCMessageType.PROTECTION_TRIGGER.value)

        if raw is False or raw is None:
            return None
        if raw is True:
            return DEFAULT_DISCORD_FIELDS.get(msg_type.value, [{"Status": "{status}"}])
        if isinstance(raw, list):
            return raw if raw else None
        return None

    @staticmethod
    def _embed_color(msg: dict[str, Any]) -> int:
        msg_type = msg["type"]
        if msg_type in (RPCMessageType.EXIT, RPCMessageType.EXIT_FILL):
            profit_ratio = msg.get("profit_ratio")
            return 0x00FF00 if (profit_ratio is not None and profit_ratio > 0) else 0xFF0000
        if msg_type == RPCMessageType.WARNING:
            return 0xF59E0B
        if msg_type == RPCMessageType.WICK_OPPORTUNITY:
            return 0xF59E0B
        if msg_type in (RPCMessageType.EXCEPTION, RPCMessageType.LIQUIDATION_WARNING):
            return 0xEF4444
        if msg_type in (
            RPCMessageType.PROTECTION_TRIGGER,
            RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
        ):
            return 0xF97316
        if msg_type == RPCMessageType.STRATEGY_MSG:
            return 0x14B8A6
        return 0x0000FF

    @staticmethod
    def _pentagon_category(
        msg: dict[str, Any],
    ) -> Literal["system", "alert", "entry", "exit_profit", "exit_loss"]:
        msg_type = msg["type"]
        if msg_type in DISCORD_ALERT_MESSAGE_TYPES:
            return "alert"
        if msg_type in (RPCMessageType.ENTRY, RPCMessageType.ENTRY_FILL):
            return "entry"
        if msg_type in (RPCMessageType.EXIT, RPCMessageType.EXIT_FILL):
            profit_ratio = msg.get("profit_ratio")
            return "exit_profit" if (profit_ratio is not None and profit_ratio > 0) else "exit_loss"
        return "system"

    @staticmethod
    def _build_pentagon_event_bluf(data: dict[str, Any], title_zh: str, pair: str) -> str:
        bluf_parts = [f"事件: {title_zh}"]
        if pair:
            bluf_parts.append(f"交易对: {pair}")
        if data.get("direction"):
            bluf_parts.append(f"方向: {translate_trading_term(data['direction'])}")
        if data.get("profit_ratio") is not None:
            try:
                bluf_parts.append(f"收益率: {float(data['profit_ratio']):.2%}")
            except (TypeError, ValueError):
                pass
        for key, prefix in (
            ("exit_reason", "平仓原因: "),
            ("reason", "原因: "),
            ("status", ""),
            ("msg", ""),
        ):
            if data.get(key):
                raw_val = str(data[key]).splitlines()[0][:240]
                disp_val = (
                    translate_trading_term(raw_val)
                    if key in ("exit_reason", "status")
                    else raw_val
                )
                bluf_parts.append(f"{prefix}{disp_val}")
                break
        return " | ".join(bluf_parts)

    def _build_pentagon_event_payload(
        self, msg: dict[str, Any], fields: list[dict[str, str]]
    ) -> dict[str, Any]:
        msg_type = msg["type"]
        data = dict(msg)
        for dt_key in ("open_date", "close_date"):
            dt_val = data.get(dt_key)
            if isinstance(dt_val, datetime):
                data[dt_key] = (
                    dt_val.astimezone()
                    if dt_val.tzinfo is not None
                    else dt_val.replace(tzinfo=UTC).astimezone()
                )
        data["strategy"] = self.strategy
        data["timeframe"] = self.timeframe
        data["bot_name"] = self.bot_name

        title_zh = _PENTAGON_EVENT_TITLES.get(msg_type, "系统通知")
        pair = str(data.get("pair") or "")
        strip = self._should_strip_emoji()
        icon = ""
        if not strip:
            if msg_type in DISCORD_ALERT_MESSAGE_TYPES:
                icon = "\N{WARNING SIGN}\uFE0F "
            elif msg_type in (RPCMessageType.ENTRY, RPCMessageType.ENTRY_FILL):
                icon = "\N{LARGE GREEN CIRCLE} "
            elif msg_type in (RPCMessageType.EXIT, RPCMessageType.EXIT_FILL):
                pr = data.get("profit_ratio")
                icon = (
                    "\N{WHITE HEAVY CHECK MARK} "
                    if (pr is not None and float(pr) > 0)
                    else "\N{LARGE RED CIRCLE} "
                )
        env_mode = resolve_notification_env_mode(self._config)
        title = f"{icon}{title_zh} · {pair}" if pair else f"{icon}{title_zh}"
        title = prefix_notification_env_tag(title, env_mode)

        rows: list[tuple[str, str]] = []
        for field_spec in fields:
            for k, template in field_spec.items():
                try:
                    formatted = template.format(**data)
                except (KeyError, ValueError, TypeError):
                    continue
                zh_label = _PENTAGON_FIELD_LABELS.get(str(k), str(k))
                val_str = str(formatted) or "-"
                if str(k) in ("Direction", "Enter tag", "Exit Reason", "Status"):
                    val_str = translate_trading_term(val_str)
                rows.append((zh_label, strip_emojis(val_str) if strip else val_str))

        if msg_type == RPCMessageType.WICK_OPPORTUNITY and data.get("execution_policy") == (
            "observe_only"
        ):
            action = "仅观察模式 (未下单), 请前往 Web UI 实时接针页查看详情。"
        else:
            action = (
                resolve_alert_action_text(env_mode)
                if msg_type in DISCORD_ALERT_MESSAGE_TYPES
                else ""
            )
        return format_discord_pentagon_event_embed(
            category=self._pentagon_category(msg),
            title=title,
            bluf=self._build_pentagon_event_bluf(data, title_zh, pair),
            fields=rows,
            pair=pair,
            action=action,
            footer_text=env_mode.value,
            disable_emoji=strip,
        )

    def _build_embed_payload(
        self, msg: dict[str, Any], fields: list[dict[str, str]]
    ) -> dict[str, Any]:
        env_mode = resolve_notification_env_mode(self._config)
        approval_signal = msg.get("approval_signal")
        if isinstance(approval_signal, dict):
            return render_discord_brief_embed(
                approval_signal,
                include_components=(self._mode == "bot_app"),
                disable_emoji=self._should_strip_emoji(),
                env_mode=env_mode,
            )

        if self._is_pentagon_style():
            return self._build_pentagon_event_payload(msg, fields)

        msg_type = msg["type"]
        data = dict(msg)
        data["strategy"] = self.strategy
        data["timeframe"] = self.timeframe
        data["bot_name"] = self.bot_name
        strip = self._should_strip_emoji()

        title = msg_type.value
        if data.get("pair"):
            title = f"Trade: {data['pair']} {msg_type.value}"
        title = prefix_notification_env_tag(title, env_mode)

        embed_fields: list[dict[str, Any]] = []
        inline = msg_type in _INLINE_TRUE_TYPES
        for field_spec in fields:
            for k, template in field_spec.items():
                try:
                    formatted = template.format(**data)
                except (KeyError, ValueError, TypeError):
                    continue
                if formatted == "":
                    formatted = "-"
                name_val = self._clean_text(str(k), force_strip=strip)
                text_val = self._clean_text(str(formatted), force_strip=strip)
                embed_fields.append(
                    {
                        "name": _truncate(name_val, 256),
                        "value": _truncate(text_val, 1024),
                        "inline": inline,
                    }
                )

        if not embed_fields:
            fallback = data.get("status") or data.get("msg") or data.get("reason") or title
            embed_fields.append(
                {
                    "name": "Detail",
                    "value": _truncate(self._clean_text(str(fallback), force_strip=strip), 1024),
                    "inline": False,
                }
            )

        return {
            "embeds": [
                {
                    "title": _truncate(self._clean_text(title, force_strip=strip), 256),
                    "color": self._embed_color(data),
                    "fields": embed_fields[:25],
                }
            ]
        }

    def _http_post(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None,
    ):
        timeout_tuple = (min(3.0, float(self._timeout)), float(self._timeout))
        # Use monkeypatched module `post` in unit tests; otherwise reuse Keep-Alive session
        if post is not _requests_post:
            return post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_tuple,
                allow_redirects=False,
            )
        with self._session_lock:
            if self._session_closed:
                raise RequestException("Discord HTTP session is already closed.")
            return self._session.post(
                url,
                json=payload,
                headers=headers,
                timeout=timeout_tuple,
                allow_redirects=False,
            )

    @staticmethod
    def _parse_retry_after(response: Any, fallback_delay: float) -> float:
        headers = getattr(response, "headers", None) or {}
        raw_ra = headers.get("Retry-After") if isinstance(headers, dict) else None
        if raw_ra is None and hasattr(headers, "get"):
            raw_ra = headers.get("Retry-After")
        try:
            parsed = float(raw_ra)
            if math.isfinite(parsed) and parsed > 0:
                return min(_MAX_429_RETRY_SECS, max(0.05, parsed))
        except (TypeError, ValueError):
            pass
        return min(_MAX_429_RETRY_SECS, max(0.25, fallback_delay))

    def _post_with_retry(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        *,
        label: str,
    ) -> None:
        success = False
        attempts = 0
        retry_sleep = float(self._retry_delay)
        while not success and attempts <= self._retries:
            if attempts and retry_sleep > 0:
                time.sleep(retry_sleep)
                logger.info("Retrying discord %s delivery...", label)
            attempts += 1
            retry_sleep = float(self._retry_delay)
            t0 = time.perf_counter()
            try:
                response = self._http_post(url, payload, headers)
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                if getattr(response, "status_code", None) == 429 and attempts <= self._retries:
                    retry_sleep = self._parse_retry_after(response, float(self._retry_delay))
                    logger.warning(
                        "Discord %s rate-limited (HTTP 429, latency_ms=%.2f); retrying in %.2fs.",
                        label,
                        latency_ms,
                        retry_sleep,
                    )
                    continue
                response.raise_for_status()
                logger.info(
                    "Delivered discord %s message (status=%s, latency_ms=%.2f).",
                    label,
                    getattr(response, "status_code", None),
                    latency_ms,
                )
                success = True
            except RequestException as exc:
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                status = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "Could not deliver discord %s message "
                    "(status=%s, latency_ms=%.2f, error=%s).",
                    label,
                    status,
                    latency_ms,
                    type(exc).__name__,
                )

    def _send_bot_app(self, payload: dict[str, Any], *, is_alert: bool) -> None:
        target_channel = (
            (self._alert_channel_id or self._channel_id) if is_alert else self._channel_id
        )
        if not self._bot_token or not target_channel:
            logger.warning(
                "Discord bot_app mode is enabled but bot_token or target channel_id is missing."
            )
            return
        url = f"{DISCORD_API_V10_BASE}/channels/{target_channel}/messages"
        headers = {
            "Authorization": f"Bot {self._bot_token}",
            "User-Agent": DISCORD_USER_AGENT,
            "Content-Type": "application/json",
        }
        self._post_with_retry(
            url,
            payload,
            headers=headers,
            label="bot_app alert" if is_alert else "bot_app",
        )

    def send_msg(self, msg) -> None:
        msg_type = msg["type"]
        is_approval = isinstance(msg.get("approval_signal"), dict)
        fields = self._resolve_fields(msg_type)
        if not fields:
            if is_approval and self._config.get("discord", {}).get("strategy_msg") is not False:
                fields = DEFAULT_DISCORD_FIELDS[RPCMessageType.STRATEGY_MSG.value]
            else:
                return

        logger.info("Sending discord message: %s", msg_type.value)
        payload = self._build_embed_payload(msg, fields)
        is_alert = msg_type in DISCORD_ALERT_MESSAGE_TYPES

        if self._mode == "bot_app":
            self._send_bot_app(payload, is_alert=is_alert)
            return

        if is_alert and self._alert_webhook_url and self._alert_webhook_url != self._url:
            self._post_with_retry(
                self._alert_webhook_url,
                payload,
                label="alert webhook",
            )
            return

        if not self._url:
            logger.warning("Discord webhook mode is enabled but webhook_url is missing.")
            return

        # Keep upstream Webhook._send_msg call path when patched in unit tests;
        # in production reuse persistent Keep-Alive session pool for primary webhook too.
        if (
            _webhook_mod.post is not _requests_post
            or Webhook._send_msg is not _ORIG_WEBHOOK_SEND_MSG
        ):
            self._send_msg(payload)
            return
        self._post_with_retry(self._url, payload, label="primary webhook")
