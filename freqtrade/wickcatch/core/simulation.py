"""Deterministic offline falsification benchmark on synthetic cascades.

Synthetic data only: no network, no exchange, no keys. Run with
``python -m wick_catch.simulation``.

Strategies (same market paths, common random numbers):
  A  naive independent catcher (jiezhen + buou_trail structure): one fixed-depth
     bid per coin, flat weight per coin, tight hard stop, peak-giveback trailing,
     no time stop, no EV gate, no portfolio budget.
  B  this engine (``engine.step``, the reducer the freqtrade adapter runs): one
     active rung per coin at the best-EV tier, MAD-sigma-scaled tail-quantile
     ladder, Beta-Binomial LCB EV gate, fractional Kelly under a comonotone crash
     budget, Bayesian time stop, shrinking target, ratchet trailing stop; shadow
     statistics learn from all tiers through post-hoc attribution labels.
"""

from __future__ import annotations

import math
import os
import random
import statistics
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from enum import Enum

from .attribution import FillObservation, WickRegime, classify_wick, compute_recovery_half_life
from .engine import (
    Admission,
    Decide,
    EngineBootState,
    EngineConfig,
    EngineState,
    Event,
    GateReason,
    LabelBatch,
    LotLabel,
    SlotSnapshot,
    WindowClosed,
    initial_state,
    step,
    tier_views,
)
from .fsm import StrategyEvent, StrategyState, next_state
from .prob_model import AdverseExitModel, TrailTiers, trailing_stop_pnl, validate_tiers
from .replay import LogRecord, encode_event


BREADTH_Z = 2.0


# --------------------------------------------------------------------------
# Data-generating process
# --------------------------------------------------------------------------

class TrueLabel(Enum):
    ISOLATED = "ISOLATED"
    PANIC_REVERT = "PANIC_REVERT"
    DEATH_SPIRAL = "DEATH_SPIRAL"
    CALM = "CALM"


class ReboundModel(Enum):
    MEAN_REVERTING = "MEAN_REVERTING"
    DRIFTLESS = "DRIFTLESS"


class VolRegime(Enum):
    LOW = 0
    HIGH = 1


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    rebound: ReboundModel
    revert_range: tuple[float, float]
    p_systemic_death: float
    p_idio_death: float


SCENARIOS = (
    Scenario("MAIN", ReboundModel.MEAN_REVERTING, (0.5, 1.0), 0.03, 0.02),
    Scenario("STRESS", ReboundModel.MEAN_REVERTING, (0.2, 0.7), 0.06, 0.04),
    Scenario("NULL", ReboundModel.DRIFTLESS, (0.5, 1.0), 0.0, 0.0),
)


@dataclass(frozen=True, slots=True)
class MarketConfig:
    n_coins: int = 16
    warmup_windows: int = 3000
    eval_windows: int = 1500
    sigma_range: tuple[float, float] = (0.008, 0.025)
    p_event: tuple[float, float] = (0.02, 0.06)
    p_regime_switch: float = 0.01
    high_vol_mult: float = 2.0
    p_isolated: float = 0.02
    panic_z_median: float = 4.0
    isolated_z_median: float = 6.0
    death_z_median: float = 6.0
    tau_panic_s: float = 300.0
    tau_isolated_s: float = 120.0
    tau_death_s: float = 1800.0
    tau_calm_s: float = 600.0
    horizon_s: float = 3600.0
    step_s: float = 60.0
    ruin_level: float = 0.5

    @property
    def n_steps(self) -> int:
        return round(self.horizon_s / self.step_s)


@dataclass(frozen=True, slots=True)
class CoinWindow:
    drawdown: float
    ref_drawdown: float
    jump: float
    tau_s: float
    slip: float
    label: TrueLabel


def _lognormal(rng: random.Random, median: float, s: float) -> float:
    return median * math.exp(rng.gauss(0.0, s))


