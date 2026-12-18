"""Deterministic engine reducer shared by the simulation, the freqtrade adapter and replay.

``step(state, event) -> (state, actions)`` is a pure function: the state is an
immutable value and every output depends only on (state, event). Live trading,
offline simulation and ``wick_catch.replay`` drive the same function, so a
recorded event stream reproduces every decision bit for bit.

Causality: ``Decide`` only sees state built from events that precede it.
``LabelBatch`` events carry post-hoc labels produced at ``t_0 + H``.
"""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType

from .attribution import AttributionConfig, WickRegime
from .fsm import StrategyEvent, StrategyState
from .prob_model import (
    DEFAULT_TIERS,
    HARD_STOP_LOSS,
    AdverseExitModel,
    AllocationCandidate,
    BetaPosterior,
    BudgetConfig,
    TrailTiers,
    allocate,
    expected_value,
    ladder_z_quantiles,
    robust_sigma,
    rung_depth,
    validate_tiers,
)


# --------------------------------------------------------------------------
# Closed enumerations
# --------------------------------------------------------------------------


class EngineBootState(Enum):
    AWAITING_STARTUP_RECONCILE = "AWAITING_STARTUP_RECONCILE"
    READY = "READY"
    SHUTTING_DOWN = "SHUTTING_DOWN"


BOOT_TRANSITIONS: frozenset[tuple[EngineBootState, EngineBootState]] = frozenset(
    {
        (EngineBootState.AWAITING_STARTUP_RECONCILE, EngineBootState.READY),
        (EngineBootState.AWAITING_STARTUP_RECONCILE, EngineBootState.SHUTTING_DOWN),
        (EngineBootState.READY, EngineBootState.SHUTTING_DOWN),
    }
)


def next_boot_state(current: EngineBootState, target: EngineBootState) -> EngineBootState:
    if (current, target) not in BOOT_TRANSITIONS:
        raise ValueError(f"illegal boot transition: {current.value} -> {target.value}")
    return target


class Admission(Enum):
    OPEN = "OPEN"
    DRAINING = "DRAINING"


class GateReason(Enum):
    ELIGIBLE = "ELIGIBLE"
    COLD_START = "COLD_START"
    EV_LCB_NONPOSITIVE = "EV_LCB_NONPOSITIVE"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    INPUT_STALE = "INPUT_STALE"
    DRAINING = "DRAINING"
    HALTED = "HALTED"
    BELOW_MIN_NOTIONAL = "BELOW_MIN_NOTIONAL"


class ExecutionPolicy(Enum):
    """Single authoritative control point governing exchange order execution."""

    APPROVAL_REQUIRED = "approval_required"
    OBSERVE_ONLY = "observe_only"


def parse_execution_policy(raw: object) -> ExecutionPolicy:
    """Parse ``wick_catch.execution_policy`` fail-closed."""
    if raw is None or raw == "":
        return ExecutionPolicy.APPROVAL_REQUIRED
    if isinstance(raw, ExecutionPolicy):
        return raw
    if isinstance(raw, str):
        norm = raw.strip().lower()
        for member in ExecutionPolicy:
            if member.value == norm:
                return member
    raise ValueError(
        f"invalid execution_policy {raw!r}; expected one of "
        f"{sorted(m.value for m in ExecutionPolicy)}"
    )


class WickActivityLevel(Enum):
    """Closed real-time intrabar wick activity classification for live observation."""

    CALM = "CALM"
    RIPPLE = "RIPPLE"
    ISOLATED_PROBE = "ISOLATED_PROBE"
    CROSS_VENUE_SPIKE = "CROSS_VENUE_SPIKE"
    MARKET_PANIC_SPIKE = "MARKET_PANIC_SPIKE"


