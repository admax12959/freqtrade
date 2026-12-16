import logging
import time
from typing import Any

from requests import RequestException, post

from freqtrade.constants import Config
from freqtrade.enums import RPCMessageType
from freqtrade.rpc import RPC, RPCHandler
from freqtrade.rpc.webhook import Webhook


logger = logging.getLogger(__name__)

DISCORD_API_V10_BASE = "https://discord.com/api/v10"
DISCORD_USER_AGENT = "Freqtrade (https://github.com/freqtrade/freqtrade, 1.0)"

DISCORD_ALERT_MESSAGE_TYPES: frozenset[RPCMessageType] = frozenset(
    {
        RPCMessageType.WARNING,
        RPCMessageType.EXCEPTION,
        RPCMessageType.PROTECTION_TRIGGER,
        RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
        RPCMessageType.LIQUIDATION_WARNING,
    }
)

DEFAULT_DISCORD_FIELDS: dict[str, list[dict[str, str]]] = {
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
        self._channel_id = str(discord_cfg.get("channel_id") or "")
        self._alert_channel_id = str(discord_cfg.get("alert_channel_id") or "")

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

    def cleanup(self) -> None:
        """
        Cleanup pending module resources.
        This will do nothing for webhooks/REST calls, they will simply not be called anymore
        """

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

    def _build_embed_payload(
        self, msg: dict[str, Any], fields: list[dict[str, str]]
    ) -> dict[str, Any]:
        msg_type = msg["type"]
        data = dict(msg)
        data["strategy"] = self.strategy
        data["timeframe"] = self.timeframe
        data["bot_name"] = self.bot_name

        title = msg_type.value
        if data.get("pair"):
            title = f"Trade: {data['pair']} {msg_type.value}"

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
                embed_fields.append(
                    {
                        "name": _truncate(str(k), 256),
                        "value": _truncate(str(formatted), 1024),
                        "inline": inline,
                    }
                )

        if not embed_fields:
            fallback = data.get("status") or data.get("msg") or data.get("reason") or title
            embed_fields.append(
                {
                    "name": "Detail",
                    "value": _truncate(str(fallback), 1024),
                    "inline": False,
                }
            )

        return {
            "embeds": [
                {
                    "title": _truncate(title, 256),
                    "color": self._embed_color(data),
                    "fields": embed_fields[:25],
                }
            ]
        }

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
        while not success and attempts <= self._retries:
            if attempts:
                if self._retry_delay:
                    time.sleep(self._retry_delay)
                logger.info("Retrying discord %s delivery...", label)
            attempts += 1
            try:
                response = post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self._timeout,
                    allow_redirects=False,
                )
                response.raise_for_status()
                success = True
            except RequestException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                logger.warning(
                    "Could not deliver discord %s message (status=%s, error=%s).",
                    label,
                    status,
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
        fields = self._resolve_fields(msg_type)
        if not fields:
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

        # Keep upstream Webhook._send_msg call path for primary webhook compatibility.
        self._send_msg(payload)
