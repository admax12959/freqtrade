"""Single-source explicit state-machine simulator with fixed-notional telescoping accounting."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, IntEnum
from typing import Any

import numpy as np
import pandas as pd

from research.phase_transition.config import DAY_MS, CostModel


class PositionState(IntEnum):
    """Closed set of valid portfolio positions for a single symbol."""

    SHORT = -1
    FLAT = 0
    LONG = 1


class TradeAction(Enum):
    """Explicit state-machine transition actions."""

    HOLD = "HOLD"
    ENTER_LONG = "ENTER_LONG"
    ENTER_SHORT = "ENTER_SHORT"
    EXIT = "EXIT"
    FLIP_TO_LONG = "FLIP_TO_LONG"
    FLIP_TO_SHORT = "FLIP_TO_SHORT"


@dataclass(frozen=True)
class StrategyState:
    """Explicit strategy memory owned and advanced solely by the simulator loop."""

    pos: PositionState = PositionState.FLAT
    entry_zone: int = 0
    entry_fragility: float = 0.0
    entry_bar_idx: int = -1
    entry_metric: float = 0.0


@dataclass(frozen=True)
class TradeRecord:
    """Closed round-trip trade with exact gross, cost, funding, and net PnL."""

    direction: PositionState
    entry_idx: int
    exit_idx: int
    entry_price: float
    exit_price: float
    gross_pnl: float
    exec_cost: float
    funding_pnl: float
    net_pnl: float
    eod_forced: bool = False


@dataclass(frozen=True)
class SimulationResult:
    """Bar-level ledger, realized positions, and closed trade records for one symbol."""

    positions: np.ndarray
    bar_gross: np.ndarray
    bar_exec_cost: np.ndarray
    bar_funding: np.ndarray
    bar_net: np.ndarray
    trades: tuple[TradeRecord, ...]
    daily_dates: np.ndarray
    daily_returns: np.ndarray

    @property
    def total_net_return(self) -> float:
        return float(np.sum(self.bar_net))

    @property
    def min_trade_pnl(self) -> float:
        if not self.trades:
            return 0.0
        return float(min(t.net_pnl for t in self.trades))


def step_position(
    current: PositionState,
    target: PositionState,
) -> tuple[PositionState, TradeAction, int]:
    """Authoritative closed-set state transition table returning (next_pos, action, legs)."""
    if current == target:
        return (current, TradeAction.HOLD, 0)
    if current == PositionState.FLAT:
        action = TradeAction.ENTER_LONG if target == PositionState.LONG else TradeAction.ENTER_SHORT
        return (target, action, 1)
    if target == PositionState.FLAT:
        return (PositionState.FLAT, TradeAction.EXIT, 1)
    action = (
        TradeAction.FLIP_TO_LONG if target == PositionState.LONG else TradeAction.FLIP_TO_SHORT
    )
    return (target, action, 2)


def _compute_daily_returns(
    open_times: np.ndarray,
    bar_net: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Aggregate bar-level arithmetic net returns into full UTC calendar days."""
    if len(open_times) == 0:
        return (np.array([], dtype=np.int64), np.array([], dtype=np.float64))
    first_day = int(open_times[0] // DAY_MS)
    last_day = int(open_times[-1] // DAY_MS)
    n_days = last_day - first_day + 1
    day_idx = (open_times // DAY_MS) - first_day
    daily = np.bincount(day_idx, weights=bar_net, minlength=n_days).astype(np.float64)
    days = np.arange(first_day, last_day + 1, dtype=np.int64)
    return (days, daily)


def _build_mark_open(open_arr: np.ndarray, kline_valid: np.ndarray) -> np.ndarray:
    """Forward-fill open price across invalid gap bars without looking forward."""
    n_rows = len(open_arr)
    if n_rows == 0:
        return np.array([], dtype=np.float64)
    if bool(np.all(kline_valid)):
        return open_arr.astype(np.float64, copy=False)
    idx = np.arange(n_rows, dtype=np.int64)
    last_valid_idx = np.maximum.accumulate(np.where(kline_valid, idx, -1))
    mark = np.full(n_rows, np.nan, dtype=np.float64)
    seen = last_valid_idx >= 0
    mark[seen] = open_arr[last_valid_idx[seen]]
    return mark


def _record_trade(
    direction: PositionState,
    entry_idx: int,
    exit_idx: int,
    entry_price: float,
    exit_price: float,
    entry_cost: float,
    exit_cost: float,
    funding_acc: float,
    eod_forced: bool,
) -> TradeRecord:
    """Construct an exact TradeRecord obeying net = gross - exec_cost + funding."""
    gross = float(direction) * (exit_price - entry_price) / entry_price
    exec_cost = entry_cost + exit_cost
    net = gross - exec_cost + funding_acc
    return TradeRecord(
        direction=direction,
        entry_idx=entry_idx,
        exit_idx=exit_idx,
        entry_price=entry_price,
        exit_price=exit_price,
        gross_pnl=gross,
        exec_cost=exec_cost,
        funding_pnl=funding_acc,
        net_pnl=net,
        eod_forced=eod_forced,
    )


def simulate_positions_fast(
    open_arr: np.ndarray,
    close_arr: np.ndarray,
    kline_valid: np.ndarray,
    funding_settle: np.ndarray,
    open_times: np.ndarray,
    positions: np.ndarray,
    cost: CostModel,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized telescoping ledger for realized positions (used by N2 circular-shift null).

    Enforces valid-bar execution deferral, fixed-notional mark-to-market telescoping,
    funding cashflows, and EOD force-close on the final valid bar.
    """
    n_rows = len(open_arr)
    if n_rows == 0 or not np.any(kline_valid):
        zeros = np.zeros(n_rows, dtype=np.float64)
        days, daily = _compute_daily_returns(open_times, zeros)
        return (zeros, days, daily)

    valid_indices = np.flatnonzero(kline_valid)
    first_valid = int(valid_indices[0])
    last_valid = int(valid_indices[-1])

    # Defer position changes across invalid bars and force FLAT before first valid bar.
    pos_in = positions.astype(np.int8, copy=False)
    if bool(np.all(kline_valid)):
        pos_eff = pos_in
    else:
        idx = np.arange(n_rows, dtype=np.int64)
        src_idx = np.maximum.accumulate(np.where(kline_valid, idx, -1))
        in_span = (src_idx >= first_valid) & (idx <= last_valid)
        pos_eff = np.where(in_span, pos_in[np.maximum(src_idx, 0)], 0).astype(np.int8)

    mark_open = _build_mark_open(open_arr, kline_valid)
    prev_pos = np.empty_like(pos_eff)
    prev_pos[0] = 0
    prev_pos[1:] = pos_eff[:-1]

    legs = np.abs(pos_eff.astype(np.int16) - prev_pos.astype(np.int16)).astype(np.float64)
    is_new_entry = (pos_eff != prev_pos) & (pos_eff != 0)
    entry_idx = np.maximum.accumulate(
        np.where(is_new_entry, np.arange(n_rows, dtype=np.int64), 0)
    )
    entry_price = np.where(pos_eff != 0, mark_open[entry_idx], 1.0)

    bar_gross = np.zeros(n_rows, dtype=np.float64)
    if last_valid > first_valid:
        sl = slice(first_valid, last_valid)
        p_sl = pos_eff[sl].astype(np.float64)
        bar_gross[sl] = np.where(
            p_sl != 0.0,
            p_sl * (mark_open[first_valid + 1 : last_valid + 1] - mark_open[sl]) / entry_price[sl],
            0.0,
        )

    side_cost = cost.side_cost_rate
    bar_exec = legs * side_cost
    bar_fund = (
        (-pos_eff.astype(np.float64) * funding_settle)
        if cost.include_funding
        else np.zeros(n_rows, dtype=np.float64)
    )

    # EOD force-close on final valid bar at close[last_valid].
    if pos_eff[last_valid] != 0:
        p_last = float(pos_eff[last_valid])
        ep_last = float(entry_price[last_valid])
        close_diff = float(close_arr[last_valid]) - float(mark_open[last_valid])
        bar_gross[last_valid] += p_last * close_diff / ep_last
        bar_exec[last_valid] += side_cost

    bar_net = bar_gross - bar_exec + bar_fund
    days, daily = _compute_daily_returns(open_times, bar_net)
    return (bar_net, days, daily)


@dataclass
class _PositionLedger:
    """Mutable open-position state maintained inside run_simulation."""

    pos: PositionState = PositionState.FLAT
    entry_idx: int = -1
    entry_price: float = 0.0
    entry_cost: float = 0.0
    funding_acc: float = 0.0


def _execute_open_transition(
    ledger: _PositionLedger,
    pending_target: PositionState,
    bar_idx: int,
    exec_px: float,
    side_cost: float,
    trades: list[TradeRecord],
) -> float:
    """Apply a valid-bar open transition, appending any closed TradeRecord; returns exec cost."""
    next_pos, action, legs = step_position(ledger.pos, pending_target)
    if legs == 0:
        return 0.0
    if action in {TradeAction.EXIT, TradeAction.FLIP_TO_LONG, TradeAction.FLIP_TO_SHORT}:
        trades.append(
            _record_trade(
                direction=ledger.pos,
                entry_idx=ledger.entry_idx,
                exit_idx=bar_idx,
                entry_price=ledger.entry_price,
                exit_price=exec_px,
                entry_cost=ledger.entry_cost,
                exit_cost=side_cost,
                funding_acc=ledger.funding_acc,
                eod_forced=False,
            )
        )
    if action == TradeAction.EXIT:
        ledger.entry_idx = -1
        ledger.entry_price = 0.0
        ledger.entry_cost = 0.0
        ledger.funding_acc = 0.0
    else:
        ledger.entry_idx = bar_idx
        ledger.entry_price = exec_px
        ledger.entry_cost = side_cost
        ledger.funding_acc = 0.0
    ledger.pos = next_pos
    return legs * side_cost


def _sync_strategy_state(state: StrategyState, realized_pos: PositionState) -> StrategyState:
    if state.pos == realized_pos:
        return state
    is_open = realized_pos != PositionState.FLAT
    return StrategyState(
        pos=realized_pos,
        entry_zone=state.entry_zone if is_open else 0,
        entry_fragility=state.entry_fragility if is_open else 0.0,
        entry_bar_idx=state.entry_bar_idx if is_open else -1,
        entry_metric=state.entry_metric if is_open else 0.0,
    )


def run_simulation(
    panel_slice: pd.DataFrame,
    features: dict[str, np.ndarray],
    decide_fn: Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]],
    cost: CostModel,
) -> SimulationResult:
    """Run single-source explicit state-machine simulation with causal t -> t+1 open execution."""
    n_rows = len(panel_slice)
    open_times = panel_slice["open_time"].to_numpy(dtype=np.int64)
    open_arr = panel_slice["open"].to_numpy(dtype=np.float64)
    close_arr = panel_slice["close"].to_numpy(dtype=np.float64)
    kline_valid = panel_slice["kline_valid"].to_numpy(dtype=bool)
    funding_settle = panel_slice["funding_settlement_rate"].to_numpy(dtype=np.float64)

    positions = np.zeros(n_rows, dtype=np.int8)
    bar_gross = np.zeros(n_rows, dtype=np.float64)
    bar_exec = np.zeros(n_rows, dtype=np.float64)
    bar_fund = np.zeros(n_rows, dtype=np.float64)

    if n_rows == 0 or not np.any(kline_valid):
        days, daily = _compute_daily_returns(open_times, bar_gross)
        return SimulationResult(
            positions=positions,
            bar_gross=bar_gross,
            bar_exec_cost=bar_exec,
            bar_funding=bar_fund,
            bar_net=bar_gross,
            trades=(),
            daily_dates=days,
            daily_returns=daily,
        )

    last_valid = int(np.flatnonzero(kline_valid)[-1])
    mark_open = _build_mark_open(open_arr, kline_valid)
    side_cost = cost.side_cost_rate
    strat_state = StrategyState(pos=PositionState.FLAT)
    ledger = _PositionLedger()
    pending_target = PositionState.FLAT
    trades: list[TradeRecord] = []

    for i in range(last_valid + 1):
        if i > 0 and kline_valid[i]:
            bar_exec[i] += _execute_open_transition(
                ledger, pending_target, i, float(open_arr[i]), side_cost, trades
            )
        positions[i] = int(ledger.pos)

        if ledger.pos != PositionState.FLAT and cost.include_funding:
            f_rate = float(funding_settle[i])
            if f_rate != 0.0:
                cf = -float(ledger.pos) * f_rate
                bar_fund[i] = cf
                ledger.funding_acc += cf

        if ledger.pos != PositionState.FLAT:
            if i < last_valid:
                diff = float(mark_open[i + 1]) - float(mark_open[i])
                bar_gross[i] = float(ledger.pos) * diff / ledger.entry_price
            else:
                exit_px = float(close_arr[last_valid])
                diff = exit_px - float(mark_open[last_valid])
                bar_gross[i] = float(ledger.pos) * diff / ledger.entry_price
                bar_exec[i] += side_cost
                trades.append(
                    _record_trade(
                        direction=ledger.pos,
                        entry_idx=ledger.entry_idx,
                        exit_idx=last_valid,
                        entry_price=ledger.entry_price,
                        exit_price=exit_px,
                        entry_cost=ledger.entry_cost,
                        exit_cost=side_cost,
                        funding_acc=ledger.funding_acc,
                        eod_forced=True,
                    )
                )
                ledger.pos = PositionState.FLAT

        if i < last_valid:
            strat_state = _sync_strategy_state(strat_state, ledger.pos)
            pending_target, strat_state = decide_fn(strat_state, features, i)

    bar_net = bar_gross - bar_exec + bar_fund
    days, daily = _compute_daily_returns(open_times, bar_net)
    return SimulationResult(
        positions=positions,
        bar_gross=bar_gross,
        bar_exec_cost=bar_exec,
        bar_funding=bar_fund,
        bar_net=bar_net,
        trades=tuple(trades),
        daily_dates=days,
        daily_returns=daily,
    )
