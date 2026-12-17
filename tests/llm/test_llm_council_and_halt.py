"""Wave 4 Item 25: Comprehensive integration & Hypothesis property tests for LLM Council,
Persistent Halt Latch, Role-Polymorphic Eval, Cold-Start, Single-Tx Attribution,
Two-Ledger Materializer/Reconciler, and Webserver Dual-Mode.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import sqlite3
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pandas as pd
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import select

from freqtrade.data.dataprovider import DataProvider
from freqtrade.enums import (
    CandleType,
    RPCMessageType,
    RunMode,
    SignalDirection,
    State,
    TradingMode,
)
from freqtrade.freqtradebot import FreqtradeBot
from freqtrade.llm.attribution import (
    DEFAULT_TAKER_FEE,
    FORWARD_UNAVAILABLE_GRACE_SECS,
    ForwardReturnMaterializer,
    OrderAttributionReconciler,
    compute_live_attribution,
)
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
from freqtrade.llm.eval_runner import (
    EvalRunner,
    _compute_net_ret_4_bps,
    _summarize_arm,
    evaluate_role_promotion_gates,
)
from freqtrade.llm.halt import (
    HaltCode,
    HaltEvaluator,
    HaltResumeError,
    resolve_baseline_capital,
)
from freqtrade.llm.manager import LLMManager, _binding_activation_key
from freqtrade.llm.prompts import PromptBundle, estimate_tokens
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    AccountPnLSnapshot,
    AgentMode,
    AttributionEventType,
    CouncilDecision,
    ErrorClass,
    EvalRunCreate,
    ExecutionStatus,
    ForwardStatus,
    HeterogeneityStatus,
    LLMAction,
    LLMDecision,
    LLMRole,
    PromptCreate,
    ProviderCreate,
    ReconciliationBatchDTO,
    TradeOutcomeRecord,
)
from freqtrade.persistence import Order, Trade, init_db
from freqtrade.persistence.custom_data import _CustomData
from freqtrade.rpc.api_server.api_auth import http_basic_or_jwt_token, router_login
from freqtrade.rpc.api_server.api_llm import reset_llm_api_caches
from freqtrade.rpc.api_server.api_llm import router as api_llm
from freqtrade.rpc.api_server.webserver import ApiServer
from freqtrade.rpc.rpc import RPC, RPCException


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_store(tmp_path: Path, name: str = "llm_audit.live.sqlite") -> LLMStore:
    return LLMStore(
        db_path=tmp_path / name,
        secret_box=SecretBox(tmp_path / f".key_{name}"),
    )


def _make_snapshot(
    *,
    ts_utc: str = "2026-12-16T10:00:00+00:00",
    is_degraded: bool = False,
    degraded_reason: str = "",
    realized_cum_pnl: float = 0.0,
    open_total_profit: float = 0.0,
    closed_trades_since_epoch: list[dict] | None = None,
    has_open_trades: bool = False,
    computed_baseline_capital: float | None = 10_000.0,
) -> AccountPnLSnapshot:
    return AccountPnLSnapshot(
        ts_utc=ts_utc,
        is_degraded=is_degraded,
        degraded_reason=degraded_reason,
        realized_cum_pnl=realized_cum_pnl,
        open_total_profit=open_total_profit,
        total_mtm_pnl=realized_cum_pnl + open_total_profit,
        closed_trades_since_epoch=list(closed_trades_since_epoch or []),
        has_open_trades=has_open_trades,
        computed_baseline_capital=computed_baseline_capital,
    )


def _build_api_client(config: dict, *, rpc: object | None = None) -> TestClient:
    ApiServer._config = config
    ApiServer._has_rpc = rpc is not None
    ApiServer._rpc = rpc  # type: ignore[assignment]
    app = FastAPI()
    app.include_router(router_login, prefix="/api/v1")
    app.include_router(
        api_llm,
        prefix="/api/v1",
        dependencies=[Depends(http_basic_or_jwt_token)],
    )
    return TestClient(app)


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/v1/token/login", auth=("freqtrader", "secret-password"))
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _api_config(
    tmp_path: Path,
    *,
    runmode: RunMode = RunMode.WEBSERVER,
    dry_run: bool = False,
    strategy: str | None = None,
    db_name: str = "llm_audit.live.sqlite",
) -> dict:
    cfg: dict = {
        "runmode": runmode,
        "dry_run": dry_run,
        "timeframe": "5m",
        "trading_mode": "futures",
        "candle_type_def": CandleType.FUTURES,
        "user_data_dir": str(tmp_path),
        "datadir": str(tmp_path / "data"),
        "dataformat_ohlcv": "feather",
        "db_url": f"sqlite:///{tmp_path / 'nonexistent_tradesv3.sqlite'}",
        "api_server": {
            "username": "freqtrader",
            "password": "secret-password",
            "jwt_secret_key": "test-jwt-secret-key-at-least-32-bytes-long",
        },
        "llm": {
            "enabled": True,
            "audit_db_path": str(tmp_path / db_name),
            "master_key_path": str(tmp_path / ".llm_master.key"),
            "allow_shared_live_provider": True,
            "eval_min_delay_secs": 0.0,
        },
    }
    if strategy is not None:
        cfg["strategy"] = strategy
    return cfg


def _load_qwen_strategy_cls():
    strat_path = _REPO_ROOT / "user_data" / "strategies" / "QwenBinancePerpsStrategy.py"
    spec = importlib.util.spec_from_file_location("qwen_binance_perps_test_mod", strat_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.QwenBinancePerpsStrategy


def _make_runtime_provider(
    pid: str,
    *,
    name: str | None = None,
    base_url: str = "http://127.0.0.1:8001/v1",
    model: str = "model-a",
) -> ProviderRuntimeConfig:
    return ProviderRuntimeConfig(
        id=pid,
        name=name or pid,
        base_url=base_url,
        model=model,
        api_key=None,
        response_format_mode="json_object",
        send_chat_template_kwargs=False,
        timeout_connect_s=2.0,
        timeout_read_s=10.0,
        max_tokens=256,
        rpm_limit=60,
        daily_token_limit=500_000,
    )


def _make_prompt_bundle(
    pid: str,
    *,
    role: LLMRole = LLMRole.REVIEWER,
    prompt_hash: str | None = None,
    system_template: str = "System instruction",
    user_template: str = "pair={{ pair }} side={{ candidate_side }}",
) -> PromptBundle:
    return PromptBundle(
        id=pid,
        profile=f"prof_{pid}",
        version="1.0.0",
        role=role.value,
        hash_version=2,
        prompt_hash=prompt_hash or f"hash_{pid}",
        system_template=system_template,
        user_template=user_template,
        required_vars=("pair",),
        temperature=0.0,
        max_tokens=256,
        allow_thinking=False,
        output_schema_version="v1",
    )


# ---------------------------------------------------------------------------
# Block 0: Contract Cross-Audit Regression Tests
# ---------------------------------------------------------------------------


def test_bootstrap_defaults_never_auto_activates_empty_db(tmp_path: Path):
    """Spec line 640: bootstrap_defaults() on an empty DB must NOT write legacy is_active=1."""
    store = _make_store(tmp_path)
    try:
        store.bootstrap_defaults(
            {
                "base_url": "http://127.0.0.1:8001/v1",
                "model": "qwen4-test",
                "active_prompt": "binance_perps_v1",
                "prompt_dir": str(_REPO_ROOT / "user_data" / "llm_prompts"),
            },
            tmp_path,
        )
        providers = store.list_providers()
        prompts = store.list_prompts()
        assert len(providers) == 1
        assert providers[0].is_active is False
        assert len(prompts) == 1
        assert prompts[0].is_active is False
        assert store.get_provider_runtime() is None
        assert store.get_active_prompt_bundle() is None
    finally:
        store.close()


def test_bindings_endpoint_exposes_top_level_cold_start_status_when_unbound(tmp_path: Path):
    """Contract regression: GET /llm/bindings must include top-level cold_start_status."""
    reset_llm_api_caches()
    cfg = _api_config(tmp_path, runmode=RunMode.WEBSERVER, dry_run=False)
    client = _build_api_client(cfg)
    try:
        headers = _auth_headers(client)
        resp = client.get("/api/v1/llm/bindings?strategy=BrandNewStrat", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["quant_strategy"] == "BrandNewStrat"
        assert body["bindings"] == []
        assert body["cold_start_status"] is not None
        assert body["cold_start_status"]["live_scored_samples"] == 0
        assert body["cold_start_status"]["path_b_eligible"] is True
        assert body["cold_start_status"]["path_b_used"] is False
    finally:
        reset_llm_api_caches()


# ---------------------------------------------------------------------------
# Block 1: Halt & MtM Conservation (with Hypothesis)
# ---------------------------------------------------------------------------


def test_execute_entry_base_halt_blocks_all_entry_modes_and_force_entry_while_exits_unblocked(
    tmp_path: Path,
):
    """FreqtradeBot.execute_entry blocks initial/pos_adjust/replace + _rpc_force_entry when halted;
    execute_trade_exit and negative pos_adjust remain unblocked.
    """
    store = _make_store(tmp_path)
    try:
        ev = HaltEvaluator(store, {"dry_run": False, "available_capital": 10_000.0})
        ev.evaluate_snapshot(_make_snapshot(ts_utc="2026-12-16T10:00:00+00:00"))
        # Trigger daily loss halt (-2.5% <= -2%)
        assert ev.evaluate_snapshot(
            _make_snapshot(ts_utc="2026-12-16T10:05:00+00:00", realized_cum_pnl=-250.0)
        )
        assert ev.is_halted() is True

        fake_llm = SimpleNamespace(
            halt_lock=ev.halt_lock,
            is_entry_halted=ev.is_halted,
        )

        # Build lightweight FreqtradeBot instance without full exchange bootstrap
        bot = FreqtradeBot.__new__(FreqtradeBot)
        bot.state = State.RUNNING
        bot.trading_mode = TradingMode.FUTURES
        bot.config = {
            "dry_run": False,
            "runmode": RunMode.LIVE,
            "manual_approval_required": False,
            "stake_currency": "USDT",
            "force_entry_enable": True,
            "max_open_trades": 5,
            "trading_mode": "futures",
        }
        bot.llm = fake_llm
        bot.strategy = SimpleNamespace(
            order_time_in_force={"entry": "GTC", "exit": "GTC"},
            order_types={"entry": "limit", "exit": "limit", "force_exit": "market"},
            confirm_trade_entry=lambda **kw: True,
            confirm_trade_exit=lambda **kw: True,
            custom_exit_price=lambda **kw: kw["proposed_rate"],
            position_adjustment_enable=True,
        )
        bot.exchange = MagicMock()
        bot.wallets = MagicMock()
        bot.get_valid_enter_price_and_stake = MagicMock(return_value=(100.0, 50.0, 2.0))
        bot.handle_similar_open_order = MagicMock(return_value=False)

        dummy_trade = SimpleNamespace(
            id=1, pair="BTC/USDT:USDT", is_short=False, open_orders_ids=[]
        )

        # All 3 entry modes must be blocked BEFORE exchange.create_order
        for mode, tr in (
            ("initial", None),
            ("pos_adjust", dummy_trade),
            ("replace", dummy_trade),
        ):
            ok = bot.execute_entry(
                "BTC/USDT:USDT",
                50.0,
                price=100.0,
                trade=tr,  # type: ignore[arg-type]
                mode=mode,  # type: ignore[arg-type]
            )
            assert ok is False
        assert bot.exchange.create_order.call_count == 0

        # RPC _rpc_force_entry precheck must fail closed with RPCException
        bot.exchange.get_markets.return_value = {"BTC/USDT:USDT": {"active": True}}
        bot.exchange.get_pair_quote_currency.return_value = "USDT"
        rpc = RPC.__new__(RPC)
        rpc._freqtrade = bot
        rpc._config = bot.config
        with pytest.raises(RPCException, match=r"HALT|停机"):
            rpc._rpc_force_entry("BTC/USDT:USDT", 100.0, order_side=SignalDirection.LONG)

        # Unblocked exit path: _is_entry_blocked_by_llm_halt is NEVER consulted on exits;
        # verify execute_trade_exit proceeds straight to exchange.create_order when halted.
        bot.exchange.get_rate.return_value = 101.0
        bot.exchange.get_funding_fees.return_value = 0.0
        bot.exchange.get_precision_amount.return_value = None
        bot.exchange.get_precision_price.return_value = None
        bot.exchange.get_min_pair_stake_amount.return_value = 0.0
        bot.exchange.create_order.return_value = {
            "id": "exit-ord-1",
            "status": "closed",
            "amount": 1.0,
            "filled": 1.0,
            "remaining": 0.0,
            "price": 101.0,
            "average": 101.0,
            "side": "sell",
            "type": "limit",
        }
        bot._exit_reason_cache = {}
        bot.update_trade_state = MagicMock()
        bot.wallets.update = MagicMock()
        bot.rpc = MagicMock()
        bot._notify_exit = MagicMock()
        bot._record_exit_llm_attribution = MagicMock()
        bot._safe_exit_amount = MagicMock(return_value=0.5)
        bot.handle_cancel_order = MagicMock()
        bot.strategy.exit_pricing = {"price_side": "same"}

        init_db("sqlite://")
        open_t = Trade(
            pair="BTC/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0005,
            fee_close=0.0005,
            exchange="binance",
            is_open=True,
            is_short=False,
            leverage=1.0,
            trading_mode="futures",
            open_date=datetime(2026, 12, 16, 9, 0),
        )
        Trade.session.add(open_t)
        Trade.commit()

        from freqtrade.enums import ExitCheckTuple, ExitType

        exit_ok = bot.execute_trade_exit(
            open_t,
            101.0,
            ExitCheckTuple(exit_type=ExitType.EXIT_SIGNAL),
            sub_trade_amt=0.5,  # negative pos_adjust / partial exit while halted
        )
        assert exit_ok is True
        assert bot.exchange.create_order.call_count == 1
    finally:
        store.close()


@settings(max_examples=30, deadline=None)
@given(
    is_short=st.booleans(),
    open_rate=st.floats(min_value=10.0, max_value=50_000.0, allow_nan=False, allow_infinity=False),
    qty=st.floats(min_value=0.05, max_value=20.0, allow_nan=False, allow_infinity=False),
    partial_frac=st.floats(min_value=0.1, max_value=0.7, allow_nan=False, allow_infinity=False),
    partial_mult=st.floats(min_value=0.85, max_value=1.15, allow_nan=False, allow_infinity=False),
    final_mult=st.floats(min_value=0.85, max_value=1.15, allow_nan=False, allow_infinity=False),
    funding_fees=st.floats(min_value=-25.0, max_value=25.0, allow_nan=False, allow_infinity=False),
)
def test_hypothesis_profit_struct_total_profit_conservation_across_partial_exit_funding_and_close(
    is_short: bool,
    open_rate: float,
    qty: float,
    partial_frac: float,
    partial_mult: float,
    final_mult: float,
    funding_fees: float,
):
    """Property test: ProfitStruct.total_profit before close equals close_profit_abs after close
    under arbitrary partial_exit + funding_fees + long/short transitions (zero MtM step jump).
    """
    init_db("sqlite://")
    fee_rate = 0.0005
    qty = round(qty, 6)
    partial_qty = round(qty * partial_frac, 6)
    rem_qty = round(qty - partial_qty, 6)
    qty = round(partial_qty + rem_qty, 6)
    if partial_qty <= 1e-6 or rem_qty <= 1e-6:
        return
    entry_cost = open_rate * qty
    entry_fee = entry_cost * fee_rate

    partial_price = open_rate * partial_mult
    final_price = open_rate * final_mult
    entry_side = "sell" if is_short else "buy"
    exit_side = "buy" if is_short else "sell"
    funding_part1 = funding_fees * 0.4
    funding_part2 = funding_fees - funding_part1

    trade = Trade(
        pair="BTC/USDT:USDT",
        stake_amount=entry_cost,
        amount=qty,
        amount_requested=qty,
        open_rate=open_rate,
        open_rate_requested=open_rate,
        fee_open=fee_rate,
        fee_open_cost=entry_fee,
        fee_open_currency="USDT",
        fee_close=fee_rate,
        exchange="binance",
        is_open=True,
        is_short=is_short,
        leverage=1.0,
        trading_mode="futures",
        funding_fees=0.0,
        open_date=datetime(2026, 12, 16, 8, 0),
    )
    entry_order = Order(
        ft_order_side=entry_side,
        order_id="ord-entry",
        ft_pair="BTC/USDT:USDT",
        ft_is_open=False,
        side=entry_side,
        order_type="limit",
        status="closed",
        price=open_rate,
        average=open_rate,
        amount=qty,
        filled=qty,
        remaining=0.0,
        cost=entry_cost,
        ft_amount=qty,
        ft_price=open_rate,
        funding_fee=0.0,
        order_date=datetime(2026, 12, 16, 8, 0),
        order_filled_date=datetime(2026, 12, 16, 8, 0),
    )
    partial_cost = partial_price * partial_qty
    partial_order = Order(
        ft_order_side=exit_side,
        order_id="ord-partial",
        ft_pair="BTC/USDT:USDT",
        ft_is_open=False,
        side=exit_side,
        order_type="limit",
        status="closed",
        price=partial_price,
        average=partial_price,
        amount=partial_qty,
        filled=partial_qty,
        remaining=0.0,
        cost=partial_cost,
        ft_amount=partial_qty,
        ft_price=partial_price,
        funding_fee=funding_part1,
        order_date=datetime(2026, 12, 16, 8, 10),
        order_filled_date=datetime(2026, 12, 16, 8, 10),
    )
    trade.orders = [entry_order, partial_order]
    Trade.session.add(trade)
    Trade.commit()

    # Apply partial exit state update on open trade and accrue running funding fees
    trade.recalc_trade_from_orders()
    trade.set_funding_fees(funding_part2)
    assert trade.is_open is True
    assert trade.amount == pytest.approx(rem_qty, rel=1e-5, abs=1e-5)

    # Pre-close conservative MtM total_profit via FreqtradeBot._open_trade_mtm_profit
    pre_close_total = FreqtradeBot._open_trade_mtm_profit(trade, final_price)

    # Execute final closing order at exact same final_price with funding_part2 settled
    final_cost = final_price * rem_qty
    final_order = Order(
        ft_order_side=exit_side,
        order_id="ord-final",
        ft_pair="BTC/USDT:USDT",
        ft_is_open=False,
        side=exit_side,
        order_type="limit",
        status="closed",
        price=final_price,
        average=final_price,
        amount=rem_qty,
        filled=rem_qty,
        remaining=0.0,
        cost=final_cost,
        ft_amount=rem_qty,
        ft_price=final_price,
        funding_fee=funding_part2,
        order_date=datetime(2026, 12, 16, 8, 20),
        order_filled_date=datetime(2026, 12, 16, 8, 20),
    )
    trade.orders.append(final_order)
    trade.close(final_price)
    Trade.commit()

    assert trade.is_open is False
    assert trade.close_profit_abs is not None
    # Total realized + open MtM before close == realized close_profit_abs after close
    tol = max(1e-4, abs(entry_cost) * 1e-6)
    assert math.isclose(pre_close_total, float(trade.close_profit_abs), abs_tol=tol)


def test_degraded_mark_price_preserves_peak_and_utc_day_baseline_and_blocks_resume(
    tmp_path: Path,
):
    """is_degraded=True must NEVER mutate peak_pnl_abs or UTC day baseline,
    and resume_with_epoch must reject with 409 MARK_PRICE_DEGRADED.
    """
    store = _make_store(tmp_path)
    try:
        ev = HaltEvaluator(store, {"dry_run": False, "available_capital": 10_000.0})
        # Initialize Epoch 1 with +100 profit on 2026-12-16
        ev.evaluate_snapshot(
            _make_snapshot(ts_utc="2026-12-16T10:00:00+00:00", realized_cum_pnl=100.0)
        )
        ev.evaluate_snapshot(
            _make_snapshot(ts_utc="2026-12-16T10:05:00+00:00", realized_cum_pnl=150.0)
        )
        state_before = store.get_runtime_state()
        epoch_before = store.get_risk_epoch(int(ev.active_epoch_id or 1))
        assert epoch_before is not None
        peak_before = epoch_before.peak_pnl_abs
        day_key_before = state_before["utc_day_key"]
        day_base_before = state_before["utc_day_baseline_total_pnl_abs"]

        # Degraded snapshot across next UTC midnight with extreme fake +5000 / -5000 PnL
        degraded_snap = _make_snapshot(
            ts_utc="2026-12-17T00:05:00+00:00",
            is_degraded=True,
            degraded_reason="mark_price_stale:BTC/USDT:USDT",
            realized_cum_pnl=150.0,
            open_total_profit=5000.0,
            has_open_trades=True,
        )
        assert ev.evaluate_snapshot(degraded_snap) is False
        assert ev.is_halted() is False

        state_after = store.get_runtime_state()
        epoch_after = store.get_risk_epoch(int(ev.active_epoch_id or 1))
        assert epoch_after is not None
        assert epoch_after.peak_pnl_abs == peak_before
        assert state_after["utc_day_key"] == day_key_before
        assert state_after["utc_day_baseline_total_pnl_abs"] == day_base_before

        # Halt cleanly, then try resuming with degraded snapshot -> 409 MARK_PRICE_DEGRADED
        assert ev.evaluate_snapshot(
            _make_snapshot(ts_utc="2026-12-16T10:10:00+00:00", realized_cum_pnl=-150.0)
        )
        assert ev.is_halted() is True
        with pytest.raises(HaltResumeError) as exc_info:
            ev.resume_with_epoch("operator reviewed", degraded_snap, 10_000.0)
        assert exc_info.value.code == "MARK_PRICE_DEGRADED"
        assert exc_info.value.status_code == 409
    finally:
        store.close()


@settings(max_examples=25, deadline=None)
@given(
    capital=st.floats(
        min_value=1_000.0, max_value=200_000.0, allow_nan=False, allow_infinity=False
    ),
    loss_ratio=st.floats(min_value=0.025, max_value=0.20, allow_nan=False, allow_infinity=False),
    benign_delta_ratio=st.floats(
        min_value=-0.015, max_value=0.05, allow_nan=False, allow_infinity=False
    ),
    next_day_delta_ratio=st.floats(
        min_value=-0.015, max_value=0.05, allow_nan=False, allow_infinity=False
    ),
)
def test_hypothesis_utc_midnight_rollover_and_underwater_manual_resume_no_retrigger(
    tmp_path_factory: pytest.TempPathFactory,
    capital: float,
    loss_ratio: float,
    benign_delta_ratio: float,
    next_day_delta_ratio: float,
):
    """Property test: resuming underwater resets epoch & UTC day baselines to current MtM;
    neither the next benign tick nor UTC midnight rollover spuriously re-triggers halt.
    """
    tmp_dir = tmp_path_factory.mktemp("hyp_halt")
    store = _make_store(tmp_dir)
    try:
        ev = HaltEvaluator(store, {"dry_run": False, "available_capital": capital})
        # Init Epoch 1 at 0 PnL on Day 1
        ev.evaluate_snapshot(
            _make_snapshot(
                ts_utc="2026-12-16T12:00:00+00:00",
                computed_baseline_capital=capital,
            )
        )
        # Drop underwater to trigger halt (<= -2%)
        underwater_pnl = -capital * loss_ratio
        underwater_snap = _make_snapshot(
            ts_utc="2026-12-16T23:50:00+00:00",
            realized_cum_pnl=underwater_pnl * 0.4,
            open_total_profit=underwater_pnl * 0.6,
            has_open_trades=True,
            computed_baseline_capital=capital,
        )
        assert ev.evaluate_snapshot(underwater_snap) is True
        assert ev.is_halted() is True

        # Manual resume while still underwater
        new_epoch = ev.resume_with_epoch("manual resume underwater", underwater_snap, capital)
        assert new_epoch.epoch_id == 2
        assert ev.is_halted() is False

        # Tick 1 after resume (same UTC day, benign move > -2%) -> MUST NOT re-trigger
        tick1_pnl = underwater_pnl + capital * benign_delta_ratio
        tick1 = _make_snapshot(
            ts_utc="2026-12-16T23:55:00+00:00",
            realized_cum_pnl=underwater_pnl * 0.4,
            open_total_profit=tick1_pnl - underwater_pnl * 0.4,
            has_open_trades=True,
            computed_baseline_capital=capital,
        )
        assert ev.evaluate_snapshot(tick1) is False
        assert ev.is_halted() is False

        # Tick 2 across UTC midnight rollover -> rolls UTC baseline to tick2_pnl -> MUST NOT halt
        tick2_pnl = tick1_pnl + capital * next_day_delta_ratio
        tick2 = _make_snapshot(
            ts_utc="2026-12-17T00:01:00+00:00",
            realized_cum_pnl=underwater_pnl * 0.4,
            open_total_profit=tick2_pnl - underwater_pnl * 0.4,
            has_open_trades=True,
            computed_baseline_capital=capital,
        )
        assert ev.evaluate_snapshot(tick2) is False
        assert ev.is_halted() is False
        assert store.get_runtime_state()["utc_day_key"] == "2026-12-17"
    finally:
        store.close()


def test_naive_utc_close_date_filter_boundary_dedup_and_early_open_late_close_consecutive_losses(
    tmp_path: Path,
):
    """Verify naive UTC Trade.close_date SQLAlchemy filter, boundary_closed_trade_ids_json
    same-second dedup, skipping partial_exit & breakeven (< 1e-9), and counting early-open/
    late-close 3 consecutive full closed losses.
    """
    init_db("sqlite://")
    store = _make_store(tmp_path)
    try:
        ev = HaltEvaluator(store, {"dry_run": False, "available_capital": 100_000.0})

        # Create boundary closed trade BEFORE/AT epoch creation
        t_boundary = Trade(
            pair="ETH/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0,
            fee_close=0.0,
            exchange="binance",
            is_open=False,
            close_profit_abs=-50.0,
            open_date=datetime(2026, 12, 16, 7, 0),
            close_date=datetime(2026, 12, 16, 9, 0, 0),  # naive UTC
        )
        Trade.session.add(t_boundary)
        Trade.commit()

        # Init Epoch 1 with boundary trade included in boundary_closed_trade_ids
        ev.evaluate_snapshot(
            _make_snapshot(
                ts_utc="2026-12-16T09:00:00+00:00",
                closed_trades_since_epoch=[
                    {
                        "trade_id": int(t_boundary.id),
                        "close_date_utc": "2026-12-16T09:00:00+00:00",
                        "close_profit_abs": -50.0,
                        "is_open": False,
                    }
                ],
                computed_baseline_capital=100_000.0,
            )
        )
        # Pin epoch created_at to exact same second as t_boundary to test same-second dedup!
        with store._write_lock:
            conn = store._open_writer()
            conn.execute(
                "UPDATE risk_epochs SET created_at = ? WHERE epoch_id = ?",
                ("2026-12-16T09:00:00+00:00", ev.active_epoch_id),
            )
            conn.commit()
        ev.hydrate_from_store()
        assert int(t_boundary.id) in ev._active_epoch.boundary_closed_trade_ids  # type: ignore[union-attr]

        # Trade opened EARLY (08:00, BEFORE epoch) and closed LATE (09:05, AFTER epoch) -> counted!
        t_early_open_1 = Trade(
            pair="BTC/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0,
            fee_close=0.0,
            exchange="binance",
            is_open=False,
            close_profit_abs=-20.0,
            open_date=datetime(2026, 12, 16, 8, 0),  # early open
            close_date=datetime(2026, 12, 16, 9, 5),  # naive UTC late close
        )
        t_loss_2 = Trade(
            pair="SOL/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0,
            fee_close=0.0,
            exchange="binance",
            is_open=False,
            close_profit_abs=-15.0,
            open_date=datetime(2026, 12, 16, 9, 6),
            close_date=datetime(2026, 12, 16, 9, 10),
        )
        # Breakeven trade (< 1e-9) between loss 2 and loss 3 -> MUST be skipped
        t_breakeven = Trade(
            pair="BNB/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0,
            fee_close=0.0,
            exchange="binance",
            is_open=False,
            close_profit_abs=5e-10,
            open_date=datetime(2026, 12, 16, 9, 11),
            close_date=datetime(2026, 12, 16, 9, 12),
        )
        Trade.session.add_all([t_early_open_1, t_loss_2, t_breakeven])
        Trade.commit()

        # Verify _query_closed_trades_since_active_epoch filters naive UTC Trade.close_date
        bot = FreqtradeBot.__new__(FreqtradeBot)
        bot.llm = SimpleNamespace(halt_evaluator=ev)
        all_closed = list(
            Trade.session.scalars(select(Trade).where(Trade.is_open.is_(False))).all()
        )
        queried = bot._query_closed_trades_since_active_epoch(all_closed)
        queried_ids = {row["trade_id"] for row in queried}
        assert {
            int(t_boundary.id),
            int(t_early_open_1.id),
            int(t_loss_2.id),
            int(t_breakeven.id),
        }.issubset(queried_ids)

        # Inject a partial_exit item too -> only 2 real losses so far (boundary deduped!) -> NO halt
        queried_with_partial = [
            *queried,
            {
                "trade_id": 9999,
                "close_date_utc": "2026-12-16T09:13:00+00:00",
                "close_profit_abs": -30.0,
                "is_open": False,
                "is_partial_exit": True,
            },
        ]
        assert (
            ev.evaluate_snapshot(
                _make_snapshot(
                    ts_utc="2026-12-16T09:14:00+00:00",
                    closed_trades_since_epoch=queried_with_partial,
                    computed_baseline_capital=100_000.0,
                )
            )
            is False
        )
        assert ev.is_halted() is False

        # Add 3rd full closed loss -> triggers HALT_CONSECUTIVE_LOSS!
        t_loss_3 = Trade(
            pair="XRP/USDT:USDT",
            stake_amount=100.0,
            amount=1.0,
            amount_requested=1.0,
            open_rate=100.0,
            open_rate_requested=100.0,
            fee_open=0.0,
            fee_close=0.0,
            exchange="binance",
            is_open=False,
            close_profit_abs=-10.0,
            open_date=datetime(2026, 12, 16, 9, 14),
            close_date=datetime(2026, 12, 16, 9, 15),
        )
        Trade.session.add(t_loss_3)
        Trade.commit()

        all_closed_2 = list(
            Trade.session.scalars(select(Trade).where(Trade.is_open.is_(False))).all()
        )
        queried_2 = bot._query_closed_trades_since_active_epoch(all_closed_2)
        assert (
            ev.evaluate_snapshot(
                _make_snapshot(
                    ts_utc="2026-12-16T09:16:00+00:00",
                    closed_trades_since_epoch=queried_2,
                    computed_baseline_capital=100_000.0,
                )
            )
            is True
        )
        assert ev.get_halt_state().halt_code == HaltCode.HALT_CONSECUTIVE_LOSS.value
    finally:
        store.close()


def test_live_refuses_dry_run_wallet_fallback_and_capital_stale_409(tmp_path: Path):
    """Live (dry_run=False) refuses dry_run_wallet fallback;
    confirmed_capital > 1% returns 409 CAPITAL_STALE.
    """
    assert (
        resolve_baseline_capital(
            {"dry_run": False, "dry_run_wallet": 10_000.0},
            wallets_total=None,
        )
        is None
    )
    assert (
        resolve_baseline_capital(
            {"dry_run": True, "dry_run_wallet": 10_000.0},
            wallets_total=None,
        )
        == 10_000.0
    )

    reset_llm_api_caches()
    cfg = _api_config(tmp_path, runmode=RunMode.LIVE, dry_run=False, strategy="TestStrat")
    dp = DataProvider(cfg, exchange=None)
    mgr = LLMManager(cfg, dp)
    try:
        snap = _make_snapshot(
            ts_utc="2026-12-16T10:00:00+00:00",
            computed_baseline_capital=10_000.0,
        )
        mgr.on_account_snapshot(snap)
        # Halt via daily loss
        halted_snap = _make_snapshot(
            ts_utc="2026-12-16T10:05:00+00:00",
            realized_cum_pnl=-300.0,
            computed_baseline_capital=10_000.0,
        )
        mgr.on_account_snapshot(halted_snap)
        assert mgr.is_entry_halted() is True

        fake_ft = SimpleNamespace(
            llm=mgr,
            build_llm_account_snapshot=lambda: halted_snap,
        )
        fake_rpc = SimpleNamespace(_freqtrade=fake_ft)
        client = _build_api_client(cfg, rpc=fake_rpc)
        headers = _auth_headers(client)

        # >1% mismatch (10,200 vs 10,000 -> 2%) -> 409 CAPITAL_STALE
        r_stale = client.post(
            "/api/v1/llm/halt/resume",
            headers=headers,
            json={"audit_reason": "resume attempt", "confirmed_capital": 10_200.0},
        )
        assert r_stale.status_code == 409
        assert r_stale.json()["detail"]["code"] == "CAPITAL_STALE"

        # Within 1% (10,050 vs 10,000 -> 0.5%) -> succeeds
        r_ok = client.post(
            "/api/v1/llm/halt/resume",
            headers=headers,
            json={"audit_reason": "confirmed capital ok", "confirmed_capital": 10_050.0},
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["epoch_id"] == 2
        assert mgr.is_entry_halted() is False
    finally:
        mgr.shutdown()
        reset_llm_api_caches()


def test_first_cause_latch_parse_reset_bucket_dedup_local_cb_exclusion_and_warning_only_alerts(
    tmp_path: Path,
):
    """First-cause latch, parse success reset, same-candle_ts timeout/5xx dedup vs 3 distinct
    candle_ts buckets, local CIRCUIT_OPEN exclusion, and RPCMessageType.WARNING-only alerts.
    """
    sent_msgs: list[dict] = []

    class FakeRPC:
        def send_msg(self, msg: dict) -> None:
            sent_msgs.append(msg)

    store = _make_store(tmp_path, "halt_burst.sqlite")
    try:
        ev = HaltEvaluator(store, {"dry_run": False, "available_capital": 10_000.0}, rpc=FakeRPC())
        ev.evaluate_snapshot(_make_snapshot(ts_utc="2026-12-16T10:00:00+00:00"))
        ep = ev.active_epoch_id

        # Parse streak reset on success: 2 errors -> NONE resets -> 2 more errors -> NO halt yet
        for _ in range(2):
            assert not ev.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="v1",
                candle_ts=1000,
                error_class=ErrorClass.INVALID_JSON,
                http_status=200,
                risk_epoch_id=ep,
                binding_epoch=1,
            )
        assert not ev.record_llm_outcome(
            role="reviewer",
            provider_id="p1",
            prompt_version_id="v1",
            candle_ts=1000,
            error_class=ErrorClass.NONE,
            http_status=200,
            risk_epoch_id=ep,
            binding_epoch=1,
        )
        for _ in range(2):
            assert not ev.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="v1",
                candle_ts=1300,
                error_class=ErrorClass.SCHEMA_VALIDATION_ERROR,
                http_status=200,
                risk_epoch_id=ep,
                binding_epoch=1,
            )
        assert ev.is_halted() is False

        # 3rd consecutive parse error -> HALT_LLM_PARSE_BURST
        assert ev.record_llm_outcome(
            role="reviewer",
            provider_id="p1",
            prompt_version_id="v1",
            candle_ts=1600,
            error_class=ErrorClass.THINKING_TRUNCATED,
            http_status=200,
            risk_epoch_id=ep,
            binding_epoch=1,
        )
        assert ev.get_halt_state().halt_code == HaltCode.HALT_LLM_PARSE_BURST.value
        assert len(sent_msgs) == 1
        assert sent_msgs[0]["type"] == RPCMessageType.WARNING
        assert all(m["type"] != RPCMessageType.PROTECTION_TRIGGER_GLOBAL for m in sent_msgs)

        # First-cause latch: subsequent daily loss must NOT overwrite halt_code or emit alert
        assert (
            ev.evaluate_snapshot(
                _make_snapshot(ts_utc="2026-12-16T10:10:00+00:00", realized_cum_pnl=-500.0)
            )
            is False
        )
        assert ev.get_halt_state().halt_code == HaltCode.HALT_LLM_PARSE_BURST.value
        assert len(sent_msgs) == 1

        # Resume to Epoch 2, test timeout bucket dedup & local CIRCUIT_OPEN exclusion
        ev.resume_with_epoch(
            "resume for bucket test",
            _make_snapshot(ts_utc="2026-12-16T10:15:00+00:00"),
            10_000.0,
        )
        ep2 = ev.active_epoch_id
        # 5 timeouts on SAME candle_ts=2000 -> counts as 1 bucket only
        for _ in range(5):
            assert not ev.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="v1",
                candle_ts=2000,
                error_class=ErrorClass.TIMEOUT,
                http_status=None,
                risk_epoch_id=ep2,
                binding_epoch=1,
            )
        # Local CircuitBreaker OPEN on distinct candles must NOT count as burst buckets
        for c_ts in (2300, 2600, 2900):
            assert not ev.record_llm_outcome(
                role="reviewer",
                provider_id="p1",
                prompt_version_id="v1",
                candle_ts=c_ts,
                error_class=ErrorClass.CIRCUIT_OPEN,
                http_status=None,
                risk_epoch_id=ep2,
                binding_epoch=1,
            )
        assert ev.is_halted() is False

        # 2nd distinct timeout bucket (3200) -> still not halted; 3rd (3500) -> halts!
        assert not ev.record_llm_outcome(
            role="reviewer",
            provider_id="p1",
            prompt_version_id="v1",
            candle_ts=3200,
            error_class=ErrorClass.TIMEOUT,
            http_status=None,
            risk_epoch_id=ep2,
            binding_epoch=1,
        )
        assert ev.record_llm_outcome(
            role="reviewer",
            provider_id="p1",
            prompt_version_id="v1",
            candle_ts=3500,
            error_class=ErrorClass.TIMEOUT,
            http_status=None,
            risk_epoch_id=ep2,
            binding_epoch=1,
        )
        assert ev.get_halt_state().halt_code == HaltCode.HALT_LLM_TIMEOUT_BURST.value
        assert len(sent_msgs) == 2
        assert all(m["type"] == RPCMessageType.WARNING for m in sent_msgs)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Block 2: Parallel Council & Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_council_pre_dispatch_side_effect_free_short_circuit_no_half_open_probe_leak():
    """Pre-dispatch can_allow() + can_consume_request() short-circuits without leaking
    HALF_OPEN _half_open_probe_in_flight on the healthy peer or consuming request quota.
    """
    rev_prov = _make_runtime_provider("prov-rev", base_url="http://127.0.0.1:8001/v1", model="m-a")
    cri_prov = _make_runtime_provider("prov-cri", base_url="http://127.0.0.1:8002/v1", model="m-b")
    rev_bind = RoleBinding(LLMRole.REVIEWER, rev_prov, _make_prompt_bundle("pr-r"))
    cri_bind = RoleBinding(
        LLMRole.CRITIC, cri_prov, _make_prompt_bundle("pr-c", role=LLMRole.CRITIC)
    )

    # Put Reviewer breaker into HALF_OPEN (cooldown expired), Critic breaker OPEN
    rev_cb = CircuitBreaker(failure_threshold=1, cooldown_secs=1.0)
    rev_cb.record_failure()
    rev_cb._opened_at = time.monotonic() - 5.0  # force HALF_OPEN
    assert rev_cb.state.value == "HALF_OPEN"
    assert rev_cb._half_open_probe_in_flight is False

    cri_cb = CircuitBreaker(failure_threshold=1, cooldown_secs=60.0)
    cri_cb.record_failure()
    assert cri_cb.state.value == "OPEN"

    rev_budget = UsageBudgetGuard(rpm_limit=60, daily_token_limit=100_000)
    cri_budget = UsageBudgetGuard(rpm_limit=60, daily_token_limit=100_000)

    http_calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={"choices": []})

    client = OpenAICompatClient(SSRFPolicy(), transport=httpx.MockTransport(handler))
    audits: list[RoleExecutionOutcome] = []

    async def _on_audit(_snap: CouncilJobSnapshot, out: RoleExecutionOutcome) -> None:
        audits.append(out)

    coord = CouncilCoordinator(
        get_client=lambda _pid: client,
        get_breaker=lambda pid: rev_cb if pid == "prov-rev" else cri_cb,
        get_budget=lambda pid: rev_budget if pid == "prov-rev" else cri_budget,
        get_provider_semaphore=lambda _pid: asyncio.Semaphore(2),
        get_current_epoch=lambda: (1, 1),
        on_role_audit=_on_audit,
        on_role_telemetry=lambda _s, _o, _m: None,
    )
    snap = CouncilJobSnapshot(
        job_id="j1",
        run_id="r1",
        quant_strategy="StratA",
        pair="BTC/USDT:USDT",
        timeframe="5m",
        candle_ts=1765881600,
        agent_mode=AgentMode.MULTI,
        risk_epoch_id=1,
        binding_epoch=1,
        bindings={LLMRole.REVIEWER: rev_bind, LLMRole.CRITIC: cri_bind},
        feature_packet={"pair": "BTC/USDT:USDT", "candidate_side": "long"},
        candidate_side="long",
        ref_price=50_000.0,
        enqueued_mono=time.monotonic(),
    )
    try:
        res = await coord.execute(snap)
        assert res.decision.machine_verdict == LLMAction.HOLD
        assert res.decision.reason_code == "PRECHECK_CRITIC_CIRCUIT_OPEN"
        assert http_calls == 0
        # Crucial invariant: Reviewer HALF_OPEN probe flag was NOT leaked!
        assert rev_cb._half_open_probe_in_flight is False
        assert rev_cb.can_allow() is True
        assert rev_budget.get_usage_snapshot()["today_requests"] == 0
        assert cri_budget.get_usage_snapshot()["today_requests"] == 0
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_council_heterogeneous_tail_pool_cap_and_epoch_fence():
    """Heterogeneous tail pool is capped at <= 4 (5th tail hard-cancelled non-blockingly),
    and (risk_epoch_id, binding_epoch) fence prevents stale tails from bumping error streaks.
    """
    rev_prov = _make_runtime_provider("prov-rev", base_url="http://127.0.0.1:8001/v1", model="m-a")
    cri_prov = _make_runtime_provider("prov-cri", base_url="http://127.0.0.1:8002/v1", model="m-b")
    rev_bind = RoleBinding(LLMRole.REVIEWER, rev_prov, _make_prompt_bundle("pr-r"))
    cri_bind = RoleBinding(
        LLMRole.CRITIC, cri_prov, _make_prompt_bundle("pr-c", role=LLMRole.CRITIC)
    )
    assert (
        classify_heterogeneity(AgentMode.MULTI, rev_bind, cri_bind)
        == HeterogeneityStatus.HETEROGENEOUS
    )

    release_slow = asyncio.Event()
    current_epoch = [1, 1]  # [risk_epoch_id, binding_epoch]
    telemetry_events: list[tuple[str, bool, ErrorClass]] = []
    audit_outcomes: list[RoleExecutionOutcome] = []

    class SlowRevFastCriticClient:
        async def complete_decision(self, prov, *, role=LLMRole.REVIEWER, **kwargs):
            from freqtrade.llm.client import CompletionOutcome
            from freqtrade.llm.types import CriticDecisionPayload

            if role == LLMRole.CRITIC:
                return CompletionOutcome(
                    payload=CriticDecisionPayload(
                        veto=True,
                        confidence=0.9,
                        risk_multiplier=0.0,
                        reason_code="FAST_VETO",
                        thesis_falsifiers=["high risk"],
                    ),
                    error_class=ErrorClass.NONE,
                    error_detail="",
                    http_status=200,
                    http_ms=2.0,
                    parse_ms=0.5,
                    prompt_tokens=20,
                    completion_tokens=10,
                    thinking_text="",
                    raw_output="{}",
                )
            # Slow Reviewer waits until release_slow, then fails with INVALID_JSON
            await release_slow.wait()
            return CompletionOutcome(
                payload=None,
                error_class=ErrorClass.INVALID_JSON,
                error_detail="malformed tail json",
                http_status=200,
                http_ms=50.0,
                parse_ms=1.0,
                prompt_tokens=20,
                completion_tokens=5,
                thinking_text="",
                raw_output="not-json",
            )

    fake_cli = SlowRevFastCriticClient()
    breakers = {"prov-rev": CircuitBreaker(10, 60.0), "prov-cri": CircuitBreaker(10, 60.0)}
    budgets = {"prov-rev": UsageBudgetGuard(), "prov-cri": UsageBudgetGuard()}

    async def _on_audit(_snap: CouncilJobSnapshot, out: RoleExecutionOutcome) -> None:
        audit_outcomes.append(out)

    coord = CouncilCoordinator(
        get_client=lambda _pid: fake_cli,  # type: ignore[arg-type]
        get_breaker=lambda pid: breakers[pid],
        get_budget=lambda pid: budgets[pid],
        get_provider_semaphore=lambda _pid: asyncio.Semaphore(2),
        get_current_epoch=lambda: (current_epoch[0], current_epoch[1]),
        on_role_audit=_on_audit,
        on_role_telemetry=lambda _s, out, matched: telemetry_events.append(
            (out.role.value, matched, out.error_class)
        ),
        max_bg_tail_slots=4,
    )

    try:
        results = []
        for idx in range(5):
            snap = CouncilJobSnapshot(
                job_id=f"j-{idx}",
                run_id=f"run-{idx}",
                quant_strategy="StratA",
                pair="BTC/USDT:USDT",
                timeframe="5m",
                candle_ts=1765881600 + idx * 300,
                agent_mode=AgentMode.MULTI,
                risk_epoch_id=1,
                binding_epoch=1,
                bindings={LLMRole.REVIEWER: rev_bind, LLMRole.CRITIC: cri_bind},
                feature_packet={"pair": "BTC/USDT:USDT", "candidate_side": "long"},
                candidate_side="long",
                ref_price=50_000.0,
                enqueued_mono=time.monotonic(),
            )
            results.append(await coord.execute(snap))

        # First 4 tails scheduled into bounded pool; 5th rejected non-blockingly & cancelled early
        assert sum(1 for r in results if r.tail_task_scheduled) == 4
        assert coord.active_tail_count <= 4
        assert results[4].tail_task_scheduled is False
        assert results[4].reviewer_outcome is not None
        assert results[4].reviewer_outcome.execution_status == ExecutionStatus.CANCELLED_EARLY

        # Advance binding_epoch BEFORE releasing background tails -> epoch fence blocks streaks!
        current_epoch[1] = 2
        release_slow.set()
        await asyncio.sleep(0.05)

        tail_rev_events = [e for e in telemetry_events if e[0] == "reviewer"]
        assert len(tail_rev_events) == 4
        assert all(matched is False for _, matched, _ in tail_rev_events)
    finally:
        await coord.shutdown()


@pytest.mark.asyncio
async def test_council_same_model_diff_prompt_semaphore_le_2_hard_cancel_and_estimated_tokens():
    """same_model_diff_prompt enforces per-provider semaphore <= 2, hard-cancels peer on
    terminal rejection with execution_status='cancelled_early', and accounts estimate_tokens.
    """
    shared_prov = _make_runtime_provider("prov-shared", model="qwen4-shared")
    rev_bind = RoleBinding(
        LLMRole.REVIEWER,
        shared_prov,
        _make_prompt_bundle("pr-r", prompt_hash="hash-rev", user_template="rev pair={{ pair }}"),
    )
    cri_bind = RoleBinding(
        LLMRole.CRITIC,
        shared_prov,
        _make_prompt_bundle(
            "pr-c",
            role=LLMRole.CRITIC,
            prompt_hash="hash-cri",
            user_template="critic pair={{ pair }} extra prompt words for token estimation",
        ),
    )
    assert (
        classify_heterogeneity(AgentMode.MULTI, rev_bind, cri_bind)
        == HeterogeneityStatus.SAME_MODEL_DIFF_PROMPT
    )

    in_flight = 0
    max_observed = 0
    critic_cancelled = False

    class ConcurrencyCheckingClient:
        async def complete_decision(self, prov, *, role=LLMRole.REVIEWER, **kwargs):
            nonlocal in_flight, max_observed, critic_cancelled
            from freqtrade.llm.client import CompletionOutcome
            from freqtrade.llm.types import LLMDecisionPayload

            in_flight += 1
            max_observed = max(max_observed, in_flight)
            try:
                if role == LLMRole.REVIEWER:
                    await asyncio.sleep(0.02)
                    return CompletionOutcome(
                        payload=LLMDecisionPayload(
                            action="hold", confidence=0.8, risk_scale=0.0, reason="pass"
                        ),
                        error_class=ErrorClass.NONE,
                        error_detail="",
                        http_status=200,
                        http_ms=20.0,
                        parse_ms=0.5,
                        prompt_tokens=30,
                        completion_tokens=10,
                        thinking_text="",
                        raw_output="{}",
                    )
                try:
                    await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    critic_cancelled = True
                    raise
            finally:
                in_flight -= 1

    budget = UsageBudgetGuard(rpm_limit=100, daily_token_limit=100_000)
    breaker = CircuitBreaker(failure_threshold=5, cooldown_secs=60.0)
    sem = asyncio.Semaphore(2)
    audits: list[RoleExecutionOutcome] = []

    async def _on_audit(_snap: CouncilJobSnapshot, out: RoleExecutionOutcome) -> None:
        audits.append(out)

    coord = CouncilCoordinator(
        get_client=lambda _pid: ConcurrencyCheckingClient(),  # type: ignore[arg-type]
        get_breaker=lambda _pid: breaker,
        get_budget=lambda _pid: budget,
        get_provider_semaphore=lambda _pid: sem,
        get_current_epoch=lambda: (1, 1),
        on_role_audit=_on_audit,
        on_role_telemetry=lambda _s, _o, _m: None,
    )

    # Fire 3 concurrent runs on the same provider -> semaphore caps concurrency at <= 2
    snaps = [
        CouncilJobSnapshot(
            job_id=f"j-{i}",
            run_id=f"r-{i}",
            quant_strategy="StratA",
            pair=f"COIN{i}/USDT:USDT",
            timeframe="5m",
            candle_ts=1765881600,
            agent_mode=AgentMode.MULTI,
            risk_epoch_id=1,
            binding_epoch=1,
            bindings={LLMRole.REVIEWER: rev_bind, LLMRole.CRITIC: cri_bind},
            feature_packet={"pair": f"COIN{i}/USDT:USDT", "candidate_side": "long"},
            candidate_side="long",
            ref_price=100.0,
            enqueued_mono=time.monotonic(),
        )
        for i in range(3)
    ]
    results = await asyncio.gather(*(coord.execute(s) for s in snaps))

    assert max_observed <= 2
    assert critic_cancelled is True
    assert all(r.decision.machine_verdict == LLMAction.HOLD for r in results)
    cancelled_critics = [
        o
        for o in audits
        if o.role == LLMRole.CRITIC and o.execution_status == ExecutionStatus.CANCELLED_EARLY
    ]
    assert len(cancelled_critics) == 3

    # Verify estimate_tokens was recorded into UsageBudgetGuard
    expected_est = estimate_tokens(cri_bind.prompt.system_template) + estimate_tokens(
        "critic pair=COIN0/USDT:USDT extra prompt words for token estimation"
    )
    assert cancelled_critics[0].prompt_tokens == expected_est
    assert budget.get_usage_snapshot()["today_tokens"] >= 3 * (40 + expected_est)


@pytest.mark.asyncio
async def test_council_open_position_inspection_calls_only_reviewer_even_when_critic_open():
    """Open-position inspection (candidate_side == '') calls ONLY Reviewer,
    never blocked by Critic.
    """
    rev_prov = _make_runtime_provider("prov-rev", base_url="http://127.0.0.1:8001/v1", model="m-a")
    cri_prov = _make_runtime_provider("prov-cri", base_url="http://127.0.0.1:8002/v1", model="m-b")
    rev_bind = RoleBinding(LLMRole.REVIEWER, rev_prov, _make_prompt_bundle("pr-r"))
    cri_bind = RoleBinding(
        LLMRole.CRITIC, cri_prov, _make_prompt_bundle("pr-c", role=LLMRole.CRITIC)
    )

    rev_cb = CircuitBreaker(failure_threshold=2, cooldown_secs=60.0)
    cri_cb = CircuitBreaker(failure_threshold=1, cooldown_secs=60.0)
    cri_cb.record_failure()  # Critic breaker is OPEN!
    assert cri_cb.state.value == "OPEN"

    called_roles: list[LLMRole] = []

    class ReviewerExitClient:
        async def complete_decision(self, prov, *, role=LLMRole.REVIEWER, **kwargs):
            from freqtrade.llm.client import CompletionOutcome
            from freqtrade.llm.types import LLMDecisionPayload

            called_roles.append(role)
            return CompletionOutcome(
                payload=LLMDecisionPayload(
                    action="exit", confidence=0.91, risk_scale=0.0, reason="take profit"
                ),
                error_class=ErrorClass.NONE,
                error_detail="",
                http_status=200,
                http_ms=5.0,
                parse_ms=0.5,
                prompt_tokens=20,
                completion_tokens=10,
                thinking_text="",
                raw_output="{}",
            )

    coord = CouncilCoordinator(
        get_client=lambda _pid: ReviewerExitClient(),  # type: ignore[arg-type]
        get_breaker=lambda pid: rev_cb if pid == "prov-rev" else cri_cb,
        get_budget=lambda _pid: UsageBudgetGuard(),
        get_provider_semaphore=lambda _pid: asyncio.Semaphore(2),
        get_current_epoch=lambda: (1, 1),
        on_role_audit=lambda _s, _o: asyncio.sleep(0),
        on_role_telemetry=lambda _s, _o, _m: None,
    )
    snap = CouncilJobSnapshot(
        job_id="j-open",
        run_id="r-open",
        quant_strategy="StratA",
        pair="BTC/USDT:USDT",
        timeframe="5m",
        candle_ts=1765881600,
        agent_mode=AgentMode.MULTI,
        risk_epoch_id=1,
        binding_epoch=1,
        bindings={LLMRole.REVIEWER: rev_bind, LLMRole.CRITIC: cri_bind},
        feature_packet={"pair": "BTC/USDT:USDT", "candidate_side": ""},
        candidate_side="",  # open-position inspection!
        ref_price=50_000.0,
        enqueued_mono=time.monotonic(),
    )
    res = await coord.execute(snap)
    assert called_roles == [LLMRole.REVIEWER]
    assert res.critic_outcome is None
    assert res.llm_decision.action == "exit"
    assert res.llm_decision.is_actionable is True


def test_qwen_strategy_no_max_drawdown_and_bot_loop_start_tick_cache_no_in_flight_cache():
    """QwenBinancePerpsStrategy omits MaxDrawdown from protections(); bot_loop_start clears
    per-tick cache and NEVER caches PENDING_IN_FLIGHT.
    """
    StrategyCls = _load_qwen_strategy_cls()
    strat = StrategyCls({"trading_mode": "futures", "timeframe": "5m", "llm": {"enabled": True}})

    methods = [p["method"] for p in strat.protections]
    assert "MaxDrawdown" not in methods
    assert "CooldownPeriod" in methods
    assert "StoplossGuard" in methods

    # Mock DataProvider with candle_ts=1000
    candle_dt = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
    df = pd.DataFrame([{"date": candle_dt, "close": 50_000.0}])
    in_flight_state = {"flag": True}
    dp_calls = {"get_llm": 0}

    settled_dec = LLMDecision(
        pair="BTC/USDT:USDT",
        action="long",
        confidence=0.85,
        risk_scale=0.8,
        reason="ok",
        trace_id="tr-1",
        timestamp_utc=candle_dt,
        candle_ts=int(candle_dt.timestamp()),
        prompt_version="1.0",
        prompt_hash="h1",
        provider_id="p1",
        error_class=ErrorClass.NONE,
        is_actionable=True,
    )
    degraded_dec = LLMDecision.degraded("BTC/USDT:USDT", ErrorClass.UNAVAILABLE, "in_flight")

    dp = MagicMock()
    dp.get_analyzed_dataframe.return_value = (df, candle_dt)
    dp.is_llm_in_flight.side_effect = lambda pair, ts: in_flight_state["flag"]

    def _get_llm(pair, expected_candle_ts=None):
        dp_calls["get_llm"] += 1
        return degraded_dec if in_flight_state["flag"] else settled_dec

    dp.get_llm_decision.side_effect = _get_llm
    dp.get_llm_council_decision.return_value = CouncilDecision(
        run_id="r1",
        agent_mode=AgentMode.SINGLE,
        binding_epoch=1,
        machine_verdict=LLMAction.LONG,
        final_confidence=0.85,
        final_risk_scale=0.8,
        reason_code="APPROVED",
    )
    strat.dp = dp

    # Start Tick 1 while in_flight=True -> MUST NOT cache PENDING_IN_FLIGHT
    strat.bot_loop_start(candle_dt)
    d1, _, _ = strat._get_tick_council_decision("BTC/USDT:USDT")
    assert d1.is_actionable is False
    assert dp_calls["get_llm"] == 1

    # In-flight finishes within same tick -> next call re-queries dp and caches settled result!
    in_flight_state["flag"] = False
    d2, _, _ = strat._get_tick_council_decision("BTC/USDT:USDT")
    assert d2.is_actionable is True
    assert dp_calls["get_llm"] == 2

    # Subsequent call within SAME tick hits cache (no extra dp call)
    d3, _, _ = strat._get_tick_council_decision("BTC/USDT:USDT")
    assert d3.trace_id == "tr-1"
    assert dp_calls["get_llm"] == 2

    # Next bot_loop_start clears per-tick cache -> re-queries dp
    strat.bot_loop_start(candle_dt + timedelta(seconds=5))
    strat._get_tick_council_decision("BTC/USDT:USDT")
    assert dp_calls["get_llm"] == 3


# ---------------------------------------------------------------------------
# Block 3: Role Eval & Cold-Start
# ---------------------------------------------------------------------------


@settings(max_examples=25, deadline=None)
@given(
    raw_rets=st.lists(
        st.floats(min_value=-0.05, max_value=0.05, allow_nan=False, allow_infinity=False),
        min_size=20,
        max_size=30,
    ),
    sides=st.lists(st.sampled_from(["long", "short"]), min_size=20, max_size=30),
)
def test_hypothesis_eval_section_3_2_formulas_and_gates_fail_closed(
    raw_rets: list[float],
    sides: list[str],
):
    """Property test: verifies §3.2 net_ret_4_bps (1.5x fee stress), Reviewer opposite-side -> hold,
    action_rate [0.05, 0.95], filter_alpha_bps >= 0, A/B delta_bps >= 0, Critic veto_rate
    [0.05, 0.60], veto_alpha_bps >= 0, and None/NaN fail-closed.
    """
    n = min(len(raw_rets), len(sides))
    raw_rets = raw_rets[:n]
    sides = sides[:n]

    # Verify exact 1.5x fee stress formula for every sample
    for r, s in zip(raw_rets, sides, strict=True):
        dir_sign = 1.0 if s == "long" else -1.0
        expected = round((dir_sign * r - 1.5 * 2.0 * DEFAULT_TAKER_FEE) * 10_000.0, 2)
        assert _compute_net_ret_4_bps(s, r, fee_stress_multiplier=1.5) == expected

    # Construct Reviewer samples where index 0 outputs OPPOSITE side -> must normalize to hold!
    rev_samples = []
    for i, (r, s) in enumerate(zip(raw_rets, sides, strict=True)):
        opp = "short" if s == "long" else "long"
        act = opp if i == 0 else (s if i < n // 2 else "hold")
        rev_samples.append(
            {
                "candidate_side": s,
                "forward_status": ForwardStatus.MATERIALIZED.value,
                "forward_ret_4": r,
                "net_ret_4_bps": _compute_net_ret_4_bps(s, r),
                "action": act,
                "error_class": ErrorClass.NONE.value,
                "total_ms": 10.0,
            }
        )
    arm_rev = _summarize_arm(rev_samples, role=LLMRole.REVIEWER)
    # Sample 0 (opposite side) MUST NOT be counted as approved!
    expected_approved_cnt = (n // 2) - 1
    assert arm_rev["scored_samples"] == n
    assert arm_rev["action_rate"] == round(expected_approved_cnt / n, 4)

    # Verify Reviewer gates pass iff action_rate in [0.05, 0.95] and filter_alpha_bps >= 0
    passed, _, checks = evaluate_role_promotion_gates(
        arm_rev, None, role=LLMRole.REVIEWER, min_samples=20, max_json_error_rate=0.05
    )
    check_map = {c.code: c.verdict for c in checks}
    exp_ar_ok = 0.05 <= arm_rev["action_rate"] <= 0.95
    exp_fa_ok = arm_rev["filter_alpha_bps"] is not None and arm_rev["filter_alpha_bps"] >= 0.0
    assert (check_map["REVIEWER_ACTION_RATE_BOUNDS"] == "PASS") is exp_ar_ok
    assert (check_map["REVIEWER_FILTER_ALPHA_BPS"] == "PASS") is exp_fa_ok
    assert passed is (exp_ar_ok and exp_fa_ok)

    # A/B delta_bps check: identical Arm B vs Arm A has delta_bps == 0.0 -> PASS
    _, _, ab_checks = evaluate_role_promotion_gates(
        arm_rev, arm_rev, role=LLMRole.REVIEWER, min_samples=20, max_json_error_rate=0.05
    )
    ab_map = {c.code: c.verdict for c in ab_checks}
    assert ab_map["AB_DELTA_BPS"] == ("PASS" if arm_rev["filter_alpha_bps"] is not None else "FAIL")

    # Critic samples: 25% veto rate -> veto_rate in [0.05, 0.60]
    cri_samples = []
    for i, (r, s) in enumerate(zip(raw_rets, sides, strict=True)):
        cri_samples.append(
            {
                "candidate_side": s,
                "forward_status": ForwardStatus.MATERIALIZED.value,
                "forward_ret_4": r,
                "net_ret_4_bps": _compute_net_ret_4_bps(s, r),
                "veto": i < max(1, n // 4),
                "error_class": ErrorClass.NONE.value,
                "total_ms": 10.0,
            }
        )
    arm_cri = _summarize_arm(cri_samples, role=LLMRole.CRITIC)
    cri_passed, _, cri_checks = evaluate_role_promotion_gates(
        arm_cri, None, role=LLMRole.CRITIC, min_samples=20, max_json_error_rate=0.05
    )
    cri_map = {c.code: c.verdict for c in cri_checks}
    assert cri_map["CRITIC_VETO_RATE_BOUNDS"] == "PASS"
    exp_va_ok = arm_cri["veto_alpha_bps"] is not None and arm_cri["veto_alpha_bps"] >= 0.0
    assert (cri_map["CRITIC_VETO_ALPHA_BPS"] == "PASS") is exp_va_ok
    assert cri_passed is exp_va_ok

    # None / NaN fail-closed invariant
    for bad_val in (None, float("nan"), float("inf")):
        bad_arm = {
            "role": "reviewer",
            "scored_samples": 25,
            "json_error_rate": 0.0,
            "action_rate": 0.5,
            "filter_alpha_bps": bad_val,
        }
        ok, _, dets = evaluate_role_promotion_gates(bad_arm, None, role=LLMRole.REVIEWER)
        assert ok is False
        assert any(d.code == "REVIEWER_FILTER_ALPHA_BPS" and d.verdict == "FAIL" for d in dets)


def test_eval_min_20_scored_samples_and_live_reeval_revocation_bumps_binding_epoch(
    tmp_path: Path,
):
    """Live cert requires scored_samples >= max(20, min_samples); live re-eval failing
    writes passed=0, revokes certificate, bumps binding_epoch, and calls reload_runtime_state().
    """
    store = _make_store(tmp_path)
    try:
        prov = store.create_provider(
            ProviderCreate(name="P1", base_url="http://127.0.0.1:8001/v1", model="m1")
        )
        prompt = store.create_prompt(
            PromptCreate(
                profile="rev",
                role=LLMRole.REVIEWER,
                system_template="sys",
                user_template="pair={{ pair }}",
            )
        )
        prov_rt = store.get_provider_runtime(prov.id)
        prompt_b = store.get_prompt_bundle(prompt.id)
        assert prov_rt is not None and prompt_b is not None

        act_key = _binding_activation_key(
            quant_strategy="StratLive",
            timeframe="5m",
            binding=RoleBinding(LLMRole.REVIEWER, prov_rt, prompt_b),
        )
        # Seed initial PASS cert and active 2D binding
        store.append_eval_certificate(
            activation_key=act_key,
            quant_strategy="StratLive",
            timeframe="5m",
            role=LLMRole.REVIEWER,
            prompt_version_id=prompt.id,
            prompt_hash=prompt.prompt_hash,
            resolved_model_id=prov.model,
            provider_endpoint_scope="http://127.0.0.1:8001/v1",
            source_env="live",
            passed=True,
        )
        store.upsert_strategy_binding("StratLive", LLMRole.REVIEWER, prompt.id, prov.id)
        epoch_before = int(store.get_runtime_state()["binding_epoch"])

        # Seed only 10 materialized decision_runs (< 20 floor even though payload.min_samples=5)
        for i in range(10):
            tid = f"tr-seed-{i}"
            store.insert_audit_log(
                {
                    "trace_id": tid,
                    "ts_utc": f"2026-12-16T08:{i:02d}:00+00:00",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765872000 + i * 300,
                    "provider_id": prov.id,
                    "prompt_version_id": prompt.id,
                    "prompt_hash": prompt.prompt_hash,
                    "input_snapshot": {"pair": "BTC/USDT:USDT"},
                    "action": "long",
                    "confidence": 0.8,
                    "risk_scale": 0.5,
                    "error_class": "NONE",
                    "candidate_side": "long",
                    "ref_price": 50_000.0,
                    "run_id": f"run-seed-{i}",
                    "role": "reviewer",
                }
            )
            store.insert_decision_run(
                {
                    "run_id": f"run-seed-{i}",
                    "ts_utc": f"2026-12-16T08:{i:02d}:00+00:00",
                    "quant_strategy": "StratLive",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765872000 + i * 300,
                    "mature_at_ts": 1765872000 + i * 300 + 3600,
                    "agent_mode": "single",
                    "binding_epoch": epoch_before,
                    "candidate_side": "long",
                    "ref_price": 50_000.0,
                    "machine_verdict": "long",
                    "reviewer_trace_id": tid,
                    "forward_status": "materialized",
                    "forward_ret_4": 0.01,
                }
            )

        def ok_handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": (
                                    '{"action":"long","confidence":0.8,'
                                    '"risk_scale":0.5,"reason":"ok"}'
                                )
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                },
            )

        reload_calls = {"n": 0}
        fake_mgr = SimpleNamespace(
            reload_runtime_state=lambda: reload_calls.__setitem__("n", reload_calls["n"] + 1)
        )
        cfg = _api_config(tmp_path, runmode=RunMode.LIVE, dry_run=False, strategy="StratLive")
        runner = EvalRunner(
            store=store,
            config=cfg,
            ssrf_policy=SSRFPolicy(),
            client_factory=lambda: OpenAICompatClient(
                SSRFPolicy(), transport=httpx.MockTransport(ok_handler)
            ),
            manager=fake_mgr,
        )
        try:
            run = runner.start_run(
                EvalRunCreate(
                    name="live-reeval-fail",
                    arm_a_provider_id=prov.id,
                    arm_a_prompt_id=prompt.id,
                    quant_strategy="StratLive",
                    timeframe="5m",
                    role=LLMRole.REVIEWER,
                    snapshot_source="live",
                    min_samples=5,  # must be floored to 20!
                )
            )
            deadline = time.monotonic() + 5.0
            final = store.get_eval_run(run.id)
            while final and final.status in ("pending", "running") and time.monotonic() < deadline:
                time.sleep(0.05)
                final = store.get_eval_run(run.id)

            assert final is not None
            assert final.status == "completed"
            assert final.passed_gates is False
            assert any(
                g.code == "MIN_SCORED_SAMPLES" and g.threshold == 20 and g.verdict == "FAIL"
                for g in final.gate_details
            )
            # Live re-eval failure immediately revokes cert, bumps binding_epoch, reloads manager
            latest_cert = store.get_latest_eval_certificate(act_key)
            assert latest_cert is not None and latest_cert.passed is False
            assert int(store.get_runtime_state()["binding_epoch"]) > epoch_before
            assert reload_calls["n"] >= 1
        finally:
            runner.shutdown()
    finally:
        store.close()


def test_cold_start_path_a_user_version_guard_and_path_b_permanent_close_at_20_samples(
    tmp_path: Path,
):
    """Path A enforces sibling user_version >= 2 (409 DRYRUN_MIGRATION_REQUIRED) + short-lived RO
    pull; Path B permanently closes at 20 samples (409 COLD_START_EXHAUSTED) while active override
    remains runnable with soft warn badge (COLD_START_REEVAL_DUE).
    """
    reset_llm_api_caches()
    cfg = _api_config(tmp_path, runmode=RunMode.WEBSERVER, dry_run=False, strategy="StratCold")
    client = _build_api_client(cfg)
    try:
        headers = _auth_headers(client)
        p1 = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={"name": "LiveP", "base_url": "http://127.0.0.1:8001/v1", "model": "qwen4"},
        ).json()
        pr_rev = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "rev",
                "role": "reviewer",
                "system_template": "sys",
                "user_template": "pair={{ pair }}",
            },
        ).json()
        pr_cri = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "cri",
                "role": "critic",
                "system_template": "sys-cri",
                "user_template": "pair={{ pair }}",
            },
        ).json()

        # Path A with sibling dryrun DB at user_version = 1 -> 409 DRYRUN_MIGRATION_REQUIRED
        sibling_path = tmp_path / "llm_audit.dryrun.sqlite"
        conn = sqlite3.connect(str(sibling_path))
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        conn.close()

        r_v1 = client.put(
            "/api/v1/llm/bindings/StratCold/reviewer",
            headers=headers,
            json={
                "prompt_version_id": pr_rev["id"],
                "provider_id": p1["id"],
                "enabled": True,
                "cold_start_action": "import_dryrun",
            },
        )
        assert r_v1.status_code == 409
        assert r_v1.json()["detail"]["code"] == "DRYRUN_MIGRATION_REQUIRED"

        # Upgrade sibling dryrun DB to user_version = 2 and insert matching PASS cert -> Path A OK!
        sibling_path.unlink()
        dry_store = LLMStore(sibling_path, SecretBox(tmp_path / ".dry_key"))
        try:
            from freqtrade.rpc.api_server.api_llm import _get_store

            live_store = _get_store(cfg)
            prov_rt = live_store.get_provider_runtime(p1["id"])
            prompt_b = live_store.get_prompt_bundle(pr_rev["id"])
            assert prov_rt is not None and prompt_b is not None
            act_key = _binding_activation_key(
                quant_strategy="StratCold",
                timeframe="5m",
                binding=RoleBinding(LLMRole.REVIEWER, prov_rt, prompt_b),
            )
            dry_store.append_eval_certificate(
                activation_key=act_key,
                quant_strategy="StratCold",
                timeframe="5m",
                role=LLMRole.REVIEWER,
                prompt_version_id=pr_rev["id"],
                prompt_hash=prompt_b.prompt_hash,
                resolved_model_id=prov_rt.model,
                provider_endpoint_scope="http://127.0.0.1:8001/v1",
                source_env="dry_run",
                passed=True,
            )
        finally:
            dry_store.close()

        r_a_ok = client.put(
            "/api/v1/llm/bindings/StratCold/reviewer",
            headers=headers,
            json={
                "prompt_version_id": pr_rev["id"],
                "provider_id": p1["id"],
                "enabled": True,
                "cold_start_action": "import_dryrun",
            },
        )
        assert r_a_ok.status_code == 200
        assert r_a_ok.json()["certificate_status"] == "passed"

        # Path B on Critic (< 20 live samples) -> activates cold_start_override
        r_b_ok = client.put(
            "/api/v1/llm/bindings/StratCold/critic",
            headers=headers,
            json={
                "prompt_version_id": pr_cri["id"],
                "provider_id": p1["id"],
                "enabled": True,
                "cold_start_action": "override",
                "audit_reason": "initial cold start rollout",
            },
        )
        assert r_b_ok.status_code == 200
        assert r_b_ok.json()["certificate_status"] == "cold_start_override"

        # Accumulate 20 materialized live scored samples -> Path B permanently closes (409)
        live_store = _get_store(cfg)
        for i in range(20):
            live_store.insert_decision_run(
                {
                    "run_id": f"cold-run-{i}",
                    "ts_utc": f"2026-12-16T09:{i:02d}:00+00:00",
                    "quant_strategy": "StratCold",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1765875600 + i * 300,
                    "mature_at_ts": 1765875600 + i * 300 + 3600,
                    "agent_mode": "multi",
                    "binding_epoch": 1,
                    "candidate_side": "long",
                    "ref_price": 50_000.0,
                    "machine_verdict": "long",
                    "forward_status": "materialized",
                    "forward_ret_4": 0.005,
                }
            )

        # Re-trying Path B now -> 409 COLD_START_EXHAUSTED
        r_b_closed = client.put(
            "/api/v1/llm/bindings/StratCold/critic",
            headers=headers,
            json={
                "prompt_version_id": pr_cri["id"],
                "provider_id": p1["id"],
                "enabled": True,
                "cold_start_action": "override",
                "audit_reason": "second attempt",
            },
        )
        assert r_b_closed.status_code == 409
        assert r_b_closed.json()["detail"]["code"] == "COLD_START_EXHAUSTED"

        # Meanwhile the existing cold_start_override binding remains runnable with soft warn badge!
        live_store.update_agent_mode(AgentMode.MULTI)
        status = client.get("/api/v1/llm/status?strategy=StratCold", headers=headers).json()
        cri_inv = next(i for i in status["preflight_invariants"] if i["key"] == "critic")
        assert cri_inv["status"] == "warn"
        assert cri_inv["code"] == "COLD_START_REEVAL_DUE"
    finally:
        reset_llm_api_caches()


def test_put_provider_5_field_whitelist_invalidation_vs_non_key_field_update(tmp_path: Path):
    """PUT /llm/providers/{id}: non-key fields refresh updated_at without bumping binding_epoch;
    all 5 key whitelist fields (model, base_url, response_format_mode, send_chat_template_kwargs,
    max_tokens) increment binding_epoch and invalidate old activation_key.
    """
    reset_llm_api_caches()
    cfg = _api_config(tmp_path, runmode=RunMode.WEBSERVER, dry_run=True, strategy="StratKey")
    client = _build_api_client(cfg)
    try:
        headers = _auth_headers(client)
        p = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "name": "InitialName",
                "base_url": "http://127.0.0.1:8001/v1",
                "model": "qwen-v1",
                "response_format_mode": "json_schema",
                "send_chat_template_kwargs": True,
                "max_tokens": 512,
                "rpm_limit": 60,
            },
        ).json()
        pid = p["id"]
        from freqtrade.rpc.api_server.api_llm import _get_store

        store = _get_store(cfg)
        ep0, ts0 = store.get_runtime_state_version()
        time.sleep(0.01)

        # Non-key field updates -> binding_epoch UNCHANGED, updated_at REFRESHED
        r_non_key = client.put(
            f"/api/v1/llm/providers/{pid}",
            headers=headers,
            json={"name": "RenamedOnly", "rpm_limit": 120, "timeout_read_s": 30.0},
        )
        assert r_non_key.status_code == 200
        ep1, ts1 = store.get_runtime_state_version()
        assert ep1 == ep0
        assert ts1 >= ts0

        # Each of the 5 key whitelist fields MUST increment binding_epoch
        key_mutations = [
            {"model": "qwen-v2"},
            {"base_url": "http://127.0.0.1:8002/v1"},
            {"response_format_mode": "json_object"},
            {"send_chat_template_kwargs": False},
            {"max_tokens": 1024},
        ]
        prev_ep = ep1
        for mut in key_mutations:
            resp = client.put(f"/api/v1/llm/providers/{pid}", headers=headers, json=mut)
            assert resp.status_code == 200
            cur_ep, _ = store.get_runtime_state_version()
            assert cur_ep == prev_ep + 1, f"Expected binding_epoch bump for mutation {mut}"
            prev_ep = cur_ep
    finally:
        reset_llm_api_caches()


# ---------------------------------------------------------------------------
# Block 4: Single-Tx Attribution, Two-Ledger & Webserver Dual-Mode
# ---------------------------------------------------------------------------


def test_single_tx_trade_flush_and_custom_data_commit_and_rollback_atomicity():
    """Trade.session.flush() + _CustomData share a single DB transaction
    (atomic rollback & commit).
    """
    init_db("sqlite://")
    bot = FreqtradeBot.__new__(FreqtradeBot)
    bot.strategy = SimpleNamespace(get_strategy_name=lambda: "QwenBinancePerpsStrategy")
    bot.llm = SimpleNamespace(agent_mode=AgentMode.MULTI)

    # 1. Rollback atomicity: flushed Trade + _CustomData both vanish on rollback
    t_rb = Trade(
        pair="BTC/USDT:USDT",
        stake_amount=100.0,
        amount=1.0,
        amount_requested=1.0,
        open_rate=100.0,
        open_rate_requested=100.0,
        fee_open=0.0005,
        fee_close=0.0005,
        exchange="binance",
        is_open=True,
        open_date=datetime(2026, 12, 16, 10, 0),
    )
    Trade.session.add(t_rb)
    Trade.session.flush()
    assert t_rb.id is not None
    bot._upsert_trade_llm_custom_data_same_tx(
        trade_id=int(t_rb.id),
        order_id="ord-rb-1",
        run_id="run-rb-1",
        pos_adjust=False,
    )
    Trade.session.rollback()
    assert Trade.session.scalars(select(Trade)).all() == []
    assert Trade.session.scalars(select(_CustomData)).all() == []

    # 2. Single-tx commit atomicity: Trade + _CustomData persisted together in Trade.commit()
    t_ok = Trade(
        pair="ETH/USDT:USDT",
        stake_amount=200.0,
        amount=2.0,
        amount_requested=2.0,
        open_rate=100.0,
        open_rate_requested=100.0,
        fee_open=0.0005,
        fee_close=0.0005,
        exchange="binance",
        is_open=True,
        open_date=datetime(2026, 12, 16, 10, 5),
    )
    Trade.session.add(t_ok)
    Trade.session.flush()
    assert t_ok.id is not None
    bot._upsert_trade_llm_custom_data_same_tx(
        trade_id=int(t_ok.id),
        order_id="ord-ok-1",
        run_id="run-ok-1",
        pos_adjust=False,
    )
    bot._upsert_trade_llm_custom_data_same_tx(
        trade_id=int(t_ok.id),
        order_id="ord-ok-2",
        run_id="run-ok-2",
        pos_adjust=True,
    )
    Trade.commit()

    cd = Trade.session.scalars(
        select(_CustomData).where(
            _CustomData.ft_trade_id == t_ok.id,
            _CustomData.cd_key == "llm_attribution",
        )
    ).first()
    assert cd is not None
    assert cd.cd_type == "dict"
    parsed = json.loads(cd.cd_value)
    assert parsed["entry_run_id"] == "run-ok-1"
    assert parsed["llm_order_runs"] == {"ord-ok-1": "run-ok-1", "ord-ok-2": "run-ok-2"}
    assert parsed["agent_mode"] == "multi"


def test_reconciler_orphans_monotonic_watermark_zero_tradesv3_two_ledger_and_dual_role_prune(
    tmp_path: Path,
):
    """Covers OrderAttributionReconciler (orphan reconciled_unlinked, monotonic watermark,
    trade_outcomes upsert), ForwardReturnMaterializer (>24h unavailable head-of-line protection),
    zero-tradesv3 Two-Ledger compute_live_attribution, and dual-role prune_audit_logs protection.
    """
    store = _make_store(tmp_path)
    try:
        # Seed decision_runs: 1 stale missing-OHLCV (>24h past mature_at_ts), 1 fresh with OHLCV
        base_ts = int(datetime(2026, 12, 14, 0, 0, tzinfo=UTC).timestamp())
        now_ts = base_ts + FORWARD_UNAVAILABLE_GRACE_SECS + 10_000
        fresh_ts = now_ts - 7200

        store.insert_decision_run(
            {
                "run_id": "run-stale-hol",
                "ts_utc": "2026-12-14T00:00:00+00:00",
                "quant_strategy": "StratTwo",
                "pair": "MISSING/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": base_ts,
                "mature_at_ts": base_ts + 3600,
                "agent_mode": "multi",
                "binding_epoch": 1,
                "candidate_side": "long",
                "ref_price": 100.0,
                "machine_verdict": "long",
                "reviewer_trace_id": "tr-hol-rev",
                "critic_trace_id": "tr-hol-cri",
                "forward_status": "pending",
            }
        )
        store.insert_decision_run(
            {
                "run_id": "run-fresh-ok",
                "ts_utc": "2026-12-15T00:00:00+00:00",
                "quant_strategy": "StratTwo",
                "pair": "BTC/USDT:USDT",
                "timeframe": "5m",
                "candle_ts": fresh_ts,
                "mature_at_ts": fresh_ts + 3600,
                "agent_mode": "multi",
                "binding_epoch": 1,
                "candidate_side": "long",
                "ref_price": 100.0,
                "machine_verdict": "long",
                "reviewer_trace_id": "tr-ok-rev",
                "critic_trace_id": "tr-ok-cri",
                "human_decision": "approved",
                "forward_status": "pending",
            }
        )

        # Insert Reviewer + Critic audit logs (with old timestamps > 30d) + 1 unreferenced old log
        old_ts = "2025-01-01T00:00:00+00:00"
        for tid, role, run_id in (
            ("tr-ok-rev", "reviewer", "run-fresh-ok"),
            ("tr-ok-cri", "critic", "run-fresh-ok"),
            ("tr-old-orphan", "reviewer", None),
        ):
            store.insert_audit_log(
                {
                    "trace_id": tid,
                    "ts_utc": old_ts,
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": fresh_ts,
                    "provider_id": "p1",
                    "prompt_version_id": "pv1",
                    "prompt_hash": "h1",
                    "action": "long" if role == "reviewer" else "hold",
                    "confidence": 0.8,
                    "risk_scale": 0.5,
                    "error_class": "NONE",
                    "candidate_side": "long",
                    "ref_price": 100.0,
                    "run_id": run_id,
                    "role": role,
                    "provider_model_snapshot": "qwen4",
                }
            )

        # Build OHLCV DataFrame for BTC/USDT:USDT covering fresh_ts .. fresh_ts + 15*300s
        ohlcv_rows = [
            {
                "date": datetime.fromtimestamp(fresh_ts + i * 300, tz=UTC),
                "close": 100.0 + i * 0.5,
            }
            for i in range(16)
        ]
        btc_df = pd.DataFrame(ohlcv_rows)
        dp = MagicMock()
        dp.ohlcv.side_effect = lambda pair, tf, copy=False, candle_type=None: (
            btc_df if pair == "BTC/USDT:USDT" else pd.DataFrame()
        )
        cfg = _api_config(tmp_path, strategy="StratTwo")
        mat = ForwardReturnMaterializer(store, cfg, dataprovider=dp)
        counts = mat.materialize_pending(now_ts=now_ts, limit=100)
        assert counts["unavailable"] == 1
        assert counts["materialized"] == 1
        assert store.get_decision_run("run-stale-hol")["forward_status"] == "unavailable"  # type: ignore[index]
        assert store.get_decision_run("run-fresh-ok")["forward_status"] == "materialized"  # type: ignore[index]

        # OrderAttributionReconciler: 1 LLM-linked closed + 1 orphan closed + 1 open trade
        reconciler = OrderAttributionReconciler(store)
        batch = ReconciliationBatchDTO(
            open_trades=[
                TradeOutcomeRecord(
                    trade_id=201,
                    quant_strategy="StratTwo",
                    is_open=True,
                    is_short=False,
                    orders=[{"order_id": "ord-open-1", "event_type": "entry"}],
                    custom_attribution={
                        "entry_run_id": "run-fresh-ok",
                        "agent_mode": "multi",
                        "llm_order_runs": {"ord-open-1": "run-fresh-ok"},
                    },
                )
            ],
            closed_trades=[
                TradeOutcomeRecord(
                    trade_id=101,
                    quant_strategy="StratTwo",
                    is_open=False,
                    is_short=False,
                    close_profit_abs=42.5,
                    close_profit=0.0425,
                    mfe_pct=5.0,
                    mae_pct=-1.0,
                    closed_at_utc="2026-12-16T10:00:00+00:00",
                    orders=[{"order_id": "ord-101", "event_type": "entry"}],
                    custom_attribution={
                        "entry_run_id": "run-fresh-ok",
                        "agent_mode": "multi",
                        "llm_order_runs": {"ord-101": "run-fresh-ok"},
                    },
                ),
                TradeOutcomeRecord(
                    trade_id=102,
                    quant_strategy="StratTwo",
                    is_open=False,
                    is_short=False,
                    close_profit_abs=-10.0,
                    close_profit=-0.01,
                    closed_at_utc="2026-12-16T11:00:00+00:00",
                    orders=[],  # orphan without custom_attribution!
                    custom_attribution=None,
                ),
            ],
            max_closed_ts_utc="2026-12-16T11:00:00+00:00",
        )
        rec_stats = reconciler.reconcile_batch(batch)
        assert rec_stats["outcomes_upserted"] == 3
        assert rec_stats["unlinked_orphans"] == 1
        assert store.get_runtime_state()["last_reconciled_close_ts"] == "2026-12-16T11:00:00+00:00"

        # Orphan attribution must be tagged reconciled_unlinked
        orphan_events = store.list_trade_attributions(102)
        assert len(orphan_events) == 1
        assert orphan_events[0].quant_enter_tag == "reconciled_unlinked"
        assert orphan_events[0].run_id is None

        # Monotonic watermark: older batch must NEVER regress last_reconciled_close_ts
        reconciler.reconcile_batch(
            ReconciliationBatchDTO(max_closed_ts_utc="2026-12-16T08:00:00+00:00")
        )
        assert store.get_runtime_state()["last_reconciled_close_ts"] == "2026-12-16T11:00:00+00:00"

        # Zero-tradesv3 Two-Ledger: cfg['db_url'] is nonexistent, yet both ledgers populate!
        attr_out = compute_live_attribution(store, cfg, quant_strategy="StratTwo")
        assert len(attr_out.machine_ledger) >= 1
        assert any(r.missing_fwd_n >= 0 and r.coverage_pct >= 0.0 for r in attr_out.machine_ledger)
        assert len(attr_out.live_ledger) >= 1
        assert (
            attr_out.live_ledger[0].n_trades == 1
        )  # only closed linked trades count toward realized live_ledger n_trades
        assert attr_out.live_ledger[0].realized_pnl_abs == pytest.approx(42.5)
        assert attr_out.live_ledger[0].human_approved_n == 1

        # Dual-role prune_audit_logs: both reviewer_trace_id AND critic_trace_id for open/attributed
        # run-fresh-ok are PROTECTED, while unreferenced old tr-old-orphan IS pruned!
        pruned = store.prune_audit_logs(retention_days=30)
        assert pruned == 1
        assert store.get_audit_detail("tr-ok-rev") is not None
        assert store.get_audit_detail("tr-ok-cri") is not None
        assert store.get_audit_detail("tr-old-orphan") is None
    finally:
        store.close()


def test_webserver_dual_mode_runtime_required_active_strategy_none_and_5s_split_brain_sync(
    tmp_path: Path,
):
    """Webserver offline mode: runtime_attached=False, active_strategy=None without --strategy,
    POST /llm/halt/resume -> 409 RUNTIME_REQUIRED; LLMManager state sync loop picks up external
    webserver SQLite mutations automatically.
    """
    reset_llm_api_caches()
    ws_cfg = _api_config(
        tmp_path,
        runmode=RunMode.WEBSERVER,
        dry_run=True,
        strategy=None,
        db_name="shared_llm.sqlite",
    )
    client = _build_api_client(ws_cfg, rpc=None)
    try:
        headers = _auth_headers(client)

        # Standalone webserver without --strategy
        st_resp = client.get("/api/v1/llm/status", headers=headers)
        assert st_resp.status_code == 200
        st_body = st_resp.json()
        assert st_body["runtime_attached"] is False
        assert st_body["active_strategy"] is None

        # POST /llm/halt/resume -> 409 RUNTIME_REQUIRED
        res_resp = client.post(
            "/api/v1/llm/halt/resume",
            headers=headers,
            json={"audit_reason": "offline attempt", "confirmed_capital": 10_000.0},
        )
        assert res_resp.status_code == 409
        assert res_resp.json()["detail"]["code"] == "RUNTIME_REQUIRED"

        # Seed provider + prompts via webserver API
        p1 = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={"name": "RevP", "base_url": "http://127.0.0.1:8001/v1", "model": "rev-m"},
        ).json()
        p2 = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={"name": "CriP", "base_url": "http://127.0.0.1:8002/v1", "model": "cri-m"},
        ).json()
        pr_r = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "rev",
                "role": "reviewer",
                "system_template": "sys-r",
                "user_template": "pair={{ pair }}",
            },
        ).json()
        pr_c = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "cri",
                "role": "critic",
                "system_template": "sys-c",
                "user_template": "pair={{ pair }}",
            },
        ).json()

        # Start online LLMManager pointing at the SAME SQLite DB with fast sync interval (0.05s)
        trade_cfg = _api_config(
            tmp_path,
            runmode=RunMode.DRY_RUN,
            dry_run=True,
            strategy="SplitBrainStrat",
            db_name="shared_llm.sqlite",
        )
        trade_cfg["llm"]["state_sync_interval_secs"] = 0.05
        dp = DataProvider(trade_cfg, exchange=None)
        mgr = LLMManager(trade_cfg, dp)
        try:
            assert mgr.agent_mode == AgentMode.SINGLE
            # Mutate bindings & switch mode to MULTI from standalone webserver (separate store)
            assert (
                client.put(
                    "/api/v1/llm/bindings/SplitBrainStrat/reviewer",
                    headers=headers,
                    json={
                        "prompt_version_id": pr_r["id"],
                        "provider_id": p1["id"],
                        "enabled": True,
                    },
                ).status_code
                == 200
            )
            assert (
                client.put(
                    "/api/v1/llm/bindings/SplitBrainStrat/critic",
                    headers=headers,
                    json={
                        "prompt_version_id": pr_c["id"],
                        "provider_id": p2["id"],
                        "enabled": True,
                    },
                ).status_code
                == 200
            )
            cfg_resp = client.put(
                "/api/v1/llm/config?strategy=SplitBrainStrat",
                headers=headers,
                json={"agent_mode": "multi"},
            )
            assert cfg_resp.status_code == 200

            # Wait for LLMManager state sync heartbeat to absorb external SQLite changes
            deadline = time.monotonic() + 2.0
            while mgr.agent_mode != AgentMode.MULTI and time.monotonic() < deadline:
                time.sleep(0.03)
            assert mgr.agent_mode == AgentMode.MULTI
            assert mgr.active_base_urls() == {
                "http://127.0.0.1:8001/v1",
                "http://127.0.0.1:8002/v1",
            }
        finally:
            mgr.shutdown()
    finally:
        reset_llm_api_caches()


# ---------------------------------------------------------------------------
# Block 5: Live-QA Bug-to-Property-Test Regressions (AGENTS.md §7.3)
# ---------------------------------------------------------------------------


def _insert_audit_row(
    store: LLMStore,
    *,
    trace_id: str,
    run_id: str | None,
    role: str = "reviewer",
    prompt_version_id: str = "pv1",
    error_class: str = "NONE",
    execution_status: str = "completed",
    veto: bool | None = None,
    risk_multiplier: float | None = None,
    ts_utc: str = "2026-12-16T10:00:00+00:00",
) -> None:
    store.insert_audit_log(
        {
            "trace_id": trace_id,
            "ts_utc": ts_utc,
            "pair": "BTC/USDT:USDT",
            "timeframe": "5m",
            "candle_ts": 1797464100,
            "provider_id": "p1",
            "prompt_version_id": prompt_version_id,
            "prompt_hash": f"h-{prompt_version_id}",
            "action": "long" if role == "reviewer" and error_class == "NONE" else "hold",
            "confidence": 0.8 if error_class == "NONE" else 0.4,
            "risk_scale": 0.5 if error_class == "NONE" else 0.0,
            "error_class": error_class,
            "candidate_side": "long",
            "ref_price": 50000.0,
            "run_id": run_id,
            "role": role,
            "provider_model_snapshot": "qwen4",
            "execution_status": execution_status,
            "veto": veto,
            "risk_multiplier": risk_multiplier,
        }
    )


@settings(max_examples=25, deadline=None)
@given(
    n_unfilled_sl=st.integers(min_value=1, max_value=6),
    has_filled_exit=st.booleans(),
)
def test_pbt_reconciler_filters_unfilled_orders_and_avoids_duplicate_exit(
    n_unfilled_sl: int,
    has_filled_exit: bool,
) -> None:
    """Property: unfilled open/canceled orders are never recorded in order_attributions,
    and an order already attributed as exit/force_exit never spawns a duplicate partial_exit."""
    from types import SimpleNamespace

    from freqtrade.freqtradebot import FreqtradeBot
    from freqtrade.llm.attribution import OrderAttributionReconciler

    with tempfile.TemporaryDirectory() as td:
        store = _make_store(Path(td))
        try:
            bot_stub = SimpleNamespace(
                strategy=SimpleNamespace(get_strategy_name=lambda: "StratOrd"),
                _compute_trade_mfe_mae=lambda _t: (1.0, -0.5),
            )
            orders = [
                SimpleNamespace(
                    order_id="ord-entry-1",
                    ft_order_side="buy",
                    ft_order_tag="entry_tag",
                    status="closed",
                    filled=1.0,
                    order_filled_utc=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
                    order_date_utc=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
                )
            ]
            for i in range(n_unfilled_sl):
                orders.append(
                    SimpleNamespace(
                        order_id=f"ord-sl-unfilled-{i}",
                        ft_order_side="stoploss",
                        ft_order_tag="",
                        status="canceled" if i % 2 else "open",
                        filled=0.0,
                        order_filled_utc=None,
                        order_date_utc=datetime(2026, 12, 16, 10, 1 + i, tzinfo=UTC),
                    )
                )
            if has_filled_exit:
                orders.append(
                    SimpleNamespace(
                        order_id="ord-exit-1",
                        ft_order_side="sell",
                        ft_order_tag="roi",
                        status="closed",
                        filled=1.0,
                        order_filled_utc=datetime(2026, 12, 16, 10, 20, tzinfo=UTC),
                        order_date_utc=datetime(2026, 12, 16, 10, 19, tzinfo=UTC),
                    )
                )

            trade_stub = SimpleNamespace(
                id=77,
                strategy="StratOrd",
                is_open=not has_filled_exit,
                is_short=False,
                entry_side="buy",
                enter_tag="entry_tag",
                exit_reason="roi" if has_filled_exit else "",
                close_profit_abs=12.0 if has_filled_exit else None,
                close_profit=0.02 if has_filled_exit else None,
                close_date_utc=datetime(2026, 12, 16, 10, 20, tzinfo=UTC)
                if has_filled_exit
                else None,
                orders=orders,
            )

            # Simulate execute_trade_exit already writing an exit row before reconciliation
            if has_filled_exit:
                store.upsert_order_attribution(
                    {
                        "trade_id": 77,
                        "order_id": "ord-exit-1",
                        "event_type": "exit",
                        "trigger_source": "strategy_ta",
                        "run_id": None,
                        "trace_id": None,
                        "quant_enter_tag": "",
                        "exit_reason": "roi",
                        "ts_utc": "2026-12-16T10:19:00+00:00",
                    }
                )

            rec = FreqtradeBot._build_trade_outcome_record(bot_stub, trade_stub, {})
            # Unfilled stoploss orders MUST NOT appear in rec.orders
            assert all("ord-sl-unfilled" not in o["order_id"] for o in rec.orders)
            assert len(rec.orders) == (2 if has_filled_exit else 1)

            # Even if reconciler sees an order typed as partial_exit for an existing exit order_id,
            # it must not create a duplicate row for the same order_id.
            if has_filled_exit:
                rec_dup = TradeOutcomeRecord(
                    trade_id=77,
                    quant_strategy="StratOrd",
                    is_open=True,
                    is_short=False,
                    orders=[
                        {
                            "order_id": "ord-exit-1",
                            "event_type": "partial_exit",
                            "exit_reason": "roi",
                            "ts_utc": "2026-12-16T10:19:30+00:00",
                        }
                    ],
                )
                OrderAttributionReconciler(store).reconcile_batch(
                    ReconciliationBatchDTO(open_trades=[rec_dup])
                )
            OrderAttributionReconciler(store).reconcile_batch(
                ReconciliationBatchDTO(
                    open_trades=[] if has_filled_exit else [rec],
                    closed_trades=[rec] if has_filled_exit else [],
                )
            )
            attrs = store.list_trade_attributions(77)
            assert all(a.event_type != AttributionEventType.STOPLOSS for a in attrs)
            exit_attrs = [a for a in attrs if a.order_id == "ord-exit-1"]
            assert len(exit_attrs) == (1 if has_filled_exit else 0)
        finally:
            store.close()


@settings(max_examples=25, deadline=None)
@given(
    rev_completed=st.integers(min_value=1, max_value=5),
    rev_cancelled=st.integers(min_value=0, max_value=3),
    cri_cancelled=st.integers(min_value=0, max_value=4),
    pending_fwd=st.booleans(),
)
def test_pbt_machine_ledger_coverage_pct_consistent_across_roles(
    rev_completed: int,
    rev_cancelled: int,
    cri_cancelled: int,
    pending_fwd: bool,
) -> None:
    """Property: MachineLedgerRow.coverage_pct uses identical execution-completion formula
    for BOTH reviewer and critic, independent of forward_status pending/materialized."""
    from freqtrade.llm.attribution import compute_live_attribution

    with tempfile.TemporaryDirectory() as td:
        store = _make_store(Path(td))
        try:
            n_total = rev_completed + rev_cancelled
            cri_c = min(cri_cancelled, n_total)
            for idx in range(n_total):
                run_id = f"run-cov-{idx}"
                r_tid = f"tr-cov-r-{idx}"
                c_tid = f"tr-cov-c-{idx}"
                r_status = "completed" if idx < rev_completed else "cancelled_early"
                c_status = "cancelled_early" if idx < cri_c else "completed"
                _insert_audit_row(
                    store,
                    trace_id=r_tid,
                    run_id=run_id,
                    role="reviewer",
                    prompt_version_id="pr-rev",
                    execution_status=r_status,
                )
                _insert_audit_row(
                    store,
                    trace_id=c_tid,
                    run_id=run_id,
                    role="critic",
                    prompt_version_id="pr-cri",
                    execution_status=c_status,
                    veto=False if c_status == "completed" else None,
                    risk_multiplier=1.0 if c_status == "completed" else None,
                )
                store.insert_decision_run(
                    {
                        "run_id": run_id,
                        "ts_utc": "2026-12-16T10:00:00+00:00",
                        "quant_strategy": "StratCov",
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1797464100 + idx * 300,
                        "mature_at_ts": 1797467700 + idx * 300,
                        "agent_mode": "multi",
                        "binding_epoch": 1,
                        "candidate_side": "long",
                        "ref_price": 50000.0,
                        "machine_verdict": "long",
                        "final_confidence": 0.75,
                        "final_risk_scale": 1.0,
                        "reason_code": "OK",
                        "reviewer_trace_id": r_tid,
                        "critic_trace_id": c_tid,
                        "forward_status": "pending" if pending_fwd else "materialized",
                        "forward_ret_4": None if pending_fwd else 0.01,
                    }
                )

            out = compute_live_attribution(store, {}, quant_strategy="StratCov")
            by_role = {row.role: row for row in out.machine_ledger}
            assert by_role["reviewer"].coverage_pct == pytest.approx(
                round((rev_completed / n_total) * 100.0, 2)
            )
            assert by_role["critic"].coverage_pct == pytest.approx(
                round(((n_total - cri_c) / n_total) * 100.0, 2)
            )
            expected_missing = n_total if pending_fwd else 0
            assert by_role["reviewer"].missing_fwd_n == expected_missing
            assert by_role["critic"].missing_fwd_n == expected_missing
        finally:
            store.close()


@settings(max_examples=20, deadline=None)
@given(
    n_linked_closed=st.integers(min_value=0, max_value=4),
    n_linked_open=st.integers(min_value=0, max_value=3),
    n_unlinked_closed=st.integers(min_value=0, max_value=3),
)
def test_pbt_live_ledger_excludes_open_and_unlinked_trades(
    n_linked_closed: int,
    n_linked_open: int,
    n_unlinked_closed: int,
) -> None:
    """Property: summary.linked_trades and LiveLedgerRow.n_trades count ONLY closed trades
    linked to an LLM run/trace (never open trades or unlinked strategy_ta trades)."""
    from freqtrade.llm.attribution import compute_live_attribution

    with tempfile.TemporaryDirectory() as td:
        store = _make_store(Path(td))
        try:
            _insert_audit_row(
                store,
                trace_id="tr-ll-1",
                run_id="run-ll-1",
                role="reviewer",
                prompt_version_id="pr-ll",
            )
            store.insert_decision_run(
                {
                    "run_id": "run-ll-1",
                    "ts_utc": "2026-12-16T10:00:00+00:00",
                    "quant_strategy": "StratLL",
                    "pair": "BTC/USDT:USDT",
                    "timeframe": "5m",
                    "candle_ts": 1797464100,
                    "mature_at_ts": 1797467700,
                    "agent_mode": "single",
                    "binding_epoch": 1,
                    "candidate_side": "long",
                    "ref_price": 50000.0,
                    "machine_verdict": "long",
                    "final_confidence": 0.8,
                    "final_risk_scale": 1.0,
                    "reason_code": "OK",
                    "reviewer_trace_id": "tr-ll-1",
                }
            )
            tid_counter = 1
            for _ in range(n_linked_closed):
                store.upsert_trade_outcome(
                    {
                        "trade_id": tid_counter,
                        "quant_strategy": "StratLL",
                        "is_open": False,
                        "is_short": False,
                        "close_profit_abs": 10.0,
                        "close_profit": 0.02,
                        "closed_at_utc": "2026-12-16T11:00:00+00:00",
                    }
                )
                store.upsert_order_attribution(
                    {
                        "trade_id": tid_counter,
                        "order_id": f"ord-{tid_counter}",
                        "event_type": "entry",
                        "trigger_source": "llm_single",
                        "run_id": "run-ll-1",
                        "trace_id": "tr-ll-1",
                        "ts_utc": "2026-12-16T10:00:00+00:00",
                    }
                )
                tid_counter += 1
            for _ in range(n_linked_open):
                store.upsert_trade_outcome(
                    {
                        "trade_id": tid_counter,
                        "quant_strategy": "StratLL",
                        "is_open": True,
                        "is_short": False,
                        "close_profit_abs": None,
                        "close_profit": None,
                    }
                )
                store.upsert_order_attribution(
                    {
                        "trade_id": tid_counter,
                        "order_id": f"ord-{tid_counter}",
                        "event_type": "entry",
                        "trigger_source": "llm_single",
                        "run_id": "run-ll-1",
                        "trace_id": "tr-ll-1",
                        "ts_utc": "2026-12-16T10:05:00+00:00",
                    }
                )
                tid_counter += 1
            for _ in range(n_unlinked_closed):
                store.upsert_trade_outcome(
                    {
                        "trade_id": tid_counter,
                        "quant_strategy": "StratLL",
                        "is_open": False,
                        "is_short": False,
                        "close_profit_abs": 5.0,
                        "close_profit": 0.01,
                        "closed_at_utc": "2026-12-16T11:05:00+00:00",
                    }
                )
                store.upsert_order_attribution(
                    {
                        "trade_id": tid_counter,
                        "order_id": f"ord-{tid_counter}",
                        "event_type": "entry",
                        "trigger_source": "strategy_ta",
                        "run_id": None,
                        "trace_id": None,
                        "ts_utc": "2026-12-16T09:00:00+00:00",
                    }
                )
                tid_counter += 1

            out = compute_live_attribution(store, {}, quant_strategy="StratLL")
            assert out.summary.linked_trades == n_linked_closed
            ll_total = sum(row.n_trades for row in out.live_ledger)
            assert ll_total == n_linked_closed
            assert all(row.prompt_version_id != "unknown" for row in out.live_ledger)
        finally:
            store.close()


@settings(max_examples=20, deadline=None)
@given(
    n_low_conf=st.integers(min_value=1, max_value=5),
    n_legacy_low_conf=st.integers(min_value=0, max_value=3),
    n_real_err=st.integers(min_value=0, max_value=4),
)
def test_pbt_low_confidence_does_not_inflate_error_rate_or_degraded_count(
    n_low_conf: int,
    n_legacy_low_conf: int,
    n_real_err: int,
) -> None:
    """Property: LOW_CONFIDENCE valid JSON responses (both current and legacy reason codes)
    never inflate error_rate_1h or live-attribution degraded_count, while genuine errors do."""
    from freqtrade.llm.attribution import compute_live_attribution
    from freqtrade.llm.council import RoleExecutionOutcome, synthesize_multi_decision
    from freqtrade.llm.prompts import PromptBundle

    with tempfile.TemporaryDirectory() as td:
        store = _make_store(Path(td))
        try:
            now_iso = datetime.now(UTC).isoformat()
            total = n_low_conf + n_legacy_low_conf + n_real_err
            for i in range(n_low_conf):
                _insert_audit_row(
                    store,
                    trace_id=f"tr-lc-{i}",
                    run_id=f"run-lc-{i}",
                    role="reviewer",
                    error_class="LOW_CONFIDENCE",
                    ts_utc=now_iso,
                )
                store.insert_decision_run(
                    {
                        "run_id": f"run-lc-{i}",
                        "ts_utc": now_iso,
                        "quant_strategy": "StratLC",
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1797464100 + i * 300,
                        "mature_at_ts": 1797467700 + i * 300,
                        "agent_mode": "multi",
                        "binding_epoch": 1,
                        "candidate_side": "long",
                        "ref_price": 50000.0,
                        "machine_verdict": "hold",
                        "reason_code": "REVIEWER_LOW_CONFIDENCE",
                        "reviewer_trace_id": f"tr-lc-{i}",
                    }
                )
            for i in range(n_legacy_low_conf):
                _insert_audit_row(
                    store,
                    trace_id=f"tr-legacy-lc-{i}",
                    run_id=f"run-legacy-lc-{i}",
                    role="reviewer",
                    error_class="LOW_CONFIDENCE",
                    ts_utc=now_iso,
                )
                store.insert_decision_run(
                    {
                        "run_id": f"run-legacy-lc-{i}",
                        "ts_utc": now_iso,
                        "quant_strategy": "StratLC",
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1797468100 + i * 300,
                        "mature_at_ts": 1797471700 + i * 300,
                        "agent_mode": "multi",
                        "binding_epoch": 1,
                        "candidate_side": "long",
                        "ref_price": 50000.0,
                        "machine_verdict": "hold",
                        "reason_code": "REVIEWER_ERROR:LOW_CONFIDENCE",
                        "reviewer_trace_id": f"tr-legacy-lc-{i}",
                    }
                )
            for i in range(n_real_err):
                _insert_audit_row(
                    store,
                    trace_id=f"tr-err-{i}",
                    run_id=f"run-err-{i}",
                    role="reviewer",
                    error_class="TIMEOUT",
                    ts_utc=now_iso,
                )
                store.insert_decision_run(
                    {
                        "run_id": f"run-err-{i}",
                        "ts_utc": now_iso,
                        "quant_strategy": "StratLC",
                        "pair": "BTC/USDT:USDT",
                        "timeframe": "5m",
                        "candle_ts": 1797470100 + i * 300,
                        "mature_at_ts": 1797473700 + i * 300,
                        "agent_mode": "multi",
                        "binding_epoch": 1,
                        "candidate_side": "long",
                        "ref_price": 50000.0,
                        "machine_verdict": "hold",
                        "reason_code": "REVIEWER_ERROR:TIMEOUT",
                        "reviewer_trace_id": f"tr-err-{i}",
                    }
                )

            stats_1h = store.get_recent_1h_stats()
            assert stats_1h["error_rate_1h"] == pytest.approx(round(n_real_err / total, 4))
            assert "LOW_CONFIDENCE" not in stats_1h["error_counts_1h"]

            attr = compute_live_attribution(store, {}, quant_strategy="StratLC")
            assert attr.summary.degraded_count == n_real_err
            assert attr.summary.blocked_count == n_low_conf + n_legacy_low_conf

            # Verify synthesize_multi_decision maps LOW_CONFIDENCE -> REVIEWER_LOW_CONFIDENCE
            prov = store.create_provider(
                ProviderCreate(
                    name="P",
                    base_url="http://127.0.0.1:8001/v1",
                    api_key="k",
                    model="m",
                )
            )
            bundle = PromptBundle(
                id="pb1",
                profile="p",
                version="1",
                system_template="s",
                user_template="{{pair}}",
                required_vars=("pair",),
                temperature=0.0,
                max_tokens=256,
                allow_thinking=False,
                output_schema_version="v1",
                prompt_hash="h",
                role="reviewer",
                hash_version=2,
            )
            rev_out = RoleExecutionOutcome(
                role=LLMRole.REVIEWER,
                trace_id="tr-x",
                provider=prov,
                prompt=bundle,
                rendered_system="s",
                rendered_user="u",
                error_class=ErrorClass.LOW_CONFIDENCE,
                error_detail="low conf",
                action="hold",
                confidence=0.4,
                risk_scale=0.0,
                veto=None,
                risk_multiplier=None,
                is_truncated=False,
                execution_status=ExecutionStatus.COMPLETED,
                http_status=200,
                queue_wait_ms=0.0,
                http_ms=100.0,
                parse_ms=1.0,
                prompt_tokens=10,
                completion_tokens=10,
                parsed_decision=None,
                thinking_text="",
                raw_output="{}",
                timestamp_utc=datetime.now(UTC),
            )
            cri_out = RoleExecutionOutcome(
                role=LLMRole.CRITIC,
                trace_id="tr-y",
                provider=prov,
                prompt=bundle,
                rendered_system="s",
                rendered_user="u",
                error_class=ErrorClass.NONE,
                error_detail="",
                action="hold",
                confidence=0.9,
                risk_scale=0.0,
                veto=False,
                risk_multiplier=1.0,
                is_truncated=False,
                execution_status=ExecutionStatus.COMPLETED,
                http_status=200,
                queue_wait_ms=0.0,
                http_ms=100.0,
                parse_ms=1.0,
                prompt_tokens=10,
                completion_tokens=10,
                parsed_decision=None,
                thinking_text="",
                raw_output="{}",
                timestamp_utc=datetime.now(UTC),
            )
            dec = synthesize_multi_decision(
                run_id="r",
                binding_epoch=1,
                candidate_side="long",
                ref_price=100.0,
                reviewer=rev_out,
                critic=cri_out,
            )
            assert dec.reason_code == "REVIEWER_LOW_CONFIDENCE"
        finally:
            store.close()


def test_delete_provider_lists_all_bound_roles_and_logs_validates_enums(tmp_path: Path) -> None:
    """DELETE /llm/providers/{id} 409 lists all bound roles; GET /llm/logs validates enums."""
    reset_llm_api_caches()
    cfg = _api_config(
        tmp_path,
        runmode=RunMode.WEBSERVER,
        dry_run=True,
        strategy=None,
        db_name="del_and_logs.sqlite",
    )
    client = _build_api_client(cfg, rpc=None)
    try:
        headers = _auth_headers(client)

        p = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "name": "MultiRoleProv",
                "base_url": "http://127.0.0.1:8001/v1",
                "api_key": "k",
                "model": "qwen-35b",
            },
        ).json()
        pr_r = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "r_p",
                "version": "1",
                "role": "reviewer",
                "system_template": "Return JSON",
                "user_template": "{{pair}}",
                "required_vars": ["pair"],
                "output_schema_version": "v1",
            },
        ).json()
        pr_c = client.post(
            "/api/v1/llm/prompts",
            headers=headers,
            json={
                "profile": "c_p",
                "version": "1",
                "role": "critic",
                "system_template": "Return Critic JSON",
                "user_template": "{{pair}}",
                "required_vars": ["pair"],
                "output_schema_version": "critic_v1",
            },
        ).json()
        assert (
            client.put(
                "/api/v1/llm/bindings/StratBoth/reviewer",
                headers=headers,
                json={"prompt_version_id": pr_r["id"], "provider_id": p["id"], "enabled": True},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/llm/bindings/StratBoth/critic",
                headers=headers,
                json={"prompt_version_id": pr_c["id"], "provider_id": p["id"], "enabled": True},
            ).status_code
            == 200
        )

        del_resp = client.delete(f"/api/v1/llm/providers/{p['id']}", headers=headers)
        assert del_resp.status_code == 409
        msg = del_resp.json()["detail"]["message"]
        assert "StratBoth/critic" in msg and "StratBoth/reviewer" in msg

        bad_role = client.get("/api/v1/llm/logs?role=bogus", headers=headers)
        assert bad_role.status_code == 422
        bad_hd = client.get("/api/v1/llm/logs?human_decision=bogus", headers=headers)
        assert bad_hd.status_code == 422
    finally:
        reset_llm_api_caches()
