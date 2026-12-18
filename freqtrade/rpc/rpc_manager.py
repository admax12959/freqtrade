"""This module contains class to manage RPC communications (Telegram, API, ...)"""

import itertools
import logging
import time
from collections import deque
from queue import Empty, PriorityQueue
from threading import RLock, Thread

from freqtrade.constants import Config
from freqtrade.enums import NO_ECHO_MESSAGES, RPCMessageType
from freqtrade.rpc import RPC, RPCHandler
from freqtrade.rpc.rpc_types import RPCSendMsg


logger = logging.getLogger(__name__)

NOTIFICATION_MODULE_NAMES: frozenset[str] = frozenset({"telegram", "discord", "webhook"})

_P0_TYPES: frozenset[RPCMessageType] = frozenset(
    {
        RPCMessageType.LIQUIDATION_WARNING,
        RPCMessageType.PROTECTION_TRIGGER,
        RPCMessageType.PROTECTION_TRIGGER_GLOBAL,
        RPCMessageType.EXCEPTION,
    }
)
_P1_TYPES: frozenset[RPCMessageType] = frozenset(
    {
        RPCMessageType.ENTRY,
        RPCMessageType.ENTRY_FILL,
        RPCMessageType.EXIT,
        RPCMessageType.EXIT_FILL,
        RPCMessageType.WARNING,
        RPCMessageType.WICK_OPPORTUNITY,
    }
)
_SENTINEL_PRIORITY = 99

_QueueItem = tuple[int, int, RPCSendMsg | None]


def _message_priority(msg: RPCSendMsg) -> int:
    """Assign delivery priority: P0=urgent approval/risk, P1=fills/warnings, P2=routine."""
    if isinstance(msg, dict) and isinstance(msg.get("approval_signal"), dict):
        return 0
    msg_type = msg.get("type") if isinstance(msg, dict) else None
    if msg_type in _P0_TYPES:
        return 0
    if msg_type in _P1_TYPES:
        return 1
    return 2