def _draw_window(
    rng: random.Random, mkt: MarketConfig, sc: Scenario, sigmas: list[float], vol_regime: VolRegime,
    slip_max: float,
) -> tuple[list[CoinWindow], float, list[float]]:
    """Coin windows, major-coin drawdown z, and per-coin window returns."""
    n = mkt.n_coins
    vol_mult = mkt.high_vol_mult if vol_regime is VolRegime.HIGH else 1.0
    event = rng.random() < mkt.p_event[vol_regime.value]
    isolated_coin = rng.randrange(n) if event and rng.random() < mkt.p_isolated else -1
    panic = event and isolated_coin < 0
    systemic_death = panic and rng.random() < sc.p_systemic_death
    market_z = _lognormal(rng, mkt.panic_z_median, 0.5) if panic else 0.0
    major_z = market_z * rng.uniform(0.8, 1.2) if panic else abs(rng.gauss(0.0, 1.0))

    coins, returns = [], []
    for i in range(n):
        s = sigmas[i] * vol_mult
        slip = rng.uniform(0.0, slip_max)
        if panic:
            d = min(0.8, s * max(0.0, rng.uniform(0.6, 1.4) * market_z + rng.gauss(0.0, 1.0)))
            ref_d = min(1.0, d * rng.uniform(0.85, 1.05))
            death = systemic_death or rng.random() < sc.p_idio_death
            if sc.rebound is ReboundModel.DRIFTLESS:
                mag = d * rng.uniform(*sc.revert_range)
                jump = mag if rng.random() < 0.5 else -mag
                label, tau = (TrueLabel.PANIC_REVERT if jump > 0 else TrueLabel.DEATH_SPIRAL), mkt.tau_panic_s
            elif death:
                jump = -s * _lognormal(rng, mkt.death_z_median, 0.4)
                label, tau = TrueLabel.DEATH_SPIRAL, mkt.tau_death_s
            else:
                jump = d * rng.uniform(*sc.revert_range)
                label, tau = TrueLabel.PANIC_REVERT, mkt.tau_panic_s
            coins.append(CoinWindow(d, ref_d, jump, _lognormal(rng, tau, 0.5), slip, label))
            returns.append(-d + jump)
        elif i == isolated_coin:
            d = min(0.8, s * _lognormal(rng, mkt.isolated_z_median, 0.4))
            ref_d = d * rng.uniform(0.05, 0.30)
            mag = d * rng.uniform(0.7, 1.0)
            jump = mag if sc.rebound is ReboundModel.MEAN_REVERTING or rng.random() < 0.5 else -mag
            label = TrueLabel.ISOLATED if jump > 0 else TrueLabel.DEATH_SPIRAL
            coins.append(CoinWindow(d, ref_d, jump, _lognormal(rng, mkt.tau_isolated_s, 0.5), slip, label))
            returns.append(rng.gauss(0.0, s))
        else:
            d = min(0.8, s * abs(rng.gauss(0.0, 1.0)))
            ref_d = min(1.0, d * rng.uniform(0.85, 1.05))
            jump = 0.5 * s * rng.gauss(0.0, 1.0)
            coins.append(CoinWindow(d, ref_d, jump, mkt.tau_calm_s, slip, TrueLabel.CALM))
            returns.append(rng.gauss(0.0, s))
    return coins, major_z, returns


def _post_low_path(
    rng: random.Random, low: float, jump: float, tau_s: float, noise_sd: float, mkt: MarketConfig
) -> list[float]:
    """Price after the wick low: exponential approach to low + jump plus a random walk."""
    path, walk = [], 0.0
    for k in range(1, mkt.n_steps + 1):
        walk += rng.gauss(0.0, noise_sd)
        path.append(max(1e-6, low + jump * (1.0 - math.exp(-k * mkt.step_s / tau_s)) + walk))
    return path


# --------------------------------------------------------------------------
# Lot exit simulation (shared by A and B)
# --------------------------------------------------------------------------