def classify_live_wick_activity(
    *,
    own_wick_dd: float,
    own_wick_z: float,
    rho_venue: float | None,
    basket_breadth: float | None,
    cfg: AttributionConfig = AttributionConfig(),
) -> WickActivityLevel:
    """Deterministic real-time intrabar wick classification aligned with AttributionConfig."""
    dd = own_wick_dd if math.isfinite(own_wick_dd) and own_wick_dd > 0.0 else 0.0
    z = own_wick_z if math.isfinite(own_wick_z) and own_wick_z > 0.0 else 0.0
    if z < 2.5 and dd < 0.005:
        if z >= 1.5 or dd >= 0.0025:
            return WickActivityLevel.RIPPLE
        return WickActivityLevel.CALM
    if basket_breadth is not None and math.isfinite(basket_breadth) and basket_breadth >= cfg.breadth_sync_min:
        return WickActivityLevel.MARKET_PANIC_SPIKE
    if rho_venue is not None and math.isfinite(rho_venue) and rho_venue >= cfg.rho_sync_min:
        return WickActivityLevel.CROSS_VENUE_SPIKE
    return WickActivityLevel.ISOLATED_PROBE


def theoretical_ladder(
    state: EngineState,
    cfg: EngineConfig,
    symbol: str,
    ref_price: float,
    views: Sequence[TierView] | None = None,
) -> tuple[dict[str, float | int | None], ...]:
    """Compute theoretical multi-tier wick-catch ladder prices without fabricating cold quantiles."""
    if not math.isfinite(ref_price) or ref_price <= 0.0:
        return ()
    if len(state.z_sorted) < cfg.min_samples:
        return ()
    sigma = sigma_hat(state, symbol)
    if sigma is None or not math.isfinite(sigma) or sigma <= 0.0:
        return ()
    quantiles = ladder_z_quantiles(state.z_sorted, cfg.alphas, cfg.min_samples)
    tier_list = tuple(views) if views is not None else tier_views(state, cfg)
    prior_total = BetaPosterior().alpha + BetaPosterior().beta
    rungs: list[dict[str, float | int | None]] = []
    for idx, (alpha, q) in enumerate(zip(cfg.alphas, quantiles, strict=True)):
        depth = rung_depth(q, sigma, cfg.d_min, cfg.d_max)
        limit_px = ref_price * (1.0 - depth)
        tv = tier_list[idx] if idx < len(tier_list) else None
        st = state.tiers[idx] if idx < len(state.tiers) else None
        posterior_obs = (
            max(0.0, (st.posterior.alpha + st.posterior.beta) - prior_total)
            if st is not None
            else 0.0
        )
        rungs.append(
            {
                "tier": idx,
                "alpha": float(alpha),
                "depth": float(depth),
                "limit_price": float(limit_px),
                "distance_pct": float(depth),
                "p_lcb": float(tv.p_lcb) if tv is not None else None,
                "ev_lcb_bps": float(tv.ev_lcb * 10000.0)
                if (tv is not None and tv.ev_lcb is not None)
                else None,
                "posterior_obs": round(posterior_obs),
            }
        )
    return tuple(rungs)


QUOTABLE_STATES = frozenset({StrategyState.IDLE, StrategyState.QUOTING})


class ApprovalChannel(Enum):
    WEB = "web"
    DISCORD = "discord"
    TELEGRAM = "telegram"
    SYSTEM = "system"


class ApprovalState(Enum):
    """Explicit lifecycle matching freqtrade SignalApprovalManager (and Protocol f)."""

    PENDING = "pending"
    EXECUTING = "executing"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    FAILED = "failed"
    VOIDED = "voided_by_halt"


APPROVAL_TERMINAL = frozenset(
    {ApprovalState.APPROVED, ApprovalState.REJECTED, ApprovalState.EXPIRED, ApprovalState.FAILED, ApprovalState.VOIDED}
)
APPROVAL_TRANSITIONS: frozenset[tuple[ApprovalState, ApprovalState]] = frozenset(
    {
        (ApprovalState.PENDING, ApprovalState.EXECUTING),
        (ApprovalState.PENDING, ApprovalState.REJECTED),
        (ApprovalState.PENDING, ApprovalState.EXPIRED),
        (ApprovalState.PENDING, ApprovalState.VOIDED),
        (ApprovalState.EXECUTING, ApprovalState.APPROVED),
        (ApprovalState.EXECUTING, ApprovalState.FAILED),
    }
)


