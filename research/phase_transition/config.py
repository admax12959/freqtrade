"""Single control point configuration for the phase-transition falsification tournament."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


FIVE_MIN_MS = 300_000
FIFTEEN_MIN_MS = 900_000
DAY_MS = 86_400_000


def parse_utc_ms(iso_str: str) -> int:
    """Parse an ISO-8601 UTC timestamp string into integer milliseconds."""
    dt = datetime.fromisoformat(iso_str).astimezone(UTC)
    return int(dt.timestamp() * 1000)


@dataclass(frozen=True)
class CostModel:
    """Execution friction and funding cashflow model."""

    name: str
    taker_fee_bps: float
    slippage_bps: float
    include_funding: bool

    @property
    def side_cost_rate(self) -> float:
        """One-way fractional execution cost per traded leg."""
        return (self.taker_fee_bps + self.slippage_bps) / 10_000.0


@dataclass(frozen=True)
class SurvivalGate:
    """Pre-registered binary survival thresholds (locked before inspecting OOS)."""

    min_dev_trades: int = 60
    min_oos_sharpe: float = 0.50
    min_oos_profit_factor: float = 1.15
    min_oos_trades: int = 60
    min_positive_symbols: int = 3
    min_active_symbols: int = 3
    min_trades_per_active_symbol: int = 10
    max_holm_p_value: float = 0.05
    h4_confounder_min_sharpe_ratio: float = 0.50


@dataclass(frozen=True)
class DataCompletenessGate:
    """Hard completeness thresholds checked on Dev and OOS before running tournament."""

    min_kline_valid_ratio: float = 0.99
    min_prem_valid_ratio: float = 0.99
    min_metrics_valid_ratio: float = 0.95


@dataclass(frozen=True)
class H2Params:
    """H2: Fluctuation-Dissipation Violation & Negative Susceptibility (3 params)."""

    window: int
    theta_high: float
    theta_neg: float


@dataclass(frozen=True)
class H1Params:
    """H1: Landau phi^6 Subcritical First-Order Phase Transition (4 params)."""

    w_fast: int
    w_slow: int
    lambda_c: float
    h_c: float


@dataclass(frozen=True)
class H4Params:
    """H4: Two-Sublattice Ising Frustration & Trade-Size Percolation (3 params)."""

    window: int
    phi_c: float
    gamma: float


@dataclass(frozen=True)
class B1Params:
    """B1: Minimal Causal Price-Momentum Baseline (2 params)."""

    window: int
    z_c: float


@dataclass(frozen=True)
class B2Params:
    """B2: Pure Taker OFI Momentum Baseline (2 params)."""

    window: int
    h_c: float


@dataclass(frozen=True)
class R2H1Params:
    """R2-H1: Log-space BOCPD-NIG + Order-3 Permutation Entropy (3 params)."""

    hazard_h: float
    w_pe: int
    pe_max: float


@dataclass(frozen=True)
class R2H2Params:
    """R2-H2: 1D Exponential-Kernel Hawkes Seismic Aftershock Process (3 params)."""

    z_quake: float
    decay_tau: int
    q_crit: float


@dataclass(frozen=True)
class R2H3Params:
    """R2-H3: Quantile-Calibrated Landau Phase Transition + De-Arbed Crowding (3 params)."""

    w_slow: int
    q_crit: float
    h_c: float


@dataclass(frozen=True)
class TournamentConfig:
    """Single authoritative configuration for data, models, nulls, and verdicts."""

    symbols: tuple[str, ...] = (
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "XRPUSDT",
        "DOGEUSDT",
    )
    dev_start_iso: str = "2024-12-01T00:00:00Z"
    dev_end_iso: str = "2026-02-28T23:55:00Z"
    oos_start_iso: str = "2026-03-01T00:00:00Z"
    oos_end_iso: str = "2026-11-30T23:55:00Z"
    timeframes: tuple[str, ...] = ("5m", "15m")
    zero_cost: CostModel = CostModel(
        name="zero_cost",
        taker_fee_bps=0.0,
        slippage_bps=0.0,
        include_funding=False,
    )
    base_cost: CostModel = CostModel(
        name="base_cost",
        taker_fee_bps=5.0,
        slippage_bps=3.0,
        include_funding=True,
    )
    stress_2x_cost: CostModel = CostModel(
        name="stress_2x_cost",
        taker_fee_bps=10.0,
        slippage_bps=6.0,
        include_funding=True,
    )
    n_null_shifts: int = 1000
    rng_seed: int = 20261217
    holm_family_size: int = 3
    eps: float = 1e-12
    a_min: float = 0.05
    ridge_lambda: float = 1e-8
    metrics_max_stale_ms: int = 900_000
    funding_jitter_ms: int = 5_000
    max_download_concurrency: int = 12
    download_timeout_sec: float = 20.0
    default_cache_dir: Path = Path("user_data/data/phase_transition_cache")
    survival_gate: SurvivalGate = SurvivalGate()
    completeness_gate: DataCompletenessGate = DataCompletenessGate()

    @property
    def dev_start_ms(self) -> int:
        return parse_utc_ms(self.dev_start_iso)

    @property
    def dev_end_ms(self) -> int:
        return parse_utc_ms(self.dev_end_iso)

    @property
    def oos_start_ms(self) -> int:
        return parse_utc_ms(self.oos_start_iso)

    @property
    def oos_end_ms(self) -> int:
        return parse_utc_ms(self.oos_end_iso)


def build_h2_grid() -> tuple[tuple[tuple[int, int, int], H2Params], ...]:
    """Pre-registered 12-point grid for H2."""
    windows = (12, 24, 48)
    theta_highs = (0.20, 0.35)
    theta_negs = (0.15, 0.30)
    return tuple(
        ((i, j, k), H2Params(window=w, theta_high=th, theta_neg=tn))
        for i, w in enumerate(windows)
        for j, th in enumerate(theta_highs)
        for k, tn in enumerate(theta_negs)
    )


def build_h2_pearson_grid() -> tuple[tuple[tuple[int, int, int], H2Params], ...]:
    """Scale-matched 12-point grid for H2_ablation_pearson."""
    windows = (12, 24, 48)
    theta_highs = (0.40, 0.65)
    theta_negs = (0.25, 0.45)
    return tuple(
        ((i, j, k), H2Params(window=w, theta_high=th, theta_neg=tn))
        for i, w in enumerate(windows)
        for j, th in enumerate(theta_highs)
        for k, tn in enumerate(theta_negs)
    )


def build_h1_grid() -> tuple[tuple[tuple[int, int, int], H1Params], ...]:
    """Pre-registered 16-point grid for H1 and H1_ablation_atr."""
    window_pairs = ((6, 96), (12, 144), (12, 288), (24, 288))
    lambda_cs = (0.002, 0.01)
    h_cs = (0.10, 0.20)
    return tuple(
        ((i, j, k), H1Params(w_fast=wf, w_slow=ws, lambda_c=lc, h_c=hc))
        for i, (wf, ws) in enumerate(window_pairs)
        for j, lc in enumerate(lambda_cs)
        for k, hc in enumerate(h_cs)
    )


def build_h4_grid() -> tuple[tuple[tuple[int, int, int], H4Params], ...]:
    """Pre-registered 12-point grid for H4."""
    windows = (48, 96, 288)
    phi_cs = (0.002, 0.008)
    gammas = (1.5, 2.5)
    return tuple(
        ((i, j, k), H4Params(window=w, phi_c=pc, gamma=gm))
        for i, w in enumerate(windows)
        for j, pc in enumerate(phi_cs)
        for k, gm in enumerate(gammas)
    )


def build_h4_no_perc_grid() -> tuple[tuple[tuple[int, int], H4Params], ...]:
    """Pre-registered 6-point grid for H4_ablation_no_perc."""
    windows = (48, 96, 288)
    phi_cs = (0.002, 0.008)
    return tuple(
        ((i, j), H4Params(window=w, phi_c=pc, gamma=0.0))
        for i, w in enumerate(windows)
        for j, pc in enumerate(phi_cs)
    )


def build_b1_grid() -> tuple[tuple[tuple[int, int], B1Params], ...]:
    """Pre-registered 6-point grid for B1 price momentum baseline."""
    windows = (12, 24, 48)
    z_cs = (0.25, 0.50)
    return tuple(
        ((i, j), B1Params(window=w, z_c=zc))
        for i, w in enumerate(windows)
        for j, zc in enumerate(z_cs)
    )


def build_b2_grid(
    h_cs: tuple[float, ...] = (0.10, 0.20),
) -> tuple[tuple[tuple[int, int], B2Params], ...]:
    """Pre-registered 6-point grid for B2 pure taker OFI momentum baseline."""
    windows = (6, 12, 24)
    return tuple(
        ((i, j), B2Params(window=w, h_c=hc))
        for i, w in enumerate(windows)
        for j, hc in enumerate(h_cs)
    )


def build_r2_b2_grid() -> tuple[tuple[tuple[int, int], B2Params], ...]:
    """Round 2 B2 grid aligned with low-frequency R2-H3 nucleation thresholds."""
    return build_b2_grid(h_cs=(0.05, 0.12))


def build_r2_h1_grid() -> tuple[tuple[tuple[int, int, int], R2H1Params], ...]:
    """Pre-registered 12-point grid for R2-H1 (BOCPD + Permutation Entropy)."""
    hazards = (1.0 / 48.0, 1.0 / 120.0)
    w_pes = (24, 48, 72)
    pe_maxs = (0.88, 0.94)
    return tuple(
        ((i, j, k), R2H1Params(hazard_h=hz, w_pe=wp, pe_max=pm))
        for i, hz in enumerate(hazards)
        for j, wp in enumerate(w_pes)
        for k, pm in enumerate(pe_maxs)
    )


def build_r2_h1_no_bocpd_grid() -> tuple[tuple[tuple[int, int], R2H1Params], ...]:
    """Pre-registered 6-point 2D grid for R2_H1_ablation_no_bocpd."""
    w_pes = (24, 48, 72)
    pe_maxs = (0.88, 0.94)
    return tuple(
        ((i, j), R2H1Params(hazard_h=0.0, w_pe=wp, pe_max=pm))
        for i, wp in enumerate(w_pes)
        for j, pm in enumerate(pe_maxs)
    )


def build_r2_h2_grid() -> tuple[tuple[tuple[int, int, int], R2H2Params], ...]:
    """Pre-registered 12-point grid for R2-H2 (Hawkes seismic aftershock)."""
    z_quakes = (1.5, 2.0)
    taus = (6, 12, 24)
    q_crits = (0.80, 0.90)
    return tuple(
        ((i, j, k), R2H2Params(z_quake=zq, decay_tau=tau, q_crit=qc))
        for i, zq in enumerate(z_quakes)
        for j, tau in enumerate(taus)
        for k, qc in enumerate(q_crits)
    )


def build_r2_h2_single_shock_grid() -> tuple[tuple[tuple[int, int], R2H2Params], ...]:
    """Pre-registered 6-point 2D grid for R2_H2_ablation_single_shock."""
    z_quakes = (1.5, 2.0)
    taus = (6, 12, 24)
    return tuple(
        ((i, j), R2H2Params(z_quake=zq, decay_tau=tau, q_crit=0.0))
        for i, zq in enumerate(z_quakes)
        for j, tau in enumerate(taus)
    )


def build_r2_h3_grid() -> tuple[tuple[tuple[int, int, int], R2H3Params], ...]:
    """Pre-registered 12-point grid for R2-H3 (quantile Landau + de-arbed crowding)."""
    w_slows = (24, 48, 96)
    q_crits = (0.80, 0.90)
    h_cs = (0.05, 0.12)
    return tuple(
        ((i, j, k), R2H3Params(w_slow=ws, q_crit=qc, h_c=hc))
        for i, ws in enumerate(w_slows)
        for j, qc in enumerate(q_crits)
        for k, hc in enumerate(h_cs)
    )


def r2_survival_gate_4h() -> SurvivalGate:
    """Secondary 4h survival gate with trade-count floor scaled for 4x lower frequency."""
    return SurvivalGate(
        min_dev_trades=30,
        min_oos_trades=25,
        min_trades_per_active_symbol=4,
    )


def r2_completeness_gate_1h() -> DataCompletenessGate:
    """Post-resample completeness gate for 1h panels."""
    return DataCompletenessGate(
        min_kline_valid_ratio=0.98,
        min_prem_valid_ratio=0.98,
        min_metrics_valid_ratio=0.94,
    )


def r2_completeness_gate_4h() -> DataCompletenessGate:
    """Post-resample completeness gate for 4h panels."""
    return DataCompletenessGate(
        min_kline_valid_ratio=0.95,
        min_prem_valid_ratio=0.95,
        min_metrics_valid_ratio=0.90,
    )
