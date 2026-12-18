# pragma pylint: disable=unused-argument, unused-variable, protected-access, invalid-name

"""This module manage Telegram communication"""

import asyncio
import inspect
import json
import logging
import re
from collections.abc import Callable, Coroutine
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial, wraps
from html import escape
from itertools import chain
from math import isnan
from threading import Thread
from typing import Any, Literal

from tabulate import tabulate
from telegram import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, KeyboardButtonStyle, MessageLimit, ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError
from telegram.ext import Application, CallbackContext, CallbackQueryHandler, CommandHandler

from freqtrade.__init__ import __version__
from freqtrade.constants import DUST_PER_COIN, Config
from freqtrade.enums import MarketDirection, RPCMessageType, SignalDirection, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.i18n import resolve_locale, t
from freqtrade.misc import chunks, plural
from freqtrade.persistence import Trade
from freqtrade.persistence.custom_data import _CustomData
from freqtrade.rpc import RPC, RPCException, RPCHandler
from freqtrade.rpc.approval import (
    is_min_size_token,
    parse_callback_fraction,
    parse_position_size_arg,
    render_telegram_brief,
    render_telegram_pentagon_event,
    strip_emojis,
    translate_trading_term,
)
from freqtrade.rpc.brief_protocol import (
    prefix_notification_env_tag,
    resolve_alert_action_text,
    resolve_disable_emoji,
    resolve_notification_env_mode,
)
from freqtrade.rpc.rpc_types import (
    RPCEntryMsg,
    RPCExitMsg,
    RPCLiquidationWarningMsg,
    RPCOrderMsg,
    RPCSendMsg,
)
from freqtrade.util import (
    dt_from_ts,
    dt_humanize_delta,
    fmt_coin,
    fmt_coin2,
    format_date,
    format_pct,
    round_value,
)
from freqtrade.util.datetime_helpers import dt_now


MAX_MESSAGE_LENGTH = MessageLimit.MAX_TEXT_LENGTH


logger = logging.getLogger(__name__)

logger.debug("Included module rpc.telegram ...")


def safe_async_db(func: Callable[..., Any]):
    """
    Decorator to safely handle sessions when switching async context
    :param func: function to decorate
    :return: decorated function
    """

    @wraps(func)
    def wrapper(*args, **kwargs):
        """Decorator logic"""
        try:
            return func(*args, **kwargs)
        finally:
            Trade.session.remove()
            _CustomData.session.remove()

    return wrapper


def _kv(label: str, value: Any) -> str:
    """
    Format a "label: value" pair for telegram (HTML parse mode).
    The value is html-escaped.
    :param label: label, rendered bold
    :param value: value, rendered as code
    """
    return f"<b>{label}:</b> <code>{escape(str(value))}</code>"


@dataclass
class TimeunitMappings:
    header: str
    message: str
    message2: str
    callback: str
    default: int
    dateformat: str


def authorized_only(
    command_handler: Callable[..., Coroutine[Any, Any, None]] | None = None,
    *,
    show_typing: bool = False,
):
    """
    Decorator to check if the message comes from the correct chat_id
    can only be used with Telegram Class to decorate instance methods.
    Use as `@authorized_only` or `@authorized_only(show_typing=True)`.
    :param command_handler: Telegram CommandHandler
    :param show_typing: Show "typing..." in the chat while the handler runs.
        Only use for commands that can take a while.
    :return: decorated function
    """
    if command_handler is None:
        return partial(authorized_only, show_typing=show_typing)

    @wraps(command_handler)
    async def wrapper(self, *args, **kwargs) -> None:
        """Decorator logic"""
        update = kwargs.get("update") or args[0]

        # Reject unauthorized messages
        message: Message = (
            update.message if update.callback_query is None else update.callback_query.message
        )
        cchat_id: int = int(message.chat_id)
        ctopic_id: int | None = message.message_thread_id
        from_user_id: str = str(update.effective_user.id if update.effective_user else "")

        chat_id = int(self._config["telegram"]["chat_id"])
        if cchat_id != chat_id:
            logger.info(f"Rejected unauthorized message from: {cchat_id}")
            return None
        topic_id = self._config["telegram"].get("topic_id")
        if topic_id is not None and str(ctopic_id) != topic_id:
            # This can be quite common in multi-topic environments.
            logger.debug(f"Rejected message from wrong channel: {cchat_id}, {ctopic_id}")
            return None

        authorized = self._config["telegram"].get("authorized_users", None)
        if authorized is not None and from_user_id not in authorized:
            logger.info(f"Unauthorized user tried to control the bot: {from_user_id}")
            return None
        # Rollback session to avoid getting data stored in a transaction.
        Trade.rollback()
        _CustomData.session.rollback()
        logger.debug("Executing handler: %s for chat_id: %s", command_handler.__name__, chat_id)
        try:
            if show_typing:
                await self._send_typing()
            return await command_handler(self, *args, **kwargs)
        except RPCException as e:
            await self._send_msg(str(e), parse_mode=ParseMode.MARKDOWN)
        except BaseException:
            logger.exception("Exception occurred within Telegram module")
        finally:
            Trade.session.remove()
            _CustomData.session.remove()

    return wrapper