def approval_reserves_budget(state: ApprovalState) -> bool:
    """True while a pending/in-flight entry approval holds crash budget (Protocol b)."""
    return state in (ApprovalState.PENDING, ApprovalState.EXECUTING)


def next_approval_state(current: ApprovalState, target: ApprovalState) -> ApprovalState:
    if (current, target) not in APPROVAL_TRANSITIONS:
        raise ValueError(f"illegal approval transition: {current.value} -> {target.value}")
    return target


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    """Three disjoint buckets whose sum must never exceed E_max or L_max_port * W."""

    pending_notional: float = 0.0
    resting_notional: float = 0.0
    position_notional: float = 0.0

    def __post_init__(self) -> None:
        for name in ("pending_notional", "resting_notional", "position_notional"):
            v = getattr(self, name)
            if not math.isfinite(v) or v < 0.0:
                raise ValueError(f"{name} must be finite and >= 0")

    @property
    def total_notional(self) -> float:
        return math.fsum((self.pending_notional, self.resting_notional, self.position_notional))

    def total_tail(self, tail_loss: float) -> float:
        return self.total_notional * tail_loss


# --------------------------------------------------------------------------
# Configuration and state
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EngineConfig:
    alphas: tuple[float, ...] = (0.95, 0.99, 0.997)
    k_lcb: float = 2.0
    hard_stop: float = HARD_STOP_LOSS
    trail_tiers: TrailTiers = DEFAULT_TIERS
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    fee_roundtrip: float = 0.0010
    slip_max: float = 0.005
    returns_window: int = 168
    z_buffer: int = 2000
    min_samples: int = 30
    d_min: float = 0.01
    d_max: float = 0.60
    ev_min: float = 0.0

    def __post_init__(self) -> None:
        validate_tiers(self.trail_tiers)
        if self.ev_min < 0.0:
            raise ValueError("ev_min must be >= 0")
        if not 0.0 < self.hard_stop < 1.0 or self.fee_roundtrip < 0.0 or self.slip_max < 0.0:
            raise ValueError("require 0 < hard_stop < 1, fee_roundtrip >= 0, slip_max >= 0")
        if self.returns_window < 2 or self.z_buffer < self.min_samples or self.min_samples < 1:
            raise ValueError("require returns_window >= 2 and z_buffer >= min_samples >= 1")
        if self.k_lcb < 0.0:
            raise ValueError("k_lcb must be >= 0")

    @property
    def tail_loss(self) -> float:
        """Worst-case loss per unit notional: hard stop, maximum slippage and fees."""
        return self.hard_stop + self.slip_max + self.fee_roundtrip


@dataclass(frozen=True, slots=True)
class TierStats:
    posterior: BetaPosterior = field(default_factory=BetaPosterior)
    mu_sum: float = 0.0
    mu_count: int = 0
    loss_sum: float = 0.0
    loss_count: int = 0
    half_life_sum: float = 0.0
    half_life_count: int = 0

    @property
    def mu_rebound(self) -> float | None:
        """Mean gross return of non-adverse lots (gross already includes realised slippage)."""
        return self.mu_sum / self.mu_count if self.mu_count else None

    @property
    def loss_adverse(self) -> float | None:
        return self.loss_sum / self.loss_count if self.loss_count else None

    def exit_model(self) -> AdverseExitModel:
        """tau_half calibrated from observed rebounds (exponential: median = ln 2 * mean)."""
        if self.half_life_count == 0 or self.half_life_sum <= 0.0:
            return AdverseExitModel(p_0=self.posterior.mean)
        tau = math.log(2.0) * self.half_life_sum / self.half_life_count
        return AdverseExitModel(p_0=self.posterior.mean, tau_half=tau)