class RPCManager:
    """Class to manage RPC objects (Telegram, API, ...)"""

    def __init__(self, freqtrade) -> None:
        """Initializes all enabled rpc modules"""
        self._reload_lock = RLock()
        self._lock = RLock()
        self._seq = itertools.count()
        self.registered_modules: list[RPCHandler] = []
        self._queues: dict[str, PriorityQueue[_QueueItem]] = {}
        self._workers: dict[str, Thread] = {}
        self._rpc = RPC(freqtrade)
        config = freqtrade.config

        from freqtrade.rpc.notifications_store import apply_stored_notifications_to_config

        apply_stored_notifications_to_config(config)
        self._register_notification_modules(config)

        # Enable local rest api server for cmd line control
        if config.get("api_server", {}).get("enabled", False):
            logger.info("Enabling rpc.api_server")
            from freqtrade.rpc.api_server import ApiServer

            apiserver = ApiServer(config)
            apiserver.add_rpc_handler(self._rpc)
            self._register(apiserver)

    def _build_notification_module(self, channel: str, config: Config) -> RPCHandler | None:
        """Instantiate an enabled notification module, skipping incomplete Telegram config."""
        channel_cfg = config.get(channel, {})
        if not channel_cfg.get("enabled", False):
            return None
        if channel == "telegram":
            token = str(channel_cfg.get("token") or "").strip()
            chat_id = str(channel_cfg.get("chat_id") or "").strip()
            if not token or not chat_id:
                logger.warning(
                    "rpc.telegram is enabled but token or chat_id is missing; skipping."
                )
                return None
            logger.info("Enabling rpc.telegram ...")
            from freqtrade.rpc.telegram import Telegram

            return Telegram(self._rpc, config)
        if channel == "discord":
            logger.info("Enabling rpc.discord ...")
            from freqtrade.rpc.discord import Discord

            return Discord(self._rpc, config)
        if channel == "webhook":
            logger.info("Enabling rpc.webhook ...")
            from freqtrade.rpc.webhook import Webhook

            return Webhook(self._rpc, config)
        return None

    def _register_notification_modules(self, config: Config) -> None:
        """Register enabled notification RPC modules (telegram, discord, webhook)."""
        for channel in ("telegram", "discord", "webhook"):
            if mod := self._build_notification_module(channel, config):
                self._register(mod)

    def get_active_notification_channels(self) -> list[str]:
        """Return the names of currently active notification RPC modules."""
        with self._lock:
            return [
                mod.name
                for mod in self.registered_modules
                if mod.name in NOTIFICATION_MODULE_NAMES
            ]

    def _register_single_notification_channel(self, channel: str, config: Config) -> None:
        try:
            if mod := self._build_notification_module(channel, config):
                self._register(mod)
        except Exception:
            logger.exception(f"Failed to reload rpc.{channel}")

    def reload_notifications(self, config: Config) -> list[str]:
        """
        Thread-safely reload ONLY notification RPC modules (telegram, discord, webhook)
        without disturbing api_server or other non-notification modules.
        """
        with self._reload_lock:
            with self._lock:
                old_mods = [
                    mod for mod in self.registered_modules if mod.name in NOTIFICATION_MODULE_NAMES
                ]
                self.registered_modules = [
                    mod
                    for mod in self.registered_modules
                    if mod.name not in NOTIFICATION_MODULE_NAMES
                ]
                old_queues = {
                    mod.name: self._queues.pop(mod.name)
                    for mod in old_mods
                    if mod.name in self._queues
                }
                old_workers = {
                    mod.name: self._workers.pop(mod.name)
                    for mod in old_mods
                    if mod.name in self._workers
                }

            self._stop_selected_workers(old_queues, old_workers)
            for mod in old_mods:
                logger.info(f"Cleaning up rpc.{mod.name} ...")
                try:
                    mod.cleanup()
                except Exception:
                    logger.exception(f"Exception while cleaning up rpc.{mod.name}")

            for channel in ("telegram", "discord", "webhook"):
                self._register_single_notification_channel(channel, config)

            return self.get_active_notification_channels()

    def _register(self, mod: RPCHandler) -> None:
        """
        Register a rpc module.
        Modules using a queue get a dedicated worker thread, so slow handlers
        (e.g. a slow webhook endpoint) don't block the bot.
        """
        with self._lock:
            if mod._use_queue:
                q: PriorityQueue[_QueueItem] = PriorityQueue()
                worker = Thread(
                    target=self._worker, args=(mod, q), name=f"FTRPC-{mod.name}", daemon=True
                )
                self._queues[mod.name] = q
                self._workers[mod.name] = worker
                worker.start()
            self.registered_modules.append(mod)

    def _worker(self, mod: RPCHandler, q: "PriorityQueue[_QueueItem]") -> None:
        """Deliver queued messages by priority until the stop sentinel (None) is received."""
        while True:
            _, _, msg = q.get()
            try:
                if msg is None:
                    return
                self._deliver(mod, msg)
            finally:
                q.task_done()

    @staticmethod
    def _deliver(mod: RPCHandler, msg: RPCSendMsg) -> None:
        try:
            mod.send_msg(msg)
        except NotImplementedError:
            logger.error(f"Message type '{msg['type']}' not implemented by handler {mod.name}.")
        except Exception:
            logger.exception(f"Exception occurred within RPC module {mod.name}")

    def _dispatch_snapshot(
        self,
        mod: RPCHandler,
        q: "PriorityQueue[_QueueItem] | None",
        msg: RPCSendMsg,
    ) -> None:
        """Send a message to a module using an atomically snapshotted priority queue reference."""
        if mod._use_queue:
            if q is None:
                logger.debug("Skipping message for detached queued RPC module %s", mod.name)
                return
            # Shallow copy - handlers may modify the message, and it's shared across threads.
            priority = _message_priority(msg)
            q.put((priority, next(self._seq), msg.copy()))
            if (size := q.qsize()) > 0 and size % 100 == 0:
                # Warn if a queue has 100 messages pending
                logger.warning(f"RPC module {mod.name} is slow - {size} messages pending.")
        else:
            self._deliver(mod, msg)

    def _dispatch(self, mod: RPCHandler, msg: RPCSendMsg) -> None:
        """Send a message to a module - either queued or directly."""
        with self._lock:
            q = self._queues.get(mod.name)
        self._dispatch_snapshot(mod, q, msg)

    def _snapshot_modules(
        self,
    ) -> list[tuple[RPCHandler, "PriorityQueue[_QueueItem] | None"]]:
        with self._lock:
            return [(mod, self._queues.get(mod.name)) for mod in self.registered_modules]

    def flush(self) -> None:
        """
        Block until all queued messages have been processed.
        Only used in tests.
        """
        with self._lock:
            queues = list(self._queues.values())
        for q in queues:
            q.join()

    def _discard_pending(self, q: "PriorityQueue[_QueueItem]") -> int:
        """
        Remove all pending messages from the queue, leaving only the stop sentinel.
        :return: Number of discarded messages
        """
        discarded = 0
        while True:
            try:
                _, _, msg = q.get_nowait()
            except Empty:
                break
            q.task_done()
            discarded += msg is not None
        q.put((_SENTINEL_PRIORITY, next(self._seq), None))
        return discarded

    def _stop_selected_workers(
        self,
        queues: dict[str, PriorityQueue[_QueueItem]],
        workers: dict[str, Thread],
    ) -> None:
        """
        Stop selected worker threads after delivering pending messages.
        Waits at most 10 seconds in total for pending messages - afterwards, remaining
        messages are discarded and the message currently being sent gets another 10 seconds.
        """
        for q in queues.values():
            q.put((_SENTINEL_PRIORITY, next(self._seq), None))
        deadline = time.monotonic() + 10
        for name, worker in workers.items():
            worker.join(timeout=max(deadline - time.monotonic(), 0))
            if worker.is_alive():
                discarded = self._discard_pending(queues[name])
                logger.warning(
                    f"RPC module {name} did not finish sending pending messages - "
                    f"discarding {discarded} messages."
                )
                # Give the current message a chance to finish before the module is torn down.
                worker.join(timeout=10)
                if worker.is_alive():
                    logger.warning(f"RPC module {name} is still sending - cleaning up anyway.")

    def _stop_workers(self) -> None:
        """Stop all worker threads after delivering pending messages."""
        with self._lock:
            queues = self._queues
            workers = self._workers
            self._queues = {}
            self._workers = {}
        self._stop_selected_workers(queues, workers)

    def cleanup(self) -> None:
        """Stops all enabled rpc modules"""
        logger.info("Cleaning up rpc modules ...")
        with self._reload_lock:
            with self._lock:
                old_queues = self._queues
                old_workers = self._workers
                old_mods = list(reversed(self.registered_modules))
                self._queues = {}
                self._workers = {}
                self.registered_modules = []
            self._stop_selected_workers(old_queues, old_workers)
            for mod in old_mods:
                logger.info(f"Cleaning up rpc.{mod.name} ...")
                try:
                    mod.cleanup()
                except Exception:
                    logger.exception(f"Exception while cleaning up rpc.{mod.name}")
                del mod

    def send_msg(self, msg: RPCSendMsg) -> None:
        """
        Send given message to all registered rpc modules.
        A message consists of one or more key value pairs of strings.
        e.g.:
        {
            'status': 'stopping bot'
        }
        """
        if msg.get("type") not in NO_ECHO_MESSAGES:
            logger.info(f"Sending rpc message: {msg}")
        for mod, q in self._snapshot_modules():
            logger.debug("Forwarding message to rpc.%s", mod.name)
            self._dispatch_snapshot(mod, q, msg)

    def process_msg_queue(self, queue: deque) -> None:
        """Process all messages in the queue."""
        while queue:
            msg = queue.popleft()
            logger.info(f"Sending rpc strategy_msg: {msg}")
            for mod, q in self._snapshot_modules():
                if mod._config.get(mod.name, {}).get("allow_custom_messages", False):
                    self._dispatch_snapshot(
                        mod,
                        q,
                        {
                            "type": RPCMessageType.STRATEGY_MSG,
                            "msg": msg,
                        },
                    )

    def startup_messages(self, config: Config, pairlist, protections) -> None:
        if config["dry_run"]:
            self.send_msg(
                {
                    "type": RPCMessageType.WARNING,
                    "status": "Dry run is enabled. All trades are simulated.",
                }
            )
        stake_currency = config["stake_currency"]
        stake_amount = config["stake_amount"]
        minimal_roi = config["minimal_roi"]
        stoploss = config["stoploss"]
        trailing_stop = config["trailing_stop"]
        timeframe = config["timeframe"]
        exchange_name = config["exchange"]["name"]
        if config["exchange"].get("demo_trading"):
            exchange_name += " (demo trading)"
        strategy_name = config.get("strategy", "")
        pos_adjust_enabled = "On" if config["position_adjustment_enable"] else "Off"
        self.send_msg(
            {
                "type": RPCMessageType.STARTUP,
                "status": f"*Exchange:* `{exchange_name}`\n"
                f"*Stake per trade:* `{stake_amount} {stake_currency}`\n"
                f"*Minimum ROI:* `{minimal_roi}`\n"
                f"*{'Trailing ' if trailing_stop else ''}Stoploss:* `{stoploss}`\n"
                f"*Position adjustment:* `{pos_adjust_enabled}`\n"
                f"*Timeframe:* `{timeframe}`\n"
                f"*Strategy:* `{strategy_name}`",
            }
        )
        self.send_msg(
            {
                "type": RPCMessageType.STARTUP,
                "status": f"Searching for {stake_currency} pairs to buy and sell "
                f"based on {pairlist.short_desc()}",
            }
        )
        if len(protections.name_list) > 0:
            prots = "\n".join([p for prot in protections.short_desc() for k, p in prot.items()])
            self.send_msg(
                {"type": RPCMessageType.STARTUP, "status": f"Using Protections: \n{prots}"}
            )
