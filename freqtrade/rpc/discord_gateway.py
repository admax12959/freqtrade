"""Lightweight Discord Gateway v10 Interactive Button Listener (`INTERACTION_CREATE`).

Runs in a dedicated daemon thread with its own asyncio event loop using `aiohttp` (already
installed in Freqtrade - zero extra dependencies). Uses non-privileged `GUILDS` intent (`1`),
which receives `INTERACTION_CREATE` events for button clicks without requiring Message Content.

Security invariants (real-money fail-closed):
- Only `MESSAGE_COMPONENT` (`type == 3`) interactions from the configured primary/alert channel
  are accepted.
- Clicking user ID MUST match `owner_id` (or an ID in `authorized_user_ids`). If neither is
  configured, trade execution clicks fail closed with an ephemeral warning.
- Every interaction is ACKed within <3 seconds (`type=6` DEFERRED_UPDATE_MESSAGE) before running
  the exchange RPC in a thread executor under `Trade.session.remove()` DB cleanup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import ssl
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import aiohttp
import certifi

from freqtrade.persistence import Trade
from freqtrade.rpc.approval import is_min_size_token, parse_callback_fraction
from freqtrade.rpc.brief_protocol import (
    NotificationEnvMode,
    format_local_datetime,
    render_discord_brief_embed,
    resolve_notification_env_mode,
)


if TYPE_CHECKING:
    from freqtrade.rpc import RPC


logger = logging.getLogger(__name__)

DISCORD_API_V10_BASE = "https://discord.com/api/v10"
DISCORD_USER_AGENT = "Freqtrade (https://github.com/freqtrade/freqtrade, 1.0)"
_GATEWAY_INTENT_GUILDS = 1
_EPHEMERAL_FLAG = 64

# Discord Gateway opcodes
_OP_DISPATCH = 0
_OP_HEARTBEAT = 1
_OP_IDENTIFY = 2
_OP_RESUME = 6
_OP_RECONNECT = 7
_OP_INVALID_SESSION = 9
_OP_HELLO = 10
_OP_HEARTBEAT_ACK = 11

# Non-recoverable Discord close codes (do not tight-loop reconnect)
_FATAL_CLOSE_CODES = frozenset({4004, 4010, 4011, 4012, 4013, 4014})


def _cleanup_db_session() -> None:
    session = getattr(Trade, "session", None)
    if session is not None:
        session.remove()


def _jitter_seconds(low: float, high: float) -> float:
    return low + (high - low) * (secrets.randbelow(1000) / 1000.0)


def parse_discord_custom_id(custom_id: str) -> tuple[str, str, str | None] | None:
    """Parse `ft_ap:<SIG>:<PCT>`, `ft_rj:<SIG>`, or `ft_rf:<SIG>` into `(action, sig_id, arg)`."""
    raw = str(custom_id or "").strip()
    parts = raw.split(":")
    if len(parts) < 2:
        return None
    action = parts[0]
    sig_id = parts[1].strip().upper()
    if not sig_id:
        return None
    if action == "ft_ap":
        pct = parts[2].strip() if len(parts) >= 3 else "100"
        return "approve", sig_id, pct
    if action == "ft_rj":
        return "reject", sig_id, None
    if action == "ft_rf":
        return "refresh", sig_id, None
    return None


class DiscordInteractionGateway:
    """Background Discord Gateway v10 WebSocket client handling approval button clicks."""

    def __init__(
        self,
        *,
        rpc: RPC,
        bot_token: str,
        application_id: str = "",
        channel_id: str = "",
        alert_channel_id: str = "",
        owner_id: str = "",
        authorized_user_ids: list[str] | tuple[str, ...] = (),
        disable_emoji: bool = True,
        config: Mapping[str, Any] | None = None,
    ) -> None:
        self._rpc = rpc
        self._config = config
        self._bot_token = str(bot_token or "").strip()
        self._application_id = str(application_id or "").strip()
        self._allowed_channels: frozenset[str] = frozenset(
            c for c in (str(channel_id or "").strip(), str(alert_channel_id or "").strip()) if c
        )
        auth_users = {str(u).strip() for u in authorized_user_ids if str(u).strip()}
        if str(owner_id or "").strip():
            auth_users.add(str(owner_id).strip())
        self._authorized_users: frozenset[str] = frozenset(auth_users)
        self._disable_emoji = bool(disable_emoji)

        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

        # Gateway resume state
        self._seq: int | None = None
        self._session_id: str | None = None
        self._resume_url: str | None = None
        self._ack_received: bool = True

    @property
    def is_ready(self) -> bool:
        return self._ready_event.is_set()

    def _resolve_env_mode(self) -> NotificationEnvMode:
        cfg = self._config
        if cfg is None:
            ft = getattr(self._rpc, "_freqtrade", None)
            cfg = getattr(ft, "config", None)
        return resolve_notification_env_mode(cfg if isinstance(cfg, Mapping) else None)

    def start(self) -> None:
        if not self._bot_token or self._thread is not None:
            return
        self._stop_event.clear()
        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._run_thread,
            name="DiscordInteractionGateway",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        loop = self._loop
        if loop is not None and loop.is_running():

            async def _close_ws() -> None:
                ws = self._ws
                if ws is not None and not ws.closed:
                    await ws.close()

            try:
                asyncio.run_coroutine_threadsafe(_close_ws(), loop)
            except Exception:
                logger.debug("Ignoring error scheduling Discord WS close", exc_info=True)
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        self._ready_event.clear()

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._gateway_loop())
        except Exception:
            logger.exception("Discord interaction gateway loop exited unexpectedly")
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception:
                logger.debug("Error tearing down Discord Gateway loop", exc_info=True)
            self._loop = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bot {self._bot_token}",
            "User-Agent": DISCORD_USER_AGENT,
            "Content-Type": "application/json",
        }

    async def _fetch_gateway_url(self, session: aiohttp.ClientSession) -> str:
        async with session.get(
            f"{DISCORD_API_V10_BASE}/gateway/bot",
            headers=self._headers(),
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Discord /gateway/bot returned HTTP {resp.status}")
            data = await resp.json()
            base = str(data.get("url") or "").rstrip("/")
            if not base:
                raise RuntimeError("Discord /gateway/bot response missing url")
            return f"{base}/?v=10&encoding=json"

    async def _sleep_interruptible(self, seconds: float) -> None:
        steps = max(1, int(seconds * 10))
        for _ in range(steps):
            if self._stop_event.is_set():
                return
            await asyncio.sleep(0.1)

    async def _gateway_loop(self) -> None:
        backoff = 1.0
        timeout = aiohttp.ClientTimeout(total=15)
        ssl_ctx = ssl.create_default_context(cafile=certifi.where())
        connector = aiohttp.TCPConnector(ssl=ssl_ctx)
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            try:
                while not self._stop_event.is_set():
                    t_start = time.monotonic()
                    try:
                        ws_url = (
                            f"{self._resume_url.rstrip('/')}/?v=10&encoding=json"
                            if self._resume_url and self._session_id
                            else await self._fetch_gateway_url(session)
                        )
                        should_stop = await self._connect_once(session, ws_url)
                        self._ready_event.clear()
                        if should_stop or self._stop_event.is_set():
                            break
                        # Reset backoff only after a healthy long-lived session (>= 15s)
                        if (time.monotonic() - t_start) >= 15.0:
                            backoff = 1.0
                        wait_s = max(2.0, backoff) + _jitter_seconds(0.2, 1.0)
                        logger.info(
                            "Discord Gateway disconnected; reconnecting in %.1fs.", wait_s
                        )
                        await self._sleep_interruptible(wait_s)
                        backoff = min(30.0, backoff * 2.0)
                    except asyncio.CancelledError:
                        break
                    except Exception as exc:
                        self._ready_event.clear()
                        logger.warning(
                            "Discord Gateway connection error (%s); reconnecting in %.1fs.",
                            type(exc).__name__,
                            backoff,
                        )
                        await self._sleep_interruptible(backoff)
                        backoff = min(30.0, backoff * 2.0)
            finally:
                if self._tasks:
                    try:
                        await asyncio.wait_for(
                            asyncio.gather(*list(self._tasks), return_exceptions=True),
                            timeout=2.0,
                        )
                    except TimeoutError:
                        logger.debug("Timed out waiting for Discord interaction tasks on exit")

    def _spawn_interaction_task(
        self,
        session: aiohttp.ClientSession,
        data: dict[str, Any],
    ) -> None:
        task = asyncio.create_task(self._handle_interaction(session, data))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _heartbeat_loop(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        interval_secs: float,
    ) -> None:
        await asyncio.sleep(interval_secs * _jitter_seconds(0.1, 0.5))
        while not self._stop_event.is_set() and not ws.closed:
            if not self._ack_received:
                logger.warning("Discord Gateway missed HEARTBEAT_ACK; reconnecting.")
                await ws.close(code=4000)
                return
            self._ack_received = False
            await ws.send_json({"op": _OP_HEARTBEAT, "d": self._seq})
            await asyncio.sleep(interval_secs)

    async def _send_identify_or_resume(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        if self._session_id and self._seq is not None:
            await ws.send_json(
                {
                    "op": _OP_RESUME,
                    "d": {
                        "token": self._bot_token,
                        "session_id": self._session_id,
                        "seq": self._seq,
                    },
                }
            )
            return
        await ws.send_json(
            {
                "op": _OP_IDENTIFY,
                "d": {
                    "token": self._bot_token,
                    "intents": _GATEWAY_INTENT_GUILDS,
                    "properties": {
                        "os": "linux",
                        "browser": "freqtrade",
                        "device": "freqtrade",
                    },
                },
            }
        )

    def _handle_dispatch(
        self,
        session: aiohttp.ClientSession,
        event_name: str | None,
        data: Any,
    ) -> None:
        if event_name == "READY" and isinstance(data, dict):
            self._session_id = str(data.get("session_id") or "")
            self._resume_url = str(data.get("resume_gateway_url") or "") or None
            app = data.get("application")
            if isinstance(app, dict) and app.get("id"):
                self._application_id = str(app["id"])
            self._ready_event.set()
            logger.info(
                "Discord Interaction Gateway READY (app_id=%s).",
                self._application_id or "unknown",
            )
        elif event_name == "RESUMED":
            self._ready_event.set()
            logger.info("Discord Interaction Gateway RESUMED.")
        elif event_name == "INTERACTION_CREATE" and isinstance(data, dict):
            self._spawn_interaction_task(session, data)

    async def _handle_gateway_frame(
        self,
        session: aiohttp.ClientSession,
        ws: aiohttp.ClientWebSocketResponse,
        payload: dict[str, Any],
        heartbeat_holder: list[asyncio.Task[None] | None],
    ) -> bool:
        """Process one Gateway frame; return True to break and reconnect."""
        op = payload.get("op")
        seq = payload.get("s")
        if seq is not None:
            self._seq = int(seq)
        data = payload.get("d")

        if op == _OP_HELLO and isinstance(data, dict):
            interval_ms = float(data.get("heartbeat_interval") or 41250)
            heartbeat_holder[0] = asyncio.create_task(
                self._heartbeat_loop(ws, max(5.0, interval_ms / 1000.0))
            )
            await self._send_identify_or_resume(ws)
        elif op == _OP_HEARTBEAT:
            await ws.send_json({"op": _OP_HEARTBEAT, "d": self._seq})
        elif op == _OP_HEARTBEAT_ACK:
            self._ack_received = True
        elif op == _OP_RECONNECT:
            logger.info("Discord Gateway requested RECONNECT.")
            return True
        elif op == _OP_INVALID_SESSION:
            if not bool(data):
                self._session_id = None
                self._resume_url = None
                self._seq = None
            await asyncio.sleep(_jitter_seconds(1.0, 3.0))
            return True
        elif op == _OP_DISPATCH:
            self._handle_dispatch(session, payload.get("t"), data)
        return False

    async def _connect_once(self, session: aiohttp.ClientSession, ws_url: str) -> bool:
        heartbeat_holder: list[asyncio.Task[None] | None] = [None]
        self._ack_received = True

        async with session.ws_connect(ws_url, heartbeat=None, max_msg_size=4 * 1024 * 1024) as ws:
            self._ws = ws
            try:
                async for msg in ws:
                    if self._stop_event.is_set():
                        return True
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                        break
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    try:
                        payload = json.loads(msg.data)
                    except json.JSONDecodeError:
                        continue
                    should_break = await self._handle_gateway_frame(
                        session, ws, payload, heartbeat_holder
                    )
                    if should_break:
                        break
            finally:
                self._ws = None
                hb = heartbeat_holder[0]
                if hb is not None:
                    hb.cancel()
                    try:
                        await hb
                    except asyncio.CancelledError:
                        pass

            close_code = ws.close_code
            if close_code in _FATAL_CLOSE_CODES:
                logger.error(
                    "Discord Gateway closed with non-recoverable code %s; stopping listener.",
                    close_code,
                )
                return True
            if close_code in (4007, 4009):
                self._session_id = None
                self._resume_url = None
                self._seq = None
        return False

    def _is_authorized_interaction(self, interaction: dict[str, Any]) -> tuple[bool, str]:
        """Strict fail-closed authorization for Discord button interactions."""
        channel_id = str(interaction.get("channel_id") or "").strip()
        if not self._allowed_channels or not channel_id or channel_id not in self._allowed_channels:
            return False, "该频道未授权执行交易审批操作。"

        if not self._authorized_users:
            return (
                False,
                "安全拦截: 尚未配置 Discord Owner ID, 请在 /notifications 填写后再执行实盘按钮。",
            )

        user_id = ""
        member = interaction.get("member")
        if isinstance(member, dict) and isinstance(member.get("user"), dict):
            user_id = str(member["user"].get("id") or "").strip()
        elif isinstance(interaction.get("user"), dict):
            user_id = str(interaction["user"].get("id") or "").strip()

        if not user_id or user_id not in self._authorized_users:
            return False, "权限不足: 仅授权操作员 (Owner ID) 可执行实盘审批指令。"

        return True, ""

    async def _send_interaction_callback(
        self,
        session: aiohttp.ClientSession,
        interaction_id: str,
        interaction_token: str,
        payload: dict[str, Any],
    ) -> bool:
        url = f"{DISCORD_API_V10_BASE}/interactions/{interaction_id}/{interaction_token}/callback"
        try:
            async with session.post(
                url,
                json=payload,
                headers={"User-Agent": DISCORD_USER_AGENT, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status >= 400:
                    logger.warning("Discord interaction callback returned HTTP %s", resp.status)
                    return False
                return True
        except Exception as exc:
            logger.warning("Discord interaction callback failed: %s", type(exc).__name__)
            return False

    async def _edit_original_response(
        self,
        session: aiohttp.ClientSession,
        app_id: str,
        interaction_token: str,
        payload: dict[str, Any],
    ) -> bool:
        url = f"{DISCORD_API_V10_BASE}/webhooks/{app_id}/{interaction_token}/messages/@original"
        try:
            async with session.patch(
                url,
                json=payload,
                headers={"User-Agent": DISCORD_USER_AGENT, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status >= 400:
                    logger.warning("Discord edit original message returned HTTP %s", resp.status)
                    return False
                return True
        except Exception as exc:
            logger.warning("Discord edit original message failed: %s", type(exc).__name__)
            return False

    async def _send_ephemeral_followup(
        self,
        session: aiohttp.ClientSession,
        app_id: str,
        interaction_token: str,
        content: str,
    ) -> None:
        url = f"{DISCORD_API_V10_BASE}/webhooks/{app_id}/{interaction_token}"
        try:
            async with session.post(
                url,
                json={"content": content, "flags": _EPHEMERAL_FLAG},
                headers={"User-Agent": DISCORD_USER_AGENT, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status >= 400:
                    logger.warning("Discord ephemeral followup returned HTTP %s", resp.status)
        except Exception as exc:
            logger.warning("Discord ephemeral followup failed: %s", type(exc).__name__)

    def _get_approval_manager(self) -> Any | None:
        ft = getattr(self._rpc, "_freqtrade", None)
        return getattr(ft, "approval_manager", None)

    async def _exec_refresh(
        self,
        session: aiohttp.ClientSession,
        mgr: Any,
        app_id: str,
        token: str,
        sig_id: str,
    ) -> None:
        def _refresh() -> Any | None:
            try:
                return mgr.refresh_pending_signal(sig_id, rpc=self._rpc)
            finally:
                _cleanup_db_session()

        sig = await asyncio.get_running_loop().run_in_executor(None, _refresh)
        if sig is None:
            await self._send_ephemeral_followup(
                session, app_id, token, f"信号 {sig_id} 已过期或已处理, 无需刷新。"
            )
            return
        updated_payload = render_discord_brief_embed(
            sig,
            include_components=True,
            disable_emoji=self._disable_emoji,
            env_mode=self._resolve_env_mode(),
        )
        await self._edit_original_response(session, app_id, token, updated_payload)

    async def _exec_reject(
        self,
        session: aiohttp.ClientSession,
        mgr: Any,
        app_id: str,
        token: str,
        sig_id: str,
    ) -> None:
        def _reject():
            try:
                return mgr.reject_signal(sig_id, note="Discord 按钮驳回", channel="discord")
            finally:
                _cleanup_db_session()

        ok, sig, detail = await asyncio.get_running_loop().run_in_executor(None, _reject)
        if not ok:
            await self._send_ephemeral_followup(session, app_id, token, f"提示: {detail}")
            return
        if sig is not None:
            updated_payload = render_discord_brief_embed(
                sig,
                include_components=True,
                disable_emoji=self._disable_emoji,
                settled_status=sig.status,
                settled_detail=f"{detail} ({format_local_datetime()})",
                env_mode=self._resolve_env_mode(),
            )
            edited = await self._edit_original_response(session, app_id, token, updated_payload)
            if not edited:
                await self._send_ephemeral_followup(session, app_id, token, f"提示: {detail}")
        else:
            await self._send_ephemeral_followup(session, app_id, token, detail)

    async def _exec_approve(
        self,
        session: aiohttp.ClientSession,
        mgr: Any,
        app_id: str,
        token: str,
        sig_id: str,
        arg: str | None,
    ) -> None:
        use_min_stake = is_min_size_token(arg)
        position_fraction = None if use_min_stake else parse_callback_fraction(arg)
        if arg is not None and not use_min_stake and position_fraction is None:
            await self._send_ephemeral_followup(
                session,
                app_id,
                token,
                (
                    f"[参数错误] 无效仓位档位参数: {arg}"
                    if self._disable_emoji
                    else f"\N{NO ENTRY} 无效仓位档位参数: {arg}"
                ),
            )
            return

        def _approve():
            try:
                return mgr.approve_and_execute(
                    sig_id,
                    rpc=self._rpc,
                    position_fraction=position_fraction,
                    use_min_stake=use_min_stake,
                    note="Discord 按钮审批",
                    channel="discord",
                )
            finally:
                _cleanup_db_session()

        ok, sig, detail = await asyncio.get_running_loop().run_in_executor(None, _approve)
        if not ok and sig is not None and sig.status in ("pending", "executing"):
            if self._disable_emoji:
                prefix = "[执行中] " if sig.status == "executing" else "[仓位校验未通过] "
            else:
                prefix = (
                    "\N{HOURGLASS WITH FLOWING SAND} "
                    if sig.status == "executing"
                    else "\N{NO ENTRY} 仓位校验未通过: "
                )
            await self._send_ephemeral_followup(session, app_id, token, f"{prefix}{detail}")
            return
        if not ok and sig is not None and sig.status != "failed":
            await self._send_ephemeral_followup(session, app_id, token, f"提示: {detail}")
            return
        if sig is not None:
            updated_payload = render_discord_brief_embed(
                sig,
                include_components=True,
                disable_emoji=self._disable_emoji,
                settled_status=sig.status,
                settled_detail=f"{detail} ({format_local_datetime()})",
                env_mode=self._resolve_env_mode(),
            )
            edited = await self._edit_original_response(session, app_id, token, updated_payload)
            if not edited:
                if self._disable_emoji:
                    prefix = "[已执行]" if ok else "[失败]"
                else:
                    prefix = "\N{WHITE HEAVY CHECK MARK}" if ok else "\N{NO ENTRY}"
                await self._send_ephemeral_followup(session, app_id, token, f"{prefix} {detail}")
        else:
            if self._disable_emoji:
                prefix = "[已执行]" if ok else "[失败]"
            else:
                prefix = "\N{WHITE HEAVY CHECK MARK}" if ok else "\N{NO ENTRY}"
            await self._send_ephemeral_followup(session, app_id, token, f"{prefix} {detail}")

    async def _handle_interaction(
        self,
        session: aiohttp.ClientSession,
        interaction: dict[str, Any],
    ) -> None:
        if interaction.get("type") != 3:
            return
        interaction_id = str(interaction.get("id") or "")
        interaction_token = str(interaction.get("token") or "")
        app_id = str(interaction.get("application_id") or self._application_id or "")
        custom_id = str((interaction.get("data") or {}).get("custom_id") or "")
        if not interaction_id or not interaction_token:
            return

        parsed = parse_discord_custom_id(custom_id)
        if parsed is None:
            return
        action, sig_id, arg = parsed

        ok_auth, auth_err = self._is_authorized_interaction(interaction)
        if not ok_auth:
            auth_prefix = "[无权限]" if self._disable_emoji else "\N{NO ENTRY}"
            await self._send_interaction_callback(
                session,
                interaction_id,
                interaction_token,
                {
                    "type": 4,
                    "data": {"content": f"{auth_prefix} {auth_err}", "flags": _EPHEMERAL_FLAG},
                },
            )
            return

        acked = await self._send_interaction_callback(
            session, interaction_id, interaction_token, {"type": 6}
        )
        if not acked or not app_id:
            return

        mgr = self._get_approval_manager()
        if mgr is None:
            await self._send_ephemeral_followup(
                session,
                app_id,
                interaction_token,
                (
                    "[未初始化] 人工审批管理器未初始化。"
                    if self._disable_emoji
                    else "\N{NO ENTRY} 人工审批管理器未初始化。"
                ),
            )
            return

        try:
            if action == "refresh":
                await self._exec_refresh(session, mgr, app_id, interaction_token, sig_id)
            elif action == "reject":
                await self._exec_reject(session, mgr, app_id, interaction_token, sig_id)
            else:
                await self._exec_approve(session, mgr, app_id, interaction_token, sig_id, arg)
        except Exception as exc:
            logger.exception("Unhandled error processing Discord interaction %s", custom_id)
            await self._send_ephemeral_followup(
                session,
                app_id,
                interaction_token,
                (
                    f"[异常] 处理指令时发生异常 ({type(exc).__name__}), 请在 Web 控制台核查状态。"
                    if self._disable_emoji
                    else (
                        f"\N{NO ENTRY} 处理指令时发生异常 ({type(exc).__name__}), "
                        "请在 Web 控制台核查状态。"
                    )
                ),
            )