@dataclass(frozen=True, slots=True)
class EngineState:
    """Learner state. ``sigmas`` is derived from ``returns`` (cached MAD scale per symbol)."""

    run_id: str
    returns: Mapping[str, tuple[float, ...]]
    sigmas: Mapping[str, float]
    z_fifo: tuple[float, ...]
    z_sorted: tuple[float, ...]
    tiers: tuple[TierStats, ...]


def _sigmas_of(returns: Mapping[str, tuple[float, ...]]) -> Mapping[str, float]:
    return MappingProxyType({s: robust_sigma(r) for s, r in returns.items() if len(r) >= 2})


def make_state(
    run_id: str,
    returns: Mapping[str, Sequence[float]],
    z_fifo: Sequence[float],
    tiers: Sequence[TierStats],
) -> EngineState:
    """Build a state from its primary data; every derived field is recomputed."""
    rets = {s: tuple(r) for s, r in returns.items()}
    fifo = tuple(z_fifo)
    return EngineState(run_id, MappingProxyType(rets), _sigmas_of(rets), fifo, tuple(sorted(fifo)), tuple(tiers))


def initial_state(
    run_id: str, cfg: EngineConfig, seed_returns: Mapping[str, Sequence[float]] | None = None
) -> EngineState:
    returns = {s: tuple(r)[-cfg.returns_window :] for s, r in (seed_returns or {}).items()}
    return make_state(run_id, returns, (), [TierStats() for _ in cfg.alphas])


# --------------------------------------------------------------------------
# Events and actions
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WindowClosed:
    """One closed observation window of one symbol: max drawdown from the window reference and its return."""

    symbol: str
    drawdown: float
    window_return: float


@dataclass(frozen=True, slots=True)
class LotLabel:
    regime: WickRegime
    gross: float
    half_life_s: float | None


@dataclass(frozen=True, slots=True)
class LabelBatch:
    """Post-hoc labels of every (virtual) fill of one tier inside one window: one correlated cluster."""

    seq: int
    tier: int
    n_symbols: int
    lots: tuple[LotLabel, ...]


@dataclass(frozen=True, slots=True)
class SlotSnapshot:
    """Facts about one symbol slot at decision time.

    ``committed_*`` covers pending/executing approvals, resting entry orders and
    open positions of this slot, valued at worst case. Set ``pending_approval``
    when an entry approval is already in flight so ``Decide`` keeps the slot out
    of the re-allocation pool while counting its reservation against both caps.
    """

    symbol: str
    lifecycle: StrategyState
    admission: Admission
    input_fresh: bool
    ref_price: float
    committed_notional: float = 0.0
    committed_tail: float = 0.0
    min_notional: float = 0.0
    pending_approval: bool = False

    def __post_init__(self) -> None:
        for name in ("ref_price", "committed_notional", "committed_tail", "min_notional"):
            v = getattr(self, name)
            if not math.isfinite(v):
                raise ValueError(f"{name} must be finite, got {v!r}")
        if self.ref_price <= 0.0:
            raise ValueError(f"ref_price must be > 0, got {self.ref_price}")
        if self.committed_notional < 0.0 or self.committed_tail < 0.0 or self.min_notional < 0.0:
            raise ValueError("committed_notional, committed_tail and min_notional must be >= 0")


@dataclass(frozen=True, slots=True)
class Decide:
    equity: float
    boot: EngineBootState
    slots: tuple[SlotSnapshot, ...]


@dataclass(frozen=True, slots=True)
class TierView:
    tier: int
    p_mean: float
    p_lcb: float
    mu_rebound: float | None
    loss_adverse: float | None
    ev_lcb: float | None


@dataclass(frozen=True, slots=True)
class QuotePlan:
    """Target for one quotable slot. ``notional`` is zero unless ``gate`` is ELIGIBLE."""

    symbol: str
    gate: GateReason
    sigma_hat: float | None
    ladder_depths: tuple[float, ...]
    tier: int | None
    limit_price: float | None
    notional: float


@dataclass(frozen=True, slots=True)
class Decision:
    z_quantiles: tuple[float, ...] | None
    tiers: tuple[TierView, ...]
    exit_models: tuple[AdverseExitModel, ...]
    quotes: tuple[QuotePlan, ...]