class ExitKind(Enum):
    TARGET = StrategyEvent.TARGET_REACHED
    TRAILING = StrategyEvent.TRAILING_TRIGGERED
    TIME = StrategyEvent.TIME_STOP_TRIGGERED
    HARD = StrategyEvent.HARD_STOP_TRIGGERED


@dataclass(frozen=True, slots=True)
class ExitPolicy:
    hard_stop: float
    tiers: TrailTiers
    targets: tuple[float, ...] | None
    time_stop_step: int

    def __post_init__(self) -> None:
        validate_tiers(self.tiers)
        if not 0.0 < self.hard_stop < 1.0 or self.time_stop_step < 1:
            raise ValueError("require 0 < hard_stop < 1 and time_stop_step >= 1")
        if self.targets is not None and len(self.targets) < self.time_stop_step:
            raise ValueError("targets must cover every step up to the time stop")


@dataclass(frozen=True, slots=True)
class LotOutcome:
    gross: float
    kind: ExitKind
    exit_step: int
    trailing_armed: bool


def simulate_lot(entry: float, low: float, path: list[float], slip: float, policy: ExitPolicy) -> LotOutcome:
    """Exit of one long lot filled at ``entry`` (reference price 1.0) on the descent to ``low``.

    Stops are resting stop orders filled at their trigger price minus ``slip``;
    the target is a resting limit filled at its price. Gross loss is therefore
    bounded by hard_stop + slip on every path.
    """
    if len(path) < policy.time_stop_step:
        raise ValueError("path shorter than the time stop")
    stop_px = entry * (1.0 - policy.hard_stop)
    if low <= stop_px:
        return LotOutcome(stop_px * (1.0 - slip) / entry - 1.0, ExitKind.HARD, 0, False)
    u_peak, lock = 0.0, None
    for k, p in enumerate(path, 1):
        armed = lock is not None
        if p <= stop_px:
            return LotOutcome(stop_px * (1.0 - slip) / entry - 1.0, ExitKind.HARD, k, armed)
        u = p / entry - 1.0
        if lock is not None and u <= lock:
            return LotOutcome((1.0 + lock) * (1.0 - slip) - 1.0, ExitKind.TRAILING, k, True)
        if policy.targets is not None:
            target_px = entry + policy.targets[k - 1] * (1.0 - entry)
            if p >= target_px:
                return LotOutcome(target_px / entry - 1.0, ExitKind.TARGET, k, armed)
        if u > u_peak:
            u_peak = u
            lock = trailing_stop_pnl(u_peak, policy.tiers)
        if k >= policy.time_stop_step:
            return LotOutcome(p * (1.0 - slip) / entry - 1.0, ExitKind.TIME, k, lock is not None)
    raise AssertionError("unreachable: time stop fires by the last step")


# --------------------------------------------------------------------------
# Strategy configuration
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class BaselineConfig:
    """jiezhen + buou_trail structure, simplified (no 10x leverage, no 60s re-quote)."""

    depth: float = 0.03
    weight_per_coin: float = 0.15
    hard_stop: float = 0.02
    tiers: TrailTiers = ((0.003, 0.66), (0.01, 0.80), (0.03, 0.80))


# --------------------------------------------------------------------------
# One Monte Carlo path
# --------------------------------------------------------------------------

@dataclass(slots=True)
class _Account:
    equity: float = 1.0
    peak: float = 1.0
    max_dd: float = 0.0
    min_equity: float = 1.0
    worst_window_loss: float = 0.0
    window_returns: list[float] = field(default_factory=list)
    lot_net: list[float] = field(default_factory=list)

    def book(self, pnl: float) -> None:
        r = pnl / self.equity
        self.window_returns.append(r)
        self.worst_window_loss = max(self.worst_window_loss, -r)
        self.equity += pnl
        self.peak = max(self.peak, self.equity)
        self.min_equity = min(self.min_equity, self.equity)
        self.max_dd = max(self.max_dd, 1.0 - self.equity / self.peak)


