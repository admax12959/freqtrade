"""Minimal probabilistic engine: ladder placement, rebound posterior, crash budget, exits.

Every function is pure and validates its inputs fail-closed (``ValueError``).
"""

from __future__ import annotations

import itertools
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass


def _finite(name: str, value: float) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}")


# --------------------------------------------------------------------------
# 1. Volatility normalisation and empirical tail quantiles (dynamic ladder)
# --------------------------------------------------------------------------

def robust_sigma(returns: Sequence[float], floor: float = 1e-4) -> float:
    """MAD scale estimate: max(floor, 1.4826 * median(|r - median(r)|))."""
    if not returns:
        raise ValueError("returns must be non-empty")
    if not all(map(math.isfinite, returns)):
        raise ValueError("returns must be finite")
    _finite("floor", floor)
    if floor <= 0.0:
        raise ValueError("floor must be > 0")
    center = statistics.median(returns)
    mad = statistics.median([abs(r - center) for r in returns])
    return max(floor, 1.4826 * mad)


def _quantile_sorted(z: Sequence[float], alpha: float) -> float:
    pos = alpha * (len(z) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return z[lo] + (pos - lo) * (z[hi] - z[lo])


def _sorted_samples(values: Iterable[float], min_samples: int) -> list[float]:
    if min_samples < 1:
        raise ValueError("min_samples must be >= 1")
    z = sorted(values)
    if len(z) < min_samples:
        raise ValueError(f"need >= {min_samples} samples, got {len(z)}")
    if not all(map(math.isfinite, z)):
        raise ValueError("samples must be finite")
    return z


def _check_alpha(alpha: float) -> None:
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must be in (0, 1), got {alpha}")


def empirical_quantile(values: Iterable[float], alpha: float, min_samples: int = 30) -> float:
    """Hyndman-Fan type 7 quantile (linear interpolation, pos = alpha * (K - 1))."""
    _check_alpha(alpha)
    return _quantile_sorted(_sorted_samples(values, min_samples), alpha)


def ladder_z_quantiles(
    historical_z: Iterable[float],
    alphas: Sequence[float] = (0.95, 0.99, 0.997),
    min_samples: int = 30,
) -> tuple[float, ...]:
    """Type-7 quantiles of non-negative normalised drawdowns for strictly increasing alphas (one sort)."""
    if not alphas:
        raise ValueError("alphas must be non-empty")
    for a in alphas:
        _check_alpha(a)
    if any(a >= b for a, b in itertools.pairwise(alphas)):
        raise ValueError("alphas must be strictly increasing")
    z = _sorted_samples(historical_z, min_samples)
    if z[0] < 0.0:
        raise ValueError("historical_z must be non-negative")
    return tuple(_quantile_sorted(z, a) for a in alphas)


def rung_depth(q_z: float, sigma_hat: float, d_min: float = 0.01, d_max: float = 0.60) -> float:
    """d = min(d_max, max(d_min, q_z * sigma_hat))."""
    _finite("q_z", q_z)
    _finite("sigma_hat", sigma_hat)
    if q_z < 0.0 or sigma_hat <= 0.0:
        raise ValueError("require q_z >= 0 and sigma_hat > 0")
    if not 0.0 < d_min <= d_max < 1.0:
        raise ValueError("require 0 < d_min <= d_max < 1")
    return min(d_max, max(d_min, q_z * sigma_hat))


@dataclass(frozen=True, slots=True)
class LadderRung:
    alpha: float
    depth: float
    limit_price: float


def build_ladder(
    ref_price: float,
    sigma_hat: float,
    historical_z: Iterable[float],
    alphas: Sequence[float] = (0.95, 0.99, 0.997),
    d_min: float = 0.01,
    d_max: float = 0.60,
    min_samples: int = 30,
) -> tuple[LadderRung, ...]:
    """Rung depth d_l = clip(q_z(alpha_l) * sigma_hat, d_min, d_max) below ``ref_price``."""
    _finite("ref_price", ref_price)
    if ref_price <= 0.0:
        raise ValueError("ref_price must be > 0")
    quantiles = ladder_z_quantiles(historical_z, alphas, min_samples)
    rungs = []
    for a, q in zip(alphas, quantiles, strict=False):
        depth = rung_depth(q, sigma_hat, d_min, d_max)
        rungs.append(LadderRung(a, depth, ref_price * (1.0 - depth)))
    return tuple(rungs)


# --------------------------------------------------------------------------
# 2. Online Beta-Binomial rebound posterior and LCB expected-value gate
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class BetaPosterior:
    """Conjugate posterior of P(rebound | fill at a given rung). Prior Beta(2, 4)."""

    alpha: float = 2.0
    beta: float = 4.0

    def __post_init__(self) -> None:
        _finite("alpha", self.alpha)
        _finite("beta", self.beta)
        if self.alpha <= 0.0 or self.beta <= 0.0:
            raise ValueError("alpha and beta must be > 0")

    def update(self, success: bool) -> BetaPosterior:
        if success:
            return BetaPosterior(self.alpha + 1.0, self.beta)
        return BetaPosterior(self.alpha, self.beta + 1.0)

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    @property
    def std(self) -> float:
        n = self.alpha + self.beta
        return math.sqrt((self.alpha / n) * (self.beta / n) / (n + 1.0))

    def lcb(self, k_lcb: float = 2.0) -> float:
        """Moment-matched lower bound max(0, mean - k * std); an approximation, not an exact Beta quantile."""
        _finite("k_lcb", k_lcb)
        if k_lcb < 0.0:
            raise ValueError("k_lcb must be >= 0")
        return max(0.0, self.mean - k_lcb * self.std)


def expected_value(p: float, mu_rebound: float, loss_adverse: float, fees_slip: float) -> float:
    """Two-state return per unit notional: p * mu - (1 - p) * L - c."""
    for name, v in (("p", p), ("mu_rebound", mu_rebound), ("loss_adverse", loss_adverse), ("fees_slip", fees_slip)):
        _finite(name, v)
    if not 0.0 <= p <= 1.0:
        raise ValueError("p must be in [0, 1]")
    if mu_rebound <= 0.0 or loss_adverse <= 0.0 or fees_slip < 0.0:
        raise ValueError("require mu_rebound > 0, loss_adverse > 0, fees_slip >= 0")
    return p * mu_rebound - (1.0 - p) * loss_adverse - fees_slip


# --------------------------------------------------------------------------
# 3. Comonotone crash budget with fractional Kelly sizing
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class AllocationCandidate:
    """One resting rung.

    ``loss_adverse`` is the expected loss per unit notional when the fill turns
    adverse (drives EV and Kelly). ``tail_loss`` is the worst-case loss per unit
    notional (hard stop plus maximum slippage and fees) and is the only input
    to the crash budget, so the budget is a hard bound on realised loss.
    """

    symbol: str
    tier: int
    p_lcb: float
    mu_rebound: float
    loss_adverse: float
    fees_slip: float
    tail_loss: float
    ev_min: float = 0.0

    def __post_init__(self) -> None:
        _finite("tail_loss", self.tail_loss)
        _finite("ev_min", self.ev_min)
        if self.ev_min < 0.0:
            raise ValueError("ev_min must be >= 0")
        if self.tail_loss < self.loss_adverse + self.fees_slip:
            raise ValueError("tail_loss must be >= loss_adverse + fees_slip")
        expected_value(self.p_lcb, self.mu_rebound, self.loss_adverse, self.fees_slip)

    @property
    def ev_lcb(self) -> float:
        return expected_value(self.p_lcb, self.mu_rebound, self.loss_adverse, self.fees_slip)

    @property
    def is_eligible(self) -> bool:
        return self.ev_lcb > self.ev_min

    def kelly_fraction(self) -> float:
        """Binary Kelly f* = ev_lcb / (b_win * l_loss) with b_win = mu - c, l_loss = L + c."""
        b_win = self.mu_rebound - self.fees_slip
        if not self.is_eligible or self.ev_lcb <= 0.0 or b_win <= 0.0:
            return 0.0
        return self.ev_lcb / (b_win * (self.loss_adverse + self.fees_slip))


@dataclass(frozen=True, slots=True)
class BudgetConfig:
    gamma_kelly: float = 0.25
    w_symbol_max: float = 0.10
    e_max_frac: float = 1.0
    l_max_port: float = 0.15
    min_notional: float = 0.0

    def __post_init__(self) -> None:
        for name in ("gamma_kelly", "w_symbol_max", "e_max_frac", "l_max_port", "min_notional"):
            _finite(name, getattr(self, name))
        if not 0.0 < self.gamma_kelly <= 1.0:
            raise ValueError("gamma_kelly must be in (0, 1]")
        if not 0.0 < self.w_symbol_max <= 1.0:
            raise ValueError("w_symbol_max must be in (0, 1]")
        if self.e_max_frac <= 0.0:
            raise ValueError("e_max_frac must be > 0")
        if not 0.0 < self.l_max_port <= 1.0:
            raise ValueError("l_max_port must be in (0, 1]")
        if self.min_notional < 0.0:
            raise ValueError("min_notional must be >= 0")


def _trim_to_cap(alloc: list[float], weights: Sequence[float], cap: float) -> None:
    """Shave the largest element until fsum(alloc * w) <= cap exactly (rounding guard)."""
    for _ in range(64):
        total = math.fsum(a * w for a, w in zip(alloc, weights, strict=False))
        if total <= cap:
            return
        idx = max(range(len(alloc)), key=lambda i: alloc[i] * weights[i])
        shaved = max(0.0, alloc[idx] - (total - cap) / weights[idx])
        alloc[idx] = min(shaved, math.nextafter(alloc[idx], 0.0))
    raise ArithmeticError("budget rounding guard did not converge")


def allocate(
    candidates: Sequence[AllocationCandidate],
    equity: float,
    cfg: BudgetConfig = BudgetConfig(),
    used_notional: float = 0.0,
    used_tail_loss: float = 0.0,
) -> Mapping[tuple[str, int], float]:
    """Notional per (symbol, tier) such that, for every candidate set:

    sum(alloc) <= e_max_frac * W - used_notional
    sum(alloc * tail_loss) <= l_max_port * W - used_tail_loss
    sum over one symbol <= w_symbol_max * W
    """
    for name, v in (("equity", equity), ("used_notional", used_notional), ("used_tail_loss", used_tail_loss)):
        _finite(name, v)
    if equity <= 0.0 or used_notional < 0.0 or used_tail_loss < 0.0:
        raise ValueError("require equity > 0, used_notional >= 0, used_tail_loss >= 0")
    keys = [(c.symbol, c.tier) for c in candidates]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate (symbol, tier) candidate")

    raw = [min(cfg.gamma_kelly * c.kelly_fraction(), cfg.w_symbol_max) * equity for c in candidates]
    symbol_cap = cfg.w_symbol_max * equity
    per_symbol: dict[str, float] = {}
    for c, r in zip(candidates, raw, strict=False):
        per_symbol[c.symbol] = per_symbol.get(c.symbol, 0.0) + r
    raw = [
        r * (symbol_cap / per_symbol[c.symbol]) if per_symbol[c.symbol] > symbol_cap else r
        for c, r in zip(candidates, raw, strict=False)
    ]

    rem_notional = max(0.0, cfg.e_max_frac * equity - used_notional)
    rem_loss = max(0.0, cfg.l_max_port * equity - used_tail_loss)
    tails = [c.tail_loss for c in candidates]
    ones = [1.0] * len(candidates)
    sum_raw = math.fsum(raw)
    sum_tail = math.fsum(r * t for r, t in zip(raw, tails, strict=False))
    scale = 1.0
    if sum_raw > 0.0:
        scale = min(scale, rem_notional / sum_raw)
    if sum_tail > 0.0:
        scale = min(scale, rem_loss / sum_tail)
    alloc = [r * scale for r in raw]

    if alloc:
        _trim_to_cap(alloc, ones, rem_notional)
        _trim_to_cap(alloc, tails, rem_loss)
        for c in {c.symbol for c in candidates}:
            idx = [i for i, cand in enumerate(candidates) if cand.symbol == c]
            sub = [alloc[i] for i in idx]
            _trim_to_cap(sub, [1.0] * len(sub), symbol_cap)
            for i, a in zip(idx, sub, strict=False):
                alloc[i] = a
    alloc = [0.0 if a < cfg.min_notional else a for a in alloc]
    return dict(zip(keys, alloc, strict=False))


# --------------------------------------------------------------------------
# 4. Time-decaying Bayesian adverse-selection exit and ratchet trailing stop
# --------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class AdverseExitModel:
    """P(adverse | no rebound by t) under exponential rebound hazards.

    log_odds_rebound(t) = logit(p_0) - (lambda_rec - lambda_adv) * t,
    lambda_rec = ln 2 / tau_half.
    """

    p_0: float
    tau_half: float = 300.0
    lambda_adv: float = 0.0
    target_init: float = 0.50
    target_min: float = 0.10
    p_adverse_stop: float = 0.85
    t_max_hold_s: float = 3600.0

    def __post_init__(self) -> None:
        for name in ("p_0", "tau_half", "lambda_adv", "target_init", "target_min", "p_adverse_stop", "t_max_hold_s"):
            _finite(name, getattr(self, name))
        if not 0.0 < self.p_0 < 1.0:
            raise ValueError("p_0 must be in (0, 1)")
        if self.tau_half <= 0.0 or self.t_max_hold_s <= 0.0:
            raise ValueError("tau_half and t_max_hold_s must be > 0")
        if not 0.0 <= self.lambda_adv < self.lambda_rec:
            raise ValueError("require 0 <= lambda_adv < ln(2) / tau_half")
        if not 0.0 <= self.target_min <= self.target_init:
            raise ValueError("require 0 <= target_min <= target_init")
        if not 0.0 < self.p_adverse_stop < 1.0:
            raise ValueError("p_adverse_stop must be in (0, 1)")

    @property
    def lambda_rec(self) -> float:
        return math.log(2.0) / self.tau_half

    def log_odds_rebound(self, elapsed_s: float) -> float:
        _finite("elapsed_s", elapsed_s)
        if elapsed_s < 0.0:
            raise ValueError("elapsed_s must be >= 0")
        return math.log(self.p_0) - math.log1p(-self.p_0) - (self.lambda_rec - self.lambda_adv) * elapsed_s

    def p_adverse(self, elapsed_s: float) -> float:
        return _sigmoid(-self.log_odds_rebound(elapsed_s))

    def p_rebound(self, elapsed_s: float) -> float:
        return _sigmoid(self.log_odds_rebound(elapsed_s))

    def target_ratio(self, elapsed_s: float) -> float:
        """Fraction of (ref - fill) to recover for take-profit; shrinks with p_rebound."""
        return self.target_min + (self.target_init - self.target_min) * (self.p_rebound(elapsed_s) / self.p_0)

    def time_stop(self, elapsed_s: float) -> bool:
        return self.p_adverse(elapsed_s) >= self.p_adverse_stop or elapsed_s >= self.t_max_hold_s


def _sigmoid(x: float) -> float:
    """Overflow- and cancellation-safe logistic function."""
    if x >= 0.0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


HARD_STOP_LOSS = 0.15

TrailTiers = tuple[tuple[float, float], ...]
DEFAULT_TIERS: TrailTiers = ((0.02, 0.50), (0.05, 0.70), (0.10, 0.85))


def validate_tiers(tiers: TrailTiers) -> None:
    if not tiers:
        raise ValueError("tiers must be non-empty")
    for activate, lock in tiers:
        _finite("activate", activate)
        _finite("lock", lock)
        if activate <= 0.0 or not 0.0 < lock < 1.0:
            raise ValueError("require activate > 0 and 0 < lock < 1")
    for (a1, l1), (a2, l2) in itertools.pairwise(tiers):
        if not (a1 < a2 and l1 <= l2):
            raise ValueError("activations must strictly increase and locks must not decrease")


def trailing_stop_pnl(u_peak: float, tiers: TrailTiers = DEFAULT_TIERS) -> float | None:
    """Locked pnl u_peak * lock_{k*} for the highest activated tier, or None when unarmed."""
    _finite("u_peak", u_peak)
    validate_tiers(tiers)
    lock = None
    for activate, lock_ratio in tiers:
        if activate <= u_peak:
            lock = lock_ratio
    return None if lock is None else u_peak * lock