Event = WindowClosed | LabelBatch | Decide


# --------------------------------------------------------------------------
# Reducer
# --------------------------------------------------------------------------


def prf_uniforms(run_id: str, seq: int, tier: int) -> tuple[float, float]:
    """Two stateless uniforms in [0, 1) from sha256(f"{run_id}:{seq}:{tier}")."""
    digest = hashlib.sha256(f"{run_id}:{seq}:{tier}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2.0**64, int.from_bytes(digest[8:16], "big") / 2.0**64


def sigma_hat(state: EngineState, symbol: str) -> float | None:
    return state.sigmas.get(symbol)


def _apply_window(state: EngineState, ev: WindowClosed, cfg: EngineConfig) -> EngineState:
    if not math.isfinite(ev.drawdown) or not math.isfinite(ev.window_return) or ev.drawdown < 0.0:
        raise ValueError("drawdown must be finite and >= 0, window_return finite")
    fifo, ordered = state.z_fifo, state.z_sorted
    sigma = sigma_hat(state, ev.symbol)
    if sigma is not None:
        z = ev.drawdown / sigma
        i = bisect_left(ordered, z)
        ordered = ordered[:i] + (z,) + ordered[i:]
        fifo = fifo + (z,)
        if len(fifo) > cfg.z_buffer:
            old, fifo = fifo[0], fifo[1:]
            j = bisect_left(ordered, old)
            ordered = ordered[:j] + ordered[j + 1 :]
    returns = dict(state.returns)
    window = (returns.get(ev.symbol, ()) + (ev.window_return,))[-cfg.returns_window :]
    returns[ev.symbol] = window
    sigmas = dict(state.sigmas)
    if len(window) >= 2:
        sigmas[ev.symbol] = robust_sigma(window)
    return replace(state, returns=MappingProxyType(returns), sigmas=MappingProxyType(sigmas),
                   z_fifo=fifo, z_sorted=ordered)


def _apply_labels(state: EngineState, ev: LabelBatch) -> EngineState:
    if not 0 <= ev.tier < len(state.tiers) or ev.n_symbols < len(ev.lots) or not ev.lots:
        raise ValueError("label batch needs a valid tier, 1 <= len(lots) <= n_symbols")
    st = state.tiers[ev.tier]
    posterior = st.posterior
    keep_u, pick_u = prf_uniforms(state.run_id, ev.seq, ev.tier)
    # Fills inside one window share one market shock: keep the window with probability
    # proportional to its lot count and learn from one representative lot (PPS).
    if keep_u < len(ev.lots) / ev.n_symbols:
        rep = ev.lots[min(len(ev.lots) - 1, int(pick_u * len(ev.lots)))]
        posterior = posterior.update(rep.regime is not WickRegime.ADVERSE_TREND_REGIME)
    mu_sum, mu_n, loss_sum, loss_n = st.mu_sum, st.mu_count, st.loss_sum, st.loss_count
    hl_sum, hl_n = st.half_life_sum, st.half_life_count
    for lot in ev.lots:
        if not math.isfinite(lot.gross):
            raise ValueError("lot gross must be finite")
        if lot.regime is WickRegime.ADVERSE_TREND_REGIME:
            loss_sum -= lot.gross
            loss_n += 1
        else:
            mu_sum += lot.gross
            mu_n += 1
            if lot.half_life_s is not None:
                hl_sum += lot.half_life_s
                hl_n += 1
    tiers = list(state.tiers)
    tiers[ev.tier] = TierStats(posterior, mu_sum, mu_n, loss_sum, loss_n, hl_sum, hl_n)
    return replace(state, tiers=tuple(tiers))


def tier_views(state: EngineState, cfg: EngineConfig) -> tuple[TierView, ...]:
    views = []
    for t, st in enumerate(state.tiers):
        p_lcb = st.posterior.lcb(cfg.k_lcb)
        mu, loss = st.mu_rebound, st.loss_adverse
        ev = None
        if mu is not None and loss is not None and mu > 0.0:
            ev = expected_value(p_lcb, mu, max(loss, 1e-6), cfg.fee_roundtrip)
        views.append(TierView(t, st.posterior.mean, p_lcb, mu, loss, ev))
    return tuple(views)


def _decide(state: EngineState, ev: Decide, cfg: EngineConfig) -> Decision:
    if not math.isfinite(ev.equity) or ev.equity <= 0.0:
        raise ValueError("equity must be finite and > 0")
    symbols = [s.symbol for s in ev.slots]
    if len(set(symbols)) != len(symbols):
        raise ValueError("duplicate slot symbol")
    quantiles = ladder_z_quantiles(state.z_sorted, cfg.alphas, cfg.min_samples) \
        if len(state.z_sorted) >= cfg.min_samples else None
    views = tier_views(state, cfg)
    eligible = [v for v in views if v.ev_lcb is not None and v.ev_lcb > cfg.ev_min]
    best = max(eligible, key=lambda v: (v.ev_lcb, v.tier)) if eligible else None
    any_cold = quantiles is None or any(v.ev_lcb is None for v in views)

    # Sum committed exposure across ALL slots (including IDLE with pending approval and
    # QUOTING with an uncancelled resting order under conservative D2). Callers pass
    # committed_* = 0.0 only after an order cancel ACK or terminal approval releases it.
    used_notional = math.fsum(s.committed_notional for s in ev.slots)
    used_tail = math.fsum(s.committed_tail for s in ev.slots)

    staged: list[tuple[SlotSnapshot, GateReason, float | None, tuple[float, ...]]] = []
    candidates = []
    for slot in ev.slots:
        if slot.lifecycle not in QUOTABLE_STATES or slot.pending_approval:
            continue
        if slot.committed_notional > 0.0 or slot.committed_tail > 0.0:
            continue
        sigma = sigma_hat(state, slot.symbol)
        depths = tuple(rung_depth(q, sigma, cfg.d_min, cfg.d_max) for q in quantiles) \
            if quantiles is not None and sigma is not None else ()
        if ev.boot is not EngineBootState.READY:
            gate = GateReason.HALTED
        elif slot.admission is Admission.DRAINING:
            gate = GateReason.DRAINING
        elif not slot.input_fresh:
            gate = GateReason.INPUT_STALE
        elif not depths or (best is None and any_cold):
            gate = GateReason.COLD_START
        elif best is None:
            gate = GateReason.EV_LCB_NONPOSITIVE
        else:
            gate = GateReason.ELIGIBLE
            loss_used = max(best.loss_adverse, 1e-6)
            eff_tail = max(cfg.tail_loss, loss_used + cfg.fee_roundtrip)
            candidates.append(AllocationCandidate(
                slot.symbol, best.tier, best.p_lcb, best.mu_rebound, loss_used,
                cfg.fee_roundtrip, eff_tail, cfg.ev_min,
            ))
        staged.append((slot, gate, sigma, depths))

    alloc = allocate(candidates, ev.equity, cfg.budget, used_notional, used_tail) if candidates else {}
    quotes = []
    for slot, gate, sigma, depths in staged:
        tier = price = None
        notional = 0.0
        if gate is GateReason.ELIGIBLE:
            tier = best.tier
            price = slot.ref_price * (1.0 - depths[tier])
            notional = alloc[(slot.symbol, tier)]
            if notional <= 0.0:
                gate, notional = GateReason.BUDGET_EXHAUSTED, 0.0
            elif notional < slot.min_notional:
                gate, notional = GateReason.BELOW_MIN_NOTIONAL, 0.0
        quotes.append(QuotePlan(slot.symbol, gate, sigma, depths, tier, price, notional))
    exit_models = tuple(st.exit_model() for st in state.tiers)
    return Decision(quantiles, views, exit_models, tuple(quotes))


def step(state: EngineState, event: Event, cfg: EngineConfig) -> tuple[EngineState, Decision | None]:
    if isinstance(event, WindowClosed):
        return _apply_window(state, event, cfg), None
    if isinstance(event, LabelBatch):
        return _apply_labels(state, event), None
    if isinstance(event, Decide):
        return state, _decide(state, event, cfg)
    raise TypeError(f"unknown event {type(event).__name__}")


# --------------------------------------------------------------------------
# Execution-side checks (pure)
# --------------------------------------------------------------------------


def admits_entry(
    equity: float,
    cfg: EngineConfig,
    committed_notional: float,
    committed_tail: float,
    new_notional: float,
    tail_loss: float | None = None,
) -> bool:
    """Final pre-submission check: every committed exposure plus the new order stays inside both caps."""
    eff_tail = cfg.tail_loss if tail_loss is None else max(cfg.tail_loss, tail_loss)
    values = (equity, committed_notional, committed_tail, new_notional, eff_tail)
    if not all(math.isfinite(v) for v in values) or equity <= 0.0 or min(values[1:]) < 0.0:
        return False
    return (
        committed_notional + new_notional <= cfg.budget.e_max_frac * equity
        and committed_tail + new_notional * eff_tail <= cfg.budget.l_max_port * equity
    )


class ObservedLifecycle(Enum):
    FLAT = "FLAT"
    QUOTING = "QUOTING"
    POSITION = "POSITION"
    EXITING = "EXITING"


@dataclass(frozen=True, slots=True)
class SlotObservation:
    """Executor facts for one slot (freqtrade Trade and orders; protective stop orders excluded)."""

    trade_open: bool
    entry_order_open: bool
    filled_amount: float
    exit_order_open: bool
    closed_by_stoploss: bool = False

    def lifecycle(self) -> ObservedLifecycle:
        if not self.trade_open:
            return ObservedLifecycle.FLAT
        if self.entry_order_open:
            return ObservedLifecycle.QUOTING
        if self.filled_amount <= 0.0:
            return ObservedLifecycle.FLAT
        return ObservedLifecycle.EXITING if self.exit_order_open else ObservedLifecycle.POSITION


_E = StrategyEvent
_S = StrategyState
_O = ObservedLifecycle
_HALT = (_E.HALT_TRIGGERED,)

_RECONCILE: Mapping[tuple[StrategyState, ObservedLifecycle], tuple[StrategyEvent, ...]] = MappingProxyType({
    (_S.IDLE, _O.FLAT): (),
    (_S.QUOTING, _O.QUOTING): (),
    (_S.QUOTING, _O.FLAT): (_E.QUOTE_CANCELED,),
    (_S.QUOTING, _O.POSITION): (_E.ORDER_FILLED,),
    (_S.IN_POSITION, _O.POSITION): (),
    (_S.TRAILING, _O.POSITION): (),
    (_S.EXITING, _O.EXITING): (),
    (_S.EXITING, _O.POSITION): (),
    (_S.EXITING, _O.FLAT): (_E.EXIT_FILLED,),
    (_S.COOLDOWN, _O.FLAT): (),
})


def reconcile_slot(
    fsm_state: StrategyState,
    obs: SlotObservation,
    intended_quote: bool,
) -> tuple[StrategyEvent, ...]:
    """Events that bring the lifecycle projection in line with executor facts.

    Fail-closed: any combination not explained by a legal progression yields
    HALT_TRIGGERED. HALTED is hands-off and never changes here.
    ``intended_quote`` says whether the engine asked for the resting entry seen
    on the executor (an unexpected order is a divergence).
    """
    observed = obs.lifecycle()
    if fsm_state is _S.HALTED:
        return ()
    if fsm_state is _S.IDLE and observed is _O.QUOTING:
        return (_E.QUOTE_PLACED,) if intended_quote else _HALT
    if fsm_state in (_S.IN_POSITION, _S.TRAILING) and observed is _O.FLAT and obs.closed_by_stoploss:
        return (_E.HARD_STOP_TRIGGERED, _E.EXIT_FILLED)
    return _RECONCILE.get((fsm_state, observed), _HALT)