@dataclass(frozen=True, slots=True)
class StrategyStats:
    terminal: float
    max_dd: float
    min_equity: float
    worst_window_loss: float
    sharpe: float
    lot_net: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class TierSummary:
    """Engine gate inputs per ladder tier at the end of a path (NaN where no data yet)."""

    p_mean: float
    p_lcb: float
    mu_rebound: float
    loss_adverse: float
    ev_lcb: float


@dataclass(frozen=True, slots=True)
class PathResult:
    a: StrategyStats
    b: StrategyStats
    confusion: dict[tuple[TrueLabel, WickRegime], int]
    fsm_transitions: int
    tiers: tuple[TierSummary, ...]


@dataclass(frozen=True, slots=True)
class PathRecording:
    """Engine inputs of one path, replayable with ``wick_catch.replay``."""

    config: EngineConfig
    initial: EngineState
    records: tuple[LogRecord, ...]


def _stats(acc: _Account) -> StrategyStats:
    rs = acc.window_returns
    sd = statistics.pstdev(rs) if len(rs) > 1 else 0.0
    sharpe = statistics.fmean(rs) / sd if sd > 0.0 else 0.0
    return StrategyStats(acc.equity, acc.max_dd, acc.min_equity, acc.worst_window_loss, sharpe, tuple(acc.lot_net))


def _label(fill: float, half_life: float | None, cw: CoinWindow, path: list[float],
           breadth: float, major_z: float) -> WickRegime:
    """Post-hoc label at t_0 + H relative to ``fill`` (lot entry, or the wick low for the confusion matrix)."""
    obs = FillObservation(
        r_local=cw.drawdown,
        r_ref=cw.ref_drawdown,
        market_breadth=breadth,
        major_drawdown_z=major_z,
        recovery_half_life_s=half_life,
        end_recovery_ratio=(path[-1] - fill) / (1.0 - fill),
    )
    return classify_wick(obs).regime


def _nan_if_none(x: float | None) -> float:
    return float("nan") if x is None else x


class _EngineDriver:
    """Feeds the shared reducer and optionally records every engine input with its ledger seq."""

    def __init__(self, cfg: EngineConfig, state: EngineState, record: bool) -> None:
        self.cfg, self.state, self.seq = cfg, state, 0
        self.records: list[LogRecord] | None = [] if record else None

    def next_seq(self) -> int:
        return self.seq + 1

    def feed(self, event: Event):
        self.seq += 1
        self.state, out = step(self.state, event, self.cfg)
        if self.records is not None:
            kind, payload = encode_event(event, out)
            self.records.append(LogRecord(self.seq, kind, payload))
        return out


