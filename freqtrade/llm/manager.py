# ruff: noqa: RUF001
"""Isolated multi-provider async LLM runtime manager with parallel council and halt engine."""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from collections.abc import Callable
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
from freqtrade.exchange import timeframe_to_seconds
from freqtrade.llm.attribution import ForwardReturnMaterializer, OrderAttributionReconciler
from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
from freqtrade.llm.client import OpenAICompatClient, ProviderRuntimeConfig
from freqtrade.llm.council import (
    CouncilCoordinator,
    CouncilJobSnapshot,
    RoleBinding,
    RoleExecutionOutcome,
    classify_heterogeneity,
)
from freqtrade.llm.crypto import SecretBox
from freqtrade.llm.eval_runner import MIN_LIVE_CERT_SAMPLES
from freqtrade.llm.halt import HaltEvaluator
from freqtrade.llm.prompts import (
    PromptBundle,
    compute_activation_key,
    normalize_endpoint_scope,
)
from freqtrade.llm.ssrf import DEFAULT_ALLOWED_URL_PATTERNS, SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    AccountPnLSnapshot,
    ActivePromptRef,
    AgentMode,
    CircuitState,
    ErrorClass,
    ExecutionStatus,
    ForwardStatus,
    HeterogeneityStatus,
    HumanDecision,
    LLMAction,
    LLMDecision,
    LLMRole,
    LLMStatusOut,
    PairFreshnessOut,
    PreflightInvariantOut,
    ReconciliationBatchDTO,
    RiskEpochOut,
)


logger = logging.getLogger(__name__)

_SAME_MODEL_SEMAPHORE_CAP = 2
_STATE_SYNC_INTERVAL_SECS = 5.0
_MAINTENANCE_INTERVAL_SECS = 60.0
_PRUNE_INTERVAL_SECS = 86_400.0
_RISK_QUOTA_WARN_RATIO = 0.85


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
        audit_retention_days=int(llm_cfg.get("audit_retention_days", 30)),
    )
    store.bootstrap_defaults(llm_cfg, user_data_dir)
    return store


def _safe_timeframe_secs(timeframe: str) -> int:
    try:
        secs = int(timeframe_to_seconds(timeframe))
        return secs if secs > 0 else 300
    except Exception:
        return 300


@dataclass(slots=True)
class _InferenceJob:
    pair: str
    timeframe: str
    candle_ts: int | None
    snapshot: dict[str, Any]
    enqueued_mono: float
    candidate_side: str
    ref_price: float | None
    job_id: str = ""
    run_id: str = ""
    quant_strategy: str = ""
    agent_mode: AgentMode = AgentMode.SINGLE
    risk_epoch_id: int | None = None
    binding_epoch: int = 1
    bindings: dict[LLMRole, RoleBinding] | None = None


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


def _is_live_mode(config: Config) -> bool:
    raw_rm = config.get("runmode")
    rm_val = raw_rm.value if isinstance(raw_rm, RunMode) else str(raw_rm or "").lower()
    if rm_val == RunMode.LIVE.value:
        return True
    if rm_val == RunMode.DRY_RUN.value:
        return False
    return config.get("dry_run") is False


def _binding_activation_key(
    *,
    quant_strategy: str,
    timeframe: str,
    binding: RoleBinding,
) -> str:
    eff_max_tokens = min(int(binding.prompt.max_tokens), int(binding.provider.max_tokens))
    return compute_activation_key(
        quant_strategy=quant_strategy,
        timeframe=timeframe,
        prompt_hash=binding.prompt.prompt_hash,
        resolved_model_id=binding.provider.model.strip(),
        provider_endpoint_scope=normalize_endpoint_scope(binding.provider.base_url),
        response_format_mode=binding.provider.response_format_mode,
        send_chat_template_kwargs=binding.provider.send_chat_template_kwargs,
        effective_max_tokens=eff_max_tokens,
        role=binding.role,
    )