class Telegram(RPCHandler):
    """This class handles all telegram communication"""

    def __init__(self, rpc: RPC, config: Config) -> None:
        """
        Init the Telegram call, and init the super class RPCHandler
        :param rpc: instance of RPC Helper class
        :param config: Configuration object
        """
        super().__init__(rpc, config)

        self._app: Application
        self._loop: asyncio.AbstractEventLoop
        self._init_keyboard()
        self._start_thread()

    @property
    def _locale(self) -> str:
        return resolve_locale(self._config)

    @property
    def _is_zh(self) -> bool:
        return self._locale == "zh-CN"

    @property
    def _is_pentagon_style(self) -> bool:
        tg_cfg = self._config.get("telegram", {})
        return str(tg_cfg.get("brief_style") or "default").strip().lower() in (
            "pentagon",
            "decision",
        )

    @property
    def _disable_emoji(self) -> bool:
        return resolve_disable_emoji(self._config)

    def _get_approval_manager(self) -> Any | None:
        return getattr(self._rpc._freqtrade, "approval_manager", None)

    def _t(self, key: str, default: str | None = None, **kwargs: Any) -> str:
        return t(key, locale=self._locale, default=default, **kwargs)

    def _translate_direction(self, direction: str) -> str:
        if not self._is_zh:
            return direction
        lower = direction.lower()
        if lower == "long":
            return self._t("tg.label.direction_long", default="Long")
        if lower == "short":
            return self._t("tg.label.direction_short", default="Short")
        return direction

    def _translate_gain(self, gain: str) -> str:
        if not self._is_zh:
            return gain
        if gain == "profit":
            return self._t("tg.stats.wins", default="profit")
        if gain == "loss":
            return self._t("tg.stats.losses", default="loss")
        return gain

    def _start_thread(self):
        """Creates and starts the polling thread"""
        self._thread = Thread(target=self._init, name="FTTelegram")
        self._thread.start()

    def _init_keyboard(self) -> None:
        """
        Validates the keyboard configuration from telegram config
        section.
        """
        self._keyboard: list[list[str | KeyboardButton]] = [
            ["/daily", "/profit", "/balance"],
            ["/status", "/status table", "/performance"],
            ["/count", "/start", "/stop", "/help"],
        ]
        # do not allow commands with mandatory arguments and critical cmds
        # TODO: DRY! - its not good to list all valid cmds here. But otherwise
        #       this needs refactoring of the whole telegram module (same
        #       problem in _help()).
        valid_keys: list[str] = [
            r"/start$",
            r"/pause$",
            r"/stop$",
            r"/status$",
            r"/status table$",
            r"/trades$",
            r"/performance$",
            r"/buys",
            r"/entries",
            r"/sells",
            r"/exits",
            r"/mix_tags",
            r"/daily$",
            r"/daily \d+$",
            r"/profit([_ ]long|[_ ]short)?$",
            r"/profit([_ ]long|[_ ]short)? \d+$",
            r"/stats$",
            r"/count$",
            r"/locks$",
            r"/balance$",
            r"/stopbuy$",
            r"/stopentry$",
            r"/reload_config$",
            r"/show_config$",
            r"/logs$",
            r"/whitelist$",
            r"/whitelist(\ssorted|\sbaseonly)+$",
            r"/blacklist$",
            r"/bl_delete$",
            r"/weekly$",
            r"/weekly \d+$",
            r"/monthly$",
            r"/monthly \d+$",
            r"/forcebuy$",
            r"/forcelong$",
            r"/forceshort$",
            r"/forcesell$",
            r"/forceexit$",
            r"/health$",
            r"/help$",
            r"/version$",
            r"/marketdir (long|short|even|none)$",
            r"/marketdir$",
            r"/pending$",
        ]
        # Create keys for generation
        valid_keys_print = [k.replace("$", "") for k in valid_keys]

        # custom keyboard specified in config.json
        cust_keyboard = self._config["telegram"].get("keyboard", [])
        if cust_keyboard:
            combined = "(" + ")|(".join(valid_keys) + ")"
            # check for valid shortcuts
            invalid_keys = [
                b for b in chain.from_iterable(cust_keyboard) if not re.match(combined, b)
            ]
            if len(invalid_keys):
                err_msg = (
                    "config.telegram.keyboard: Invalid commands for "
                    f"custom Telegram keyboard: {invalid_keys}"
                    f"\nvalid commands are: {valid_keys_print}"
                )
                raise OperationalException(err_msg)
            else:
                self._keyboard = cust_keyboard
                logger.info(f"using custom keyboard from config.json: {self._keyboard}")

    def _init_telegram_app(self):
        return Application.builder().token(self._config["telegram"]["token"]).build()

    def _init(self) -> None:
        """
        Initializes this module with the given config
        and starts polling for message updates
        Runs in a separate thread.
        """
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)

        self._app = self._init_telegram_app()

        self._loop.run_until_complete(self._startup_telegram())

    async def _setup_commands(self) -> None:
        """
        Registers all known command and callback handlers
        and publishes the commands for telegram's command menu ("/" autocomplete).
        """
        force_entry = self._config.get("force_entry_enable", False)
        futures = self._rpc._freqtrade.trading_mode != TradingMode.SPOT
        can_short = futures and self._rpc._freqtrade.strategy.can_short
        # (commands, handler, description for the telegram command menu)
        # The first command is shown in the menu, others are aliases.
        # Commands without description are not shown in the menu.
        commands: list[tuple[list[str], Callable, str | None]] = [
            (
                ["status"],
                self._status,
                self._t("tg.cmd.status", default="Show open trades - optionally as table"),
            ),
            (
                ["profit"],
                self._profit,
                self._t("tg.cmd.profit", default="Show cumulative profit"),
            ),
            (
                ["profit_long"],
                self._profit_long,
                self._t("tg.cmd.profit_long", default="Show cumulative profit of long trades"),
            ),
            (
                ["profit_short"],
                self._profit_short,
                self._t("tg.cmd.profit_short", default="Show cumulative profit of short trades"),
            ),
            (
                ["balance"],
                self._balance,
                self._t("tg.cmd.balance", default="Show bot managed balance per currency"),
            ),
            (["start"], self._start, self._t("tg.cmd.start", default="Start the trader")),
            (["stop"], self._stop, self._t("tg.cmd.stop", default="Stop the trader")),
            (
                ["pause", "stopbuy", "stopentry"],
                self._pause,
                self._t("tg.cmd.pause", default="Pause new entries"),
            ),
            (
                ["forceexit", "forcesell", "fx"],
                self._force_exit,
                self._t("tg.cmd.forceexit", default="Exit a trade immediately"),
            ),
            (
                ["forcelong", "forcebuy"],
                partial(self._force_enter, order_side=SignalDirection.LONG),
                self._t("tg.cmd.forcelong", default="Enter a long trade immediately")
                if force_entry
                else None,
            ),
            (
                ["forceshort"],
                partial(self._force_enter, order_side=SignalDirection.SHORT),
                self._t("tg.cmd.forceshort", default="Enter a short trade immediately")
                if force_entry and can_short
                else None,
            ),
            (
                ["reload_trade"],
                self._reload_trade_from_exchange,
                self._t("tg.cmd.reload_trade", default="Reload trade from exchange"),
            ),
            (
                ["trades"],
                self._trades,
                self._t("tg.cmd.trades", default="Show recently closed trades"),
            ),
            (
                ["delete"],
                self._delete_trade,
                self._t("tg.cmd.delete", default="Delete a trade from the database"),
            ),
            (
                ["cancel_open_order", "coo"],
                self._cancel_open_order,
                self._t("tg.cmd.cancel_open_order", default="Cancel open order of a trade"),
            ),
            (
                ["performance"],
                self._performance,
                self._t("tg.cmd.performance", default="Show performance per pair"),
            ),
            (
                ["entries", "buys"],
                self._enter_tag_performance,
                self._t("tg.cmd.entries", default="Show entry tag performance"),
            ),
            (
                ["exits", "sells"],
                self._exit_reason_performance,
                self._t("tg.cmd.exits", default="Show exit reason performance"),
            ),
            (
                ["mix_tags"],
                self._mix_tag_performance,
                self._t("tg.cmd.mix_tags", default="Show entry tag + exit reason performance"),
            ),
            (
                ["stats"],
                self._stats,
                self._t("tg.cmd.stats", default="Show wins / losses by exit reason and durations"),
            ),
            (["daily"], self._daily, self._t("tg.cmd.daily", default="Show profit per day")),
            (["weekly"], self._weekly, self._t("tg.cmd.weekly", default="Show profit per week")),
            (
                ["monthly"],
                self._monthly,
                self._t("tg.cmd.monthly", default="Show profit per month"),
            ),
            (["count"], self._count, self._t("tg.cmd.count", default="Show number of open trades")),
            (["locks"], self._locks, self._t("tg.cmd.locks", default="Show locked pairs")),
            (
                ["unlock", "delete_locks"],
                self._delete_locks,
                self._t("tg.cmd.unlock", default="Unlock a pair or lock id"),
            ),
            (
                ["reload_config", "reload_conf"],
                self._reload_config,
                self._t("tg.cmd.reload_config", default="Reload configuration"),
            ),
            (
                ["show_config", "show_conf"],
                self._show_config,
                self._t("tg.cmd.show_config", default="Show running configuration"),
            ),
            (
                ["whitelist"],
                self._whitelist,
                self._t("tg.cmd.whitelist", default="Show current whitelist"),
            ),
            (
                ["blacklist"],
                self._blacklist,
                self._t("tg.cmd.blacklist", default="Show or extend the blacklist"),
            ),
            (
                ["blacklist_delete", "bl_delete"],
                self._blacklist_delete,
                self._t("tg.cmd.blacklist_delete", default="Remove from blacklist"),
            ),
            (["logs"], self._logs, self._t("tg.cmd.logs", default="Show latest logs")),
            (
                ["health"],
                self._health,
                self._t("tg.cmd.health", default="Show latest process timestamp"),
            ),
            (["help"], self._help, self._t("tg.cmd.help", default="Show all commands")),
            (["version"], self._version, self._t("tg.cmd.version", default="Show version")),
            (
                ["marketdir"],
                self._changemarketdir,
                self._t("tg.cmd.marketdir", default="Show or set market direction"),
            ),
            (["order"], self._order, self._t("tg.cmd.order", default="Show orders of a trade")),
            (
                ["list_custom_data"],
                self._list_custom_data,
                self._t("tg.cmd.list_custom_data", default="Show custom data of a trade"),
            ),
            (
                ["tg_info"],
                self._tg_info,
                self._t("tg.cmd.tg_info", default="Show telegram configuration for this chat"),
            ),
        ]
        llm_commands: list[tuple[list[str], Callable, str | None]] = [
            (
                ["llm_status"],
                self._llm_status,
                self._t("tg.cmd.llm_status", default="Show LLM status, circuit breaker and cache"),
            ),
            (
                ["llm_health"],
                self._llm_health,
                self._t("tg.cmd.llm_health", default="Probe active LLM Provider without ordering"),
            ),
            (
                ["llm_reload"],
                self._llm_reload,
                self._t("tg.cmd.llm_reload", default="Hot-reload active Prompt and Provider state"),
            ),
        ]
        approval_commands: list[tuple[list[str], Callable, str | None]] = [
            (
                ["pending"],
                self._pending_approvals,
                "Show pending manual approval trade signals",
            ),
            (
                ["approve"],
                self._approve_signal,
                "Approve signal: /approve SIG-XXXX [100%|3/4|1/2|1/4|usdt]",
            ),
            (
                ["reject"],
                self._reject_signal,
                "Reject a pending signal: /reject SIG-XXXX",
            ),
        ]
        # Register command handlers - and build the command menu
        handles = [CommandHandler(names, handler) for names, handler, _ in commands]
        llm_handles = [CommandHandler(names, handler) for names, handler, _ in llm_commands]
        approval_handles = [
            CommandHandler(names, handler) for names, handler, _ in approval_commands
        ]
        bot_commands = [
            BotCommand(names[0], description)
            for names, _, description in [*commands, *llm_commands, *approval_commands]
            if description
        ]
        callbacks = [
            CallbackQueryHandler(self._status_table, pattern="update_status_table"),
            CallbackQueryHandler(self._daily, pattern="update_daily"),
            CallbackQueryHandler(self._weekly, pattern="update_weekly"),
            CallbackQueryHandler(self._monthly, pattern="update_monthly"),
            CallbackQueryHandler(self._profit_long, pattern="update_profit_long"),
            CallbackQueryHandler(self._profit_short, pattern="update_profit_short"),
            CallbackQueryHandler(self._profit, pattern=r"update_profit$"),
            CallbackQueryHandler(self._balance, pattern="update_balance"),
            CallbackQueryHandler(self._performance, pattern="update_performance"),
            CallbackQueryHandler(
                self._enter_tag_performance, pattern="update_enter_tag_performance"
            ),
            CallbackQueryHandler(
                self._exit_reason_performance, pattern="update_exit_reason_performance"
            ),
            CallbackQueryHandler(self._mix_tag_performance, pattern="update_mix_tag_performance"),
            CallbackQueryHandler(self._count, pattern="update_count"),
            CallbackQueryHandler(self._force_exit_inline, pattern=r"force_exit__\S+"),
            CallbackQueryHandler(self._force_enter_inline, pattern=r"force_enter__\S+"),
            CallbackQueryHandler(self._approve_signal_inline, pattern=r"approve_sig__\S+"),
            CallbackQueryHandler(self._reject_signal_inline, pattern=r"reject_sig__\S+"),
        ]
        for handle in handles:
            self._app.add_handler(handle)

        for handle in llm_handles:
            self._app.add_handler(handle)

        for handle in approval_handles:
            self._app.add_handler(handle)

        for callback in callbacks:
            self._app.add_handler(callback)

        logger.info(
            "rpc.telegram is listening for following commands: %s",
            [[x for x in sorted(h.commands)] for h in handles],
        )
        try:
            await self._app.bot.set_my_commands(bot_commands)
        except TelegramError as telegram_err:
            logger.warning(f"Could not set telegram commands: {telegram_err.message}")

    async def _startup_telegram(self) -> None:
        retries = 3
        attempt = 0
        while attempt < retries:
            try:
                await self._app.initialize()
                await self._app.start()
                break
            except Exception as ex:
                logger.error(
                    "Error starting Telegram bot (attempt %d/%d): %s", attempt + 1, retries, ex
                )
                attempt += 1
                if attempt == retries:
                    logger.warning("Telegram init failed.")
                    return
                await asyncio.sleep(2)
        await self._setup_commands()
        if self._app.updater:
            await self._app.updater.start_polling(
                bootstrap_retries=10,
                timeout=20,
                drop_pending_updates=True,
            )
            while True:
                await asyncio.sleep(10)
                if not self._app.updater.running:
                    break

    async def _send_typing(self) -> None:
        """Show "typing..." in the chat while a slow command is being processed"""
        try:
            await self._app.bot.send_chat_action(
                chat_id=self._config["telegram"]["chat_id"],
                action=ChatAction.TYPING,
                message_thread_id=self._config["telegram"].get("topic_id"),
            )
        except TelegramError as telegram_err:
            logger.debug("Could not send chat action: %s", telegram_err.message)

    async def _cleanup_telegram(self) -> None:
        if self._app.updater:
            await self._app.updater.stop()
        await self._app.stop()
        await self._app.shutdown()

    def cleanup(self) -> None:
        """Stops all running telegram threads."""
        # This can take up to `timeout` from the call to `start_polling`.
        asyncio.run_coroutine_threadsafe(self._cleanup_telegram(), self._loop)
        self._thread.join()

    def _exchange_from_msg(self, msg: RPCOrderMsg | RPCLiquidationWarningMsg) -> str:
        """
        Extracts the exchange name from the given message.
        :param msg: The message to extract the exchange name from.
        :return: The exchange name.
        """
        dry_suffix = (
            f" ({self._t('tg.label.dry_tag', default='dry')})" if self._config["dry_run"] else ""
        )
        return f"{msg['exchange']}{dry_suffix}"

    def _add_analyzed_candle(self, pair: str) -> str:
        candle_val = (
            self._config["telegram"].get("notification_settings", {}).get("show_candle", "off")
        )
        if candle_val != "off" and candle_val == "ohlc":
            analyzed_df, _ = self._rpc._freqtrade.dataprovider.get_analyzed_dataframe(
                pair, self._config["timeframe"]
            )
            candle = analyzed_df.iloc[-1].squeeze() if len(analyzed_df) > 0 else None
            if candle is not None:
                ohlc_label = self._t("tg.label.candle_ohlc", default="Candle OHLC")
                return (
                    f"<b>{ohlc_label}</b>: <code>{candle['open']}, {candle['high']}, "
                    f"{candle['low']}, {candle['close']}</code>\n"
                )

        return ""

    def _format_entry_msg(self, msg: RPCEntryMsg) -> str:
        is_fill = msg["type"] in [RPCMessageType.ENTRY_FILL]
        emoji = (
            ""
            if self._disable_emoji
            else ("\N{CHECK MARK}" if is_fill else "\N{LARGE BLUE CIRCLE}")
        )
        prefix = f"{emoji} " if emoji else ""

        terminology = {
            "1_enter": self._t("tg.entry.1_enter", default="New Trade"),
            "1_entered": self._t("tg.entry.1_entered", default="New Trade filled"),
            "x_enter": self._t("tg.entry.x_enter", default="Increasing position"),
            "x_entered": self._t("tg.entry.x_entered", default="Position increase filled"),
        }

        key = f"{'x' if msg['sub_trade'] else '1'}_{'entered' if is_fill else 'enter'}"
        wording = terminology[key]

        message = (
            f"{prefix}<b>{self._exchange_from_msg(msg)}:</b>"
            f" {wording} (#{msg['trade_id']})\n"
            f"{_kv(self._t('tg.label.pair', default='Pair'), msg['pair'])}\n"
        )
        message += self._add_analyzed_candle(msg["pair"])
        enter_tag_label = self._t("tg.label.enter_tag", default="Enter Tag")
        message += f"{_kv(enter_tag_label, msg['enter_tag'])}\n" if msg.get("enter_tag") else ""
        message += (
            f"{_kv(self._t('tg.label.amount', default='Amount'), round_value(msg['amount'], 8))}\n"
        )
        direction = self._translate_direction(msg["direction"])
        if msg.get("leverage") and msg.get("leverage", 1.0) != 1.0:
            direction += f" ({msg['leverage']:.3g}x)"
        message += f"{_kv(self._t('tg.label.direction', default='Direction'), direction)}\n"
        open_rate = fmt_coin2(msg["open_rate"], msg["quote_currency"])
        message += f"{_kv(self._t('tg.label.open_rate', default='Open Rate'), open_rate)}\n"
        if msg["type"] == RPCMessageType.ENTRY and msg["current_rate"]:
            current_rate = fmt_coin2(msg["current_rate"], msg["quote_currency"])
            message += (
                f"{_kv(self._t('tg.label.current_rate', default='Current Rate'), current_rate)}\n"
            )

        profit_fiat_extra = self.__format_profit_fiat(msg, "stake_amount")  # type: ignore
        total = fmt_coin(msg["stake_amount"], msg["quote_currency"])
        total_label = (
            self._t("tg.label.new_total", default="New Total")
            if msg["sub_trade"]
            else self._t("tg.label.total", default="Total")
        )
        message += _kv(total_label, f"{total}{profit_fiat_extra}")

        return message

    def _format_exit_wording_and_label(
        self,
        is_fill: bool,
        is_sub_trade: bool,
        is_final_exit: bool,
    ) -> tuple[str, str]:
        if not self._is_zh:
            exit_wording = "Exited" if is_fill else "Exiting"
            if is_sub_trade and not is_final_exit:
                exit_wording = f"Partially {exit_wording.lower()}"
            profit_prefix = "Sub " if (is_sub_trade or is_final_exit) else ""
            profit_label = f"{'' if is_fill else 'Unrealized '}{profit_prefix}Profit"
            return exit_wording, profit_label

        if is_sub_trade and not is_final_exit:
            exit_key = "tg.exit.partially_exited" if is_fill else "tg.exit.partially_exiting"
        else:
            exit_key = "tg.exit.exited" if is_fill else "tg.exit.exiting"
        if is_sub_trade or is_final_exit:
            profit_key = "tg.exit.sub_profit" if is_fill else "tg.exit.sub_unrealized_profit"
        else:
            profit_key = "tg.exit.profit" if is_fill else "tg.exit.unrealized_profit"
        return self._t(exit_key), self._t(profit_key)

    def _format_exit_msg(self, msg: RPCExitMsg) -> str:
        duration = msg["close_date"].replace(microsecond=0) - msg["open_date"].replace(
            microsecond=0
        )
        duration_min = duration.total_seconds() / 60

        leverage_text = (
            f" ({msg['leverage']:.3g}x)"
            if msg.get("leverage") and msg.get("leverage", 1.0) != 1.0
            else ""
        )

        profit_fiat_extra = self.__format_profit_fiat(msg, "profit_amount")
        gain_text = self._translate_gain(msg["gain"])
        profit_extra = (
            f" ({gain_text}: {fmt_coin(msg['profit_amount'], msg['quote_currency'])}"
            f"{profit_fiat_extra})"
        )

        is_fill = msg["type"] == RPCMessageType.EXIT_FILL
        is_sub_trade = bool(msg.get("sub_trade"))
        is_sub_profit = msg["profit_amount"] != msg.get("cumulative_profit")
        is_final_exit = bool(msg.get("is_final_exit", False)) and is_sub_profit
        exit_wording, profit_label = self._format_exit_wording_and_label(
            is_fill, is_sub_trade, is_final_exit
        )
        cp_extra = ""
        if is_sub_trade or is_final_exit:
            cp_fiat = self.__format_profit_fiat(msg, "cumulative_profit")

            if is_final_exit:
                cp_extra = (
                    _kv(
                        self._t("tg.exit.final_profit", default="Final Profit"),
                        f"{format_pct(msg['final_profit_ratio'])} "
                        f"({fmt_coin(msg['cumulative_profit'], msg['stake_currency'])}{cp_fiat})",
                    )
                    + "\n"
                )
            elif msg["cumulative_profit"]:
                cp_extra = (
                    _kv(
                        self._t("tg.exit.cumulative_profit", default="Cumulative Profit"),
                        f"{fmt_coin(msg['cumulative_profit'], msg['stake_currency'])}{cp_fiat}",
                    )
                    + "\n"
                )
        enter_tag = (
            f"{_kv(self._t('tg.label.enter_tag', default='Enter Tag'), msg['enter_tag'])}\n"
            if msg.get("enter_tag")
            else ""
        )
        direction_text = self._translate_direction(msg["direction"]) + leverage_text
        open_rate_lbl = self._t("tg.label.open_rate", default="Open Rate")
        open_rate_val = fmt_coin2(msg["open_rate"], msg["quote_currency"])
        exit_emoji = self._get_exit_emoji(msg)
        exit_prefix = f"{exit_emoji} " if exit_emoji else ""
        message = (
            f"{exit_prefix}<b>{self._exchange_from_msg(msg)}:</b> "
            f"{exit_wording} {msg['pair']} (#{msg['trade_id']})\n"
            f"{self._add_analyzed_candle(msg['pair'])}"
            f"{_kv(profit_label, f'{format_pct(msg["profit_ratio"])}{profit_extra}')}\n"
            f"{cp_extra}"
            f"{enter_tag}"
            f"{_kv(self._t('tg.label.exit_reason', default='Exit Reason'), msg['exit_reason'])}\n"
            f"{_kv(self._t('tg.label.direction', default='Direction'), direction_text)}\n"
            f"{_kv(self._t('tg.label.amount', default='Amount'), round_value(msg['amount'], 8))}\n"
            f"{_kv(open_rate_lbl, open_rate_val)}\n"
        )
        if msg["type"] == RPCMessageType.EXIT and msg["current_rate"]:
            current_rate = fmt_coin2(msg["current_rate"], msg["quote_currency"])
            message += (
                f"{_kv(self._t('tg.label.current_rate', default='Current Rate'), current_rate)}\n"
            )
            if msg["order_rate"]:
                exit_rate = fmt_coin2(msg["order_rate"], msg["quote_currency"])
                message += f"{_kv(self._t('tg.label.exit_rate', default='Exit Rate'), exit_rate)}"
        elif msg["type"] == RPCMessageType.EXIT_FILL:
            exit_rate = fmt_coin2(msg["close_rate"], msg["quote_currency"])
            message += f"{_kv(self._t('tg.label.exit_rate', default='Exit Rate'), exit_rate)}"

        if is_sub_trade:
            stake_amount_fiat = self.__format_profit_fiat(msg, "stake_amount")

            rem = fmt_coin(msg["stake_amount"], msg["quote_currency"])
            rem_label = self._t("tg.label.remaining", default="Remaining")
            message += f"\n{_kv(rem_label, f'{rem}{stake_amount_fiat}')}"
        else:
            dur_val = self._t(
                "tg.label.duration_min",
                default="{duration} ({minutes:.1f} min)",
                duration=duration,
                minutes=duration_min,
            )
            if self._is_zh:
                dur_val = f"{duration} ({dur_val})"
            message += f"\n{_kv(self._t('tg.label.duration', default='Duration'), dur_val)}"
        return message

    def __format_profit_fiat(
        self, msg: RPCExitMsg, key: Literal["stake_amount", "profit_amount", "cumulative_profit"]
    ) -> str:
        """
        Format Fiat currency to append to regular profit output
        :param msg: exit message
        :param key: key in msg holding the stake-currency amount to convert
        """
        profit_fiat_extra = ""
        if self._rpc._fiat_converter and (fiat_currency := msg.get("fiat_currency")):
            profit_fiat = self._rpc._fiat_converter.convert_amount(
                msg[key], msg["stake_currency"], fiat_currency
            )
            profit_fiat_extra = f" / {profit_fiat:.3f} {fiat_currency}"
        return profit_fiat_extra

    def _format_liquidation_warning_msg(self, msg: RPCLiquidationWarningMsg) -> str:
        quote_currency = msg["quote_currency"]
        direction = self._translate_direction(msg["direction"])
        if msg.get("leverage") and msg.get("leverage", 1.0) != 1.0:
            direction += f" ({msg['leverage']:.3g}x)"

        exchange_label = self._exchange_from_msg(msg)
        if self._is_zh:
            return self._format_liquidation_warning_zh(msg, exchange_label, direction)

        if msg["margin_mode"] == "cross":
            single = msg["positions_at_risk"] == 1
            headline = (
                f"\N{WARNING SIGN} <b>{exchange_label}:</b> "
                f"{msg['positions_at_risk']} of {msg['open_positions']} positions "
                f"{'is' if single else 'are'} approaching "
                f"{'its' if single else 'their'} liquidation stop\n"
                f"{_kv('Closest', msg['pair'])} (#{msg['trade_id']})\n"
            )
            advice = (
                "In cross margin all positions share the same collateral. Adding margin moves "
                "the liquidation stop away from all of them - without it freqtrade will exit "
                "each position as it reaches its own stop."
            )
        else:
            headline = (
                f"\N{WARNING SIGN} <b>{exchange_label}:</b> "
                f"<code>{msg['pair']}</code> (#{msg['trade_id']}) is approaching its liquidation "
                "stop\n"
            )
            advice = (
                "In isolated margin this position's collateral is fixed - adding funds to "
                "your account will not move its liquidation stop. Reduce or close the "
                "position, or add margin to it directly on the exchange - freqtrade picks "
                "the changed liquidation price up on the next order fill for this trade."
            )

        return (
            headline + f"{_kv('Direction', direction)}\n"
            f"{_kv('Current Rate', fmt_coin2(msg['current_rate'], quote_currency))}\n"
            f"{_kv('Liquidation Stop', fmt_coin2(msg['liquidation_price'], quote_currency))}\n"
            f"{_kv('Remaining', f'{msg["remaining_ratio"]:.2%}')} of the price move the "
            "margin covers\n\n"
            "This is freqtrade's own liquidation, placed ahead of the exchange's liquidation "
            "price by <code>liquidation_buffer</code> - it is not an exchange liquidation. "
            f"{advice}"
        )

    def _format_liquidation_warning_zh(
        self, msg: RPCLiquidationWarningMsg, exchange_label: str, direction: str
    ) -> str:
        quote_currency = msg["quote_currency"]
        if msg["margin_mode"] == "cross":
            closest_kv = _kv(self._t("tg.liq.closest"), msg["pair"])
            headline = self._t(
                "tg.liq.cross_headline",
                exchange=exchange_label,
                positions_at_risk=msg["positions_at_risk"],
                open_positions=msg["open_positions"],
                closest_kv=closest_kv,
                trade_id=msg["trade_id"],
            )
            advice = self._t("tg.liq.cross_advice")
        else:
            headline = self._t(
                "tg.liq.isolated_headline",
                exchange=exchange_label,
                pair=msg["pair"],
                trade_id=msg["trade_id"],
            )
            advice = self._t("tg.liq.isolated_advice")

        cur_rate_str = fmt_coin2(msg["current_rate"], quote_currency)
        liq_stop_str = fmt_coin2(msg["liquidation_price"], quote_currency)
        return (
            headline
            + f"{_kv(self._t('tg.label.direction'), direction)}\n"
            + f"{_kv(self._t('tg.label.current_rate'), cur_rate_str)}\n"
            + f"{_kv(self._t('tg.liq.stop'), liq_stop_str)}\n"
            + f"{_kv(self._t('tg.label.remaining'), f'{msg["remaining_ratio"]:.2%}')} "
            + self._t("tg.liq.remaining_text", advice=advice)
        )

    @staticmethod
    def _compose_passthrough_text(msg: RPCSendMsg) -> str | None:
        msg_type = msg["type"]
        if msg_type == RPCMessageType.STARTUP:
            return f"{msg['status']}"
        if msg_type == RPCMessageType.STRATEGY_MSG:
            return f"{msg['msg']}"
        if msg_type == RPCMessageType.WICK_OPPORTUNITY:
            return f"{msg.get('msg') or msg.get('summary') or ''}"
        return None

    def compose_message(self, msg: RPCSendMsg) -> str | None:
        if msg["type"] == RPCMessageType.ENTRY or msg["type"] == RPCMessageType.ENTRY_FILL:
            message = self._format_entry_msg(msg)

        elif msg["type"] == RPCMessageType.EXIT or msg["type"] == RPCMessageType.EXIT_FILL:
            message = self._format_exit_msg(msg)

        elif (
            msg["type"] == RPCMessageType.ENTRY_CANCEL or msg["type"] == RPCMessageType.EXIT_CANCEL
        ):
            message = self._format_cancel_msg(msg)

        elif msg["type"] == RPCMessageType.PROTECTION_TRIGGER:
            message = self._t(
                "tg.protection.pair",
                default=(
                    "<b>Protection</b> triggered due to {reason}. "
                    "<code>{pair}</code> will be locked until <code>{lock_end_time}</code>."
                ),
                reason=escape(str(msg["reason"])),
                pair=msg["pair"],
                lock_end_time=msg["lock_end_time"],
            )

        elif msg["type"] == RPCMessageType.PROTECTION_TRIGGER_GLOBAL:
            message = self._t(
                "tg.protection.global",
                default=(
                    "<b>Protection</b> triggered due to {reason}. "
                    "<b>All pairs</b> will be locked until <code>{lock_end_time}</code>."
                ),
                reason=escape(str(msg["reason"])),
                lock_end_time=msg["lock_end_time"],
            )

        elif msg["type"] == RPCMessageType.LIQUIDATION_WARNING:
            message = self._format_liquidation_warning_msg(msg)

        elif msg["type"] == RPCMessageType.STATUS:
            message = self._t("tg.sys.status", default="*Status:* `{status}`", status=msg["status"])

        elif msg["type"] == RPCMessageType.WARNING:
            message = self._t(
                "tg.sys.warning",
                default="\N{WARNING SIGN} *Warning:* `{status}`",
                status=msg["status"],
            )
        elif msg["type"] == RPCMessageType.EXCEPTION:
            # Errors will contain exceptions, which are wrapped in triple ticks.
            message = self._t(
                "tg.sys.error",
                default="\N{WARNING SIGN} *ERROR:* \n {status}",
                status=msg["status"],
            )

        elif (passthrough := self._compose_passthrough_text(msg)) is not None:
            message = passthrough
        else:
            logger.debug("Unknown message type: %s", msg["type"])
            return None
        return strip_emojis(message) if self._disable_emoji else message

    def _format_cancel_msg(self, msg: Any) -> str:
        is_enter = msg["type"] == RPCMessageType.ENTRY_CANCEL
        if not self._is_zh:
            message_side = "enter" if is_enter else "exit"
            return (
                f"\N{WARNING SIGN} <b>{self._exchange_from_msg(msg)}:</b> "
                f"Cancelling {'partial ' if msg.get('sub_trade') else ''}"
                f"{message_side} Order for {msg['pair']} "
                f"(#{msg['trade_id']}). Reason: {escape(str(msg['reason']))}."
            )
        side = self._t("tg.cancel.enter" if is_enter else "tg.cancel.exit")
        partial = self._t("tg.cancel.partial") if msg.get("sub_trade") else ""
        return self._t(
            "tg.cancel.msg",
            exchange=self._exchange_from_msg(msg),
            pair=msg["pair"],
            trade_id=msg["trade_id"],
            partial=partial,
            side=side,
            reason=escape(str(msg["reason"])),
        )

    def _message_loudness(self, msg: RPCSendMsg) -> str:
        """
        Determine the loudness of the message - on, off or silent
        :param msg: message to be sent
        """
        default_noti = "on"

        msg_type = msg["type"]
        noti = ""
        if msg["type"] == RPCMessageType.EXIT or msg["type"] == RPCMessageType.EXIT_FILL:
            sell_noti = (
                self._config["telegram"].get("notification_settings", {}).get(str(msg_type), {})
            )

            # For backward compatibility sell still can be string
            if isinstance(sell_noti, str):
                noti = sell_noti
            else:
                default_noti = sell_noti.get("*", default_noti)
                noti = sell_noti.get(str(msg["exit_reason"]), default_noti)
        else:
            noti = (
                self._config["telegram"]
                .get("notification_settings", {})
                .get(str(msg_type), default_noti)
            )

        return noti

    @staticmethod
    def _event_icon(msg_type: RPCMessageType, data: dict[str, Any], *, strip: bool) -> str:
        if strip:
            return ""
        if msg_type in (
            RPCMessageType.WARNING,
            RPCMessageType.EXCEPTION,
            RPCMessageType.PROTECTION_TRIGGER,
            RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
            RPCMessageType.LIQUIDATION_WARNING,
            RPCMessageType.WICK_OPPORTUNITY,
        ):
            return "\N{WARNING SIGN}\uFE0F "
        if msg_type in (RPCMessageType.ENTRY, RPCMessageType.ENTRY_FILL):
            return "\N{LARGE GREEN CIRCLE} "
        if msg_type in (RPCMessageType.EXIT, RPCMessageType.EXIT_FILL):
            pr = data.get("profit_ratio")
            return (
                "\N{WHITE HEAVY CHECK MARK} "
                if (pr is not None and float(pr) > 0)
                else "\N{LARGE RED CIRCLE} "
            )
        return ""

    @staticmethod
    def _extract_event_rows(data: dict[str, Any]) -> list[tuple[str, Any]]:
        rows: list[tuple[str, Any]] = []
        for key, label in (
            ("trade_id", "持仓编号"),
            ("pair", "交易对"),
            ("direction", "方向"),
            ("leverage", "杠杆"),
            ("order_rate", "委托价格"),
            ("open_rate", "开仓均价"),
            ("close_rate", "平仓均价"),
            ("current_rate", "当前价格"),
            ("liquidation_price", "强平参考价"),
            ("amount", "数量"),
            ("stake_amount", "保证金"),
            ("profit_amount", "实现盈亏"),
            ("profit_ratio", "收益率"),
            ("enter_tag", "入场标签"),
            ("exit_reason", "平仓原因"),
            ("reason", "触发原因"),
            ("lock_end_time", "解锁时间"),
            ("activity_label", "插针定性"),
            ("execution_label", "执行策略"),
            ("gate_label", "风控门控"),
            ("summary", "摘要"),
            ("status", "状态说明"),
        ):
            val = data.get(key)
            if val is None or val == "":
                continue
            if key == "profit_ratio":
                rows.append((label, f"{float(val):.2%}"))
            elif key == "leverage":
                rows.append((label, f"{float(val):.1f}x"))
            elif key in ("direction", "enter_tag", "exit_reason", "status"):
                rows.append((label, translate_trading_term(val)))
            else:
                rows.append((label, val))
        return rows

    def _format_pentagon_standard_event(self, msg: RPCSendMsg) -> str | None:
        """Render standard RPC events in clean Chinese HTML with bilingual trading terms."""
        msg_type = msg["type"]
        title_map: dict[RPCMessageType, str] = {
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
            RPCMessageType.PROTECTION_TRIGGER: "交易对保护熔断触发",
            RPCMessageType.PROTECTION_TRIGGER_GLOBAL: "全局保护熔断触发",
            RPCMessageType.LIQUIDATION_WARNING: "强平风险紧急预警",
            RPCMessageType.WICK_OPPORTUNITY: "接针机会预警",
        }
        title_zh = title_map.get(msg_type)
        if title_zh is None:
            return None

        data: dict[str, Any] = dict(msg)
        pair = str(data.get("pair") or "")
        strip = self._disable_emoji
        is_alert = msg_type in (
            RPCMessageType.WARNING,
            RPCMessageType.EXCEPTION,
            RPCMessageType.PROTECTION_TRIGGER,
            RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
            RPCMessageType.LIQUIDATION_WARNING,
            RPCMessageType.WICK_OPPORTUNITY,
        )
        env_mode = resolve_notification_env_mode(self._config)
        icon = self._event_icon(msg_type, data, strip=strip)
        title = f"{icon}{title_zh} · {pair}" if pair else f"{icon}{title_zh}"
        title = prefix_notification_env_tag(title, env_mode)
        cat_label = f"{env_mode.value} · 风控告警" if is_alert else f"{env_mode.value}通知"
        rows = self._extract_event_rows(data)

        bluf_parts = [f"事件: {title_zh}"]
        if pair:
            bluf_parts.append(f"交易对: {pair}")
        if data.get("profit_ratio") is not None:
            bluf_parts.append(f"收益率: {float(data['profit_ratio']):.2%}")
        if data.get("exit_reason"):
            bluf_parts.append(f"平仓原因: {translate_trading_term(data['exit_reason'])}")
        elif data.get("reason"):
            bluf_parts.append(f"原因: {data['reason']}")
        elif data.get("status"):
            bluf_parts.append(translate_trading_term(str(data["status"]).splitlines()[0][:200]))

        if msg_type == RPCMessageType.WICK_OPPORTUNITY and data.get("execution_policy") == (
            "observe_only"
        ):
            action = "仅观察模式 (未下单), 请前往 Web UI 实时接针页查看详情。"
        else:
            action = resolve_alert_action_text(env_mode) if is_alert else ""
        return render_telegram_pentagon_event(
            title=title,
            bluf=" | ".join(bluf_parts),
            fields=rows,
            action=action,
            category_label=cat_label,
            disable_emoji=strip,
        )

    @staticmethod
    def _is_structured_strategy_msg(message: str) -> bool:
        """Detect structured operational reports that must be sent as escaped HTML, not Markdown."""
        return (
            "[决策简报" in message
            or "[实盘通报]" in message
            or "[DECISION BRIEF" in message
            or "[STATUS BRIEF]" in message
            or "止损与后退策略" in message
            or "\n时间: " in message
            or "执行回报" in message
            or "执行失败" in message
            or "驳回确认" in message
        )

    def _format_pentagon_strategy_msg(self, raw_text: str) -> str | None:
        """Render non-approval STRATEGY_MSG safely as escaped HTML (never raw Markdown)."""
        text = strip_emojis(raw_text) if self._disable_emoji else raw_text
        text = text.strip()
        if not text:
            return None
        env_mode = resolve_notification_env_mode(self._config)
        lines = text.splitlines()
        if len(lines) >= 2 and self._is_structured_strategy_msg(text):
            head_text = prefix_notification_env_tag(lines[0][:180], env_mode)
            head = f"<b>{escape(head_text)}</b>"
            rest = lines[1:]
            html_parts = [head]
            if rest and rest[0].startswith("时间:"):
                html_parts.append(f"<code>{escape(rest[0][:120])}</code>")
                rest = rest[1:]
            body = "\n".join(rest).strip()
            if body:
                html_parts.append("")
                max_body = max(
                    200, min(MAX_MESSAGE_LENGTH - 96, 4000) - len("\n".join(html_parts)) - 8
                )
                clamped = body if len(body) <= max_body else body[: max_body - 1] + "…"
                html_parts.append(escape(clamped))
            rendered = "\n".join(html_parts)
            return strip_emojis(rendered) if self._disable_emoji else rendered
        return render_telegram_pentagon_event(
            title=prefix_notification_env_tag("策略通报", env_mode),
            bluf=text,
            fields=[],
            category_label=f"{env_mode.value}策略消息",
            disable_emoji=self._disable_emoji,
        )

    def send_msg(self, msg: RPCSendMsg) -> None:
        """
        Send a message to telegram channel
        :param msg: message to be sent
        """
        noti = self._message_loudness(msg)

        if noti == "off":
            logger.info(f"Notification '{msg['type']}' not sent.")
            # Notification disabled
            return

        approval_sig = msg.get("approval_signal") if isinstance(msg, dict) else None
        if isinstance(approval_sig, dict) and approval_sig.get("id"):
            env_mode = resolve_notification_env_mode(self._config)
            mode_lbl = f"{env_mode.value}审批"
            html_brief, button_rows = render_telegram_brief(
                approval_sig,
                mode_label=mode_lbl,
                env_mode=env_mode,
                disable_emoji=self._disable_emoji,
            )
            keyboard = [
                [InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in row]
                for row in button_rows
            ]
            asyncio.run_coroutine_threadsafe(
                self._send_msg(
                    html_brief,
                    parse_mode=ParseMode.HTML,
                    disable_notification=(noti == "silent"),
                    keyboard=keyboard,
                ),
                self._loop,
            )
            return

        if self._is_pentagon_style:
            if msg["type"] == RPCMessageType.STRATEGY_MSG:
                pentagon_html = self._format_pentagon_strategy_msg(str(msg.get("msg") or ""))
            else:
                pentagon_html = self._format_pentagon_standard_event(deepcopy(msg))
            if pentagon_html:
                asyncio.run_coroutine_threadsafe(
                    self._send_msg(
                        pentagon_html,
                        parse_mode=ParseMode.HTML,
                        disable_notification=(noti == "silent"),
                    ),
                    self._loop,
                )
                return

        message = self.compose_message(deepcopy(msg))
        if message:
            if msg["type"] == RPCMessageType.WICK_OPPORTUNITY or (
                msg["type"] == RPCMessageType.STRATEGY_MSG
                and self._is_structured_strategy_msg(message)
            ):
                out_msg = strip_emojis(message) if self._disable_emoji else message
                asyncio.run_coroutine_threadsafe(
                    self._send_msg(
                        escape(out_msg),
                        parse_mode=ParseMode.HTML,
                        disable_notification=(noti == "silent"),
                    ),
                    self._loop,
                )
                return

            # These carry text composed outside of this module, which still uses (legacy) markdown.
            parse_mode = (
                ParseMode.MARKDOWN
                if msg["type"]
                in (
                    RPCMessageType.STATUS,
                    RPCMessageType.WARNING,
                    RPCMessageType.EXCEPTION,
                    RPCMessageType.STARTUP,
                    RPCMessageType.STRATEGY_MSG,
                )
                else ParseMode.HTML
            )
            asyncio.run_coroutine_threadsafe(
                self._send_msg(
                    message, parse_mode=parse_mode, disable_notification=(noti == "silent")
                ),
                self._loop,
            )

    def _get_exit_emoji(self, msg: RPCExitMsg) -> str:
        """
        Get emoji for exit-messages
        :param msg: exit message
        """
        if self._disable_emoji:
            return ""

        if float(msg["profit_ratio"]) >= 0.05:
            return "\N{ROCKET}"
        elif float(msg["profit_ratio"]) >= 0.0:
            return "\N{EIGHT SPOKED ASTERISK}"
        elif msg["exit_reason"] == "stop_loss":
            return "\N{WARNING SIGN}"
        else:
            return "\N{CROSS MARK}"

    def _prepare_order_details(self, filled_orders: list, quote_currency: str, is_open: bool):
        """
        Prepare details of trade with entry adjustment enabled
        :param filled_orders: list of order dicts of the trade
        :param quote_currency: quote currency of the pair
        :param is_open: whether the trade is still open
        """
        lines_detail: list[str] = []
        if len(filled_orders) > 0:
            first_avg = filled_orders[0]["safe_price"]
        order_nr = 0
        for order in filled_orders:
            lines: list[str] = []
            if order["is_open"] is True:
                continue
            order_nr += 1
            wording = (
                self._t("tg.order.entry", default="Entry")
                if order["ft_is_entry"]
                else self._t("tg.order.exit", default="Exit")
            )

            cur_entry_amount = order["filled"] or order["amount"]
            cur_entry_average = order["safe_price"]
            lines.append("  ")
            lines.append(f"<b>{wording} #{order_nr}:</b>")
            amt_label = self._t("tg.label.amount", default="Amount")
            if order_nr == 1:
                lines.append(
                    f"<b>{amt_label}:</b> {round_value(cur_entry_amount, 8)} "
                    f"({fmt_coin(order['cost'], quote_currency)})"
                )
                avg_label = self._t("tg.order.avg_price", default="Average Price")
                lines.append(f"<b>{avg_label}:</b> {round_value(cur_entry_average, 8)}")
            else:
                # TODO: This calculation ignores fees.
                price_to_1st_entry = (cur_entry_average - first_avg) / first_avg
                if is_open:
                    lines.append(f"({dt_humanize_delta(order['order_filled_date'])})")
                lines.append(
                    f"<b>{amt_label}:</b> {round_value(cur_entry_amount, 8)} "
                    f"({fmt_coin(order['cost'], quote_currency)})"
                )
                avg_side = self._t(
                    "tg.order.avg_side_price",
                    default="Average {wording} Price",
                    wording=wording,
                )
                from_first = self._t(
                    "tg.order.from_first",
                    default="{pct} from 1st entry rate",
                    pct=format_pct(price_to_1st_entry),
                )
                lines.append(
                    f"<b>{avg_side}:</b> {round_value(cur_entry_average, 8)} ({from_first})"
                )
                filled_label = self._t("tg.order.filled", default="Order Filled")
                lines.append(f"<b>{filled_label}:</b> {order['order_filled_date']}")

            lines_detail.append("\n".join(lines))

        return lines_detail

    @authorized_only
    async def _order(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /order.
        Returns the orders of the trade
        :param update: message update
        """

        trade_ids = []
        if context.args and len(context.args) > 0:
            trade_ids = [int(i) for i in context.args if i.isnumeric()]

        results = self._rpc._rpc_trade_status(trade_ids=trade_ids)
        for r in results:
            order_title = self._t(
                "tg.order.title",
                default="<b>Order List for Trade #</b><code>{trade_id}</code>",
                trade_id=r["trade_id"],
            )
            lines = [order_title]

            lines_detail = self._prepare_order_details(
                r["orders"], r["quote_currency"], r["is_open"]
            )
            lines.extend(lines_detail if lines_detail else "")
            await self.__send_order_msg(lines, r)

    async def __send_order_msg(self, lines: list[str], r: dict[str, Any]) -> None:
        """
        Send order message, split into multiple messages if necessary.
        :param lines: message lines
        :param r: trade dict
        """
        msg = ""

        for line in lines:
            if line:
                if (len(msg) + len(line) + 1) < MAX_MESSAGE_LENGTH:
                    msg += line + "\n"
                else:
                    await self._send_msg(msg)
                    cont_title = self._t(
                        "tg.order.title_cont",
                        default=(
                            "<b>Order List for Trade #</b><code>{trade_id}</code> - continued\n"
                        ),
                        trade_id=r["trade_id"],
                    )
                    msg = cont_title + line + "\n"

        await self._send_msg(msg)

    @authorized_only
    async def _status(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /status.
        Returns the current trade status
        :param update: message update
        """

        if context.args and "table" in context.args:
            await self._status_table(update, context)
            return
        else:
            await self._status_msg(update, context)

    async def _status_msg(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for `/status` and `/status <id>`.
        :param update: message update
        """
        # Check if there's at least one numerical ID provided.
        # If so, try to get only these trades.
        trade_ids = []
        if context.args and len(context.args) > 0:
            trade_ids = [int(i) for i in context.args if i.isnumeric()]

        results = self._rpc._rpc_trade_status(trade_ids=trade_ids)
        position_adjust = self._config.get("position_adjustment_enable", False)
        max_entries = self._config.get("max_entry_position_adjustment", -1)
        for r in results:
            r["open_date_hum"] = dt_humanize_delta(r["open_date"])

            r["stake_amount_r"] = fmt_coin(r["stake_amount"], r["quote_currency"])
            r["max_stake_amount_r"] = fmt_coin(
                r["max_stake_amount"] or r["stake_amount"], r["quote_currency"]
            )
            r["profit_abs_r"] = fmt_coin(r["profit_abs"], r["quote_currency"])
            r["realized_profit_r"] = fmt_coin(r["realized_profit"], r["quote_currency"])
            r["total_profit_abs_r"] = fmt_coin(r["total_profit_abs"], r["quote_currency"])
            since_text = self._t(
                "tg.status.since",
                default="since {delta}",
                delta=r["open_date_hum"],
            )
            dir_word = self._translate_direction("Short" if r.get("is_short") else "Long")
            invested_lbl = self._t("tg.status.total_invested", default="Total invested")
            enter_tag_lbl = self._t("tg.label.enter_tag", default="Enter Tag")
            exit_reason_lbl = self._t("tg.label.exit_reason", default="Exit Reason")
            lines = [
                _kv(self._t("tg.status.trade_id", default="Trade ID"), r["trade_id"])
                + (f" <code>({since_text})</code>" if r["is_open"] else ""),
                _kv(self._t("tg.status.current_pair", default="Current Pair"), r["pair"]),
                (
                    f"<b>{self._t('tg.label.direction', default='Direction')}:</b> "
                    f"<code>{dir_word}</code>"
                    + (f" <code> ({r['leverage']}x)</code>" if r.get("leverage") else "")
                ),
                _kv(
                    self._t("tg.label.amount", default="Amount"),
                    f"{r['amount']} ({r['stake_amount_r']})",
                ),
                f"{_kv(invested_lbl, r['max_stake_amount_r'])}" if position_adjust else "",
                f"{_kv(enter_tag_lbl, r['enter_tag'])}" if r["enter_tag"] else "",
                f"{_kv(exit_reason_lbl, r['exit_reason'])}" if r.get("exit_reason") else "",
            ]

            if position_adjust:
                max_buy_str = f"/{max_entries + 1}" if (max_entries > 0) else ""
                lines.extend(
                    [
                        _kv(
                            self._t("tg.status.num_entries", default="Number of Entries"),
                            f"{r['nr_of_successful_entries']}{max_buy_str}",
                        ),
                        _kv(
                            self._t("tg.status.num_exits", default="Number of Exits"),
                            r["nr_of_successful_exits"],
                        ),
                    ]
                )

            profit_heading = (
                self._t("tg.status.unrealized_profit", default="Unrealized Profit")
                if r["is_open"]
                else self._t("tg.status.close_profit", default="Close Profit")
            )
            profit_prefix_sep = ":</b> " if self._is_zh or r["is_open"] else ": </b>"
            open_rate_lbl = self._t("tg.label.open_rate", default="Open Rate")
            close_rate_lbl = self._t("tg.label.close_rate", default="Close Rate")
            cur_rate_lbl = self._t("tg.label.current_rate", default="Current Rate")
            lines.extend(
                [
                    _kv(open_rate_lbl, round_value(r["open_rate"], 8)),
                    (
                        _kv(close_rate_lbl, round_value(r["close_rate"], 8))
                        if r["close_rate"]
                        else ""
                    ),
                    _kv(self._t("tg.label.open_date", default="Open Date"), r["open_date"]),
                    f"{_kv(self._t('tg.label.close_date', default='Close Date'), r['close_date'])}"
                    if r["close_date"]
                    else "",
                    (
                        f" \n{_kv(cur_rate_lbl, round_value(r['current_rate'], 8))}"
                        if r["is_open"]
                        else ""
                    ),
                    f"<b>{profit_heading}{profit_prefix_sep}"
                    + f"<code>{format_pct(r['profit_ratio'])}</code> "
                    f"<code>({r['profit_abs_r']})</code>",
                ]
            )

            if r["is_open"]:
                if (
                    r.get("realized_profit") is not None
                    and r.get("realized_profit_ratio") is not None
                ):
                    lines.append(
                        _kv(
                            self._t("tg.status.realized_profit", default="Realized Profit"),
                            f"{format_pct(r['realized_profit_ratio'])} ({r['realized_profit_r']})",
                        )
                    )
                if r.get("total_profit_ratio") is not None:
                    lines.append(
                        _kv(
                            self._t("tg.status.total_profit", default="Total Profit"),
                            f"{format_pct(r['total_profit_ratio'])} ({r['total_profit_abs_r']})",
                        )
                    )

                # Append empty line to improve readability
                lines.append(" ")
                # Adding liquidation only if it is not None
                if liquidation := r.get("liquidation_price"):
                    lines.append(
                        _kv(
                            self._t("tg.status.liquidation", default="Liquidation"),
                            round_value(liquidation, 8),
                        )
                    )

                if (
                    r["stop_loss_abs"] != r["initial_stop_loss_abs"]
                    and r["initial_stop_loss_ratio"] is not None
                ):
                    # Adding initial stoploss only if it is different from stoploss
                    init_sl_lbl = self._t("tg.status.initial_stoploss", default="Initial Stoploss")
                    lines.append(
                        f"<b>{init_sl_lbl}:</b> "
                        f"<code>{round_value(r['initial_stop_loss_abs'], 8)}</code> "
                        f"<code>({format_pct(r['initial_stop_loss_ratio'])})</code>"
                    )

                # Adding stoploss and stoploss percentage only if it is not None
                sl_lbl = self._t("tg.status.stoploss", default="Stoploss")
                lines.append(
                    f"{_kv(sl_lbl, round_value(r['stop_loss_abs'], 8))} "
                    + (
                        f"<code>({format_pct(r['stop_loss_ratio'])})</code>"
                        if r["stop_loss_ratio"]
                        else ""
                    )
                )
                lines.append(
                    f"<b>{self._t('tg.status.stoploss_dist', default='Stoploss distance')}:</b> "
                    f"<code>{round_value(r['stoploss_current_dist'], 8)}</code> "
                    f"<code>({format_pct(r['stoploss_current_dist_ratio'])})</code>"
                )
                if open_orders := r.get("open_orders"):
                    lines.append(
                        _kv(self._t("tg.status.open_order", default="Open Order"), open_orders)
                        + (
                            f"- <code>{r['exit_order_status']}</code>"
                            if r["exit_order_status"]
                            else ""
                        )
                    )

            await self.__send_status_msg(lines, r)

    async def __send_status_msg(self, lines: list[str], r: dict[str, Any]) -> None:
        """
        Send status message, split into multiple messages if necessary.
        :param lines: message lines
        :param r: trade dict
        """
        msg = ""

        for line in lines:
            if line:
                if (len(msg) + len(line) + 1) < MAX_MESSAGE_LENGTH:
                    msg += line + "\n"
                else:
                    await self._send_msg(msg)
                    cont = self._t("tg.label.continued", default="continued")
                    trade_id_label = self._t("tg.status.trade_id", default="Trade ID")
                    msg = f"{_kv(trade_id_label, r['trade_id'])} - {cont}\n" + line + "\n"

        await self._send_msg(msg)

    @authorized_only
    async def _status_table(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /status table.
        Returns the current trade status in table format
        :param update: message update
        """
        fiat_currency = self._config.get("fiat_display_currency", "")
        statlist, head, fiat_profit_sum, fiat_total_profit_sum = self._rpc._rpc_status_table(
            self._config["stake_currency"], fiat_currency
        )

        show_total = not isnan(fiat_profit_sum) and len(statlist) > 1
        show_total_realized = (
            not isnan(fiat_total_profit_sum) and len(statlist) > 1 and fiat_profit_sum
        ) != fiat_total_profit_sum
        max_trades_per_msg = 50
        """
        Calculate the number of messages of 50 trades per message
        0.99 is used to make sure that there are no extra (empty) messages
        As an example with 50 trades, there will be int(50/50 + 0.99) = 1 message
        """
        messages_count = max(int(len(statlist) / max_trades_per_msg + 0.99), 1)
        for i in range(messages_count):
            trades = statlist[i * max_trades_per_msg : (i + 1) * max_trades_per_msg]
            if show_total and i == messages_count - 1:
                # append total line
                total_lbl = self._t("tg.status_table.total", default="Total")
                trades.append([total_lbl, "", "", f"{fiat_profit_sum:.2f} {fiat_currency}"])
                if show_total_realized:
                    trades.append(
                        [
                            total_lbl,
                            self._t(
                                "tg.status_table.total_incl_realized",
                                default="(incl. realized Profits)",
                            ),
                            "",
                            f"{fiat_total_profit_sum:.2f} {fiat_currency}",
                        ]
                    )

            message = tabulate(trades, headers=head, tablefmt="simple")
            if show_total and i == messages_count - 1:
                # insert separators line between Total
                lines = message.split("\n")
                offset = 2 if show_total_realized else 1
                message = "\n".join(lines[:-offset] + [lines[1]] + lines[-offset:])
            await self._send_msg(
                f"<pre>{message}</pre>",
                parse_mode=ParseMode.HTML,
                reload_able=True,
                callback_path="update_status_table",
                query=update.callback_query,
            )

    async def _timeunit_stats(self, update: Update, context: CallbackContext, unit: str) -> None:
        """
        Common handler for /daily, /weekly and /monthly.
        Returns the profit (in stake currency) over the last n time units.
        :param update: message update
        :param unit: time unit - one of "days", "weeks" or "months"
        """

        vals = {
            "days": TimeunitMappings(
                self._t("tg.timeunit.days.header", default="Day"),
                self._t("tg.timeunit.days.message", default="Daily"),
                self._t("tg.timeunit.days.unit", default="days"),
                "update_daily",
                7,
                "%Y-%m-%d",
            ),
            "weeks": TimeunitMappings(
                self._t("tg.timeunit.weeks.header", default="Monday"),
                self._t("tg.timeunit.weeks.message", default="Weekly"),
                self._t("tg.timeunit.weeks.unit", default="weeks (starting from Monday)"),
                "update_weekly",
                8,
                "%Y-%m-%d",
            ),
            "months": TimeunitMappings(
                self._t("tg.timeunit.months.header", default="Month"),
                self._t("tg.timeunit.months.message", default="Monthly"),
                self._t("tg.timeunit.months.unit", default="months"),
                "update_monthly",
                6,
                "%Y-%m",
            ),
        }
        val = vals[unit]

        stake_cur = self._config["stake_currency"]
        fiat_disp_cur = self._config.get("fiat_display_currency", "")
        try:
            timescale = int(context.args[0]) if context.args else val.default
        except (TypeError, ValueError, IndexError):
            timescale = val.default
        stats = self._rpc._rpc_timeunit_profit(timescale, stake_cur, fiat_disp_cur, unit)
        stats_tab = tabulate(
            [
                [
                    f"{period['date']:{val.dateformat}} ({period['trade_count']})",
                    f"{fmt_coin(period['abs_profit'], stats['stake_currency'])}",
                    f"{period['fiat_value']:.2f} {stats['fiat_display_currency']}",
                    f"{format_pct(period['rel_profit'])}",
                ]
                for period in stats["data"]
            ],
            headers=[
                self._t("tg.timeunit.col_period", default="{header} (count)", header=val.header),
                f"{stake_cur}",
                f"{fiat_disp_cur}",
                self._t("tg.timeunit.col_profit_pct", default="Profit %"),
                self._t("tg.timeunit.col_trades", default="Trades"),
            ],
            tablefmt="simple",
        )
        message = self._t(
            "tg.timeunit.title",
            default="<b>{message} Profit over the last {timescale} {unit}</b>:\n<pre>{table}</pre>",
            message=val.message,
            timescale=timescale,
            unit=val.message2,
            table=stats_tab,
        )
        await self._send_msg(
            message,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path=val.callback,
            query=update.callback_query,
        )

    @authorized_only(show_typing=True)
    async def _daily(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /daily <n>
        Returns a daily profit (in stake currency) over the last n days.
        :param update: message update
        """
        await self._timeunit_stats(update, context, "days")

    @authorized_only(show_typing=True)
    async def _weekly(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /weekly <n>
        Returns a weekly profit (in stake currency) over the last n weeks.
        :param update: message update
        """
        await self._timeunit_stats(update, context, "weeks")

    @authorized_only(show_typing=True)
    async def _monthly(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /monthly <n>
        Returns a monthly profit (in stake currency) over the last n months.
        :param update: message update
        """
        await self._timeunit_stats(update, context, "months")

    def _profit_direction_labels(
        self, direction: str | None, bot_start_date: str
    ) -> tuple[str, str, str, str]:
        if not self._is_zh:
            direction_label = f" {direction}" if direction else ""
            return (
                f"No{direction_label} trades yet.\n{_kv('Bot started', bot_start_date)}",
                f"<code>No closed{direction_label} trade</code> \n",
                f"<b>ROI:</b> Closed{direction_label} trades",
                f"<b>ROI:</b> All{direction_label} trades",
            )
        dir_zh = self._t(f"tg.profit.dir_{direction}", default="") if direction else ""
        started_kv = _kv(self._t("tg.profit.bot_started"), bot_start_date)
        return (
            self._t("tg.profit.no_trades", direction=dir_zh, started_kv=started_kv),
            self._t("tg.profit.no_closed", direction=dir_zh),
            self._t("tg.profit.closed_roi", direction=dir_zh),
            self._t("tg.profit.all_roi", direction=dir_zh),
        )

    def _format_profit_message(
        self,
        stats: dict,
        stake_cur: str,
        fiat_disp_cur: str,
        timescale: int | None = None,
        direction: str | None = None,
    ) -> str:
        """
        Format profit statistics message for telegram.

        :param stats: Trade statistics dictionary
        :param stake_cur: Stake currency
        :param fiat_disp_cur: Fiat display currency
        :param timescale: Optional timescale filter
        :param direction: Optional direction filter ('long', 'short', or None for all)
        :return: Formatted markdown message
        """
        # Extract common variables
        profit_closed_coin = stats["profit_closed_coin"]
        profit_closed_ratio_mean = stats["profit_closed_ratio_mean"]
        profit_closed_percent = stats["profit_closed_percent"]
        profit_closed_fiat = stats["profit_closed_fiat"]
        profit_all_coin = stats["profit_all_coin"]
        profit_all_ratio_mean = stats["profit_all_ratio_mean"]
        profit_all_percent = stats["profit_all_percent"]
        profit_all_fiat = stats["profit_all_fiat"]
        trade_count = stats["trade_count"]
        first_trade_date = f"{stats['first_trade_humanized']} ({stats['first_trade_date']})"
        latest_trade_date = f"{stats['latest_trade_humanized']} ({stats['latest_trade_date']})"
        first_trade_label = (
            self._t("tg.profit.showing_since", default="Showing Profit since")
            if timescale
            else self._t("tg.profit.first_opened", default="First Trade opened")
        )
        avg_duration = stats["avg_duration"]
        best_pair = stats["best_pair"]
        best_pair_profit_ratio = stats["best_pair_profit_ratio"]
        best_pair_profit_abs = fmt_coin(stats["best_pair_profit_abs"], stake_cur)
        winrate = stats["winrate"]
        expectancy = stats["expectancy"]
        expectancy_ratio = stats["expectancy_ratio"]

        # Direction-specific labels
        no_trades_msg, no_closed_msg, closed_roi_label, all_roi_label = (
            self._profit_direction_labels(direction, stats["bot_start_date"])
        )

        if stats["trade_count"] == 0:
            return no_trades_msg

        # Build message
        if stats["closed_trade_count"] > 0:
            fiat_closed_trades = (
                f"∙ <code>{fmt_coin(profit_closed_fiat, fiat_disp_cur)}</code>\n"
                if fiat_disp_cur
                else ""
            )
            markdown_msg = (
                f"{closed_roi_label}\n"
                f"∙ <code>{fmt_coin(profit_closed_coin, stake_cur)} "
                f"({format_pct(profit_closed_ratio_mean)}) "
                f"({profit_closed_percent} \N{GREEK CAPITAL LETTER SIGMA}%)</code>\n"
                f"{fiat_closed_trades}"
            )
        else:
            markdown_msg = no_closed_msg

        fiat_all_trades = (
            f"∙ <code>{fmt_coin(profit_all_fiat, fiat_disp_cur)}</code>\n" if fiat_disp_cur else ""
        )
        total_cnt_lbl = self._t("tg.profit.total_count", default="Total Trade Count")
        bot_started_lbl = self._t("tg.profit.bot_started", default="Bot started")
        latest_lbl = self._t("tg.profit.latest_opened", default="Latest Trade opened")
        win_loss_lbl = self._t("tg.profit.win_loss", default="Win / Loss")
        win_loss_val = f"{stats['winning_trades']} / {stats['losing_trades']}"
        winrate_lbl = self._t("tg.profit.winrate", default="Winrate")
        exp_lbl = self._t("tg.profit.expectancy", default="Expectancy (Ratio)")
        exp_val = f"{expectancy:.2f} ({expectancy_ratio:.2f})"
        markdown_msg += (
            f"{all_roi_label}\n"
            f"∙ <code>{fmt_coin(profit_all_coin, stake_cur)} "
            f"({format_pct(profit_all_ratio_mean)}) "
            f"({profit_all_percent} \N{GREEK CAPITAL LETTER SIGMA}%)</code>\n"
            f"{fiat_all_trades}"
            f"{_kv(total_cnt_lbl, trade_count)}\n"
            f"{_kv(bot_started_lbl, stats['bot_start_date'])}\n"
            f"{_kv(first_trade_label, first_trade_date)}\n"
            f"{_kv(latest_lbl, latest_trade_date)}\n"
            f"{_kv(win_loss_lbl, win_loss_val)}\n"
            f"{_kv(winrate_lbl, format_pct(winrate))}\n"
            f"{_kv(exp_lbl, exp_val)}"
        )

        if stats["closed_trade_count"] > 0:
            best_performing = (
                f"{best_pair}: {best_pair_profit_abs} ({format_pct(best_pair_profit_ratio)})"
            )
            max_drawdown = (
                f"{format_pct(stats['max_drawdown'])} "
                f"({fmt_coin(stats['max_drawdown_abs'], stake_cur)})"
            )
            current_drawdown = (
                f"{format_pct(stats['current_drawdown'])} "
                f"({fmt_coin(stats['current_drawdown_abs'], stake_cur)})"
            )
            from_lbl = self._t("tg.profit.from", default="from")
            to_lbl = self._t("tg.profit.to", default="to")
            avg_dur_lbl = self._t("tg.profit.avg_duration", default="Avg. Duration")
            best_lbl = self._t("tg.profit.best_pair", default="Best Performing")
            vol_lbl = self._t("tg.profit.trading_volume", default="Trading volume")
            pf_lbl = self._t("tg.profit.profit_factor", default="Profit factor")
            max_dd_lbl = self._t("tg.profit.max_drawdown", default="Max Drawdown")
            cur_dd_lbl = self._t("tg.profit.current_drawdown", default="Current Drawdown")
            markdown_msg += (
                f"\n{_kv(avg_dur_lbl, avg_duration)}\n"
                f"{_kv(best_lbl, best_performing)}\n"
                f"{_kv(vol_lbl, fmt_coin(stats['trading_volume'], stake_cur))}\n"
                f"{_kv(pf_lbl, f'{stats["profit_factor"]:.2f}')}\n"
                f"{_kv(max_dd_lbl, max_drawdown)}\n"
                f"    {from_lbl} <code>{stats['max_drawdown_start']} "
                f"({fmt_coin(stats['drawdown_high'], stake_cur)})</code>\n"
                f"    {to_lbl} <code>{stats['max_drawdown_end']} "
                f"({fmt_coin(stats['drawdown_low'], stake_cur)})</code>\n"
                f"{_kv(cur_dd_lbl, current_drawdown)}\n"
                f"    {from_lbl} <code>{stats['current_drawdown_start']} "
                f"({fmt_coin(stats['current_drawdown_high'], stake_cur)})</code>\n"
            )

        return markdown_msg

    async def _profit_handler(
        self,
        update: Update,
        context: CallbackContext,
        direction: str | None = None,
    ) -> None:
        """
        Common handler for profit commands.

        :param update: Telegram update
        :param context: Callback context
        :param direction: Trade direction filter ('long', 'short', or None)
        """
        stake_cur = self._config["stake_currency"]
        fiat_disp_cur = self._config.get("fiat_display_currency", "")

        start_date = dt_from_ts(0)
        timescale = None
        try:
            if context.args:
                if not direction:
                    arg = context.args[0].lower()
                    if arg in ("short", "long"):
                        direction = arg
                        context.args.pop(0)  # Remove direction from args
                timescale = int(context.args[0]) - 1
                today_start = datetime.combine(dt_now().date(), datetime.min.time())
                start_date = today_start - timedelta(days=timescale)
        except (TypeError, ValueError, IndexError):
            pass

        # Get stats with optional direction filter
        stats_kwargs = {
            "stake_currency": stake_cur,
            "fiat_display_currency": fiat_disp_cur,
            "start_date": start_date,
        }
        if direction:
            stats_kwargs["direction"] = direction

        stats = self._rpc._rpc_trade_statistics(**stats_kwargs)
        markdown_msg = self._format_profit_message(
            stats, stake_cur, fiat_disp_cur, timescale, direction
        )

        await self._send_msg(
            markdown_msg,
            reload_able=True,
            callback_path="update_profit" if not direction else f"update_profit_{direction}",
            query=update.callback_query,
        )

    @authorized_only(show_typing=True)
    async def _profit(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /profit.
        Returns a cumulative profit statistics.
        :param update: message update
        """
        await self._profit_handler(update, context)

    @authorized_only(show_typing=True)
    async def _profit_long(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /profit_long.
        Returns cumulative profit statistics for long trades.
        :param update: message update
        """
        await self._profit_handler(update, context, direction="long")

    @authorized_only(show_typing=True)
    async def _profit_short(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /profit_short.
        Returns cumulative profit statistics for short trades.
        :param update: message update
        """
        await self._profit_handler(update, context, direction="short")

    @authorized_only(show_typing=True)
    async def _stats(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /stats
        Show stats of recent trades
        :param update: message update
        """
        stats = self._rpc._rpc_stats()

        reason_map = {
            "roi": "ROI",
            "stop_loss": "StopLoss" if self._is_zh else "Stoploss",
            "trailing_stop_loss": "追踪 StopLoss" if self._is_zh else "Trail. Stop",
            "stoploss_on_exchange": "StopLoss" if self._is_zh else "Stoploss",
            "exit_signal": "策略平仓信号" if self._is_zh else "Exit Signal",
            "force_exit": "强制平仓" if self._is_zh else "Force Exit",
            "emergency_exit": "紧急平仓" if self._is_zh else "Emergency Exit",
        }
        exit_reasons_tabulate = [
            [reason_map.get(reason, reason), sum(count.values()), count["wins"], count["losses"]]
            for reason, count in stats["exit_reasons"].items()
        ]
        exit_reasons_msg = self._t("tg.stats.no_trades", default="No trades yet.")
        stats_headers = [
            self._t("tg.stats.col_reason", default="Exit Reason"),
            self._t("tg.stats.col_exits", default="Exits"),
            self._t("tg.stats.col_wins", default="Wins"),
            self._t("tg.stats.col_losses", default="Losses"),
        ]
        for reason in chunks(exit_reasons_tabulate, 25):
            exit_reasons_msg = tabulate(reason, headers=stats_headers)
            if len(exit_reasons_tabulate) > 25:
                await self._send_msg(f"<pre>{escape(exit_reasons_msg)}</pre>")
                exit_reasons_msg = ""

        durations = stats["durations"]
        duration_msg = tabulate(
            [
                [
                    self._t("tg.stats.wins", default="Wins"),
                    (
                        str(timedelta(seconds=durations["wins"]))
                        if durations["wins"] is not None
                        else "N/A"
                    ),
                ],
                [
                    self._t("tg.stats.losses", default="Losses"),
                    (
                        str(timedelta(seconds=durations["losses"]))
                        if durations["losses"] is not None
                        else "N/A"
                    ),
                ],
            ],
            headers=["", self._t("tg.stats.avg_duration", default="Avg. Duration")],
        )
        msg = f"<pre>{escape(exit_reasons_msg)}</pre>\n<pre>{duration_msg}</pre>"

        await self._send_msg(msg)

    @authorized_only(show_typing=True)
    async def _balance(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /balance
        :param update: message update
        """
        full_result = context.args and "full" in context.args
        result = self._rpc._rpc_balance(
            self._config["stake_currency"], self._config.get("fiat_display_currency", "")
        )

        balance_dust_level = self._config["telegram"].get("balance_dust_level", 0.0)
        if not balance_dust_level:
            balance_dust_level = DUST_PER_COIN.get(self._config["stake_currency"], 1.0)

        output = ""
        if self._config["dry_run"]:
            output += self._t(
                "tg.balance.dry_warning",
                default="<b>Warning:</b> Simulated balances in Dry Mode.\n",
            )
        starting_cap = fmt_coin(result["starting_capital"], self._config["stake_currency"])
        start_cap_lbl = self._t("tg.balance.starting_cap", default="Starting capital")
        output += f"{start_cap_lbl}: <code>{starting_cap}</code>"
        starting_cap_fiat = (
            fmt_coin(result["starting_capital_fiat"], self._config["fiat_display_currency"])
            if result["starting_capital_fiat"] > 0
            else ""
        )
        output += (
            (f" <code>, {starting_cap_fiat}</code>.\n")
            if result["starting_capital_fiat"] > 0
            else ".\n"
        )

        avail_lbl = self._t("tg.balance.available", default="Available")
        bal_lbl = self._t("tg.balance.balance", default="Balance")
        pend_lbl = self._t("tg.balance.pending", default="Pending")
        owned_lbl = self._t("tg.balance.bot_owned", default="Bot Owned")
        est_lbl = self._t("tg.balance.est", default="Est.")
        total_dust_balance = 0
        total_dust_currencies = 0
        for curr in result["currencies"]:
            curr_output = ""
            if (curr["is_position"] or curr["est_stake"] > balance_dust_level) and (
                full_result or curr["is_bot_managed"]
            ):
                if curr["is_position"]:
                    curr_output = (
                        f"<b>{curr['currency']}:</b>\n"
                        f"\t<code>{curr['side']}: {round_value(curr['position'], 8)}</code>\n"
                        f"\t<code>{est_lbl} {curr['stake']}: "
                        f"{fmt_coin(curr['est_stake'], curr['stake'], False)}</code>\n"
                    )
                else:
                    est_stake = fmt_coin(
                        curr["est_stake" if full_result else "est_stake_bot"], curr["stake"], False
                    )

                    curr_output = (
                        f"<b>{curr['currency']}:</b>\n"
                        f"\t<code>{avail_lbl}: "
                        f"{fmt_coin(curr['free'], curr['currency'], False)}</code>\n"
                        f"\t<code>{bal_lbl}: "
                        f"{fmt_coin(curr['balance'], curr['currency'], False)}</code>\n"
                        f"\t<code>{pend_lbl}: "
                        f"{fmt_coin(curr['used'], curr['currency'], False)}</code>\n"
                        f"\t<code>{owned_lbl}: "
                        f"{fmt_coin(curr['bot_owned'], curr['currency'], False)}</code>\n"
                        f"\t<code>{est_lbl} {curr['stake']}: {est_stake}</code>\n"
                    )

            elif curr["est_stake"] <= balance_dust_level:
                total_dust_balance += curr["est_stake"]
                total_dust_currencies += 1

            # Handle overflowing message length
            if len(output + curr_output) >= MAX_MESSAGE_LENGTH:
                await self._send_msg(output)
                output = curr_output
            else:
                output += curr_output

        if total_dust_balance > 0:
            dust_header = (
                f"{total_dust_currencies} {self._t('tg.balance.other_currencies')}"
                if self._is_zh
                else (
                    f"{total_dust_currencies} Other "
                    f"{plural(total_dust_currencies, 'Currency', 'Currencies')}"
                )
            )
            output += (
                f"<b>{dust_header} "
                f"(&lt; {balance_dust_level} {result['stake']}):</b>\n"
                f"\t<code>{est_lbl} {result['stake']}: "
                f"{fmt_coin(total_dust_balance, result['stake'], False)}</code>\n"
            )
        tc = result["trade_count"] > 0
        stake_improve = f" <code>({result['starting_capital_ratio']:.2%})</code>" if tc else ""
        fiat_val = f" <code>({result['starting_capital_fiat_ratio']:.2%})</code>" if tc else ""
        value = fmt_coin(result["value" if full_result else "value_bot"], result["symbol"], False)
        total_stake = fmt_coin(
            result["total" if full_result else "total_bot"], result["stake"], False
        )
        fiat_estimated_value = (
            f"\t<code>{result['symbol']}: {value}</code>{fiat_val}\n" if result["symbol"] else ""
        )
        est_val_lbl = self._t("tg.balance.estimated_value", default="Estimated Value")
        managed_only = (
            self._t("tg.balance.bot_managed_only", default=" (Bot managed assets only)")
            if not full_result
            else ""
        )
        output += (
            f"\n<b>{est_val_lbl}{managed_only}</b>:\n"
            f"\t<code>{result['stake']}: {total_stake}</code>{stake_improve}\n"
            f"{fiat_estimated_value}"
        )
        await self._send_msg(
            output, reload_able=True, callback_path="update_balance", query=update.callback_query
        )

    @authorized_only
    async def _start(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /start.
        Starts the bot
        :param update: message update
        """
        msg = self._rpc._rpc_start()
        status_lbl = self._t("tg.label.status", default="Status")
        await self._send_msg(f"{status_lbl}: <code>{escape(str(msg['status']))}</code>")

    @authorized_only
    async def _stop(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /stop.
        Stops the bot
        :param update: message update
        """
        msg = self._rpc._rpc_stop()
        status_lbl = self._t("tg.label.status", default="Status")
        await self._send_msg(f"{status_lbl}: <code>{escape(str(msg['status']))}</code>")

    @authorized_only
    async def _reload_config(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /reload_config.
        Triggers a config file reload
        :param update: message update
        """
        msg = self._rpc._rpc_reload_config()
        status_lbl = self._t("tg.label.status", default="Status")
        await self._send_msg(f"{status_lbl}: <code>{escape(str(msg['status']))}</code>")

    @authorized_only
    async def _pause(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /stop_buy /stop_entry and /pause.
        Sets bot state to paused
        :param update: message update
        """
        msg = self._rpc._rpc_pause()
        status_lbl = self._t("tg.label.status", default="Status")
        await self._send_msg(f"{status_lbl}: <code>{escape(str(msg['status']))}</code>")

    @authorized_only
    async def _reload_trade_from_exchange(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /reload_trade <tradeid>.
        :param update: message update
        """
        if not context.args or len(context.args) == 0:
            raise RPCException(self._t("tg.msg.trade_id_missing", default="Trade-id not set."))
        trade_id = int(context.args[0])
        msg = self._rpc._rpc_reload_trade_from_exchange(trade_id)
        status_lbl = self._t("tg.label.status", default="Status")
        await self._send_msg(f"{status_lbl}: <code>{escape(str(msg['status']))}</code>")

    @authorized_only
    async def _force_exit(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /forceexit <id>.
        Sells the given trade at current price
        :param update: message update
        """

        if context.args:
            trade_id = context.args[0]
            await self._force_exit_action(trade_id)
        else:
            fiat_currency = self._config.get("fiat_display_currency", "")
            try:
                statlist, _, _, _ = self._rpc._rpc_status_table(
                    self._config["stake_currency"], fiat_currency
                )
            except RPCException:
                await self._send_msg(
                    msg=self._t("tg.msg.no_open_trade", default="No open trade found.")
                )
                return
            trades = []
            for trade in statlist:
                trades.append((trade[0], f"{trade[0]} {trade[1]} {trade[2]} {trade[3]}"))

            trade_buttons = [
                InlineKeyboardButton(text=trade[1], callback_data=f"force_exit__{trade[0]}")
                for trade in trades
            ]
            buttons_aligned = self._layout_inline_keyboard(trade_buttons, cols=1)

            buttons_aligned.append(
                [
                    InlineKeyboardButton(
                        text=self._t("tg.btn.cancel", default="Cancel"),
                        callback_data="force_exit__cancel",
                        style=KeyboardButtonStyle.DANGER,
                    )
                ]
            )
            await self._send_msg(
                msg=self._t("tg.msg.which_trade", default="Which trade?"),
                keyboard=buttons_aligned,
            )

    async def _force_exit_action(self, trade_id: str):
        if trade_id != "cancel":
            try:
                loop = asyncio.get_running_loop()
                # Workaround to avoid nested loops
                await loop.run_in_executor(None, safe_async_db(self._rpc._rpc_force_exit), trade_id)
            except RPCException as e:
                await self._send_msg(str(e), parse_mode=ParseMode.MARKDOWN)

    @authorized_only
    async def _force_exit_inline(self, update: Update, _: CallbackContext) -> None:
        if update.callback_query:
            query = update.callback_query
            if query.data and "__" in query.data:
                # Input data is "force_exit__<tradid|cancel>"
                trade_id = query.data.split("__")[1].split(" ")[0]
                if trade_id == "cancel":
                    await query.answer()
                    await query.edit_message_text(
                        text=self._t("tg.msg.force_exit_canceled", default="Force exit canceled.")
                    )
                    return
                trade: Trade | None = (
                    Trade.get_trades(trade_filter=Trade.id == int(trade_id)).first()
                    if trade_id.isdigit()
                    else None
                )
                await query.answer()
                if trade:
                    await query.edit_message_text(
                        text=self._t(
                            "tg.msg.force_exit_manual",
                            default="Manually exiting Trade #{trade_id}, {pair}",
                            trade_id=trade_id,
                            pair=trade.pair,
                        )
                    )
                    await self._force_exit_action(trade_id)
                else:
                    await query.edit_message_text(
                        text=self._t(
                            "tg.msg.trade_not_found",
                            default="Trade {trade_id} not found.",
                            trade_id=trade_id,
                        )
                    )

    async def _force_enter_action(self, pair, price: float | None, order_side: SignalDirection):
        if pair != "cancel":
            try:

                @safe_async_db
                def _force_enter():
                    self._rpc._rpc_force_entry(pair, price, order_side=order_side)

                loop = asyncio.get_running_loop()
                # Workaround to avoid nested loops
                await loop.run_in_executor(None, _force_enter)
            except RPCException as e:
                logger.exception("Forcebuy error!")
                await self._send_msg(str(e), ParseMode.HTML)

    @authorized_only
    async def _force_enter_inline(self, update: Update, _: CallbackContext) -> None:
        if update.callback_query:
            query = update.callback_query
            if query.data and "__" in query.data:
                # Input data is "force_enter__<pair|cancel>_<side>"
                payload = query.data.split("__")[1]
                if payload == "cancel":
                    await query.answer()
                    await query.edit_message_text(
                        text=self._t("tg.msg.force_enter_canceled", default="Force enter canceled.")
                    )
                    return
                if payload and "_||_" in payload:
                    pair, side = payload.split("_||_")
                    order_side = SignalDirection(side)
                    await query.answer()
                    await query.edit_message_text(
                        text=self._t(
                            "tg.msg.force_enter_manual",
                            default="Manually entering {order_side} for {pair}",
                            order_side=order_side,
                            pair=pair,
                        )
                    )
                    await self._force_enter_action(pair, None, order_side)

    @staticmethod
    def _layout_inline_keyboard(
        buttons: list[InlineKeyboardButton], cols=3
    ) -> list[list[InlineKeyboardButton]]:
        return [buttons[i : i + cols] for i in range(0, len(buttons), cols)]

    @authorized_only
    async def _force_enter(
        self, update: Update, context: CallbackContext, order_side: SignalDirection
    ) -> None:
        """
        Handler for /forcelong <asset> <price> and `/forceshort <asset> <price>
        Buys a pair trade at the given or current price
        :param update: message update
        :param order_side: direction of the trade (long or short)
        """
        if context.args:
            pair = context.args[0]
            price = float(context.args[1]) if len(context.args) > 1 else None
            await self._force_enter_action(pair, price, order_side)
        else:
            try:
                # Don't offer pairs for a side the bot can't enter
                self._rpc._force_entry_side_validations(order_side == SignalDirection.SHORT)
            except RPCException as e:
                await self._send_msg(str(e), ParseMode.HTML)
                return
            whitelist = self._rpc._rpc_whitelist()["whitelist"]
            pair_buttons = [
                InlineKeyboardButton(
                    text=pair, callback_data=f"force_enter__{pair}_||_{order_side}"
                )
                for pair in sorted(whitelist)
            ]
            buttons_aligned = self._layout_inline_keyboard(pair_buttons)

            buttons_aligned.append(
                [
                    InlineKeyboardButton(
                        text=self._t("tg.btn.cancel", default="Cancel"),
                        callback_data="force_enter__cancel",
                        style=KeyboardButtonStyle.DANGER,
                    )
                ]
            )
            await self._send_msg(
                msg=self._t("tg.msg.which_pair", default="Which pair?"),
                keyboard=buttons_aligned,
                query=update.callback_query,
            )

    @authorized_only(show_typing=True)
    async def _trades(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /trades <n>
        Returns last n recent trades.
        :param update: message update
        """
        stake_cur = self._config["stake_currency"]
        try:
            nrecent = int(context.args[0]) if context.args else 10
        except (TypeError, ValueError, IndexError):
            nrecent = 10
        nonspot = self._config.get("trading_mode", TradingMode.SPOT) != TradingMode.SPOT
        trades = self._rpc._rpc_trade_history(nrecent)
        trades_tab = tabulate(
            [
                [
                    dt_humanize_delta(dt_from_ts(trade["close_timestamp"])),
                    (
                        f"{trade['pair']} (#{trade['trade_id']}"
                        f"{(' ' + ('S' if trade['is_short'] else 'L')) if nonspot else ''})"
                    ),
                    f"{format_pct(trade['close_profit'])} ({trade['close_profit_abs']})",
                ]
                for trade in trades["trades"]
            ],
            headers=[
                self._t("tg.trades.col_close_date", default="Close Date"),
                self._t("tg.trades.col_pair_ls", default="Pair (ID L/S)")
                if nonspot
                else self._t("tg.trades.col_pair", default="Pair (ID)"),
                self._t(
                    "tg.trades.col_profit",
                    default="Profit ({stake_cur})",
                    stake_cur=stake_cur,
                ),
            ],
            tablefmt="simple",
        )
        title = self._t(
            "tg.trades.title",
            default="<b>{count} recent trades</b>:\n",
            count=min(trades["trades_count"], nrecent),
        )
        message = title + (f"<pre>{trades_tab}</pre>" if trades["trades_count"] > 0 else "")
        await self._send_msg(message, parse_mode=ParseMode.HTML)

    @authorized_only
    async def _delete_trade(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /delete <id>.
        Delete the given trade
        :param update: message update
        """
        if not context.args or len(context.args) == 0:
            raise RPCException(self._t("tg.msg.trade_id_missing", default="Trade-id not set."))
        trade_id = int(context.args[0])
        msg = self._rpc._rpc_delete(trade_id)
        care_msg = self._t(
            "tg.msg.delete_manual_care",
            default="Please make sure to take care of this asset on the exchange manually.",
        )
        await self._send_msg(f"{escape(str(msg['result_msg']))}\n{care_msg}")

    @authorized_only
    async def _cancel_open_order(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /cancel_open_order <id>.
        Cancel open order for tradeid
        :param update: message update
        """
        if not context.args or len(context.args) == 0:
            raise RPCException(self._t("tg.msg.trade_id_missing", default="Trade-id not set."))
        trade_id = int(context.args[0])
        self._rpc._rpc_cancel_open_order(trade_id)
        await self._send_msg(self._t("tg.msg.open_order_canceled", default="Open order canceled."))

    @authorized_only(show_typing=True)
    async def _performance(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /performance.
        Shows a performance statistic from finished trades
        :param update: message update
        """
        trades = self._rpc._rpc_performance()
        output = self._t("tg.perf.title", default="<b>Performance:</b>\n")
        for i, trade in enumerate(trades):
            stat_line = (
                f"{i + 1}.\t <code>{trade['pair']}\t"
                f"{fmt_coin(trade['profit_abs'], self._config['stake_currency'])} "
                f"({format_pct(trade['profit_ratio'])}) "
                f"({trade['count']})</code>\n"
            )

            if len(output + stat_line) >= MAX_MESSAGE_LENGTH:
                await self._send_msg(output, parse_mode=ParseMode.HTML)
                output = stat_line
            else:
                output += stat_line

        await self._send_msg(
            output,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path="update_performance",
            query=update.callback_query,
        )

    @authorized_only(show_typing=True)
    async def _enter_tag_performance(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /entries PAIR .
        Shows a performance statistic from finished trades
        :param update: message update
        """
        pair = None
        if context.args and isinstance(context.args[0], str):
            pair = context.args[0]

        trades = self._rpc._rpc_enter_tag_performance(pair)
        output = self._t("tg.perf.entries_title", default="<b>Entry Tag Performance:</b>\n")
        for i, trade in enumerate(trades):
            stat_line = (
                f"{i + 1}.\t <code>{escape(str(trade['enter_tag']))}\t"
                f"{fmt_coin(trade['profit_abs'], self._config['stake_currency'])} "
                f"({format_pct(trade['profit_ratio'])}) "
                f"({trade['count']})</code>\n"
            )

            if len(output + stat_line) >= MAX_MESSAGE_LENGTH:
                await self._send_msg(output, parse_mode=ParseMode.HTML)
                output = stat_line
            else:
                output += stat_line

        await self._send_msg(
            output,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path="update_enter_tag_performance",
            query=update.callback_query,
        )

    @authorized_only(show_typing=True)
    async def _exit_reason_performance(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /exits.
        Shows a performance statistic from finished trades
        :param update: message update
        """
        pair = None
        if context.args and isinstance(context.args[0], str):
            pair = context.args[0]

        trades = self._rpc._rpc_exit_reason_performance(pair)
        output = self._t("tg.perf.exits_title", default="<b>Exit Reason Performance:</b>\n")
        for i, trade in enumerate(trades):
            stat_line = (
                f"{i + 1}.\t <code>{escape(str(trade['exit_reason']))}\t"
                f"{fmt_coin(trade['profit_abs'], self._config['stake_currency'])} "
                f"({format_pct(trade['profit_ratio'])}) "
                f"({trade['count']})</code>\n"
            )

            if len(output + stat_line) >= MAX_MESSAGE_LENGTH:
                await self._send_msg(output, parse_mode=ParseMode.HTML)
                output = stat_line
            else:
                output += stat_line

        await self._send_msg(
            output,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path="update_exit_reason_performance",
            query=update.callback_query,
        )

    @authorized_only(show_typing=True)
    async def _mix_tag_performance(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /mix_tags.
        Shows a performance statistic from finished trades
        :param update: message update
        """
        pair = None
        if context.args and isinstance(context.args[0], str):
            pair = context.args[0]

        trades = self._rpc._rpc_mix_tag_performance(pair)
        output = self._t("tg.perf.mix_title", default="<b>Mix Tag Performance:</b>\n")
        for i, trade in enumerate(trades):
            stat_line = (
                f"{i + 1}.\t <code>{escape(str(trade['mix_tag']))}\t"
                f"{fmt_coin(trade['profit_abs'], self._config['stake_currency'])} "
                f"({format_pct(trade['profit_ratio'])}) "
                f"({trade['count']})</code>\n"
            )

            if len(output + stat_line) >= MAX_MESSAGE_LENGTH:
                await self._send_msg(output, parse_mode=ParseMode.HTML)
                output = stat_line
            else:
                output += stat_line

        await self._send_msg(
            output,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path="update_mix_tag_performance",
            query=update.callback_query,
        )

    @authorized_only
    async def _count(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /count.
        Returns the number of trades running
        :param update: message update
        """
        counts = self._rpc._rpc_count()
        count_headers = self._t("tg.count.headers", default="current|max|total stake").split("|")
        message = tabulate(
            {k: [v] for k, v in counts.items()},
            headers=count_headers,
            tablefmt="simple",
        )
        message = f"<pre>{message}</pre>"
        logger.debug(message)
        await self._send_msg(
            message,
            parse_mode=ParseMode.HTML,
            reload_able=True,
            callback_path="update_count",
            query=update.callback_query,
        )

    @authorized_only
    async def _locks(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /locks.
        Returns the currently active locks
        :param update: message update
        """
        rpc_locks = self._rpc._rpc_locks()
        if not rpc_locks["locks"]:
            await self._send_msg(
                self._t("tg.locks.none", default="No active locks."), parse_mode=ParseMode.HTML
            )

        lock_headers = [
            self._t("tg.locks.col_id", default="ID"),
            self._t("tg.locks.col_pair", default="Pair"),
            self._t("tg.locks.col_until", default="Until"),
            self._t("tg.locks.col_reason", default="Reason"),
        ]
        for locks in chunks(rpc_locks["locks"], 25):
            message = tabulate(
                [
                    [lock["id"], lock["pair"], lock["lock_end_time"], lock["reason"]]
                    for lock in locks
                ],
                headers=lock_headers,
                tablefmt="simple",
            )
            message = f"<pre>{escape(message)}</pre>"
            logger.debug(message)
            await self._send_msg(message, parse_mode=ParseMode.HTML)

    @authorized_only
    async def _delete_locks(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /delete_locks.
        Deletes the given lock (by id or pair) and shows the remaining locks
        :param update: message update
        """
        arg = context.args[0] if context.args and len(context.args) > 0 else None
        lockid = None
        pair = None
        if arg:
            try:
                lockid = int(arg)
            except ValueError:
                pair = arg

        self._rpc._rpc_delete_lock(lockid=lockid, pair=pair)
        await self._locks(update, context)

    @authorized_only
    async def _whitelist(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /whitelist
        Shows the currently active whitelist
        :param update: message update
        """
        whitelist = self._rpc._rpc_whitelist()

        if context.args:
            if "sorted" in context.args:
                whitelist["whitelist"] = sorted(whitelist["whitelist"])
            if "baseonly" in context.args:
                whitelist["whitelist"] = [pair.split("/")[0] for pair in whitelist["whitelist"]]

        message = self._t(
            "tg.whitelist.msg",
            default="Using whitelist <code>{method}</code> with {length} pairs\n",
            method=escape(str(whitelist["method"])),
            length=whitelist["length"],
        )
        message += f"<code>{', '.join(whitelist['whitelist'])}</code>"

        logger.debug(message)
        await self._send_msg(message)

    @authorized_only
    async def _blacklist(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /blacklist
        Shows the currently active blacklist
        :param update: message update
        """
        await self.send_blacklist_msg(self._rpc._rpc_blacklist(context.args))

    async def send_blacklist_msg(self, blacklist: dict):
        errmsgs = []
        for error in blacklist["errors"].values():
            errmsgs.append(
                self._t(
                    "tg.blacklist.error",
                    default="Error: {msg}",
                    msg=escape(str(error["error_msg"])),
                )
            )
        if errmsgs:
            await self._send_msg("\n".join(errmsgs))

        message = self._t(
            "tg.blacklist.msg",
            default="Blacklist contains {length} pairs\n",
            length=blacklist["length"],
        )
        message += f"<code>{', '.join(blacklist['blacklist'])}</code>"

        logger.debug(message)
        await self._send_msg(message)

    @authorized_only
    async def _blacklist_delete(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /bl_delete
        Deletes pair(s) from current blacklist
        :param update: message update
        """
        await self.send_blacklist_msg(self._rpc._rpc_blacklist_delete(context.args or []))

    @authorized_only
    async def _logs(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /logs
        Shows the latest logs
        :param update: message update
        """
        try:
            limit = int(context.args[0]) if context.args else 10
        except (TypeError, ValueError, IndexError):
            limit = 10
        logs = RPC._rpc_get_logs(limit)["logs"]
        msgs = ""
        for logrec in logs:
            msg = (
                f"<b>{escape(logrec[0])}</b> {escape(logrec[2])}: {escape(logrec[3])} - "
                f"<code>{escape(logrec[4])}</code>"
            )
            if len(msgs + msg) + 10 >= MAX_MESSAGE_LENGTH:
                # Send message immediately if it would become too long
                await self._send_msg(msgs)
                msgs = msg + "\n"
            else:
                # Append message to messages to send
                msgs += msg + "\n"

        if msgs:
            await self._send_msg(msgs)

    @authorized_only
    async def _help(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /help.
        Show commands of the bot
        :param update: message update
        """
        force_enter_enabled = bool(self._config.get("force_entry_enable", False))
        can_short = (
            self._rpc._freqtrade.trading_mode != TradingMode.SPOT
            and self._rpc._freqtrade.strategy.can_short
        )
        if self._is_zh:
            force_enter_text = ""
            if force_enter_enabled:
                force_enter_text = self._t("tg.help.forcelong")
                if can_short:
                    force_enter_text += self._t("tg.help.forceshort")
            await self._send_msg(self._t("tg.help.body", force_enter_text=force_enter_text))
            return

        force_enter_text = (
            "<b>/forcelong &lt;pair&gt; [&lt;rate&gt;]:</b> <code>Instantly buys the given pair. "
            "Optionally takes a rate at which to buy "
            "(only applies to limit orders).</code> \n"
        )
        if can_short:
            force_enter_text += (
                "<b>/forceshort &lt;pair&gt; [&lt;rate&gt;]:</b> <code>Instantly shorts the given "
                "pair. "
                "Optionally takes a rate at which to sell "
                "(only applies to limit orders).</code> \n"
            )
        message = (
            "<i>Bot Control</i>\n"
            "------------\n"
            "<b>/start:</b> <code>Starts the trader</code>\n"
            "<b>/pause:</b> <code>Pause the new entries for trader, but handles open trades "
            "gracefully</code>\n"
            "<b>/stop:</b> <code>Stops the trader</code>\n"
            "<b>/stopentry:</b> <code>Stops entering, but handles open trades gracefully</code> \n"
            "<b>/forceexit &lt;trade_id&gt;|all:</b> <code>Instantly exits the given trade or all "
            "trades, "
            "regardless of profit</code>\n"
            "<b>/fx &lt;trade_id&gt;|all:</b> <code>Alias to /forceexit</code>\n"
            f"{force_enter_text if force_enter_enabled else ''}"
            "<b>/delete &lt;trade_id&gt;:</b> <code>Instantly delete the given trade in the "
            "database</code>\n"
            "<b>/reload_trade &lt;trade_id&gt;:</b> <code>Reload trade from exchange "
            "Orders</code>\n"
            "<b>/cancel_open_order &lt;trade_id&gt;:</b> <code>Cancels open orders for trade. "
            "Only valid when the trade has open orders.</code>\n"
            "<b>/coo &lt;trade_id&gt;|all:</b> <code>Alias to /cancel_open_order</code>\n"
            "<b>/whitelist [sorted] [baseonly]:</b> <code>Show current whitelist. Optionally in "
            "order and/or only displaying the base currency of each pairing.</code>\n"
            "<b>/blacklist [pair]:</b> <code>Show current blacklist, or adds one or more pairs "
            "to the blacklist.</code> \n"
            "<b>/blacklist_delete [pairs]| /bl_delete [pairs]:</b> "
            "<code>Delete pair / pattern from blacklist. Will reset on reload_conf.</code> \n"
            "<b>/reload_config:</b> <code>Reload configuration file</code> \n"
            "<b>/unlock &lt;pair|id&gt;:</b> <code>Unlock this Pair (or this lock id if it's "
            "numeric)</code>\n"
            "<i>Current state</i>\n"
            "------------\n"
            "<b>/show_config:</b> <code>Show running configuration</code> \n"
            "<b>/locks:</b> <code>Show currently locked pairs</code>\n"
            "<b>/balance:</b> <code>Show bot managed balance per currency</code>\n"
            "<b>/balance full:</b> <code>Show account balance per currency</code>\n"
            "<b>/logs [limit]:</b> <code>Show latest logs - defaults to 10</code> \n"
            "<b>/count:</b> <code>Show number of active trades compared to allowed number of "
            "trades</code>\n"
            "<b>/health</b> <code>Show latest process timestamp - defaults to 1970-01-01 "
            "00:00:00</code> \n"
            "<b>/marketdir [long | short | even | none]:</b> <code>Updates the user managed "
            "variable "
            "that represents the current market direction. If no direction is provided </code>"
            "<code>the currently set market direction will be output.</code> \n"
            "<b>/list_custom_data &lt;trade_id&gt; &lt;key&gt;:</b> <code>List custom_data for "
            "Trade ID &amp; Key combo.</code>\n"
            "<code>If no Key is supplied it will list all key-value pairs found for that Trade "
            "ID.</code>\n"
            "<i>Statistics</i>\n"
            "------------\n"
            "<b>/status &lt;trade_id&gt;|[table]:</b> <code>Lists all open trades</code>\n"
            "         <b>&lt;trade_id&gt; :</b> <code>Lists one or more specific trades.</code>\n"
            "                        <code>Separate multiple &lt;trade_id&gt; with a blank "
            "space.</code>\n"
            "         <b>table :</b> <code>will display trades in a table</code>\n"
            "                <code>pending buy orders are marked with an asterisk (*)</code>\n"
            "                <code>pending sell orders are marked with a double asterisk "
            "(**)</code>\n"
            "<b>/entries &lt;pair|none&gt;:</b> <code>Shows the enter_tag performance</code>\n"
            "<b>/exits &lt;pair|none&gt;:</b> <code>Shows the exit reason performance</code>\n"
            "<b>/mix_tags &lt;pair|none&gt;:</b> <code>Shows combined entry tag + exit reason "
            "performance</code>\n"
            "<b>/trades [limit]:</b> <code>Lists last closed trades (limited to 10 by "
            "default)</code>\n"
            "<b>/profit [&lt;n&gt;]:</b> <code>Lists cumulative profit from all finished trades, "
            "over the last n days</code>\n"
            "<b>/profit_long [&lt;n&gt;]:</b> <code>Lists cumulative profit from all finished long "
            "trades, "
            "over the last n days</code>\n"
            "<b>/profit_short [&lt;n&gt;]:</b> <code>Lists cumulative profit from all finished "
            "short trades, "
            "over the last n days</code>\n"
            "<b>/performance:</b> <code>Show performance of each finished trade grouped by "
            "pair</code>\n"
            "<b>/daily &lt;n&gt;:</b> <code>Shows profit or loss per day, over the last n "
            "days</code>\n"
            "<b>/weekly &lt;n&gt;:</b> <code>Shows statistics per week, over the last n "
            "weeks</code>\n"
            "<b>/monthly &lt;n&gt;:</b> <code>Shows statistics per month, over the last n "
            "months</code>\n"
            "<b>/stats:</b> <code>Shows Wins / losses by Sell reason as well as "
            "Avg. holding durations for buys and sells.</code>\n"
            "<b>/help:</b> <code>This help message</code>\n"
            "<b>/version:</b> <code>Show version</code>\n"
            "<i>LLM</i>\n"
            "------------\n"
            "<b>/llm_status:</b> <code>Show LLM runtime status, circuit breaker and cache</code>\n"
            "<b>/llm_health:</b> <code>Probe active LLM Provider without ordering</code>\n"
            "<b>/llm_reload:</b> <code>Hot-reload active Prompt and Provider state</code>\n"
        )

        await self._send_msg(message)

    @authorized_only
    async def _health(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /health
        Shows the last process timestamp
        :param update: message update
        """
        health = self._rpc.health()
        last_lbl = self._t("tg.health.last_process", default="Last process")
        start_lbl = self._t("tg.health.bot_start", default="Initial bot start")
        restart_lbl = self._t("tg.health.bot_startup", default="Last bot restart")
        message = f"{last_lbl}: <code>{health['last_process_loc']}</code>\n"
        message += f"{start_lbl}: <code>{health['bot_start_loc']}</code>\n"
        message += f"{restart_lbl}: <code>{health['bot_startup_loc']}</code>"
        await self._send_msg(message)

    @authorized_only
    async def _version(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /version.
        Show version information
        :param update: message update
        """
        strategy_version = self._rpc._freqtrade.strategy.version()
        version_string = f"{_kv(self._t('tg.version.version', default='Version'), __version__)}"
        if strategy_version is not None:
            strat_lbl = self._t("tg.version.strategy_version", default="Strategy version")
            strat_sep = ":" if self._is_zh else ": "
            version_string += (
                f"\n<b>{strat_lbl}{strat_sep}</b> <code>{escape(str(strategy_version))}</code>"
            )

        await self._send_msg(version_string)

    @authorized_only
    async def _show_config(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /show_config.
        Show config information
        :param update: message update
        """
        val = RPC._rpc_show_config(
            self._config,
            self._rpc._freqtrade.state,
            can_short=self._rpc._freqtrade.strategy.can_short,
        )

        if val["trailing_stop"]:
            init_sl_lbl = self._t("tg.config.initial_stoploss", default="Initial Stoploss")
            trail_pos_lbl = self._t("tg.config.trailing_positive", default="Trailing stop positive")
            trail_off_lbl = self._t("tg.config.trailing_offset", default="Trailing stop offset")
            trail_only_lbl = self._t(
                "tg.config.trailing_only_offset", default="Only trail above offset"
            )
            sl_info = (
                f"{_kv(init_sl_lbl, val['stoploss'])}\n"
                f"{_kv(trail_pos_lbl, val['trailing_stop_positive'])}\n"
                f"{_kv(trail_off_lbl, val['trailing_stop_positive_offset'])}\n"
                f"{_kv(trail_only_lbl, val['trailing_only_offset_is_reached'])}\n"
            )

        else:
            sl_info = f"{_kv(self._t('tg.config.stoploss', default='Stoploss'), val['stoploss'])}\n"

        pa_lbl = self._t("tg.config.pa", default="Position adjustment")
        if val["position_adjustment_enable"]:
            max_pa_lbl = self._t("tg.config.max_pa", default="Max enter position adjustment")
            pa_info = (
                f"<b>{pa_lbl}:</b> {self._t('tg.config.on', default='On')}\n"
                f"{_kv(max_pa_lbl, val['max_entry_position_adjustment'])}\n"
            )
        else:
            pa_info = f"<b>{pa_lbl}:</b> {self._t('tg.config.off', default='Off')}\n"

        mode_val = (
            self._t("tg.label.dry_tag", default="Dry-run")
            if val["dry_run"]
            else self._t("tg.config.live", default="Live")
        )
        demo_tag = (
            f" ({self._t('tg.label.demo_tag', default='Demo')})" if val["demo_trading"] else ""
        )
        market_lbl = self._t("tg.config.market", default="Market")
        market_sep = ":" if self._is_zh else ": "
        exch_lbl = self._t("tg.config.exchange", default="Exchange")
        stake_lbl = self._t("tg.config.stake_per_trade", default="Stake per trade")
        stake_val = f"{val['stake_amount']} {val['stake_currency']}"
        max_open_lbl = self._t("tg.config.max_open_trades", default="Max open Trades")
        min_roi_lbl = self._t("tg.config.min_roi", default="Minimum ROI")
        entry_strat_lbl = self._t("tg.config.entry_pricing", default="Entry strategy")
        exit_strat_lbl = self._t("tg.config.exit_pricing", default="Exit strategy")
        entry_json = escape(json.dumps(val["entry_pricing"]))
        exit_json = escape(json.dumps(val["exit_pricing"]))
        await self._send_msg(
            f"{_kv(self._t('tg.config.mode', default='Mode'), mode_val)}\n"
            f"{_kv(exch_lbl, val['exchange'] + demo_tag)}\n"
            f"<b>{market_lbl}{market_sep}</b> <code>{val['trading_mode']}</code>\n"
            f"{_kv(stake_lbl, stake_val)}\n"
            f"{_kv(max_open_lbl, val['max_open_trades'])}\n"
            f"{_kv(min_roi_lbl, val['minimal_roi'])}\n"
            f"<b>{entry_strat_lbl}:</b> <pre>{entry_json}</pre>\n"
            f"<b>{exit_strat_lbl}:</b> <pre>{exit_json}</pre>\n"
            f"{sl_info}"
            f"{pa_info}"
            f"{_kv(self._t('tg.config.timeframe', default='Timeframe'), val['timeframe'])}\n"
            f"{_kv(self._t('tg.config.strategy', default='Strategy'), val['strategy'])}\n"
            f"{_kv(self._t('tg.config.state', default='Current state'), val['state'])}"
        )

    @authorized_only
    async def _list_custom_data(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /list_custom_data <id> <key>.
        List custom_data for specified trade (and key if supplied).
        :param update: message update
        """
        try:
            if not context.args or len(context.args) == 0:
                raise RPCException(self._t("tg.msg.trade_id_missing", default="Trade-id not set."))
            trade_id = int(context.args[0])
            key = None if len(context.args) < 2 else str(context.args[1])

            results = self._rpc._rpc_list_custom_data(trade_id, key)
            messages = []
            if len(results) > 0:
                trade_custom_data = results[0]["custom_data"]
                found_suffix = "ies: " if len(trade_custom_data) > 1 else "y: "
                found_hdr = (
                    self._t(
                        "tg.custom_data.found_many"
                        if len(trade_custom_data) > 1
                        else "tg.custom_data.found_one"
                    )
                    if self._is_zh
                    else f"Found custom-data entr{found_suffix}"
                )
                messages.append(found_hdr)
                for custom_data in trade_custom_data:
                    lines = [
                        _kv(self._t("tg.custom_data.key", default="Key"), custom_data["key"]),
                        _kv(self._t("tg.custom_data.type", default="Type"), custom_data["type"]),
                        _kv(self._t("tg.custom_data.value", default="Value"), custom_data["value"]),
                        _kv(
                            self._t("tg.custom_data.created", default="Create Date"),
                            format_date(custom_data["created_at"]),
                        ),
                        _kv(
                            self._t("tg.custom_data.updated", default="Update Date"),
                            format_date(custom_data["updated_at"]),
                        ),
                    ]
                    # Filter empty lines using list-comprehension
                    messages.append("\n".join([line for line in lines if line]))
                for msg in messages:
                    if len(msg) > MAX_MESSAGE_LENGTH:
                        msg = self._t(
                            "tg.custom_data.dropped",
                            default=(
                                "Message dropped because length exceeds "
                                "maximum allowed characters: {limit}"
                            ),
                            limit=MAX_MESSAGE_LENGTH,
                        )
                        logger.warning(msg)
                    await self._send_msg(msg)
            else:
                message = self._t(
                    "tg.custom_data.not_found",
                    default=(
                        "Didn't find any custom-data entries for Trade ID: <code>{trade_id}</code>"
                    ),
                    trade_id=trade_id,
                )
                if key is not None:
                    message += self._t(
                        "tg.custom_data.with_key",
                        default=" and Key: <code>{data_key}</code>.",
                        data_key=escape(key),
                    )
                await self._send_msg(message)

        except RPCException as e:
            await self._send_msg(str(e), parse_mode=ParseMode.MARKDOWN)

    async def _update_msg(
        self,
        query: CallbackQuery,
        msg: str,
        callback_path: str = "",
        reload_able: bool = False,
        parse_mode: str = ParseMode.HTML,
    ) -> None:
        if reload_able:
            reply_markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            self._t("tg.btn.refresh", default="Refresh"),
                            callback_data=callback_path,
                        )
                    ],
                ]
            )
        else:
            reply_markup = InlineKeyboardMarkup([[]])
        updated_lbl = self._t("tg.label.updated", default="Updated")
        msg += f"\n{updated_lbl}: {dt_now().ctime()}"
        if self._disable_emoji:
            msg = strip_emojis(msg)
        if not query.message:
            return

        try:
            await query.edit_message_text(
                text=msg, parse_mode=parse_mode, reply_markup=reply_markup
            )
        except BadRequest as e:
            if "not modified" in e.message.lower():
                pass
            else:
                logger.warning("TelegramError: %s", e.message)
        except TelegramError as telegram_err:
            logger.warning("TelegramError: %s! Giving up on that message.", telegram_err.message)

    def _build_reply_markup(
        self,
        *,
        reload_able: bool,
        callback_path: str,
        keyboard: list[list[InlineKeyboardButton]] | None,
    ) -> InlineKeyboardMarkup | ReplyKeyboardMarkup:
        if reload_able and self._config["telegram"].get("reload", True):
            refresh_label = self._t("tg.btn.refresh", default="Refresh")
            if self._disable_emoji:
                refresh_label = strip_emojis(refresh_label)
            return InlineKeyboardMarkup(
                [[InlineKeyboardButton(refresh_label, callback_data=callback_path)]]
            )
        if keyboard is not None:
            if self._disable_emoji:
                keyboard = [
                    [
                        InlineKeyboardButton(
                            strip_emojis(btn.text),
                            callback_data=btn.callback_data,
                        )
                        for btn in row
                    ]
                    for row in keyboard
                ]
            return InlineKeyboardMarkup(keyboard)
        return ReplyKeyboardMarkup(self._keyboard, resize_keyboard=True)

    async def _send_msg(
        self,
        msg: str,
        parse_mode: str = ParseMode.HTML,
        disable_notification: bool = False,
        keyboard: list[list[InlineKeyboardButton]] | None = None,
        callback_path: str = "",
        reload_able: bool = False,
        query: CallbackQuery | None = None,
    ) -> None:
        """
        Send given message (HTML by default)
        :param msg: message
        :param parse_mode: telegram parse mode
        :param disable_notification: send the message silently
        :param keyboard: inline keyboard to attach - defaults to the reply keyboard
        :param callback_path: callback data for the "Refresh" button
        :param reload_able: attach a "Refresh" button (if reload is enabled in the config)
        :param query: callback query - if set, the existing message is updated instead
        """
        if self._disable_emoji:
            msg = strip_emojis(msg)
        if query:
            await self._update_msg(
                query=query,
                msg=msg,
                parse_mode=parse_mode,
                callback_path=callback_path,
                reload_able=reload_able,
            )
            return
        reply_markup = self._build_reply_markup(
            reload_able=reload_able,
            callback_path=callback_path,
            keyboard=keyboard,
        )
        network_retried = False
        flood_retries = 0
        while True:
            try:
                await self._app.bot.send_message(
                    self._config["telegram"]["chat_id"],
                    text=msg,
                    parse_mode=parse_mode,
                    reply_markup=reply_markup,
                    disable_notification=disable_notification,
                    message_thread_id=self._config["telegram"].get("topic_id"),
                )
                return
            except RetryAfter as retry_err:
                if flood_retries >= 3:
                    logger.warning(
                        f"TelegramError: {retry_err.message}! Giving up on that message."
                    )
                    return
                flood_retries += 1
                delay = self._retry_after_seconds(retry_err)
                logger.warning(
                    f"Telegram flood control exceeded, retrying in {delay} seconds "
                    f"(attempt {flood_retries}/3)."
                )
                await asyncio.sleep(delay)
            except NetworkError as network_err:
                # Sometimes the telegram server resets the current connection,
                # if this is the case we send the message again.
                if network_retried:
                    logger.warning(
                        f"TelegramError: {network_err.message}! Giving up on that message."
                    )
                    return
                network_retried = True
                logger.warning(
                    f"Telegram NetworkError: {network_err.message}! Trying one more time."
                )
            except TelegramError as telegram_err:
                logger.warning(f"TelegramError: {telegram_err.message}! Giving up on that message.")
                return

    @staticmethod
    def _retry_after_seconds(retry_err: RetryAfter) -> float:
        """
        Seconds to wait before retrying, as requested by telegram.
        PTB returns int or timedelta (depending on PTB_TIMEDELTA / PTB version).
        :param retry_err: RetryAfter exception raised by telegram
        """
        retry_after = retry_err.retry_after
        if isinstance(retry_after, timedelta):
            return retry_after.total_seconds()
        return float(retry_after)

    @authorized_only
    async def _changemarketdir(self, update: Update, context: CallbackContext) -> None:
        """
        Handler for /marketdir.
        Updates the bot's market_direction
        :param update: message update
        """
        if context.args and len(context.args) == 1:
            new_market_dir_arg = context.args[0]
            old_market_dir = self._rpc._get_market_direction()
            new_market_dir = None
            if new_market_dir_arg == "long":
                new_market_dir = MarketDirection.LONG
            elif new_market_dir_arg == "short":
                new_market_dir = MarketDirection.SHORT
            elif new_market_dir_arg == "even":
                new_market_dir = MarketDirection.EVEN
            elif new_market_dir_arg == "none":
                new_market_dir = MarketDirection.NONE

            if new_market_dir is not None:
                self._rpc._update_market_direction(new_market_dir)
                await self._send_msg(
                    self._t(
                        "tg.marketdir.updated",
                        default=(
                            "Successfully updated market direction "
                            "from <b>{old}</b> to <b>{new}</b>."
                        ),
                        old=old_market_dir,
                        new=new_market_dir,
                    )
                )
            else:
                raise RPCException(
                    self._t(
                        "tg.marketdir.invalid",
                        default=(
                            "Invalid market direction provided. \n"
                            "Valid market directions: *long, short, even, none*"
                        ),
                    )
                )
        elif context.args is not None and len(context.args) == 0:
            old_market_dir = self._rpc._get_market_direction()
            await self._send_msg(
                self._t(
                    "tg.marketdir.current",
                    default="Currently set market direction: <b>{current}</b>",
                    current=old_market_dir,
                )
            )
        else:
            raise RPCException(
                self._t(
                    "tg.marketdir.usage",
                    default=(
                        "Invalid usage of command /marketdir. \n"
                        "Usage: */marketdir [short | long | even | none]*"
                    ),
                )
            )

    async def _call_llm_rpc(self, method_name: str, *, run_in_executor: bool = False) -> Any:
        fn = getattr(self._rpc, method_name, None)
        if not callable(fn):
            return None
        try:
            if inspect.iscoroutinefunction(fn):
                return await fn()
            if run_in_executor:
                loop = asyncio.get_running_loop()
                res = await loop.run_in_executor(None, fn)
            else:
                res = fn()
            if inspect.isawaitable(res):
                return await res
            return res
        except RPCException:
            return None

    @staticmethod
    def _format_prompt_version(version: Any) -> str:
        if version is None or str(version).strip() == "":
            return "?"
        ver = str(version).strip()
        return ver if ver.startswith("v") else f"v{ver}"

    def _format_llm_status_msg(self, status: dict[str, Any]) -> str:
        runtime_str = (
            self._t("tg.llm.runtime_attached", default="attached")
            if status.get("runtime_attached")
            else self._t("tg.llm.runtime_detached", default="detached")
        )
        provider = status.get("active_provider") or {}
        prompt = status.get("active_prompt") or {}
        provider_name = (
            f"{provider.get('name', '-')} ({provider.get('model', '-')})"
            if isinstance(provider, dict) and provider
            else "-"
        )
        prompt_ver = self._format_prompt_version(prompt.get("version"))
        prompt_desc = (
            f"{prompt.get('profile', '-')} {prompt_ver} [{str(prompt.get('prompt_hash', ''))[:8]}]"
            if isinstance(prompt, dict) and prompt
            else "-"
        )
        p50 = status.get("latency_p50_ms")
        p95 = status.get("latency_p95_ms")
        latency_str = f"{p50:.1f}ms / {p95:.1f}ms" if p50 is not None and p95 is not None else "N/A"
        req_total = status.get("total_requests_1h", 0)
        err_rate = float(status.get("error_rate_1h", 0.0) or 0.0)
        lines = [
            self._t("tg.llm.status_title", default="<b>LLM Runtime Status</b>"),
            _kv(self._t("tg.llm.status_runtime", default="Runtime"), runtime_str),
            _kv(
                self._t("tg.llm.circuit", default="Circuit Breaker"),
                status.get("circuit_state", "unknown"),
            ),
            _kv(
                self._t("tg.llm.consecutive_failures", default="Consecutive Failures"),
                status.get("consecutive_failures", 0),
            ),
            _kv(self._t("tg.llm.provider", default="Provider"), provider_name),
            _kv(self._t("tg.llm.prompt", default="Prompt"), prompt_desc),
            _kv(self._t("tg.llm.latency", default="Latency P50 / P95"), latency_str),
            _kv(
                self._t("tg.llm.requests_1h", default="Requests 1h / Error Rate"),
                f"{req_total} / {err_rate:.1%}",
            ),
        ]
        pair_freshness = status.get("pair_freshness") or []
        if pair_freshness:
            lines.append(f"\n<b>{self._t('tg.llm.pair_cache', default='Pair Cache')}:</b>")
            for item in pair_freshness[:15]:
                pair = escape(str(item.get("pair", "?")))
                action = escape(str(item.get("action", "-")))
                conf = item.get("confidence")
                age = item.get("age_secs")
                err = item.get("error_class")
                conf_s = f"{float(conf):.2f}" if conf is not None else "-"
                age_s = f"{float(age):.0f}s" if age is not None else "-"
                err_s = f" [{escape(str(err))}]" if err and str(err).upper() != "NONE" else ""
                lines.append(f"• <code>{pair}</code>: {action} ({conf_s}, {age_s}){err_s}")
        else:
            lines.append(
                f"<i>{self._t('tg.llm.no_pair_cache', default='No cached pair decisions yet.')}</i>"
            )
        return "\n".join(lines)

    def _format_llm_health_msg(self, res: dict[str, Any]) -> str:
        ok = bool(res.get("ok"))
        result_txt = (
            self._t("tg.llm.health_ok", default="OK")
            if ok
            else self._t("tg.llm.health_fail", default="FAILED")
        )
        latency = res.get("latency_ms")
        latency_str = f"{float(latency):.1f} ms" if latency is not None else "N/A"
        json_txt = (
            self._t("tg.llm.yes", default="Yes")
            if res.get("json_supported")
            else self._t("tg.llm.no", default="No")
        )
        lines = [
            self._t("tg.llm.health_title", default="<b>LLM Provider Health</b>"),
            _kv(self._t("tg.label.status", default="Status"), result_txt),
            _kv(self._t("tg.llm.model", default="Model"), res.get("model") or "-"),
            _kv("HTTP", res.get("http_status") if res.get("http_status") is not None else "-"),
            _kv(self._t("tg.llm.latency", default="Latency"), latency_str),
            _kv(self._t("tg.llm.health_json", default="JSON Supported"), json_txt),
        ]
        if res.get("error_class") and not ok:
            lines.append(_kv("Error Class", res["error_class"]))
        if res.get("message"):
            lines.append(f"<code>{escape(str(res['message']))}</code>")
        return "\n".join(lines)

    @authorized_only
    async def _llm_status(self, update: Update, context: CallbackContext) -> None:
        """Handler for /llm_status. Show LLM runtime status, circuit breaker and pair cache."""
        res = await self._call_llm_rpc("_rpc_llm_status")
        if not isinstance(res, dict) or not res.get("enabled", False):
            await self._send_msg(
                self._t(
                    "tg.llm.not_enabled",
                    default="<b>LLM module is not enabled.</b>",
                )
            )
            return
        await self._send_msg(self._format_llm_status_msg(res))

    @authorized_only(show_typing=True)
    async def _llm_health(self, update: Update, context: CallbackContext) -> None:
        """Handler for /llm_health. Probe active LLM Provider without placing orders."""
        res = await self._call_llm_rpc("_rpc_llm_health", run_in_executor=True)
        if not isinstance(res, dict) or res.get("enabled") is False:
            await self._send_msg(
                self._t(
                    "tg.llm.not_enabled",
                    default="<b>LLM module is not enabled.</b>",
                )
            )
            return
        await self._send_msg(self._format_llm_health_msg(res))

    def _format_llm_reload_msg(self, res: dict[str, Any]) -> str:
        lines = [self._t("tg.llm.reload_title", default="<b>LLM Hot-Reload Complete</b>")]
        provider = res.get("active_provider")
        if isinstance(provider, dict):
            prov_str = f"{provider.get('name', '-')} ({provider.get('model', '-')})"
            lines.append(_kv(self._t("tg.llm.provider", default="Provider"), prov_str))
        elif provider:
            model = res.get("active_model")
            prov_str = f"{provider} ({model})" if model else str(provider)
            lines.append(_kv(self._t("tg.llm.provider", default="Provider"), prov_str))

        prompt = res.get("active_prompt")
        if isinstance(prompt, dict):
            prompt_ver = self._format_prompt_version(prompt.get("version"))
            prompt_str = f"{prompt.get('profile', '-')} {prompt_ver}"
            lines.append(_kv(self._t("tg.llm.prompt", default="Prompt"), prompt_str))
        elif prompt:
            prompt_hash = res.get("prompt_hash")
            hash_suffix = f" [{str(prompt_hash)[:8]}]" if prompt_hash else ""
            lines.append(_kv(self._t("tg.llm.prompt", default="Prompt"), f"{prompt}{hash_suffix}"))

        detail = res.get("message")
        if detail:
            lines.append(f"<code>{escape(str(detail))}</code>")
        else:
            lines.append(
                self._t(
                    "tg.llm.reload_msg",
                    default="Reloaded active Prompt and Provider state.",
                )
            )
        return "\n".join(lines)

    @authorized_only
    async def _llm_reload(self, update: Update, context: CallbackContext) -> None:
        """Handler for /llm_reload. Hot-reload active Prompt and Provider state."""
        res = await self._call_llm_rpc("_rpc_llm_reload")
        if not isinstance(res, dict) or res.get("enabled") is False:
            await self._send_msg(
                self._t(
                    "tg.llm.not_enabled",
                    default="<b>LLM module is not enabled.</b>",
                )
            )
            return
        await self._send_msg(self._format_llm_reload_msg(res))

    @authorized_only
    async def _pending_approvals(self, update: Update, context: CallbackContext) -> None:
        """Handler for /pending. Lists pending manual approval signals with 4-tier buttons."""
        mgr = self._get_approval_manager()
        if mgr is None:
            await self._send_msg("人工审批管理器未初始化。", parse_mode=ParseMode.HTML)
            return
        pending = mgr.get_pending()
        if not pending:
            mode_txt = "已启用" if mgr.enabled else "未启用"
            await self._send_msg(
                escape(
                    f"[实盘通报] 当前无待审批交易信号。\n"
                    f"人工审批总闸: {mode_txt}"
                ),
                parse_mode=ParseMode.HTML,
            )
            return

        mode_lbl = "模拟盘审批" if self._config.get("dry_run", True) else "实盘审批"
        for sig in pending:
            html_brief, button_rows = render_telegram_brief(
                sig,
                mode_label=mode_lbl,
                disable_emoji=self._disable_emoji,
            )
            keyboard = [
                [InlineKeyboardButton(lbl, callback_data=cb) for lbl, cb in row]
                for row in button_rows
            ]
            await self._send_msg(
                html_brief,
                parse_mode=ParseMode.HTML,
                keyboard=keyboard,
            )

    @authorized_only
    async def _approve_signal(self, update: Update, context: CallbackContext) -> None:
        """Handler for /approve SIG-XXXX [100%|75%|50%|25%|all|3/4|4/3|1/2|1/4|usdt] [leverage]."""
        mgr = self._get_approval_manager()
        if mgr is None:
            await self._send_msg("人工审批管理器未初始化。", parse_mode=ParseMode.HTML)
            return
        if not context.args:
            await self._send_msg(
                escape("用法: /approve SIG-XXXX [100%|3/4|1/2|1/4|min|USDT金额] [杠杆倍数]"),
                parse_mode=ParseMode.HTML,
            )
            return

        sig_id = str(context.args[0]).strip().upper()
        position_fraction: float | None = None
        stake_amount: float | None = None
        leverage: float | None = None
        use_min_stake = False
        try:
            if len(context.args) >= 2:
                if is_min_size_token(context.args[1]):
                    use_min_stake = True
                else:
                    position_fraction, stake_amount = parse_position_size_arg(context.args[1])
            if len(context.args) >= 3:
                leverage = float(context.args[2])
        except ValueError as exc:
            await self._send_msg(escape(strip_emojis(str(exc))), parse_mode=ParseMode.HTML)
            return

        @safe_async_db
        def _exec():
            return mgr.approve_and_execute(
                sig_id,
                rpc=self._rpc,
                position_fraction=position_fraction,
                stake_amount=stake_amount,
                leverage=leverage,
                use_min_stake=use_min_stake,
                note="Telegram 指令审批",
                channel="telegram",
            )

        loop = asyncio.get_running_loop()
        ok, _, detail = await loop.run_in_executor(None, _exec)
        prefix = "[已批准]" if ok else "[未通过]"
        await self._send_msg(escape(strip_emojis(f"{prefix} {detail}")), parse_mode=ParseMode.HTML)

    @authorized_only
    async def _reject_signal(self, update: Update, context: CallbackContext) -> None:
        """Handler for /reject SIG-XXXX [note]."""
        mgr = self._get_approval_manager()
        if mgr is None:
            await self._send_msg("人工审批管理器未初始化。", parse_mode=ParseMode.HTML)
            return
        if not context.args:
            await self._send_msg(
                escape("用法: /reject SIG-XXXX [原因说明]"),
                parse_mode=ParseMode.HTML,
            )
            return

        sig_id = str(context.args[0]).strip().upper()
        note = " ".join(context.args[1:]).strip() if len(context.args) > 1 else "Telegram 指令驳回"
        ok, _, detail = mgr.reject_signal(sig_id, note=note, channel="telegram")
        prefix = "[已驳回]" if ok else "[提示]"
        await self._send_msg(escape(strip_emojis(f"{prefix} {detail}")), parse_mode=ParseMode.HTML)

    async def _safe_edit_callback_msg(self, query: CallbackQuery, text: str) -> None:
        clean_text = strip_emojis(text)
        try:
            await query.edit_message_text(text=clean_text)
        except BadRequest as err:
            if "not modified" in err.message.lower():
                return
            logger.warning("TelegramError editing callback message: %s", err.message)
            await self._send_msg(escape(clean_text), parse_mode=ParseMode.HTML)
        except TelegramError as err:
            logger.warning("TelegramError editing callback message: %s", err.message)
            await self._send_msg(escape(clean_text), parse_mode=ParseMode.HTML)

    @authorized_only
    async def _approve_signal_inline(self, update: Update, _: CallbackContext) -> None:
        """Inline callback handler for approve_sig__<ID> or approve_sig__<ID>__<PCT>."""
        if not update.callback_query:
            return
        query = update.callback_query
        if not (query.data and "__" in query.data):
            return
        parts = query.data.split("__")
        sig_id = parts[1].strip().upper()
        pct_token = parts[2].strip() if len(parts) >= 3 else None
        use_min_stake = is_min_size_token(pct_token)
        position_fraction = None if use_min_stake else parse_callback_fraction(pct_token)
        if pct_token is not None and not use_min_stake and position_fraction is None:
            await query.answer("无效的仓位档位参数。")
            await self._send_msg(
                escape(f"[参数错误] 信号 {sig_id} 收到无效档位参数: {pct_token}"),
                parse_mode=ParseMode.HTML,
            )
            return

        # Sub-100ms instant Telegram UI acknowledgement BEFORE executing exchange RPC
        await query.answer("已收到指令, 正在校验并执行...")

        mgr = self._get_approval_manager()
        if mgr is None:
            await self._safe_edit_callback_msg(query, "人工审批管理器未初始化。")
            return

        @safe_async_db
        def _exec():
            return mgr.approve_and_execute(
                sig_id,
                rpc=self._rpc,
                position_fraction=position_fraction,
                use_min_stake=use_min_stake,
                note="Telegram 按钮审批",
                channel="telegram",
            )

        loop = asyncio.get_running_loop()
        ok, sig, detail = await loop.run_in_executor(None, _exec)
        if not ok and sig is not None and sig.status in ("pending", "executing"):
            # Keep original brief + buttons intact while pending or concurrently executing
            prefix = "[执行中]" if sig.status == "executing" else "[仓位校验未通过]"
            await self._send_msg(
                escape(strip_emojis(f"{prefix} {detail}")),
                parse_mode=ParseMode.HTML,
            )
            return
        prefix = "[已批准]" if ok else "[未通过]"
        await self._safe_edit_callback_msg(query, f"{prefix} {detail}")

    @authorized_only
    async def _reject_signal_inline(self, update: Update, _: CallbackContext) -> None:
        """Inline callback handler for reject_sig__<ID>."""
        if not update.callback_query:
            return
        query = update.callback_query
        if not (query.data and "__" in query.data):
            return
        sig_id = query.data.split("__", 1)[1].strip().upper()
        await query.answer("已收到驳回指令, 正在处理...")

        mgr = self._get_approval_manager()
        if mgr is None:
            await self._safe_edit_callback_msg(query, "人工审批管理器未初始化。")
            return

        ok, sig, detail = mgr.reject_signal(sig_id, note="Telegram 按钮驳回", channel="telegram")
        if not ok and sig is not None and sig.status == "executing":
            await self._send_msg(
                escape(strip_emojis(f"[执行中] {detail}")),
                parse_mode=ParseMode.HTML,
            )
            return
        prefix = "[已驳回]" if ok else "[提示]"
        await self._safe_edit_callback_msg(query, f"{prefix} {detail}")

    async def _tg_info(self, update: Update, context: CallbackContext) -> None:
        """
        Intentionally unauthenticated Handler for /tg_info.
        Returns information about the current telegram chat - even if chat_id does not
        correspond to this chat.

        :param update: message update
        """
        if not update.message:
            return
        chat_id = update.message.chat_id
        topic_id = update.message.message_thread_id
        user_id = (
            update.effective_user.id if topic_id is not None and update.effective_user else None
        )

        config_lines = ['"enabled": true', '"token": "********"', f'"chat_id": "{chat_id}"']
        if topic_id:
            config_lines.append(f'"topic_id": "{topic_id}"')
            if user_id:
                config_lines.append(f'//"authorized_users": ["{user_id}"]')
        config_str = ",\n    ".join(config_lines)
        msg = (
            "Freqtrade Bot Info:\n"
            f'<pre><code class="language-json">{{\n    {config_str}\n}}</code></pre>'
        )
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=msg,
                parse_mode=ParseMode.HTML,
                message_thread_id=topic_id,
            )
        except TelegramError as telegram_err:
            logger.warning("TelegramError: %s! Giving up on that message.", telegram_err.message)