def _simulate(sc: Scenario, mkt: MarketConfig, base: BaselineConfig, eng: EngineConfig, seed: int,
              record: bool) -> tuple[PathResult, PathRecording | None]:
    rng = random.Random(seed)  # noqa: S311
    n = mkt.n_coins
    symbols = tuple(f"C{i:02d}" for i in range(n))
    sigmas = [rng.uniform(*mkt.sigma_range) for _ in range(n)]
    seed_returns = {sym: [rng.gauss(0.0, s) for _ in range(eng.returns_window)] for sym, s in zip(symbols, sigmas, strict=False)}
    start = initial_state(f"sim-{sc.name}-{seed}", eng, seed_returns)
    drv = _EngineDriver(eng, start, record)
    base_policy = ExitPolicy(base.hard_stop, base.tiers, None, mkt.n_steps)
    acc_a, acc_b = _Account(), _Account()
    confusion: dict[tuple[TrueLabel, WickRegime], int] = {}
    fsm_transitions = 0
    vol_regime = VolRegime.LOW
    times = [k * mkt.step_s for k in range(1, mkt.n_steps + 1)]
    idle_slots = tuple(SlotSnapshot(sym, StrategyState.IDLE, Admission.OPEN, True, 1.0) for sym in symbols)

    for w in range(mkt.warmup_windows + mkt.eval_windows):
        evaluating = w >= mkt.warmup_windows
        if rng.random() < mkt.p_regime_switch:
            vol_regime = VolRegime.HIGH if vol_regime is VolRegime.LOW else VolRegime.LOW
        vol_mult = mkt.high_vol_mult if vol_regime is VolRegime.HIGH else 1.0
        decision = drv.feed(Decide(acc_b.equity, EngineBootState.READY, idle_slots))
        policies = [_engine_policy(m, eng, times) for m in decision.exit_models]
        trade_b = evaluating and acc_b.equity >= mkt.ruin_level
        if trade_b:
            committed = math.fsum(q.notional * eng.tail_loss for q in decision.quotes)
            if committed > eng.budget.l_max_port * acc_b.equity:
                raise AssertionError("crash budget breached by the engine decision")

        coins, major_z, rets = _draw_window(rng, mkt, sc, sigmas, vol_regime, eng.slip_max)
        z_obs = [cw.drawdown / q.sigma_hat if q.sigma_hat else 0.0 for cw, q in zip(coins, decision.quotes, strict=False)]
        n_wide = sum(z >= BREADTH_Z for z in z_obs)
        trade_a = evaluating and acc_a.equity >= mkt.ruin_level
        pnl_a = pnl_b = 0.0
        shadow: list[list[LotLabel]] = [[] for _ in eng.alphas]
        for i, (cw, quote) in enumerate(zip(coins, decision.quotes, strict=False)):
            depths = quote.ladder_depths
            live_tier = quote.tier if trade_b and quote.gate is GateReason.ELIGIBLE else None
            fills_a = trade_a and cw.drawdown > base.depth
            fills_b = [t for t, d in enumerate(depths) if cw.drawdown > d]
            state = StrategyState.IDLE
            if live_tier is not None:
                state = next_state(state, StrategyEvent.QUOTE_PLACED)
            real_b: list[LotOutcome] = []
            if fills_a or fills_b:
                low = 1.0 - cw.drawdown
                noise_sd = sigmas[i] * vol_mult * math.sqrt(mkt.step_s / 3600.0)
                path = _post_low_path(rng, low, cw.jump, cw.tau_s, noise_sd, mkt)
                timed = list(zip(times, path, strict=False))
                breadth = (n_wide - (z_obs[i] >= BREADTH_Z)) / (n - 1)
                if fills_a:
                    out = simulate_lot(1.0 - base.depth, low, path, cw.slip, base_policy)
                    net = out.gross - eng.fee_roundtrip
                    acc_a.lot_net.append(net)
                    pnl_a += base.weight_per_coin * acc_a.equity * net
                for t in fills_b:
                    entry = 1.0 - depths[t]
                    out = simulate_lot(entry, low, path, cw.slip, policies[t])
                    half_life = compute_recovery_half_life(1.0, entry, timed)
                    shadow[t].append(LotLabel(_label(entry, half_life, cw, path, breadth, major_z),
                                              out.gross, half_life))
                    if t == 0 and evaluating:
                        wick = _label(low, compute_recovery_half_life(1.0, low, timed), cw, path, breadth, major_z)
                        confusion[(cw.label, wick)] = confusion.get((cw.label, wick), 0) + 1
                    if t == live_tier:
                        net = out.gross - eng.fee_roundtrip
                        acc_b.lot_net.append(net)
                        pnl_b += quote.notional * net
                        real_b.append(out)
            if live_tier is not None:
                state, steps = _drive_lifecycle(state, real_b)
                fsm_transitions += steps + 1
                if state is not StrategyState.IDLE:
                    raise AssertionError(f"lifecycle did not return to IDLE: {state}")

        if evaluating:
            if trade_a:
                acc_a.book(pnl_a)
            if trade_b:
                worst = math.fsum(q.notional * eng.tail_loss for q in decision.quotes)
                if -pnl_b > worst + 1e-12:
                    raise AssertionError("realised window loss exceeded the committed tail loss")
                acc_b.book(pnl_b)

        for t, lots in enumerate(shadow):
            if lots:
                drv.feed(LabelBatch(drv.next_seq(), t, n, tuple(lots)))
        for sym, cw, r in zip(symbols, coins, rets, strict=False):
            drv.feed(WindowClosed(sym, cw.drawdown, r))

    tiers = tuple(
        TierSummary(v.p_mean, v.p_lcb, _nan_if_none(v.mu_rebound), _nan_if_none(v.loss_adverse), _nan_if_none(v.ev_lcb))
        for v in tier_views(drv.state, eng)
    )
    result = PathResult(_stats(acc_a), _stats(acc_b), confusion, fsm_transitions, tiers)
    recording = PathRecording(eng, start, tuple(drv.records)) if drv.records is not None else None
    return result, recording


