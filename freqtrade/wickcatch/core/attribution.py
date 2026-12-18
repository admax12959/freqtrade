"""Deterministic, auditable post-hoc wick attribution.

Causality boundary: ``classify_wick`` consumes recovery features that only
exist at ``t_0 + H``. It labels completed fills (audit, posterior updates); it
must never feed an entry decision taken at ``t_0``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum


class WickRegime(Enum):
    ISOLATED_WICK = "ISOLATED_WICK"
    MARKET_PANIC_LIQUIDITY = "MARKET_PANIC_LIQUIDITY"
    ADVERSE_TREND_REGIME = "ADVERSE_TREND_REGIME"


class ReasonCode(Enum):
    NOT_RECOVERED = "NOT_RECOVERED"
    VENUE_ISOLATED_CALM_MARKET = "VENUE_ISOLATED_CALM_MARKET"
    SINGLE_ASSET_CROSS_VENUE_PANIC = "SINGLE_ASSET_CROSS_VENUE_PANIC"
    MARKET_WIDE_PANIC = "MARKET_WIDE_PANIC"


def _finite(name: str, value: float) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}")


@dataclass(frozen=True, slots=True)
class FillObservation:
    r_local: float
    r_ref: float
    market_breadth: float
    major_drawdown_z: float
    recovery_half_life_s: float | None
    end_recovery_ratio: float

    def __post_init__(self) -> None:
        for name in ("r_local", "r_ref", "market_breadth", "major_drawdown_z", "end_recovery_ratio"):
            _finite(name, getattr(self, name))
        if not 0.0 < self.r_local <= 1.0:
            raise ValueError(f"r_local must be in (0, 1], got {self.r_local}")
        if not 0.0 <= self.r_ref <= 1.0:
            raise ValueError(f"r_ref must be in [0, 1], got {self.r_ref}")
        if not 0.0 <= self.market_breadth <= 1.0:
            raise ValueError(f"market_breadth must be in [0, 1], got {self.market_breadth}")
        if self.major_drawdown_z < 0.0:
            raise ValueError(f"major_drawdown_z must be >= 0, got {self.major_drawdown_z}")
        if self.recovery_half_life_s is not None:
            _finite("recovery_half_life_s", self.recovery_half_life_s)
            if self.recovery_half_life_s < 0.0:
                raise ValueError("recovery_half_life_s must be None or >= 0")


@dataclass(frozen=True, slots=True)
class AttributionConfig:
    tau_recovery_max_s: float = 1800.0
    q_hold_min: float = 0.25
    rho_sync_min: float = 0.30
    breadth_sync_min: float = 0.30
    major_z_min: float = 2.5

    def __post_init__(self) -> None:
        for name in ("tau_recovery_max_s", "q_hold_min", "rho_sync_min", "breadth_sync_min", "major_z_min"):
            _finite(name, getattr(self, name))
        if self.tau_recovery_max_s <= 0.0:
            raise ValueError("tau_recovery_max_s must be > 0")
        if not 0.0 <= self.q_hold_min <= 1.0:
            raise ValueError("q_hold_min must be in [0, 1]")
        if not 0.0 < self.rho_sync_min <= 1.0:
            raise ValueError("rho_sync_min must be in (0, 1]")
        if not 0.0 < self.breadth_sync_min <= 1.0:
            raise ValueError("breadth_sync_min must be in (0, 1]")
        if self.major_z_min <= 0.0:
            raise ValueError("major_z_min must be > 0")


@dataclass(frozen=True, slots=True)
class AttributionResult:
    regime: WickRegime
    rho_venue: float
    is_recovered: bool
    is_venue_isolated: bool
    is_market_calm: bool
    reason_code: ReasonCode


def compute_recovery_half_life(
    ref_price: float,
    fill_price: float,
    post_prices: Iterable[tuple[float, float]],
) -> float | None:
    """Earliest elapsed second at which price retraced half of ``ref - fill``."""
    _finite("ref_price", ref_price)
    _finite("fill_price", fill_price)
    if not ref_price > fill_price > 0.0:
        raise ValueError("require ref_price > fill_price > 0")
    threshold = fill_price + 0.5 * (ref_price - fill_price)
    last_elapsed = 0.0
    first: float | None = None
    for elapsed_s, price in post_prices:
        _finite("elapsed_s", elapsed_s)
        _finite("price", price)
        if elapsed_s < last_elapsed or price <= 0.0:
            raise ValueError("post_prices must have non-decreasing elapsed_s >= 0 and price > 0")
        last_elapsed = elapsed_s
        if first is None and price >= threshold:
            first = elapsed_s
    return first


def classify_wick(obs: FillObservation, cfg: AttributionConfig = AttributionConfig()) -> AttributionResult:
    rho_venue = obs.r_ref / obs.r_local
    is_recovered = (
        obs.recovery_half_life_s is not None
        and obs.recovery_half_life_s <= cfg.tau_recovery_max_s
        and obs.end_recovery_ratio >= cfg.q_hold_min
    )
    is_venue_isolated = rho_venue < cfg.rho_sync_min
    is_market_calm = obs.market_breadth < cfg.breadth_sync_min and obs.major_drawdown_z < cfg.major_z_min

    if not is_recovered:
        regime, reason = WickRegime.ADVERSE_TREND_REGIME, ReasonCode.NOT_RECOVERED
    elif is_venue_isolated and is_market_calm:
        regime, reason = WickRegime.ISOLATED_WICK, ReasonCode.VENUE_ISOLATED_CALM_MARKET
    elif is_market_calm:
        regime, reason = WickRegime.MARKET_PANIC_LIQUIDITY, ReasonCode.SINGLE_ASSET_CROSS_VENUE_PANIC
    else:
        regime, reason = WickRegime.MARKET_PANIC_LIQUIDITY, ReasonCode.MARKET_WIDE_PANIC
    return AttributionResult(regime, rho_venue, is_recovered, is_venue_isolated, is_market_calm, reason)