class LLMManager:
    """Isolated multi-provider async worker managing council inference, halt engine, and WAL."""

    def __init__(
        self,
        config: Config,
        dataprovider: DataProvider,
        rpc: Any | None = None,
        *,
        store: LLMStore | None = None,
        client: OpenAICompatClient | None = None,
        client_factory: Callable[[str], OpenAICompatClient] | None = None,
    ) -> None:
        self._config = config
        self._llm_cfg = config.get("llm", {})
        self._dp = dataprovider
        self._rpc = rpc
        self._ssrf_policy = build_ssrf_policy(config)
        self.store = store or create_llm_store(config)
        self._injected_client = client
        self._client_factory = client_factory
        self._clients: dict[str, OpenAICompatClient] = {}

        self._quant_strategy: str | None = str(config.get("strategy") or "").strip() or None
        self._default_timeframe: str = str(config.get("timeframe") or "5m")
        self._ttl_secs = float(self._llm_cfg.get("decision_ttl_secs", 300.0))
        self._min_confidence = float(self._llm_cfg.get("min_confidence", 0.55))
        self._min_refresh_secs: float | None = (
            float(self._llm_cfg["min_refresh_secs"])
            if self._llm_cfg.get("min_refresh_secs") is not None
            else None
        )
        self._open_pos_cooldown_secs = float(
            self._llm_cfg.get("open_position_cooldown_secs", 0.0)
        )
        raw_trigger = self._llm_cfg.get("trigger_mode")
        if raw_trigger is not None:
            self._trigger_mode = str(raw_trigger).strip().lower()
        else:
            # Default candidate_or_open when strategy is configured; keep "all" for legacy tests
            self._trigger_mode = "candidate_or_open" if self._quant_strategy else "all"

        self._max_concurrency = max(1, min(4, int(self._llm_cfg.get("max_concurrency", 2))))
        self._cb_threshold = int(self._llm_cfg.get("circuit_failure_threshold", 3))
        self._cb_cooldown = float(self._llm_cfg.get("circuit_cooldown_secs", 60.0))
        self._state_sync_interval = float(
            self._llm_cfg.get("state_sync_interval_secs", _STATE_SYNC_INTERVAL_SECS)
        )
        self._maintenance_interval = float(
            self._llm_cfg.get("maintenance_interval_secs", _MAINTENANCE_INTERVAL_SECS)
        )

        # Per-provider isolated breakers, budgets, and same_model_diff_prompt semaphores
        self._breakers: dict[str, CircuitBreaker] = {}
        self._budgets: dict[str, UsageBudgetGuard] = {}
        self._provider_urls: dict[str, str] = {}
        self._provider_sems: dict[str, asyncio.Semaphore] = {}
        self._fallback_breaker = CircuitBreaker(
            failure_threshold=self._cb_threshold,
            cooldown_secs=self._cb_cooldown,
        )
        self._fallback_budget = UsageBudgetGuard()
        self._alert_cache: TTLCache[str, bool] = TTLCache(
            maxsize=64,
            ttl=float(self._llm_cfg.get("alert_cooldown_secs", 900.0)),
        )

        self._state_lock = threading.RLock()
        self._agent_mode: AgentMode = AgentMode.SINGLE
        self._binding_epoch: int = 1
        self._last_state_version: tuple[int, str] = (1, "")
        self._bindings: dict[LLMRole, RoleBinding] = {}
        self._using_2d_bindings: bool = False
        self._active_provider: ProviderRuntimeConfig | None = None
        self._active_prompt: PromptBundle | None = None
        self._last_enqueued_key: dict[str, tuple[int | None, str, str, float]] = {}
        self._pending_jobs: dict[str, _InferenceJob] = {}
        self._in_flight_registry: dict[tuple[str, int], tuple[str, int, float]] = {}
        self._in_flight_count = 0
        self._stopping = False
        self._void_entries_cb: Callable[[], Any] | None = None

        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_ready = threading.Event()
        self._wakeup_event: asyncio.Event | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._thread: threading.Thread | None = None

        # Run one-shot legacy binding migration when started with a valid strategy name
        if self._quant_strategy:
            self.store.ensure_legacy_strategy_binding(
                self._quant_strategy, self._default_timeframe
            )

        self._halt = HaltEvaluator(
            store=self.store,
            config=self._config,
            rpc=self._rpc,
            on_halt_void_entries=self._handle_halt_void_entries,
        )
        self._reconciler = OrderAttributionReconciler(self.store)
        self._materializer = ForwardReturnMaterializer(self.store, self._config, self._dp)
        self._council = CouncilCoordinator(
            get_client=self._get_provider_client,
            get_breaker=self._get_provider_breaker,
            get_budget=self._get_provider_budget,
            get_provider_semaphore=self._get_provider_semaphore,
            get_current_epoch=self._get_current_epoch_tuple,
            on_role_audit=self._persist_role_audit,
            on_role_telemetry=self._handle_role_telemetry,
            on_clear_in_flight=self._clear_snapshot_in_flight,
            min_confidence=self._min_confidence,
        )

        self.reload_runtime_state()
        self._dp._set_llm_ttl(self._ttl_secs)
        self._dp._set_llm_gate_recorder(self.record_gate_outcome)
        halt_setter = getattr(self._dp, "_set_llm_halt_checker", None)
        if callable(halt_setter):
            halt_setter(self.is_entry_halted)

        self._hydrate_recent_decisions()
        raw_rm = config.get("runmode")
        rm_str = raw_rm.value if isinstance(raw_rm, RunMode) else str(raw_rm or "unknown")
        prov = self._active_provider
        prompt = self._active_prompt
        logger.info(
            "LLMManager initialized: runmode=%s strategy=%s mode=%s epoch=%d audit_db=%s "
            "provider=%s model=%s prompt=%s@%s hash=%s ttl_secs=%.1f max_concurrency=%d",
            rm_str,
            self._quant_strategy or "none",
            self._agent_mode.value,
            self._binding_epoch,
            self.store.db_path,
            prov.name if prov else "none",
            prov.model if prov else "none",
            prompt.profile if prompt else "none",
            prompt.version if prompt else "none",
            prompt.prompt_hash[:8] if prompt else "none",
            self._ttl_secs,
            self._max_concurrency,
        )
        self._start()

    # --- Backward-Compatible Breaker / Budget Properties ---

    @property
    def _breaker(self) -> CircuitBreaker:
        with self._state_lock:
            if self._active_provider is not None:
                return self._get_provider_breaker(self._active_provider.id)
            return self._fallback_breaker

    @property
    def _budget(self) -> UsageBudgetGuard:
        with self._state_lock:
            if self._active_provider is not None:
                return self._get_provider_budget(self._active_provider.id)
            return self._fallback_budget

    @property
    def halt_lock(self) -> threading.RLock:
        return self._halt.halt_lock

    @property
    def halt_evaluator(self) -> HaltEvaluator:
        return self._halt

    @property
    def current_binding_epoch(self) -> int:
        with self._state_lock:
            return self._binding_epoch

    @property
    def agent_mode(self) -> AgentMode:
        with self._state_lock:
            return self._agent_mode

    # --- Per-Provider Isolated Resource Accessors ---

    def _get_provider_client(self, provider_id: str) -> OpenAICompatClient:
        if self._injected_client is not None:
            return self._injected_client
        with self._state_lock:
            existing = self._clients.get(provider_id)
            if existing is not None:
                return existing
            created = (
                self._client_factory(provider_id)
                if self._client_factory is not None
                else OpenAICompatClient(ssrf_policy=self._ssrf_policy)
            )
            self._clients[provider_id] = created
            return created

    def _get_provider_breaker(self, provider_id: str) -> CircuitBreaker:
        with self._state_lock:
            brk = self._breakers.get(provider_id)
            if brk is None:
                brk = CircuitBreaker(
                    failure_threshold=self._cb_threshold,
                    cooldown_secs=self._cb_cooldown,
                )
                self._breakers[provider_id] = brk
            return brk

    def _get_provider_budget(self, provider_id: str) -> UsageBudgetGuard:
        with self._state_lock:
            b = self._budgets.get(provider_id)
            if b is None:
                b = UsageBudgetGuard()
                self._budgets[provider_id] = b
            return b

    def _get_provider_semaphore(self, provider_id: str) -> asyncio.Semaphore:
        sem = self._provider_sems.get(provider_id)
        if sem is None:
            sem = asyncio.Semaphore(_SAME_MODEL_SEMAPHORE_CAP)
            self._provider_sems[provider_id] = sem
        return sem

    def get_provider_circuit_state(self, provider_id: str) -> CircuitState:
        return self._get_provider_breaker(provider_id).state

    def get_provider_consecutive_failures(self, provider_id: str) -> int:
        return int(self._get_provider_breaker(provider_id).consecutive_failures)

    def get_provider_usage_snapshot(self, provider_id: str) -> dict[str, Any]:
        return self._get_provider_budget(provider_id).get_usage_snapshot()

    def _get_current_epoch_tuple(self) -> tuple[int | None, int]:
        with self._state_lock:
            b_epoch = self._binding_epoch
        return self._halt.active_epoch_id, b_epoch

    # --- Halt & Reconciliation Hooks ---

    def set_void_entries_callback(self, callback: Callable[[], Any] | None) -> None:
        with self._state_lock:
            self._void_entries_cb = callback

    def _handle_halt_void_entries(self) -> None:
        cb = self._void_entries_cb
        if cb is None:
            return
        voided = cb()
        if isinstance(voided, list):
            for item in voided:
                if isinstance(item, dict):
                    run_id = str(item.get("run_id") or "")
                    sig_id = str(item.get("signal_id") or "") or None
                    self.store.update_decision_run_human_decision(
                        run_id,
                        HumanDecision.VOIDED_BY_HALT.value,
                        approval_signal_id=sig_id,
                    )
                elif isinstance(item, str) and item:
                    self.store.update_decision_run_human_decision(
                        "",
                        HumanDecision.VOIDED_BY_HALT.value,
                        approval_signal_id=item,
                    )

    def is_entry_halted(self) -> bool:
        return self._halt.is_halted()

    def on_account_snapshot(
        self,
        snapshot: AccountPnLSnapshot,
        *,
        on_trade_close: bool = False,
    ) -> bool:
        return self._halt.evaluate_snapshot(snapshot, on_trade_close=on_trade_close)

    def resume_from_halt(
        self,
        audit_reason: str,
        snapshot: AccountPnLSnapshot,
        confirmed_capital: float,
    ) -> RiskEpochOut:
        return self._halt.resume_with_epoch(audit_reason, snapshot, confirmed_capital)

    def reconcile_order_attributions(self, batch_dto: ReconciliationBatchDTO) -> dict[str, int]:
        return self._reconciler.reconcile_batch(batch_dto)

    def record_order_attribution(self, record: dict[str, Any]) -> None:
        if self._loop and not self._loop.is_closed():
            self._dispatch_bg_sync(self.store.upsert_order_attribution, record)
        else:
            self.store.upsert_order_attribution(record)

    # --- Hydration & Candle Helpers ---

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

    # --- Thread & Event Loop Lifecycle ---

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

        for coro in (
            self._dispatcher_loop(),
            self._state_sync_loop(),
            self._maintenance_loop(),
        ):
            task = loop.create_task(coro)
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)

        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                loop.run_until_complete(self._council.shutdown())
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                clients_to_close = list(self._clients.values())
                if self._injected_client is not None:
                    clients_to_close.append(self._injected_client)
                for cli in clients_to_close:
                    loop.run_until_complete(cli.aclose())
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                logger.exception("关闭 LLM 事件循环时发生异常")
            finally:
                loop.close()
                self._loop_ready.clear()

    def shutdown(self) -> None:
        """Stop background thread, close all httpx clients, WAL SQLite writer, and event loop."""
        with self._state_lock:
            if self._stopping:
                return
            self._stopping = True
            self._pending_jobs.clear()
            self._in_flight_registry.clear()

        self._dp._set_llm_gate_recorder(None)
        halt_setter = getattr(self._dp, "_set_llm_halt_checker", None)
        if callable(halt_setter):
            halt_setter(None)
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

    # --- Hot Reload, Split-Brain Sync & Active URLs ---

    def _load_bindings_from_store(
        self,
        strategy: str | None,
    ) -> tuple[dict[LLMRole, RoleBinding], bool]:
        bindings: dict[LLMRole, RoleBinding] = {}
        if strategy:
            rows = self.store.list_strategy_bindings(strategy)
            for row in rows:
                if not row.get("enabled"):
                    continue
                role = LLMRole(str(row["role"]))
                prov = self.store.get_provider_runtime(str(row["provider_id"]))
                prompt = self.store.get_prompt_bundle(str(row["prompt_version_id"]))
                if prov is not None and prompt is not None:
                    bindings[role] = RoleBinding(role=role, provider=prov, prompt=prompt)

        if bindings:
            return bindings, True

        # Legacy fallback when no 2D strategy binding exists yet
        prov = self.store.get_provider_runtime()
        prompt = self.store.get_active_prompt_bundle()
        if prov is not None and prompt is not None:
            bindings[LLMRole.REVIEWER] = RoleBinding(
                role=LLMRole.REVIEWER, provider=prov, prompt=prompt
            )
        return bindings, False

    def reload_runtime_state(self) -> dict[str, Any]:
        """Atomically refresh agent_mode, binding_epoch, 2D bindings, and per-provider budgets."""
        runtime_state = self.store.get_runtime_state()
        mode = AgentMode(str(runtime_state.get("agent_mode") or AgentMode.SINGLE.value))
        binding_epoch = int(runtime_state.get("binding_epoch") or 1)
        updated_at = str(runtime_state.get("updated_at") or "")

        bindings, using_2d = self._load_bindings_from_store(self._quant_strategy)

        # Hydrate per-provider UTC-day usage from SQLite before taking _state_lock
        usage_by_pid: dict[str, dict[str, Any]] = {}
        for rb in bindings.values():
            pid = rb.provider.id
            if pid not in usage_by_pid:
                usage_by_pid[pid] = self.store.get_provider_today_usage(pid)

        rev_binding = bindings.get(LLMRole.REVIEWER)
        prov = rev_binding.provider if rev_binding else None
        prompt = rev_binding.prompt if rev_binding else None

        with self._state_lock:
            prev_prompt_hash = self._active_prompt.prompt_hash if self._active_prompt else None
            changed_provider = (
                self._active_provider is None
                or prov is None
                or self._active_provider.id != prov.id
                or self._active_provider.base_url != prov.base_url
            )
            changed_prompt = (prompt.prompt_hash if prompt else None) != prev_prompt_hash

            self._agent_mode = mode
            self._binding_epoch = binding_epoch
            self._last_state_version = (binding_epoch, updated_at)
            self._bindings = dict(bindings)
            self._using_2d_bindings = using_2d
            self._active_provider = prov
            self._active_prompt = prompt

            for rb in bindings.values():
                pid = rb.provider.id
                prev_url = self._provider_urls.get(pid)
                brk = self._get_provider_breaker(pid)
                if prev_url is not None and prev_url != rb.provider.base_url:
                    brk.reset()
                self._provider_urls[pid] = rb.provider.base_url

                budget = self._get_provider_budget(pid)
                budget.configure(
                    rpm_limit=rb.provider.rpm_limit,
                    daily_token_limit=rb.provider.daily_token_limit,
                )
                usage = usage_by_pid[pid]
                budget.hydrate_today(
                    requests_used=int(usage["requests_used"]),
                    tokens_used=int(usage["tokens_used"]),
                    utc_day=str(usage["utc_day"]),
                )

            if changed_provider and prov is not None:
                self._get_provider_breaker(prov.id).reset()

        self._halt.sync_binding_epoch(binding_epoch)
        if prev_prompt_hash is not None and (changed_provider or changed_prompt):
            logger.info(
                "LLM runtime state reloaded: mode=%s epoch=%d provider=%s prompt=%s@%s",
                mode.value,
                binding_epoch,
                prov.name if prov else "none",
                prompt.profile if prompt else "none",
                prompt.version if prompt else "none",
            )
        return {
            "agent_mode": mode,
            "binding_epoch": binding_epoch,
            "bindings": bindings,
            "using_2d_bindings": using_2d,
        }

    def reload_active_state(self) -> tuple[ProviderRuntimeConfig | None, PromptBundle | None]:
        """Backward-compatible wrapper delegating to reload_runtime_state()."""
        self.reload_runtime_state()
        with self._state_lock:
            return self._active_provider, self._active_prompt

    def is_live_busy(self) -> bool:
        with self._state_lock:
            return self._in_flight_count > 0 or bool(self._pending_jobs)

    def active_base_urls(self) -> set[str]:
        """Return set of active provider base_urls for all currently bound roles."""
        with self._state_lock:
            urls: set[str] = set()
            rev = self._bindings.get(LLMRole.REVIEWER)
            if rev is not None and rev.provider.base_url:
                urls.add(rev.provider.base_url)
            if self._agent_mode == AgentMode.MULTI:
                cri = self._bindings.get(LLMRole.CRITIC)
                if cri is not None and cri.provider.base_url:
                    urls.add(cri.provider.base_url)
            return urls

    def active_base_url(self) -> str | None:
        """Backward-compatible single active base_url wrapper."""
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

    # --- PENDING_IN_FLIGHT CAS ---

    def _mark_in_flight(
        self,
        pair: str,
        candle_ts: int | None,
        job_id: str,
        binding_epoch: int,
    ) -> None:
        if candle_ts is None:
            return
        deadline = time.monotonic() + self._ttl_secs
        with self._state_lock:
            self._in_flight_registry[(pair, candle_ts)] = (job_id, binding_epoch, deadline)
        dp_mark = getattr(self._dp, "mark_llm_in_flight", None)
        if callable(dp_mark):
            dp_mark(pair, candle_ts, job_id, binding_epoch, deadline)

    def _clear_in_flight(self, pair: str, candle_ts: int | None, job_id: str) -> None:
        if candle_ts is None:
            return
        with self._state_lock:
            cur = self._in_flight_registry.get((pair, candle_ts))
            if cur is not None and cur[0] == job_id:
                self._in_flight_registry.pop((pair, candle_ts), None)
        dp_clear = getattr(self._dp, "clear_llm_in_flight", None)
        if callable(dp_clear):
            dp_clear(pair, candle_ts, job_id)

    def _clear_snapshot_in_flight(self, snapshot: CouncilJobSnapshot) -> None:
        self._clear_in_flight(snapshot.pair, snapshot.candle_ts, snapshot.job_id)

    def is_pair_in_flight(self, pair: str, candle_ts: int) -> bool:
        now = time.monotonic()
        with self._state_lock:
            entry = self._in_flight_registry.get((pair, candle_ts))
            if entry is None:
                return False
            if now > entry[2]:
                self._in_flight_registry.pop((pair, candle_ts), None)
                return False
            return True

    # --- Non-Blocking Main-Thread Hooks ---

    def _should_skip_by_trigger_mode(
        self,
        *,
        cand_side: str,
        open_trade: Any | None,
        prev: tuple[int | None, str, str, float] | None,
        now_mono: float,
    ) -> bool:
        if self._trigger_mode != "candidate_or_open":
            return False
        if cand_side in ("long", "short"):
            return False
        if open_trade is None:
            return True
        return bool(
            self._open_pos_cooldown_secs > 0.0
            and prev is not None
            and (now_mono - prev[3]) < self._open_pos_cooldown_secs
        )

    def enqueue_pairs(
        self,
        pairs: list[str],
        timeframe: str,
        open_trades: list[Any] | None = None,
    ) -> int:
        """Non-blocking O(1) enqueue with frozen epoch/binding snapshot and candle+prompt dedup."""
        with self._state_lock:
            if self._stopping or LLMRole.REVIEWER not in self._bindings:
                return 0
            agent_mode = self._agent_mode
            binding_epoch = self._binding_epoch
            bindings_snap = dict(self._bindings)
            rev_hash = bindings_snap[LLMRole.REVIEWER].prompt.prompt_hash
            cri_hash = (
                bindings_snap[LLMRole.CRITIC].prompt.prompt_hash
                if LLMRole.CRITIC in bindings_snap and agent_mode == AgentMode.MULTI
                else ""
            )
            dedup_hash = f"{rev_hash}:{cri_hash}" if cri_hash else rev_hash
        risk_epoch_id = self._halt.active_epoch_id
        quant_strategy = self._quant_strategy or ""

        trade_by_pair = {getattr(t, "pair", ""): t for t in (open_trades or [])}
        now_mono = time.monotonic()
        enqueued = 0

        for pair in pairs:
            open_trade = trade_by_pair.get(pair)
            candle_ts, snapshot, cand_side, ref_price = _extract_pair_snapshot(
                self._dp, pair, timeframe, open_trade=open_trade
            )
            if not snapshot:
                continue

            pos_sig = str(snapshot.get("position_side", "flat"))
            with self._state_lock:
                prev = self._last_enqueued_key.get(pair)

            if self._should_skip_by_trigger_mode(
                cand_side=cand_side,
                open_trade=open_trade,
                prev=prev,
                now_mono=now_mono,
            ):
                continue

            if prev is not None:
                prev_ts, prev_hash, prev_pos, prev_mono = prev
                same_candle = (
                    prev_ts == candle_ts and prev_hash == dedup_hash and prev_pos == pos_sig
                )
                if same_candle and (
                    self._min_refresh_secs is None
                    or (now_mono - prev_mono) < self._min_refresh_secs
                ):
                    continue

            job_id = uuid4().hex[:12]
            run_id = uuid4().hex
            job = _InferenceJob(
                pair=pair,
                timeframe=timeframe,
                candle_ts=candle_ts,
                snapshot=snapshot,
                enqueued_mono=now_mono,
                candidate_side=cand_side,
                ref_price=ref_price,
                job_id=job_id,
                run_id=run_id,
                quant_strategy=quant_strategy,
                agent_mode=agent_mode,
                risk_epoch_id=risk_epoch_id,
                binding_epoch=binding_epoch,
                bindings=bindings_snap,
            )
            with self._state_lock:
                self._last_enqueued_key[pair] = (candle_ts, dedup_hash, pos_sig, now_mono)
                self._pending_jobs[pair] = job
            self._mark_in_flight(pair, candle_ts, job_id, binding_epoch)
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
        if not trace_id:
            return
        self._dispatch_bg_sync(
            self.store.update_audit_gate_outcome,
            trace_id,
            was_entry_candidate=was_entry_candidate,
            gate_outcome=gate_outcome,
            candidate_side=candidate_side,
            ref_price=ref_price,
        )

    def link_trade(self, pair: str, trade_id: int, trace_id: str | None = None) -> None:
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
        self._dispatch_bg_sync(self.store.link_audit_trade, tid, trade_id)

    def _dispatch_bg_sync(self, fn: Any, *args: Any, **kwargs: Any) -> None:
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

    # --- Async Background Loops ---

    async def _state_sync_loop(self) -> None:
        while True:
            await asyncio.sleep(self._state_sync_interval)
            try:
                version = await asyncio.to_thread(self.store.get_runtime_state_version)
                with self._state_lock:
                    changed = version != self._last_state_version
                if changed:
                    await asyncio.to_thread(self.reload_runtime_state)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("5s 运行态版本同步检查失败，将于下周期重试。", exc_info=True)

    async def _maintenance_loop(self) -> None:
        last_prune_mono = time.monotonic()
        while True:
            await asyncio.sleep(self._maintenance_interval)
            try:
                await asyncio.to_thread(self._materializer.materialize_pending)
                now_mono = time.monotonic()
                if (now_mono - last_prune_mono) >= _PRUNE_INTERVAL_SECS:
                    pruned = await asyncio.to_thread(self.store.prune_audit_logs)
                    last_prune_mono = now_mono
                    if pruned > 0:
                        logger.info("LLM 每日审计清理完成：已清理 %d 条过期记录。", pruned)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug(
                    "LLM 后台维护循环（前向收益物化/审计清理）异常，已忽略。", exc_info=True
                )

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

    def _build_snapshot_from_job(self, job: _InferenceJob) -> CouncilJobSnapshot:
        with self._state_lock:
            bindings = dict(job.bindings) if job.bindings is not None else dict(self._bindings)
            agent_mode = job.agent_mode if job.bindings is not None else self._agent_mode
            binding_epoch = job.binding_epoch if job.bindings is not None else self._binding_epoch
        risk_epoch_id = (
            job.risk_epoch_id if job.bindings is not None else self._halt.active_epoch_id
        )
        return CouncilJobSnapshot(
            job_id=job.job_id or uuid4().hex[:12],
            run_id=job.run_id or uuid4().hex,
            quant_strategy=job.quant_strategy or (self._quant_strategy or ""),
            pair=job.pair,
            timeframe=job.timeframe,
            candle_ts=job.candle_ts,
            agent_mode=agent_mode,
            risk_epoch_id=risk_epoch_id,
            binding_epoch=binding_epoch,
            bindings=bindings,
            feature_packet=job.snapshot,
            candidate_side=job.candidate_side,
            ref_price=job.ref_price,
            enqueued_mono=job.enqueued_mono,
        )

    def _check_live_cert_gate(self, snapshot: CouncilJobSnapshot) -> str | None:
        if (
            not _is_live_mode(self._config)
            or not self._using_2d_bindings
            or not snapshot.quant_strategy
            or snapshot.candidate_side not in ("long", "short")
        ):
            return None

        roles = (
            (LLMRole.REVIEWER, LLMRole.CRITIC)
            if snapshot.agent_mode == AgentMode.MULTI
            else (LLMRole.REVIEWER,)
        )
        for role in roles:
            rb = snapshot.bindings.get(role)
            if rb is None:
                return f"LIVE_BINDING_MISSING:{role.value}"
            act_key = _binding_activation_key(
                quant_strategy=snapshot.quant_strategy,
                timeframe=snapshot.timeframe,
                binding=rb,
            )
            cert = self.store.get_latest_eval_certificate(act_key)
            if cert is None or not cert.passed:
                return f"LIVE_CERT_INVALID:{role.value}"
        return None

    async def _persist_role_audit(
        self,
        snapshot: CouncilJobSnapshot,
        outcome: RoleExecutionOutcome,
    ) -> None:
        record = {
            "trace_id": outcome.trace_id,
            "ts_utc": outcome.timestamp_utc.isoformat(),
            "pair": snapshot.pair,
            "timeframe": snapshot.timeframe,
            "candle_ts": snapshot.candle_ts,
            "provider_id": outcome.provider.id,
            "prompt_version_id": outcome.prompt.id,
            "prompt_hash": outcome.prompt.prompt_hash,
            "input_snapshot": snapshot.feature_packet,
            "rendered_system": outcome.rendered_system,
            "rendered_user": outcome.rendered_user,
            "thinking_text": outcome.thinking_text,
            "raw_output": outcome.raw_output,
            "parsed_decision": outcome.parsed_decision,
            "action": outcome.action,
            "confidence": outcome.confidence,
            "risk_scale": outcome.risk_scale,
            "error_class": outcome.error_class.value,
            "error_detail": outcome.error_detail,
            "http_status": outcome.http_status,
            "queue_wait_ms": outcome.queue_wait_ms,
            "http_ms": outcome.http_ms,
            "parse_ms": outcome.parse_ms,
            "total_ms": round(outcome.queue_wait_ms + outcome.http_ms + outcome.parse_ms, 2),
            "prompt_tokens": outcome.prompt_tokens,
            "completion_tokens": outcome.completion_tokens,
            "was_entry_candidate": snapshot.candidate_side in ("long", "short"),
            "gate_outcome": "none",
            "candidate_side": snapshot.candidate_side,
            "ref_price": snapshot.ref_price,
            "linked_trade_id": None,
            "run_id": snapshot.run_id,
            "role": outcome.role.value,
            "risk_epoch_id": snapshot.risk_epoch_id,
            "provider_model_snapshot": outcome.provider.model,
            "veto": outcome.veto,
            "risk_multiplier": outcome.risk_multiplier,
            "is_truncated": outcome.is_truncated,
            "execution_status": outcome.execution_status.value,
        }
        await asyncio.to_thread(self.store.insert_audit_log, record)

    def _handle_role_telemetry(
        self,
        snapshot: CouncilJobSnapshot,
        outcome: RoleExecutionOutcome,
        epoch_matches: bool,
    ) -> None:
        if outcome.execution_status == ExecutionStatus.COMPLETED and not outcome.is_local_fast_fail:
            breaker = self._get_provider_breaker(outcome.provider.id)
            if outcome.error_class in (ErrorClass.NONE, ErrorClass.LOW_CONFIDENCE):
                if breaker.record_success():
                    self._emit_alert(
                        f"circuit_recovered:{outcome.provider.id}",
                        f"Provider（{outcome.provider.name}）已恢复正常，熔断器已闭合。",
                    )
            else:
                if breaker.record_failure():
                    self._emit_alert(
                        f"circuit_opened:{outcome.provider.id}",
                        f"Provider（{outcome.provider.name}）连续失败触发熔断"
                        f"（{outcome.error_class.value}），"
                        f"已自动降级为禁止新开仓并保留交易所止损：{outcome.error_detail}",
                    )

        if epoch_matches:
            self._halt.record_llm_outcome(
                role=outcome.role.value,
                provider_id=outcome.provider.id,
                prompt_version_id=outcome.prompt.id,
                candle_ts=snapshot.candle_ts,
                error_class=outcome.error_class,
                http_status=outcome.http_status,
                risk_epoch_id=snapshot.risk_epoch_id,
                binding_epoch=snapshot.binding_epoch,
                execution_status=outcome.execution_status,
            )

    async def _persist_decision_run(
        self,
        snapshot: CouncilJobSnapshot,
        verdict: str,
        confidence: float,
        risk_scale: float,
        reason_code: str,
        reviewer_trace_id: str | None,
        critic_trace_id: str | None,
    ) -> None:
        if snapshot.candle_ts is None:
            return
        tf_sec = _safe_timeframe_secs(snapshot.timeframe)
        mature_at_ts = int(snapshot.candle_ts) + 12 * tf_sec
        safe_verdict = verdict if verdict in ("long", "short", "hold") else LLMAction.HOLD.value
        await asyncio.to_thread(
            self.store.insert_decision_run,
            {
                "run_id": snapshot.run_id,
                "ts_utc": datetime.now(UTC).isoformat(),
                "quant_strategy": snapshot.quant_strategy,
                "pair": snapshot.pair,
                "timeframe": snapshot.timeframe,
                "candle_ts": int(snapshot.candle_ts),
                "mature_at_ts": mature_at_ts,
                "agent_mode": snapshot.agent_mode.value,
                "binding_epoch": snapshot.binding_epoch,
                "candidate_side": snapshot.candidate_side,
                "ref_price": snapshot.ref_price,
                "machine_verdict": safe_verdict,
                "final_confidence": confidence,
                "final_risk_scale": risk_scale,
                "reason_code": reason_code,
                "reviewer_trace_id": reviewer_trace_id,
                "critic_trace_id": critic_trace_id,
                "human_decision": HumanDecision.NONE.value,
                "forward_status": ForwardStatus.PENDING.value,
            },
        )

    async def _execute_job(self, job: _InferenceJob) -> None:
        snapshot = self._build_snapshot_from_job(job)
        if LLMRole.REVIEWER not in snapshot.bindings:
            self._clear_snapshot_in_flight(snapshot)
            return

        cert_err = await asyncio.to_thread(self._check_live_cert_gate, snapshot)
        if cert_err is not None:
            self._clear_snapshot_in_flight(snapshot)
            await self._persist_decision_run(
                snapshot,
                verdict=LLMAction.HOLD.value,
                confidence=0.0,
                risk_scale=0.0,
                reason_code=cert_err,
                reviewer_trace_id=None,
                critic_trace_id=None,
            )
            rev_b = snapshot.bindings[LLMRole.REVIEWER]
            dec = LLMDecision.degraded(
                pair=snapshot.pair,
                error_class=ErrorClass.UNAVAILABLE,
                reason=f"实盘评测凭证门禁未通过（{cert_err}），已阻断新开仓。",
                candle_ts=snapshot.candle_ts,
                prompt_version=rev_b.prompt.version,
                prompt_hash=rev_b.prompt.prompt_hash,
                provider_id=rev_b.provider.id,
            )
            self._publish_decision(snapshot, dec)
            return

        result = await self._council.execute(snapshot)
        await self._persist_decision_run(
            snapshot,
            verdict=result.decision.machine_verdict.value,
            confidence=result.decision.final_confidence,
            risk_scale=result.decision.final_risk_scale,
            reason_code=result.decision.reason_code,
            reviewer_trace_id=result.decision.reviewer_trace_id,
            critic_trace_id=result.decision.critic_trace_id,
        )
        self._publish_decision(
            snapshot,
            result.llm_decision,
            council_decision=result.decision,
        )

    def _publish_decision(
        self,
        snapshot: CouncilJobSnapshot,
        decision: LLMDecision,
        council_decision: Any | None = None,
    ) -> None:
        """Publish to DataProvider only if binding_epoch matches and candle is not superseded."""
        with self._state_lock:
            cur_binding_epoch = self._binding_epoch
        if snapshot.binding_epoch != cur_binding_epoch:
            logger.warning(
                "LLM stale-epoch decision discarded: pair=%s run_id=%s job_epoch=%d cur_epoch=%d",
                snapshot.pair,
                snapshot.run_id,
                snapshot.binding_epoch,
                cur_binding_epoch,
            )
            return

        existing = self._dp._get_all_llm_decisions().get(snapshot.pair)
        if (
            existing is not None
            and existing.candle_ts is not None
            and snapshot.candle_ts is not None
            and snapshot.candle_ts < existing.candle_ts
        ):
            logger.warning(
                "LLM late decision discarded (superseded in cache): pair=%s trace_id=%s "
                "job_candle_ts=%s cached_candle_ts=%s action=%s error=%s",
                snapshot.pair,
                decision.trace_id,
                snapshot.candle_ts,
                existing.candle_ts,
                decision.action,
                decision.error_class.value,
            )
            return

        latest_ts = self._latest_analyzed_candle_ts(snapshot.pair, snapshot.timeframe)
        if (
            latest_ts is not None
            and snapshot.candle_ts is not None
            and snapshot.candle_ts < latest_ts
        ):
            logger.warning(
                "LLM decision arrived after candle rollover: pair=%s trace_id=%s "
                "job_candle_ts=%s latest_candle_ts=%s action=%s",
                snapshot.pair,
                decision.trace_id,
                snapshot.candle_ts,
                latest_ts,
                decision.action,
            )
        if council_decision is not None:
            setter = getattr(self._dp, "_set_llm_council_decision", None)
            if callable(setter):
                setter(snapshot.pair, council_decision)
        self._dp._set_llm_decision(snapshot.pair, decision)

    # --- Preflight Invariants & Status / Probe ---

    def _role_invariant(
        self,
        *,
        role: LLMRole,
        strategy: str | None,
        timeframe: str,
        mode: AgentMode,
        bindings: dict[LLMRole, RoleBinding],
        is_live: bool,
    ) -> PreflightInvariantOut:
        if role == LLMRole.CRITIC and mode == AgentMode.SINGLE:
            return PreflightInvariantOut(
                key="critic",
                status="na",
                code="SINGLE_MODE_NA",
                detail="Single 模式下 Critic 不参与",
                link_path="/llm/prompts",
            )

        rb = bindings.get(role)
        if rb is None:
            return PreflightInvariantOut(
                key="reviewer" if role == LLMRole.REVIEWER else "critic",
                status="error",
                code="UNBOUND",
                detail=f"{role.value} 角色尚未绑定 Prompt 与 Provider",
                link_path="/llm/prompts",
            )

        if not strategy:
            return PreflightInvariantOut(
                key="reviewer" if role == LLMRole.REVIEWER else "critic",
                status="ok",
                code="BOUND",
                detail=f"{rb.prompt.profile}@{rb.prompt.version}",
                link_path="/llm/prompts",
            )

        act_key = _binding_activation_key(quant_strategy=strategy, timeframe=timeframe, binding=rb)
        cert = self.store.get_latest_eval_certificate(act_key)
        if cert is not None and cert.passed:
            if cert.source_env == "legacy_migrated":
                return PreflightInvariantOut(
                    key="reviewer" if role == LLMRole.REVIEWER else "critic",
                    status="warn",
                    code="LEGACY_MIGRATED_PENDING_EVAL",
                    detail="历史迁移过渡凭证，建议重新评测",
                    link_path="/llm/prompts",
                )
            if cert.source_env == "cold_start_override":
                scored = self.store.get_scored_sample_count(strategy)
                if scored >= MIN_LIVE_CERT_SAMPLES:
                    return PreflightInvariantOut(
                        key="reviewer" if role == LLMRole.REVIEWER else "critic",
                        status="warn",
                        code="COLD_START_REEVAL_DUE",
                        detail=f"冷启动已满 {scored} 条样本，待重新评测",
                        link_path="/llm/prompts",
                    )
                return PreflightInvariantOut(
                    key="reviewer" if role == LLMRole.REVIEWER else "critic",
                    status="warn",
                    code="COLD_START_OVERRIDE",
                    detail=f"冷启动首发中（{scored}/20 样本）",
                    link_path="/llm/prompts",
                )
            return PreflightInvariantOut(
                key="reviewer" if role == LLMRole.REVIEWER else "critic",
                status="ok",
                code="CERT_PASSED",
                detail=f"凭证有效（{cert.source_env}）",
                link_path="/llm/prompts",
            )

        if is_live:
            return PreflightInvariantOut(
                key="reviewer" if role == LLMRole.REVIEWER else "critic",
                status="error",
                code="CERT_FAILED" if cert is not None else "CERT_MISSING",
                detail="实盘缺少有效 PASS 评测凭证",
                link_path="/llm/prompts",
            )
        return PreflightInvariantOut(
            key="reviewer" if role == LLMRole.REVIEWER else "critic",
            status="ok",
            code="DRYRUN_UNRESTRICTED",
            detail="模拟盘运行中（允许积累样本）",
            link_path="/llm/prompts",
        )

    def _distinct_invariant(
        self,
        mode: AgentMode,
        hetero: HeterogeneityStatus,
    ) -> PreflightInvariantOut:
        if mode == AgentMode.SINGLE:
            return PreflightInvariantOut(
                key="distinct",
                status="na",
                code="SINGLE_MODE_NA",
                detail="Single 模式无需异构校验",
                link_path="/llm/providers",
            )
        if hetero == HeterogeneityStatus.HETEROGENEOUS:
            return PreflightInvariantOut(
                key="distinct",
                status="ok",
                code="HETEROGENEOUS",
                detail="异构双模型",
                link_path="/llm/providers",
            )
        if hetero == HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT:
            return PreflightInvariantOut(
                key="distinct",
                status="warn",
                code="SAME_MODEL_DIFF_PROMPT",
                detail="同模型双提示词（单卡并发限流 <= 2）",
                link_path="/llm/providers",
            )
        return PreflightInvariantOut(
            key="distinct",
            status="error",
            code="HETEROGENEITY_BLOCKED",
            detail="Reviewer 与 Critic 三元组完全相同或缺失绑定（已阻断）",
            link_path="/llm/providers",
        )

    def _risk_invariant(
        self,
        mode: AgentMode,
        bindings: dict[LLMRole, RoleBinding],
    ) -> PreflightInvariantOut:
        halt_state = self._halt.get_halt_state()
        if halt_state.is_halted:
            return PreflightInvariantOut(
                key="risk",
                status="error",
                code=halt_state.halt_code or "HALTED",
                detail=f"账户已持久化停机锁存（{halt_state.halt_code}）",
                link_path="/llm/providers",
            )
        roles = (
            (LLMRole.REVIEWER, LLMRole.CRITIC)
            if mode == AgentMode.MULTI
            else (LLMRole.REVIEWER,)
        )
        for role in roles:
            rb = bindings.get(role)
            if rb is None:
                continue
            cb_state = self._get_provider_breaker(rb.provider.id).state
            if cb_state != CircuitState.CLOSED:
                return PreflightInvariantOut(
                    key="risk",
                    status="warn",
                    code="CIRCUIT_NOT_CLOSED",
                    detail=f"{rb.provider.name} 熔断器处于 {cb_state.value}",
                    link_path="/llm/providers",
                )
            usage = self._get_provider_budget(rb.provider.id).get_usage_snapshot()
            ratio = float(usage["daily_token_ratio"])
            if ratio >= _RISK_QUOTA_WARN_RATIO:
                return PreflightInvariantOut(
                    key="risk",
                    status="warn",
                    code="QUOTA_HIGH",
                    detail=f"{rb.provider.name} 日配额已使用 {ratio * 100:.1f}%",
                    link_path="/llm/providers",
                )
        return PreflightInvariantOut(
            key="risk",
            status="ok",
            code="RISK_OK",
            detail="风控与熔断状态正常",
            link_path="/llm/providers",
        )

    def compute_preflight_invariants(
        self, strategy: str | None = None
    ) -> list[PreflightInvariantOut]:
        """Compute the 4-badge preflight invariant matrix per spec §7.2."""
        eff_strategy = (strategy or self._quant_strategy or "").strip() or None
        with self._state_lock:
            mode = self._agent_mode
            bindings = (
                dict(self._bindings)
                if eff_strategy == self._quant_strategy
                else self._load_bindings_from_store(eff_strategy)[0]
            )
        is_live = _is_live_mode(self._config)
        hetero = classify_heterogeneity(
            mode,
            bindings.get(LLMRole.REVIEWER),
            bindings.get(LLMRole.CRITIC),
        )
        return [
            self._role_invariant(
                role=LLMRole.REVIEWER,
                strategy=eff_strategy,
                timeframe=self._default_timeframe,
                mode=mode,
                bindings=bindings,
                is_live=is_live,
            ),
            self._role_invariant(
                role=LLMRole.CRITIC,
                strategy=eff_strategy,
                timeframe=self._default_timeframe,
                mode=mode,
                bindings=bindings,
                is_live=is_live,
            ),
            self._distinct_invariant(mode, hetero),
            self._risk_invariant(mode, bindings),
        ]

    def get_status(self, strategy: str | None = None) -> LLMStatusOut:
        eff_strategy = (strategy or self._quant_strategy or "").strip() or None
        stats = self.store.get_recent_1h_stats()
        with self._state_lock:
            mode = self._agent_mode
            binding_epoch = self._binding_epoch
            bindings = (
                dict(self._bindings)
                if eff_strategy == self._quant_strategy
                else self._load_bindings_from_store(eff_strategy)[0]
            )
            rev_binding = bindings.get(LLMRole.REVIEWER)
            prov = rev_binding.provider if rev_binding else self._active_provider
            prompt = rev_binding.prompt if rev_binding else self._active_prompt

        active_prov_out = self.store.get_provider(prov.id) if prov is not None else None
        if active_prov_out is not None and prov is not None:
            usage = self.get_provider_usage_snapshot(prov.id)
            active_prov_out = active_prov_out.model_copy(
                update={
                    "circuit_state": self.get_provider_circuit_state(prov.id).value,
                    "today_requests": int(usage["today_requests"]),
                    "today_tokens": int(usage["today_tokens"]),
                    "daily_token_ratio": float(usage["daily_token_ratio"]),
                }
            )

        active_prompt_ref = (
            ActivePromptRef(
                id=prompt.id,
                profile=prompt.profile,
                version=prompt.version,
                prompt_hash=prompt.prompt_hash,
            )
            if prompt is not None
            else None
        )

        now = datetime.now(UTC)
        default_tf = self._default_timeframe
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

        hetero = classify_heterogeneity(
            mode,
            bindings.get(LLMRole.REVIEWER),
            bindings.get(LLMRole.CRITIC),
        )
        invariants = self.compute_preflight_invariants(eff_strategy)
        halt_state = self._halt.get_halt_state()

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
            active_strategy=eff_strategy,
            epoch_initialized=self._halt.epoch_initialized,
            agent_mode=mode,
            binding_epoch=binding_epoch,
            heterogeneity_status=hetero,
            preflight_invariants=invariants,
            halt_state=halt_state,
        )

    def probe_active_provider_sync(self, role: LLMRole | str | None = None) -> dict[str, Any]:
        """Run a bounded live health check on the active bound provider via the worker loop."""
        target_role = (
            LLMRole(role.value if isinstance(role, LLMRole) else str(role))
            if role is not None
            else LLMRole.REVIEWER
        )
        with self._state_lock:
            rb = self._bindings.get(target_role)
            prov = rb.provider if rb is not None else (
                self._active_provider if target_role == LLMRole.REVIEWER else None
            )
        if prov is None:
            return {
                "ok": False,
                "http_status": None,
                "latency_ms": 0.0,
                "model": "",
                "error_class": ErrorClass.UNAVAILABLE.value,
                "message": f"当前未配置激活的 {target_role.value} LLM Provider。",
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
        cli = self._get_provider_client(prov.id)
        fut = asyncio.run_coroutine_threadsafe(cli.probe_provider(prov), self._loop)
        return fut.result(timeout=25.0)