def run_path(args: tuple[Scenario, MarketConfig, BaselineConfig, EngineConfig, int]) -> PathResult:
    sc, mkt, base, eng, seed = args
    return _simulate(sc, mkt, base, eng, seed, record=False)[0]


def record_path(sc: Scenario, mkt: MarketConfig, base: BaselineConfig, eng: EngineConfig,
                seed: int) -> tuple[PathResult, PathRecording]:
    result, recording = _simulate(sc, mkt, base, eng, seed, record=True)
    if recording is None:
        raise RuntimeError('recording expected')
    return result, recording


def _engine_policy(model: AdverseExitModel, eng: EngineConfig, times: list[float]) -> ExitPolicy:
    """Shrinking target schedule up to the first step where the Bayesian time stop fires."""
    targets = []
    for s in times:
        targets.append(model.target_ratio(s))
        if model.time_stop(s):
            break
    return ExitPolicy(eng.hard_stop, eng.trail_tiers, tuple(targets), len(targets))


def _drive_lifecycle(state: StrategyState, lots: list[LotOutcome]) -> tuple[StrategyState, int]:
    """Replay one symbol's window through the authoritative transition table."""
    if not lots:
        return next_state(state, StrategyEvent.QUOTE_CANCELED), 1
    last = max(lots, key=lambda o: o.exit_step)
    events = [StrategyEvent.ORDER_FILLED]
    if last.trailing_armed:
        events.append(StrategyEvent.TRAILING_ARMED)
    events += [last.kind.value, StrategyEvent.EXIT_FILLED, StrategyEvent.COOLDOWN_EXPIRED]
    for ev in events:
        state = next_state(state, ev)
    return state, len(events)


# --------------------------------------------------------------------------
# Aggregation and report
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ScenarioReport:
    scenario: Scenario
    paths: tuple[PathResult, ...]


def run_scenario(
    sc: Scenario,
    n_paths: int,
    seed: int = 20261217,
    mkt: MarketConfig = MarketConfig(),
    base: BaselineConfig = BaselineConfig(),
    eng: EngineConfig = EngineConfig(),
    workers: int = 1,
) -> ScenarioReport:
    jobs = [(sc, mkt, base, eng, seed * 100_003 + p) for p in range(n_paths)]
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = tuple(pool.map(run_path, jobs))
    else:
        results = tuple(map(run_path, jobs))
    return ScenarioReport(sc, results)


