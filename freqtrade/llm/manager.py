# ruff: noqa: RUF001
"""Async background LLM runtime manager isolated from Freqtrade's trading loop."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import orjson
from cachetools import TTLCache

from freqtrade.constants import Config
from freqtrade.data.dataprovider import DataProvider
from freqtrade.enums import RPCMessageType, RunMode
from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
from freqtrade.llm.client import OpenAICompatClient, ProviderRuntimeConfig
from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.prompts import PromptBundle, render_prompt_pair
from freqtrade.llm.ssrf import DEFAULT_ALLOWED_URL_PATTERNS, SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    ActivePromptRef,
    ErrorClass,
    LLMDecision,
    LLMStatusOut,
    PairFreshnessOut,
)


logger = logging.getLogger(__name__)


def build_ssrf_policy(config: Config) -> SSRFPolicy:
    llm_cfg = config.get("llm", {})
    raw_patterns = llm_cfg.get("allowed_url_patterns")
    patterns = (
        tuple(str(p) for p in raw_patterns)
        if isinstance(raw_patterns, list) and raw_patterns
        else DEFAULT_ALLOWED_URL_PATTERNS
    )
    return SSRFPolicy(
        allowed_url_patterns=patterns,
        allow_private_urls=bool(llm_cfg.get("allow_private_urls", False)),
    )


def resolve_llm_paths(config: Config) -> tuple[Path, Path, Path]:
    user_data_dir = Path(config.get("user_data_dir") or "user_data")
    llm_cfg = config.get("llm", {})
    explicit_db = llm_cfg.get("audit_db_path")
    if explicit_db:
        db_path = Path(explicit_db)
    else:
        raw_runmode = config.get("runmode")
        runmode_val = (
            raw_runmode.value if isinstance(raw_runmode, RunMode) else str(raw_runmode or "")
        )
        dry_run = config.get("dry_run")
        if runmode_val == RunMode.DRY_RUN.value or (
            runmode_val in ("", RunMode.WEBSERVER.value) and dry_run is True
        ):
            default_db_name = "llm_audit.dryrun.sqlite"
        elif runmode_val == RunMode.LIVE.value or (
            runmode_val in ("", RunMode.WEBSERVER.value) and dry_run is False
        ):
            default_db_name = "llm_audit.live.sqlite"
        else:
            default_db_name = "llm_audit.sqlite"
        db_path = user_data_dir / default_db_name
    key_path = Path(llm_cfg.get("master_key_path") or (user_data_dir / ".llm_master.key"))
    return user_data_dir, db_path, key_path


def create_llm_store(config: Config) -> LLMStore:
    user_data_dir, db_path, key_path = resolve_llm_paths(config)
    llm_cfg = config.get("llm", {})
    box = SecretBox(
        key_file=key_path,
        master_key_env=str(llm_cfg.get("master_key_env") or "FREQTRADE_LLM_MASTER_KEY"),
    )
    store = LLMStore(
        db_path=db_path,
        secret_box=box,
        max_audit_rows=int(llm_cfg.get("max_audit_rows", 50_000)),
        audit_retention_days=int(llm_cfg.get("audit_retention_days", 90)),
    )
    store.bootstrap_defaults(llm_cfg, user_data_dir)
    return store


@dataclass(slots=True)
class _InferenceJob:
    pair: str
    timeframe: str
    candle_ts: int | None
    snapshot: dict[str, Any]
    enqueued_mono: float
    candidate_side: str
    ref_price: float | None


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _extract_pair_snapshot(
    dp: DataProvider,
    pair: str,
    timeframe: str,
    open_trade: Any | None = None,
) -> tuple[int | None, dict[str, Any], str, float | None]:
    """Extract a typed numeric snapshot from the latest analyzed dataframe (O(1) tail read)."""
    df, _ = dp.get_analyzed_dataframe(pair, timeframe)
    if df.empty:
        return None, {}, "", None

    last = df.iloc[-1]
    raw_date = last.get("date")
    candle_ts: int | None = None
    if raw_date is not None and hasattr(raw_date, "timestamp"):
        try:
            candle_ts = int(raw_date.timestamp())
        except (TypeError, ValueError, OSError):
            candle_ts = None

    close_val = _safe_float(last.get("close"))
    open_val = _safe_float(last.get("open"))
    high_val = _safe_float(last.get("high"))
    low_val = _safe_float(last.get("low"))
    vol_val = _safe_float(last.get("volume"))

    def _pct_change(bars: int) -> float | None:
        if close_val is None or len(df) <= bars:
            return None
        prev = _safe_float(df.iloc[-1 - bars].get("close"))
        if prev is None or prev == 0:
            return None
        return round(((close_val - prev) / prev) * 100.0, 4)

    candidate_side = ""
    if last.get("enter_long") == 1:
        candidate_side = "long"
    elif last.get("enter_short") == 1:
        candidate_side = "short"

    pos_side = "flat"
    pos_lev = 1.0
    upnl_pct = 0.0
    if open_trade is not None:
        pos_side = "short" if getattr(open_trade, "is_short", False) else "long"
        pos_lev = float(getattr(open_trade, "leverage", 1.0) or 1.0)
        open_rate = _safe_float(getattr(open_trade, "open_rate", None))
        if open_rate and close_val and open_rate > 0:
            raw_r = (close_val - open_rate) / open_rate
            upnl_pct = round((-raw_r if pos_side == "short" else raw_r) * pos_lev * 100.0, 3)

    ema_fast = _safe_float(last.get("ema_fast"))
    ema_slow = _safe_float(last.get("ema_slow"))
    ema_trend = "neutral"
    if ema_fast is not None and ema_slow is not None:
        ema_trend = "bullish" if ema_fast > ema_slow else "bearish"

    atr = _safe_float(last.get("atr"))
    atr_pct = round((atr / close_val) * 100.0, 4) if (atr and close_val and close_val > 0) else None

    snapshot: dict[str, Any] = {
        "pair": pair,
        "timeframe": timeframe,
        "candle_ts": candle_ts,
        "close": close_val,
        "open": open_val,
        "high": high_val,
        "low": low_val,
        "volume": vol_val,
        "price_change_pct_1": _pct_change(1),
        "price_change_pct_4": _pct_change(4),
        "price_change_pct_12": _pct_change(12),
        "rsi": _safe_float(last.get("rsi")),
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "ema_trend": ema_trend,
        "atr": atr,
        "atr_pct": atr_pct,
        "bb_width": _safe_float(last.get("bb_width")),
        "adx": _safe_float(last.get("adx")),
        "funding_rate": _safe_float(last.get("funding_rate")),
        "mark_price": _safe_float(last.get("mark_price")) or close_val,
        "open_interest_change_pct": _safe_float(last.get("open_interest_change_pct")),
        "candidate_side": candidate_side or "none",
        "position_side": pos_side,
        "position_leverage": pos_lev,
        "unrealized_pnl_pct": upnl_pct,
        "recent_candles_summary": f"最新收盘价={close_val}, 1周期涨跌={_pct_change(1)}%",
        "market_note": "",
    }
    return candle_ts, snapshot, candidate_side, close_val


class LLMManager:
    """Isolated async worker managing Qwen inference, circuit breaking, and WAL audit writes."""

    def __init__(
        self,
        config: Config,
        dataprovider: DataProvider,
        rpc: Any | None = None,
        *,
        store: LLMStore | None = None,
        client: OpenAICompatClient | None = None,
    ) -> None:
        self._config = config
        self._llm_cfg = config.get("llm", {})
        self._dp = dataprovider
        self._rpc = rpc
        self._ssrf_policy = build_ssrf_policy(config)
        self.store = store or create_llm_store(config)
        self._client = client or OpenAICompatClient(ssrf_policy=self._ssrf_policy)

        self._ttl_secs = float(self._llm_cfg.get("decision_ttl_secs", 300.0))
        self._min_confidence = float(self._llm_cfg.get("min_confidence", 0.55))
        self._min_refresh_secs: float | None = (
            float(self._llm_cfg["min_refresh_secs"])
            if self._llm_cfg.get("min_refresh_secs") is not None
            else None
        )
        self._max_concurrency = max(1, min(4, int(self._llm_cfg.get("max_concurrency", 2))))

        self._breaker = CircuitBreaker(
            failure_threshold=int(self._llm_cfg.get("circuit_failure_threshold", 3)),
            cooldown_secs=float(self._llm_cfg.get("circuit_cooldown_secs", 60.0)),
        )
        self._budget = UsageBudgetGuard()
        self._alert_cache: TTLCache[str, bool] = TTLCache(
            maxsize=64,
            ttl=float(self._llm_cfg.get("alert_cooldown_secs", 900.0)),
        )

        self._state_lock = threading.RLock()
        self._active_provider: ProviderRuntimeConfig | None = None
        self._active_prompt: PromptBundle | None = None
        self._last_enqueued_key: dict[str, tuple[int | None, str, str, float]] = {}
        self._pending_jobs: dict[str, _InferenceJob] = {}
        self._in_flight_count = 0
        self._stopping = False
        self._consecutive_schema_errors = 0

        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._wakeup_event: asyncio.Event | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._thread: threading.Thread | None = None

        prov, prompt = self.reload_active_state()
        self._dp._set_llm_ttl(self._ttl_secs)
        self._dp._set_llm_gate_recorder(self.record_gate_outcome)
        self._hydrate_recent_decisions()
        raw_rm = config.get("runmode")
        rm_str = raw_rm.value if isinstance(raw_rm, RunMode) else str(raw_rm or "unknown")
        logger.info(
            "LLMManager initialized: runmode=%s audit_db=%s provider=%s model=%s "
            "prompt=%s@%s hash=%s ttl_secs=%.1f max_concurrency=%d min_confidence=%.2f",
            rm_str,
            self.store.db_path,
            prov.name if prov else "none",
            prov.model if prov else "none",
            prompt.profile if prompt else "none",
            prompt.version if prompt else "none",
            prompt.prompt_hash[:8] if prompt else "none",
            self._ttl_secs,
            self._max_concurrency,
            self._min_confidence,
        )
        self._start()

    @staticmethod
    def _decision_from_audit_row(
        row: dict[str, Any],
        prompt: PromptBundle,
        now_utc: datetime,
        ttl_secs: float,
    ) -> tuple[LLMDecision, str] | None:
        try:
            ts_dt = datetime.fromisoformat(str(row["ts_utc"]))
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=UTC)
            age = (now_utc - ts_dt).total_seconds()
            if age < 0 or age > ttl_secs:
                return None
            err_cls = ErrorClass(str(row["error_class"]))
        except ValueError:
            return None

        pos_sig = "flat"
        try:
            snap = orjson.loads(row.get("input_snapshot_json") or "{}")
            if isinstance(snap, dict):
                pos_sig = str(snap.get("position_side", "flat"))
        except Exception:
            logger.debug(
                "Could not decode input_snapshot_json for trace_id=%s", row.get("trace_id")
            )

        reason = str(row.get("error_detail") or "")
        if row.get("parsed_decision_json") and err_cls == ErrorClass.NONE:
            try:
                parsed = orjson.loads(row["parsed_decision_json"])
                if isinstance(parsed, dict):
                    reason = str(parsed.get("reason") or reason)
            except Exception:
                logger.debug(
                    "Could not decode parsed_decision_json for trace_id=%s", row.get("trace_id")
                )

        action = str(row.get("action") or "hold")
        candle_ts = int(row["candle_ts"]) if row.get("candle_ts") is not None else None
        dec = LLMDecision(
            pair=str(row["pair"]),
            action=action,
            confidence=float(row.get("confidence") or 0.0),
            risk_scale=0.0 if action == "hold" else float(row.get("risk_scale") or 0.0),
            reason=reason,
            trace_id=str(row["trace_id"]),
            timestamp_utc=ts_dt,
            candle_ts=candle_ts,
            prompt_version=prompt.version,
            prompt_hash=prompt.prompt_hash,
            provider_id=str(row.get("provider_id") or ""),
            error_class=err_cls,
            is_actionable=err_cls == ErrorClass.NONE,
        )
        return dec, pos_sig

    def _hydrate_recent_decisions(self) -> None:
        """Warm DataProvider cache and restart dedup map from fresh audit rows."""
        with self._state_lock:
            prompt = self._active_prompt
        if prompt is None:
            return
        now_utc = datetime.now(UTC)
        cutoff = (now_utc - timedelta(seconds=self._ttl_secs)).isoformat()
        try:
            rows = self.store.get_latest_audit_by_pair(
                prompt_hash=prompt.prompt_hash,
                since_utc=cutoff,
            )
        except Exception:
            logger.warning("Failed to hydrate recent LLM decisions from audit store", exc_info=True)
            return

        now_mono = time.monotonic()
        hydrated_pairs: list[str] = []
        for row in rows:
            parsed_row = self._decision_from_audit_row(row, prompt, now_utc, self._ttl_secs)
            if parsed_row is None:
                continue
            dec, pos_sig = parsed_row
            age_secs = max(0.0, (now_utc - dec.timestamp_utc).total_seconds())
            self._dp._set_llm_decision(dec.pair, dec)
            with self._state_lock:
                self._last_enqueued_key[dec.pair] = (
                    dec.candle_ts,
                    prompt.prompt_hash,
                    pos_sig,
                    now_mono - age_secs,
                )
            hydrated_pairs.append(f"{dec.pair}@{dec.candle_ts}({dec.action})")
        if hydrated_pairs:
            logger.info(
                "Hydrated %d fresh LLM decision(s) from audit store: %s",
                len(hydrated_pairs),
                ", ".join(hydrated_pairs),
            )

    def _latest_analyzed_candle_ts(self, pair: str, timeframe: str) -> int | None:
        try:
            df, _ = self._dp.get_analyzed_dataframe(pair, timeframe)
            if df is not None and not df.empty and "date" in df.columns:
                raw_date = df.iloc[-1].get("date")
                if raw_date is not None and hasattr(raw_date, "timestamp"):
                    return int(raw_date.timestamp())
        except Exception:
            logger.debug("Could not read latest analyzed candle_ts for %s", pair, exc_info=True)
        return None

    # --- Thread & Event Loop Lifecycle (mirrors ExchangeWS._start_forever) ---

    def _start(self) -> None:
        self._thread = threading.Thread(
            name="FTLLMWorker",
            target=self._run_loop_forever,
            daemon=True,
        )
        self._thread.start()
        self._loop_ready.wait(timeout=5.0)

    def _run_loop_forever(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._wakeup_event = asyncio.Event()
        dispatcher_task = loop.create_task(self._dispatcher_loop())
        self._bg_tasks.add(dispatcher_task)
        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(self._client.aclose())
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                logger.exception("关闭 LLM 事件循环时发生异常")
            finally:
                loop.close()
                self._loop_ready.clear()

    def shutdown(self) -> None:
        """Stop background thread, close httpx client, WAL SQLite writer, and event loop."""
        with self._state_lock:
            if self._stopping:
                return
            self._stopping = True
            self._pending_jobs.clear()

        self._dp._set_llm_gate_recorder(None)
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                logger.warning("LLM 后台工作线程未在 5 秒内完全退出。")
        self.store.close()
        self._thread = None
        self._loop = None
        logger.info("LLMManager shut down cleanly.")

    # --- Hot Reload & Live Status ---

    def reload_active_state(self) -> tuple[ProviderRuntimeConfig | None, PromptBundle | None]:
        """Atomically refresh active Provider and Prompt from SQLite store."""
        prov = self.store.get_provider_runtime()
        prompt = self.store.get_active_prompt_bundle()
        with self._state_lock:
            prev_prompt_hash = self._active_prompt.prompt_hash if self._active_prompt else None
            changed_provider = (
                self._active_provider is None
                or prov is None
                or self._active_provider.id != prov.id
                or self._active_provider.base_url != prov.base_url
            )
            changed_prompt = (prompt.prompt_hash if prompt else None) != prev_prompt_hash
            self._active_provider = prov
            self._active_prompt = prompt
            if prov is not None:
                self._budget.configure(
                    rpm_limit=prov.rpm_limit,
                    daily_token_limit=prov.daily_token_limit,
                )
            if changed_provider:
                self._breaker.reset()
        if prev_prompt_hash is not None and (changed_provider or changed_prompt):
            logger.info(
                "LLM active state reloaded: provider=%s model=%s prompt=%s@%s hash=%s "
                "provider_changed=%s prompt_changed=%s",
                prov.name if prov else "none",
                prov.model if prov else "none",
                prompt.profile if prompt else "none",
                prompt.version if prompt else "none",
                prompt.prompt_hash[:8] if prompt else "none",
                changed_provider,
                changed_prompt,
            )
        return prov, prompt

    def is_live_busy(self) -> bool:
        with self._state_lock:
            return self._in_flight_count > 0 or bool(self._pending_jobs)

    def active_base_url(self) -> str | None:
        with self._state_lock:
            return self._active_provider.base_url if self._active_provider else None

    def _emit_alert(self, category: str, text: str) -> None:
        if not self._rpc or category in self._alert_cache:
            return
        self._alert_cache[category] = True
        try:
            self._rpc.send_msg({"type": RPCMessageType.WARNING, "status": f"[LLM] {text}"})
        except Exception:
            logger.debug("发送 LLM RPC 告警失败，已忽略。")

    # --- Non-Blocking Main-Thread Hooks ---

    def enqueue_pairs(
        self,
        pairs: list[str],
        timeframe: str,
        open_trades: list[Any] | None = None,
    ) -> int:
        """Non-blocking O(1) enqueue called after strategy.analyze() with candle+prompt dedup."""
        with self._state_lock:
            if self._stopping or not self._active_provider or not self._active_prompt:
                return 0
            prompt_hash = self._active_prompt.prompt_hash

        trade_by_pair = {getattr(t, "pair", ""): t for t in (open_trades or [])}
        now_mono = time.monotonic()
        enqueued = 0

        for pair in pairs:
            open_trade = trade_by_pair.get(pair)
            candle_ts, snapshot, cand_side, ref_price = _extract_pair_snapshot(
                self._dp, pair, timeframe, open_trade=open_trade
            )
            if not snapshot:
                logger.debug(
                    "LLM enqueue skipped %s (%s): empty analyzed dataframe.", pair, timeframe
                )
                continue

            pos_sig = str(snapshot.get("position_side", "flat"))
            with self._state_lock:
                prev = self._last_enqueued_key.get(pair)
            if prev is not None:
                prev_ts, prev_hash, prev_pos, prev_mono = prev
                same_candle = (
                    prev_ts == candle_ts and prev_hash == prompt_hash and prev_pos == pos_sig
                )
                if same_candle and (
                    self._min_refresh_secs is None
                    or (now_mono - prev_mono) < self._min_refresh_secs
                ):
                    logger.debug(
                        "LLM enqueue deduplicated: pair=%s candle_ts=%s pos=%s hash=%s",
                        pair,
                        candle_ts,
                        pos_sig,
                        prompt_hash[:8],
                    )
                    continue

            job = _InferenceJob(
                pair=pair,
                timeframe=timeframe,
                candle_ts=candle_ts,
                snapshot=snapshot,
                enqueued_mono=now_mono,
                candidate_side=cand_side,
                ref_price=ref_price,
            )
            with self._state_lock:
                self._last_enqueued_key[pair] = (candle_ts, prompt_hash, pos_sig, now_mono)
                # Latest-wins single-slot per pair coalescing
                self._pending_jobs[pair] = job
                queue_size = len(self._pending_jobs)
            if (
                str(self._config.get("trading_mode", "")).lower() == "futures"
                and snapshot.get("funding_rate") is None
            ):
                logger.warning(
                    "LLM snapshot missing funding_rate in futures mode: pair=%s candle_ts=%s",
                    pair,
                    candle_ts,
                )
            logger.info(
                "LLM job enqueued: pair=%s tf=%s candle_ts=%s candidate=%s pos=%s "
                "funding_rate=%s oi_chg_pct=%s queue_size=%d",
                pair,
                timeframe,
                candle_ts,
                cand_side or "none",
                pos_sig,
                snapshot.get("funding_rate"),
                snapshot.get("open_interest_change_pct"),
                queue_size,
            )
            enqueued += 1

        if enqueued > 0 and self._loop and not self._loop.is_closed() and self._wakeup_event:
            self._loop.call_soon_threadsafe(self._wakeup_event.set)
        return enqueued

    def record_gate_outcome(
        self,
        trace_id: str,
        *,
        gate_outcome: str,
        was_entry_candidate: bool = True,
        candidate_side: str = "",
        ref_price: float | None = None,
    ) -> None:
        """Non-blocking background WAL update for entry gate decisions (never blocks process())."""
        if not trace_id:
            return
        logger.debug(
            "LLM gate outcome scheduled: trace_id=%s outcome=%s candidate=%s ref_price=%s",
            trace_id,
            gate_outcome,
            candidate_side or "none",
            ref_price,
        )
        self._dispatch_bg_sync(
            self.store.update_audit_gate_outcome,
            trace_id,
            was_entry_candidate=was_entry_candidate,
            gate_outcome=gate_outcome,
            candidate_side=candidate_side,
            ref_price=ref_price,
        )

    def link_trade(self, pair: str, trade_id: int, trace_id: str | None = None) -> None:
        """Non-blocking background WAL writeback linking a Freqtrade Trade ID to trace_id."""
        tid = trace_id
        if not tid:
            cached = self._dp._get_all_llm_decisions().get(pair)
            tid = cached.trace_id if cached else ""
        if not tid:
            logger.warning(
                "LLM link_trade skipped (no cached trace_id): pair=%s trade_id=%s",
                pair,
                trade_id,
            )
            return
        logger.info(
            "LLM link_trade scheduled: pair=%s trade_id=%s trace_id=%s", pair, trade_id, tid
        )
        self._dispatch_bg_sync(self.store.link_audit_trade, tid, trade_id)

    def _dispatch_bg_sync(self, fn: Any, *args: Any, **kwargs: Any) -> None:
        """Schedule a sync store call on the worker loop without creating coroutines on main."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._schedule_bg_call, fn, args, kwargs)
        except RuntimeError:
            logger.debug("LLM 事件循环已关闭，跳过后台审计回写。")

    def _schedule_bg_call(self, fn: Any, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        task = loop.create_task(asyncio.to_thread(fn, *args, **kwargs))
        self._bg_tasks.add(task)
        task.add_done_callback(self._on_bg_task_done)

    def _on_bg_task_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("LLM background store task failed", exc_info=exc)

    # --- Async Inference Worker ---

    async def _dispatcher_loop(self) -> None:
        sem = asyncio.Semaphore(self._max_concurrency)
        wakeup = self._wakeup_event
        if wakeup is None:
            return
        while True:
            await wakeup.wait()
            wakeup.clear()
            while True:
                await sem.acquire()
                job = self._pop_next_job()
                if job is None:
                    sem.release()
                    break
                task = asyncio.create_task(self._run_job_and_release(job, sem))
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)

    def _pop_next_job(self) -> _InferenceJob | None:
        with self._state_lock:
            if not self._pending_jobs:
                return None
            # Prioritize pairs with an active TA entry candidate (critical for 1-slot servers)
            for pair, job in self._pending_jobs.items():
                if job.candidate_side:
                    return self._pending_jobs.pop(pair)
            first_pair = next(iter(self._pending_jobs))
            return self._pending_jobs.pop(first_pair)

    async def _run_job_and_release(self, job: _InferenceJob, sem: asyncio.Semaphore) -> None:
        with self._state_lock:
            self._in_flight_count += 1
        try:
            await self._execute_job(job)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(f"执行 {job.pair} 的 LLM 推理任务时发生未捕获异常")
        finally:
            with self._state_lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)
            sem.release()

    async def _execute_job(self, job: _InferenceJob) -> None:
        with self._state_lock:
            provider = self._active_provider
            prompt = self._active_prompt
        if provider is None or prompt is None:
            return

        trace_id = uuid4().hex
        queue_wait_ms = round((time.monotonic() - job.enqueued_mono) * 1000.0, 2)

        allowed, cb_state = self._breaker.allow_request()
        if not allowed:
            logger.warning(
                "LLM job skipped (CIRCUIT_OPEN): pair=%s candle_ts=%s trace_id=%s "
                "cb_state=%s queue_wait_ms=%.1f",
                job.pair,
                job.candle_ts,
                trace_id,
                cb_state.value,
                queue_wait_ms,
            )
            dec = LLMDecision.degraded(
                pair=job.pair,
                error_class=ErrorClass.CIRCUIT_OPEN,
                reason=f"熔断器处于 {cb_state.value} 状态，已跳过本次远程调用。",
                trace_id=trace_id,
                candle_ts=job.candle_ts,
                prompt_version=prompt.version,
                prompt_hash=prompt.prompt_hash,
                provider_id=provider.id,
            )
            await self._persist_audit(
                trace_id=trace_id,
                job=job,
                provider=provider,
                prompt=prompt,
                rendered_system="",
                rendered_user="",
                thinking_text="",
                raw_output="",
                parsed_decision=None,
                decision=dec,
                error_detail=dec.reason,
                http_status=None,
                queue_wait_ms=queue_wait_ms,
                http_ms=0.0,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )
            self._publish_decision(job, dec, trace_id)
            return

        budget_ok, budget_msg = self._budget.check_and_consume_request()
        if not budget_ok:
            logger.warning(
                "LLM job skipped (RATE_LIMITED): pair=%s candle_ts=%s trace_id=%s "
                "queue_wait_ms=%.1f detail=%s",
                job.pair,
                job.candle_ts,
                trace_id,
                queue_wait_ms,
                budget_msg,
            )
            dec = LLMDecision.degraded(
                pair=job.pair,
                error_class=ErrorClass.RATE_LIMITED,
                reason=budget_msg,
                trace_id=trace_id,
                candle_ts=job.candle_ts,
                prompt_version=prompt.version,
                prompt_hash=prompt.prompt_hash,
                provider_id=provider.id,
            )
            await self._persist_audit(
                trace_id=trace_id,
                job=job,
                provider=provider,
                prompt=prompt,
                rendered_system="",
                rendered_user="",
                thinking_text="",
                raw_output="",
                parsed_decision=None,
                decision=dec,
                error_detail=dec.reason,
                http_status=None,
                queue_wait_ms=queue_wait_ms,
                http_ms=0.0,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )
            self._publish_decision(job, dec, trace_id)
            return

        rendered_sys, rendered_usr, missing = render_prompt_pair(
            system_template=prompt.system_template,
            user_template=prompt.user_template,
            context=job.snapshot,
            required_vars=list(prompt.required_vars),
        )
        if missing:
            err_msg = f"渲染 Prompt 缺少必需变量：{', '.join(missing)}"
            logger.warning(
                "LLM job rejected (missing required prompt vars): pair=%s candle_ts=%s "
                "trace_id=%s missing=%s prompt=%s@%s",
                job.pair,
                job.candle_ts,
                trace_id,
                ",".join(missing),
                prompt.profile,
                prompt.version,
            )
            dec = LLMDecision.degraded(
                pair=job.pair,
                error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
                reason=err_msg,
                trace_id=trace_id,
                candle_ts=job.candle_ts,
                prompt_version=prompt.version,
                prompt_hash=prompt.prompt_hash,
                provider_id=provider.id,
            )
            await self._persist_audit(
                trace_id=trace_id,
                job=job,
                provider=provider,
                prompt=prompt,
                rendered_system=rendered_sys,
                rendered_user=rendered_usr,
                thinking_text="",
                raw_output="",
                parsed_decision=None,
                decision=dec,
                error_detail=err_msg,
                http_status=None,
                queue_wait_ms=queue_wait_ms,
                http_ms=0.0,
                parse_ms=0.0,
                prompt_tokens=0,
                completion_tokens=0,
            )
            self._publish_decision(job, dec, trace_id)
            return

        outcome = await self._client.complete_decision(
            provider,
            system_prompt=rendered_sys,
            user_prompt=rendered_usr,
            temperature=prompt.temperature,
            max_tokens=prompt.max_tokens,
            allow_thinking=prompt.allow_thinking,
            min_confidence=self._min_confidence,
        )
        self._budget.record_tokens(outcome.prompt_tokens + outcome.completion_tokens)
        decision = self._handle_outcome(
            job=job,
            trace_id=trace_id,
            provider=provider,
            prompt=prompt,
            outcome=outcome,
        )
        # Persist audit record BEFORE publishing to DataProvider so gate_outcome / link_trade
        # updates can never race ahead of the initial INSERT.
        await self._persist_audit(
            trace_id=trace_id,
            job=job,
            provider=provider,
            prompt=prompt,
            rendered_system=rendered_sys,
            rendered_user=rendered_usr,
            thinking_text=outcome.thinking_text,
            raw_output=outcome.raw_output,
            parsed_decision=outcome.payload.model_dump() if outcome.payload else None,
            decision=decision,
            error_detail=outcome.error_detail,
            http_status=outcome.http_status,
            queue_wait_ms=queue_wait_ms,
            http_ms=outcome.http_ms,
            parse_ms=outcome.parse_ms,
            prompt_tokens=outcome.prompt_tokens,
            completion_tokens=outcome.completion_tokens,
        )
        self._publish_decision(job, decision, trace_id)

        log_fn = (
            logger.info
            if decision.error_class in (ErrorClass.NONE, ErrorClass.LOW_CONFIDENCE)
            else logger.warning
        )
        log_fn(
            "LLM decision completed: pair=%s candle_ts=%s trace_id=%s candidate=%s "
            "action=%s conf=%.2f risk_scale=%.2f actionable=%s error=%s http=%s "
            "wait_ms=%.1f http_ms=%.1f parse_ms=%.1f total_ms=%.1f tok=%d/%d provider=%s%s",
            job.pair,
            job.candle_ts,
            trace_id,
            job.candidate_side or "none",
            decision.action,
            decision.confidence,
            decision.risk_scale,
            decision.is_actionable,
            decision.error_class.value,
            outcome.http_status,
            queue_wait_ms,
            outcome.http_ms,
            outcome.parse_ms,
            queue_wait_ms + outcome.http_ms + outcome.parse_ms,
            outcome.prompt_tokens,
            outcome.completion_tokens,
            provider.name,
            f" detail={outcome.error_detail}" if outcome.error_detail else "",
        )

    def _publish_decision(self, job: _InferenceJob, decision: LLMDecision, trace_id: str) -> None:
        """Publish `decision` to DataProvider without letting an older candle overwrite a newer."""
        existing = self._dp._get_all_llm_decisions().get(job.pair)
        if (
            existing is not None
            and existing.candle_ts is not None
            and job.candle_ts is not None
            and job.candle_ts < existing.candle_ts
        ):
            logger.warning(
                "LLM late decision discarded (superseded in cache): pair=%s trace_id=%s "
                "job_candle_ts=%s cached_candle_ts=%s action=%s error=%s",
                job.pair,
                trace_id,
                job.candle_ts,
                existing.candle_ts,
                decision.action,
                decision.error_class.value,
            )
            return
        latest_ts = self._latest_analyzed_candle_ts(job.pair, job.timeframe)
        if latest_ts is not None and job.candle_ts is not None and job.candle_ts < latest_ts:
            logger.warning(
                "LLM decision arrived after candle rollover: pair=%s trace_id=%s "
                "job_candle_ts=%s latest_candle_ts=%s action=%s "
                "(persisted; gated by candle_ts)",
                job.pair,
                trace_id,
                job.candle_ts,
                latest_ts,
                decision.action,
            )
        self._dp._set_llm_decision(job.pair, decision)

    def _handle_outcome(
        self,
        *,
        job: _InferenceJob,
        trace_id: str,
        provider: ProviderRuntimeConfig,
        prompt: PromptBundle,
        outcome: Any,
    ) -> LLMDecision:
        if outcome.error_class in (ErrorClass.NONE, ErrorClass.LOW_CONFIDENCE):
            self._consecutive_schema_errors = 0
            if self._breaker.record_success():
                self._emit_alert(
                    "circuit_recovered",
                    f"Provider（{provider.name}）已恢复正常，熔断器已闭合。",
                )
            payload = outcome.payload
            is_low = outcome.error_class == ErrorClass.LOW_CONFIDENCE
            return LLMDecision(
                pair=job.pair,
                action="hold" if is_low else payload.action,
                confidence=payload.confidence,
                risk_scale=0.0 if (is_low or payload.action == "hold") else payload.risk_scale,
                reason=outcome.error_detail if is_low else payload.reason,
                trace_id=trace_id,
                timestamp_utc=datetime.now(UTC),
                candle_ts=job.candle_ts,
                prompt_version=prompt.version,
                prompt_hash=prompt.prompt_hash,
                provider_id=provider.id,
                error_class=outcome.error_class,
                is_actionable=not is_low,
            )

        if outcome.error_class in (
            ErrorClass.INVALID_JSON,
            ErrorClass.SCHEMA_VALIDATION_ERROR,
            ErrorClass.THINKING_TRUNCATED,
        ):
            self._consecutive_schema_errors += 1
            if self._consecutive_schema_errors >= 3:
                self._emit_alert(
                    "schema_errors",
                    f"连续 {self._consecutive_schema_errors} 次输出解析失败"
                    f"（{outcome.error_class.value}）：{outcome.error_detail}",
                )
        if self._breaker.record_failure():
            self._emit_alert(
                "circuit_opened",
                f"Provider（{provider.name}）连续失败触发熔断（{outcome.error_class.value}），"
                f"已自动降级为禁止新开仓并保留交易所止损：{outcome.error_detail}",
            )

        return LLMDecision.degraded(
            pair=job.pair,
            error_class=outcome.error_class,
            reason=outcome.error_detail,
            trace_id=trace_id,
            candle_ts=job.candle_ts,
            prompt_version=prompt.version,
            prompt_hash=prompt.prompt_hash,
            provider_id=provider.id,
        )

    async def _persist_audit(
        self,
        *,
        trace_id: str,
        job: _InferenceJob,
        provider: ProviderRuntimeConfig,
        prompt: PromptBundle,
        rendered_system: str,
        rendered_user: str,
        thinking_text: str,
        raw_output: str,
        parsed_decision: dict[str, Any] | None,
        decision: LLMDecision,
        error_detail: str,
        http_status: int | None,
        queue_wait_ms: float,
        http_ms: float,
        parse_ms: float,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        record = {
            "trace_id": trace_id,
            "ts_utc": decision.timestamp_utc.isoformat(),
            "pair": job.pair,
            "timeframe": job.timeframe,
            "candle_ts": job.candle_ts,
            "provider_id": provider.id,
            "prompt_version_id": prompt.id,
            "prompt_hash": prompt.prompt_hash,
            "input_snapshot": job.snapshot,
            "rendered_system": rendered_system,
            "rendered_user": rendered_user,
            "thinking_text": thinking_text,
            "raw_output": raw_output,
            "parsed_decision": parsed_decision,
            "action": decision.action,
            "confidence": decision.confidence,
            "risk_scale": decision.risk_scale,
            "error_class": decision.error_class.value,
            "error_detail": error_detail,
            "http_status": http_status,
            "queue_wait_ms": queue_wait_ms,
            "http_ms": http_ms,
            "parse_ms": parse_ms,
            "total_ms": round(queue_wait_ms + http_ms + parse_ms, 2),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "was_entry_candidate": bool(job.candidate_side),
            "gate_outcome": "none",
            "candidate_side": job.candidate_side,
            "ref_price": job.ref_price,
            "linked_trade_id": None,
        }
        await asyncio.to_thread(self.store.insert_audit_log, record)

    # --- Synchronous Status & Probe Helpers (for RPC / Telegram) ---

    def get_status(self) -> LLMStatusOut:
        stats = self.store.get_recent_1h_stats()
        active_prov_out = None
        active_prompt_ref = None
        with self._state_lock:
            prov = self._active_provider
            prompt = self._active_prompt
        if prov is not None:
            active_prov_out = self.store.get_provider(prov.id)
        if prompt is not None:
            active_prompt_ref = ActivePromptRef(
                id=prompt.id,
                profile=prompt.profile,
                version=prompt.version,
                prompt_hash=prompt.prompt_hash,
            )

        now = datetime.now(UTC)
        default_tf = str(self._config.get("timeframe") or "5m")
        pair_freshness: list[PairFreshnessOut] = []
        for pair, dec in sorted(self._dp._get_all_llm_decisions().items()):
            age = round(dec.age_secs(now), 2)
            latest_ts = self._latest_analyzed_candle_ts(pair, default_tf)
            candle_mismatch = latest_ts is not None and dec.candle_ts != latest_ts
            stale = age > self._ttl_secs or candle_mismatch
            pair_freshness.append(
                PairFreshnessOut(
                    pair=pair,
                    last_candle_ts=dec.candle_ts,
                    age_secs=age,
                    action=dec.action,
                    confidence=dec.confidence,
                    is_actionable=dec.is_actionable and not stale,
                    error_class=ErrorClass.STALE_TTL.value if stale else dec.error_class.value,
                )
            )

        return LLMStatusOut(
            enabled=True,
            runtime_attached=True,
            circuit_state=self._breaker.state.value,
            consecutive_failures=self._breaker.consecutive_failures,
            active_provider=active_prov_out,
            active_prompt=active_prompt_ref,
            latency_p50_ms=stats["latency_p50_ms"],
            latency_p95_ms=stats["latency_p95_ms"],
            total_requests_1h=stats["total_requests_1h"],
            error_rate_1h=stats["error_rate_1h"],
            error_counts_1h=stats["error_counts_1h"],
            pair_freshness=pair_freshness,
        )

    def probe_active_provider_sync(self) -> dict[str, Any]:
        """Run a bounded live health check on the active provider via the worker loop."""
        with self._state_lock:
            prov = self._active_provider
        if prov is None:
            return {
                "ok": False,
                "http_status": None,
                "latency_ms": 0.0,
                "model": "",
                "error_class": ErrorClass.UNAVAILABLE.value,
                "message": "当前未配置激活的 LLM Provider。",
                "json_supported": False,
            }
        if not self._loop or self._loop.is_closed():
            return {
                "ok": False,
                "http_status": None,
                "latency_ms": 0.0,
                "model": prov.model,
                "error_class": ErrorClass.UNAVAILABLE.value,
                "message": "LLM 后台事件循环未运行。",
                "json_supported": False,
            }
        fut = asyncio.run_coroutine_threadsafe(self._client.probe_provider(prov), self._loop)
        return fut.result(timeout=25.0)