def _q(values: list[float], q: float) -> float:
    s = sorted(values)
    pos = q * (len(s) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (pos - lo) * (s[hi] - s[lo])


def format_report(rep: ScenarioReport, mkt: MarketConfig) -> str:
    lines = [(f"== Scenario {rep.scenario.name}: rebound={rep.scenario.rebound.value} "
             f"revert={rep.scenario.revert_range} p_systemic_death={rep.scenario.p_systemic_death} "
             f"p_idio_death={rep.scenario.p_idio_death}")]
    header = f"{'strategy':<10}{'survival':>9}{'med_ret':>9}{'med_mdd':>9}{'p95_mdd':>9}" \
             f"{'worst_win':>10}{'sharpe':>9}{'calmar':>9}{'fills':>9}{'ev_fill':>10}"
    lines.append(header)
    for name, pick in (("A_naive", lambda r: r.a), ("B_engine", lambda r: r.b)):
        stats = [pick(r) for r in rep.paths]
        survival = sum(s.min_equity >= mkt.ruin_level for s in stats) / len(stats)
        rets = [s.terminal - 1.0 for s in stats]
        mdds = [s.max_dd for s in stats]
        calmar = [(s.terminal - 1.0) / s.max_dd for s in stats if s.max_dd > 0.0]
        lots = [x for s in stats for x in s.lot_net]
        ev = statistics.fmean(lots) if lots else float("nan")
        lines.append(
            f"{name:<10}{survival:>9.3f}{_q(rets, 0.5):>+9.3f}{_q(mdds, 0.5):>9.3f}{_q(mdds, 0.95):>9.3f}"
            f"{max(s.worst_window_loss for s in stats):>10.4f}{_q([s.sharpe for s in stats], 0.5):>+9.4f}"
            f"{(_q(calmar, 0.5) if calmar else float('nan')):>+9.3f}{len(lots) / len(stats):>9.1f}{ev:>+10.5f}"
        )
    total: dict[tuple[TrueLabel, WickRegime], int] = {}
    for r in rep.paths:
        for k, v in r.confusion.items():
            total[k] = total.get(k, 0) + v
    lines.append("B gate at path end, median over paths (p=P(non-adverse label), ev_lcb>0 means the tier trades):")
    for t in range(len(rep.paths[0].tiers)):
        cols = []
        for name in ("p_mean", "p_lcb", "mu_rebound", "loss_adverse", "ev_lcb"):
            vals = [getattr(r.tiers[t], name) for r in rep.paths if math.isfinite(getattr(r.tiers[t], name))]
            cols.append(f"{name}={_q(vals, 0.5):+.4f}" if vals else f"{name}=n/a")
        lines.append(f"  tier{t + 1}  " + "  ".join(cols))
    regimes = list(WickRegime)
    lines.append("attribution confusion, OOS coin-windows where tier-1 would fill; label relative to the wick low "
                 "(rows: DGP truth, cols: classify_wick):")
    lines.append(f"{'':<14}" + "".join(f"{g.value:>24}" for g in regimes))
    for lab in TrueLabel:
        lines.append(f"{lab.value:<14}" + "".join(f"{total.get((lab, g), 0):>24}" for g in regimes))
    lines.append(f"B lifecycle transitions replayed through TRANSITIONS: {sum(r.fsm_transitions for r in rep.paths)}")
    return "\n".join(lines)


def main(n_paths: int = 48) -> None:
    mkt = MarketConfig()
    workers = max(1, min(n_paths, os.cpu_count() or 1))
    print("wick_catch offline falsification benchmark (synthetic data, no network)")
    print(f"paths per scenario={n_paths}  coins={mkt.n_coins}  shadow warm-up windows={mkt.warmup_windows} "
          f"(zero capital)  OOS windows={mkt.eval_windows}  window={mkt.horizon_s:.0f}s  ruin<{mkt.ruin_level}")
    print("assumptions: touch fills; stops fill at trigger minus slippage <= slip_max; positions close within "
          "their window; DGP parameters are uncalibrated priors, not fitted to market data")
    print("metrics: survival=share of paths never below ruin; med_ret=median total OOS return; "
          "mdd=max drawdown; worst_win=worst single-window loss/equity over all paths; "
          "sharpe=median per-window mean/std (not annualised); calmar=median return/mdd; "
          "fills=lots per path; ev_fill=mean net return per lot on notional")
    for sc in SCENARIOS:
        print()
        print(format_report(run_scenario(sc, n_paths, mkt=mkt, workers=workers), mkt))


if __name__ == "__main__":
    main()
