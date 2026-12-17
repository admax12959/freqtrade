"""Round 2 low-frequency regime primitives and hypotheses (BOCPD+PE, Hawkes, Landau)."""

from __future__ import annotations

import bisect
import math
from collections import deque
from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd
from scipy.special import gammaln

from research.phase_transition.config import (
    R2H1Params,
    R2H2Params,
    R2H3Params,
    TournamentConfig,
)
from research.phase_transition.hypotheses import (
    ewma_mean_causal,
    ewma_welford_bivariate,
    ising_magnetization,
    rolling_carry_residual,
    sign_nonzero,
    taker_ofi,
    true_range_norm,
)
from research.phase_transition.simulator import PositionState, StrategyState


LN6 = math.log(6.0)
LOG_PI = math.log(math.pi)
BOCPD_R_MAX = 360
BOCPD_MU0 = 0.0
BOCPD_KAPPA0 = 1.0
BOCPD_ALPHA0 = 2.0
BOCPD_BETA0 = 2.0


def causal_standardized_returns(
    panel: pd.DataFrame,
    scale_win: int,
    eps: float,
    clip_limit: float = 10.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Piecewise close-to-close log returns standardized by lagged Welford vol (zero div-by-0).

    Uses ln(C_t / C_{t-1}) on consecutive valid bars, falling back to ln(C_t / O_t) on the
    first valid bar or post-gap recovery bar. Outputs std_valid=False and z=0.0 until at
    least max(12, scale_win // 4) valid bars have elapsed and lagged sigma > 1e-6.
    """
    k_valid = panel["kline_valid"].to_numpy(dtype=bool)
    opens = panel["open"].to_numpy(dtype=np.float64)
    closes = panel["close"].to_numpy(dtype=np.float64)
    n_rows = len(k_valid)

    ret = np.zeros(n_rows, dtype=np.float64)
    kv_list = k_valid.tolist()
    o_list = opens.tolist()
    c_list = closes.tolist()
    prev_valid = False
    prev_close = 0.0
    for i in range(n_rows):
        if kv_list[i]:
            ref = prev_close if prev_valid else o_list[i]
            ret[i] = math.log(c_list[i] / ref)
            prev_close = c_list[i]
            prev_valid = True
        else:
            prev_valid = False

    _, _, var_r, _, _, valid_cnt = ewma_welford_bivariate(ret, ret, k_valid, scale_win)
    sigma_prev = np.zeros(n_rows, dtype=np.float64)
    if n_rows > 1:
        sigma_prev[1:] = np.sqrt(np.maximum(var_r[:-1], 0.0))

    min_vol_bars = max(12, scale_win // 4)
    std_valid = k_valid & (valid_cnt > min_vol_bars) & (sigma_prev > 1e-6)
    z_out = np.zeros(n_rows, dtype=np.float64)
    z_out[std_valid] = np.clip(
        ret[std_valid] / np.maximum(sigma_prev[std_valid], eps),
        -clip_limit,
        clip_limit,
    )
    return (z_out, std_valid)


def causal_filtered_quantile(
    values: np.ndarray,
    include_mask: np.ndarray,
    capacity: int,
    min_samples: int,
    q: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Strict causal rolling quantile over prior (<= t-1) filtered samples via bisect deque."""
    n_rows = len(values)
    q_out = np.full(n_rows, np.nan, dtype=np.float64)
    ready = np.zeros(n_rows, dtype=bool)
    vals = values.tolist()
    inc = include_mask.tolist()

    ring: deque[float] = deque()
    ordered: list[float] = []

    for i in range(n_rows):
        cur_len = len(ordered)
        if cur_len >= min_samples:
            pos = q * (cur_len - 1)
            lo = math.floor(pos)
            hi = math.ceil(pos)
            frac = pos - lo
            q_out[i] = ordered[lo] * (1.0 - frac) + ordered[hi] * frac
            ready[i] = True

        if inc[i]:
            v = vals[i]
            if math.isfinite(v):
                if len(ring) >= capacity:
                    oldest = ring.popleft()
                    del ordered[bisect.bisect_left(ordered, oldest)]
                ring.append(v)
                bisect.insort(ordered, v)

    return (q_out, ready)


def _ordinal_pattern_3(c0: float, c1: float, c2: float) -> int:
    """Map 3 values to deterministic ordinal pattern ID 0..5 (ties broken by index order)."""
    if c0 <= c1:
        if c1 <= c2:
            return 0  # (0, 1, 2)
        if c0 <= c2:
            return 1  # (0, 2, 1)
        return 2  # (2, 0, 1)
    if c0 <= c2:
        return 3  # (1, 0, 2)
    if c1 <= c2:
        return 4  # (1, 2, 0)
    return 5  # (2, 1, 0)


def order3_permutation_entropy(
    closes: np.ndarray,
    kline_valid: np.ndarray,
    w_pe: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Causal order-3 normalized permutation entropy in [0, 1] over consecutive valid triples."""
    n_rows = len(closes)
    pe_out = np.ones(n_rows, dtype=np.float64)
    pe_ready = np.zeros(n_rows, dtype=bool)
    c_list = closes.tolist()
    kv_list = kline_valid.tolist()

    ring: deque[int] = deque()
    counts = [0, 0, 0, 0, 0, 0]
    streak = 0
    last_pe = 1.0

    for i in range(n_rows):
        if not kv_list[i]:
            streak = 0
            pe_out[i] = last_pe
            continue
        streak += 1
        if streak >= 3:
            pat = _ordinal_pattern_3(c_list[i - 2], c_list[i - 1], c_list[i])
            if len(ring) >= w_pe:
                counts[ring.popleft()] -= 1
            ring.append(pat)
            counts[pat] += 1
            if len(ring) == w_pe:
                ent = 0.0
                inv_w = 1.0 / w_pe
                for cnt in counts:
                    if cnt > 0:
                        prob = cnt * inv_w
                        ent -= prob * math.log(prob)
                last_pe = min(1.0, max(0.0, ent / LN6))
                pe_ready[i] = True
        pe_out[i] = last_pe

    return (pe_out, pe_ready)


def _logsumexp_1d(arr: np.ndarray) -> float:
    m = float(np.max(arr))
    if not math.isfinite(m):
        return float("-inf")
    return m + math.log(float(np.sum(np.exp(arr - m))))


def bocpd_nig_logspace(
    z_arr: np.ndarray,
    std_valid: np.ndarray,
    hazard_h: float,
    r_max: int = BOCPD_R_MAX,
    eps: float = 1e-12,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized log-space BOCPD with conjugate NIG prior and moment-matched tail cap.

    Returns (p_break, mu_hat, snr, prob_sum) where p_break = P(1) + P(2).
    """
    n_rows = len(z_arr)
    p_break_out = np.zeros(n_rows, dtype=np.float64)
    mu_hat_out = np.zeros(n_rows, dtype=np.float64)
    snr_out = np.zeros(n_rows, dtype=np.float64)
    prob_sum_out = np.ones(n_rows, dtype=np.float64)

    n_slots = r_max + 1
    log_h = math.log(max(hazard_h, eps))
    log_1mh = math.log(max(1.0 - hazard_h, eps))
    kappa_cap = BOCPD_KAPPA0 + float(r_max)
    alpha_cap = BOCPD_ALPHA0 + 0.5 * float(r_max)

    log_p = np.full(n_slots, float("-inf"), dtype=np.float64)
    log_p[0] = 0.0
    mu = np.full(n_slots, BOCPD_MU0, dtype=np.float64)
    kappa = np.full(n_slots, BOCPD_KAPPA0, dtype=np.float64)
    alpha = np.full(n_slots, BOCPD_ALPHA0, dtype=np.float64)
    beta = np.full(n_slots, BOCPD_BETA0, dtype=np.float64)

    z_list = z_arr.tolist()
    v_list = std_valid.tolist()
    last_pb = 0.0
    last_mu = 0.0
    last_snr = 0.0
    last_sum = 1.0

    for i in range(n_rows):
        if not v_list[i]:
            p_break_out[i] = last_pb
            mu_hat_out[i] = last_mu
            snr_out[i] = last_snr
            prob_sum_out[i] = last_sum
            continue

        zt = z_list[i]
        nu = 2.0 * alpha
        scale_sq = np.maximum(beta * (kappa + 1.0) / (alpha * kappa), eps)
        diff = zt - mu
        log_pred = (
            gammaln(0.5 * (nu + 1.0))
            - gammaln(0.5 * nu)
            - 0.5 * (LOG_PI + np.log(nu * scale_sq))
            - 0.5 * (nu + 1.0) * np.log1p((diff * diff) / (nu * scale_sq))
        )

        log_joint = log_p + log_pred
        log_new = np.full(n_slots, float("-inf"), dtype=np.float64)
        log_new[0] = _logsumexp_1d(log_joint) + log_h
        log_new[1:r_max] = log_joint[: r_max - 1] + log_1mh

        log_ta = float(log_joint[r_max - 1]) + log_1mh
        log_tb = float(log_joint[r_max]) + log_1mh
        log_tail = float(np.logaddexp(log_ta, log_tb))
        log_new[r_max] = log_tail

        norm = _logsumexp_1d(log_new)
        if math.isfinite(norm):
            log_p = log_new - norm
        else:
            log_p = np.full(n_slots, float("-inf"), dtype=np.float64)
            log_p[0] = 0.0
        probs = np.exp(log_p)

        # Conjugate sufficient-statistic update.
        kappa_u = kappa + 1.0
        mu_u = (kappa * mu + zt) / kappa_u
        alpha_u = alpha + 0.5
        beta_u = beta + 0.5 * (kappa * diff * diff) / kappa_u

        # Moment-matched tail merge with effective sample cap to prevent variance collapse.
        if math.isfinite(log_tail) and log_tail > -700.0:
            w_a = math.exp(log_ta - log_tail)
            w_b = 1.0 - w_a
            mu_a, mu_b = float(mu_u[r_max - 1]), float(mu_u[r_max])
            mu_m = w_a * mu_a + w_b * mu_b
            var_a = float(beta_u[r_max - 1] / alpha_u[r_max - 1])
            var_b = float(beta_u[r_max] / alpha_u[r_max])
            var_m = w_a * (var_a + (mu_a - mu_m) ** 2) + w_b * (var_b + (mu_b - mu_m) ** 2)
            kap_m = min(kappa_cap, w_a * float(kappa_u[r_max - 1]) + w_b * float(kappa_u[r_max]))
            alp_m = min(alpha_cap, w_a * float(alpha_u[r_max - 1]) + w_b * float(alpha_u[r_max]))
            bet_m = alp_m * max(var_m, eps)
        else:
            mu_m = float(mu_u[r_max - 1])
            kap_m = min(kappa_cap, float(kappa_u[r_max - 1]))
            alp_m = min(alpha_cap, float(alpha_u[r_max - 1]))
            bet_m = alp_m * max(float(beta_u[r_max - 1] / alpha_u[r_max - 1]), eps)

        mu[1:r_max] = mu_u[: r_max - 1]
        kappa[1:r_max] = kappa_u[: r_max - 1]
        alpha[1:r_max] = alpha_u[: r_max - 1]
        beta[1:r_max] = beta_u[: r_max - 1]
        mu[0], kappa[0], alpha[0], beta[0] = BOCPD_MU0, BOCPD_KAPPA0, BOCPD_ALPHA0, BOCPD_BETA0
        mu[r_max], kappa[r_max], alpha[r_max], beta[r_max] = mu_m, kap_m, alp_m, bet_m

        last_sum = float(np.sum(probs))
        last_pb = float(probs[1] + probs[2]) if n_slots > 2 else 0.0
        last_mu = float(np.dot(probs, mu))
        within_var = beta / (np.maximum(alpha - 1.0, eps) * kappa)
        between_var = (mu - last_mu) ** 2
        sigma_post = math.sqrt(max(float(np.dot(probs, within_var + between_var)), 0.0))
        last_snr = last_mu / (sigma_post + eps)

        p_break_out[i] = last_pb
        mu_hat_out[i] = last_mu
        snr_out[i] = last_snr
        prob_sum_out[i] = last_sum

    return (p_break_out, mu_hat_out, snr_out, prob_sum_out)


# ---------------------------------------------------------------------------
# R2-H1: Log-space BOCPD-NIG + Order-3 Permutation Entropy (+ No-BOCPD N1)
# ---------------------------------------------------------------------------


def compute_features_r2_h1(
    panel: pd.DataFrame,
    params: R2H1Params,
    cfg: TournamentConfig,
    *,
    tf_hours: int,
    no_bocpd_ablation: bool = False,
    bocpd_cache: dict[tuple[int, float], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]
    | None = None,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for R2-H1 or R2_H1_ablation_no_bocpd."""
    scale_win = max(12, 168 // tf_hours)
    z_arr, std_valid = causal_standardized_returns(panel, scale_win, cfg.eps)
    closes = panel["close"].to_numpy(dtype=np.float64)
    k_valid = panel["kline_valid"].to_numpy(dtype=bool)
    pe_arr, pe_ready = order3_permutation_entropy(closes, k_valid, params.w_pe)

    if no_bocpd_ablation:
        mu_z, _, var_z, _, _, _ = ewma_welford_bivariate(z_arr, z_arr, std_valid, params.w_pe)
        snr = mu_z / (np.sqrt(np.maximum(var_z, 0.0) / max(params.w_pe, 1)) + cfg.eps)
        p_break = np.zeros(len(panel), dtype=np.float64)
        mu_hat = mu_z
        prob_sum = np.ones(len(panel), dtype=np.float64)
    else:
        cache_key = (id(panel), params.hazard_h)
        if bocpd_cache is not None and cache_key in bocpd_cache:
            p_break, mu_hat, snr, prob_sum = bocpd_cache[cache_key]
        else:
            p_break, mu_hat, snr, prob_sum = bocpd_nig_logspace(
                z_arr, std_valid, params.hazard_h, eps=cfg.eps
            )
            if bocpd_cache is not None:
                bocpd_cache[cache_key] = (p_break, mu_hat, snr, prob_sum)

    ready = std_valid & pe_ready
    return {
        "valid": k_valid,
        "ready": ready,
        "p_break": p_break,
        "mu_hat": mu_hat,
        "snr": snr,
        "pe": pe_arr,
        "prob_sum": prob_sum,
    }


def make_decide_r2_h1(
    params: R2H1Params,
    *,
    no_bocpd_ablation: bool = False,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create R2-H1 or R2_H1_ablation_no_bocpd single-source transition function."""
    pe_max = params.pe_max
    p_break_lim = 0.30

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if not bool(feat["ready"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        pe_t = float(feat["pe"][idx])
        pb_t = float(feat["p_break"][idx])
        mu_t = float(feat["mu_hat"][idx])
        snr_t = float(feat["snr"][idx])
        break_hit = (not no_bocpd_ablation) and (pb_t >= p_break_lim)

        if state.pos != PositionState.FLAT:
            if break_hit or pe_t >= pe_max or (int(state.pos) * mu_t) <= 0.0:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        if pe_t < pe_max and (not break_hit) and abs(snr_t) > 1.0 and mu_t != 0.0:
            target = PositionState(sign_nonzero(mu_t))
            return (target, StrategyState(pos=target))
        return (PositionState.FLAT, state)

    return decide


# ---------------------------------------------------------------------------
# R2-H2: 1D Exponential-Kernel Hawkes Seismic Aftershock (+ Single-Shock N1)
# ---------------------------------------------------------------------------


def compute_features_r2_h2(
    panel: pd.DataFrame,
    params: R2H2Params,
    cfg: TournamentConfig,
    *,
    tf_hours: int,
    single_shock_ablation: bool = False,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for R2-H2 or R2_H2_ablation_single_shock."""
    scale_win = max(12, 168 // tf_hours)
    s_arr, std_valid = causal_standardized_returns(panel, scale_win, cfg.eps)
    k_valid = panel["kline_valid"].to_numpy(dtype=bool)
    n_rows = len(panel)

    if single_shock_ablation:
        return {
            "valid": k_valid,
            "ready": std_valid,
            "s_t": s_arr,
            "lam_tot": np.abs(s_arr),
            "dom": np.sign(s_arr),
            "q_thresh": np.full(n_rows, params.z_quake, dtype=np.float64),
        }

    rho = 2.0 ** (-1.0 / max(params.decay_tau, 1))
    lam_pos = np.zeros(n_rows, dtype=np.float64)
    lam_neg = np.zeros(n_rows, dtype=np.float64)
    lam_tot = np.zeros(n_rows, dtype=np.float64)
    dom = np.zeros(n_rows, dtype=np.float64)

    s_list = s_arr.tolist()
    v_list = std_valid.tolist()
    zq = params.z_quake
    lp = 0.0
    ln = 0.0

    for i in range(n_rows):
        if v_list[i]:
            st = s_list[i]
            lp = rho * lp + (st if st > zq else 0.0)
            ln = rho * ln + (-st if st < -zq else 0.0)
        tot = lp + ln
        lam_pos[i] = lp
        lam_neg[i] = ln
        lam_tot[i] = tot
        dom[i] = (lp - ln) / (tot + cfg.eps)

    active_mask = std_valid & (lam_tot >= zq)
    q_thresh, q_ready = causal_filtered_quantile(
        lam_tot, active_mask, capacity=60, min_samples=20, q=params.q_crit
    )
    return {
        "valid": k_valid,
        "ready": std_valid & q_ready,
        "s_t": s_arr,
        "lam_pos": lam_pos,
        "lam_neg": lam_neg,
        "lam_tot": lam_tot,
        "dom": dom,
        "q_thresh": q_thresh,
    }


def make_decide_r2_h2(
    params: R2H2Params,
    *,
    single_shock_ablation: bool = False,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create R2-H2 (fresh-shock gated, chatter-free) or single-shock N1 transition function."""
    zq = params.z_quake
    tau = params.decay_tau

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if not bool(feat["ready"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        s_t = float(feat["s_t"][idx])

        if single_shock_ablation:
            if state.pos != PositionState.FLAT:
                held_done = state.entry_bar_idx >= 0 and (idx - state.entry_bar_idx) >= tau
                opp_shock = (int(state.pos) * s_t) < -zq
                if held_done or opp_shock:
                    return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
                return (state.pos, state)
            if abs(s_t) > zq:
                target = PositionState(sign_nonzero(s_t))
                return (target, StrategyState(pos=target, entry_bar_idx=idx))
            return (PositionState.FLAT, state)

        lt_t = float(feat["lam_tot"][idx])
        dom_t = float(feat["dom"][idx])
        qt_t = float(feat["q_thresh"][idx])

        if state.pos != PositionState.FLAT:
            if lt_t < (0.5 * state.entry_metric) or (int(state.pos) * dom_t) <= 0.0:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        # Fresh shock required on bar t -> eliminates zero-shock decay re-entry chattering.
        if abs(s_t) > zq and lt_t > max(qt_t, 1.25 * zq) and abs(dom_t) > 0.50:
            target = PositionState(sign_nonzero(dom_t))
            return (target, StrategyState(pos=target, entry_bar_idx=idx, entry_metric=lt_t))
        return (PositionState.FLAT, state)

    return decide


# ---------------------------------------------------------------------------
# R2-H3: Positive-Quantile Landau phi^6 + De-Arbed Crowding (+ ATR N1 / Raw Diag)
# ---------------------------------------------------------------------------


def compute_features_r2_h3(
    panel: pd.DataFrame,
    params: R2H3Params,
    cfg: TournamentConfig,
    *,
    tf_hours: int,
    atr_ablation: bool = False,
    raw_dipole_diag: bool = False,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for R2-H3, R2_H3_ablation_atr, or raw-dipole diag."""
    base_valid = (
        panel["kline_valid"].to_numpy(dtype=bool)
        & panel["metrics_valid"].to_numpy(dtype=bool)
        & panel["prem_valid"].to_numpy(dtype=bool)
        & np.isfinite(panel["last_funding_rate"].to_numpy(dtype=np.float64))
    )
    f_arr = taker_ofi(
        panel["quote_volume"].to_numpy(dtype=np.float64),
        panel["taker_buy_quote_volume"].to_numpy(dtype=np.float64),
        cfg.eps,
    )
    oi = np.where(base_valid, panel["sum_open_interest"].to_numpy(dtype=np.float64), 0.0)
    oiv = np.where(base_valid, panel["sum_open_interest_value"].to_numpy(dtype=np.float64), 0.0)
    q_vol = np.where(base_valid, panel["quote_volume"].to_numpy(dtype=np.float64), 0.0)
    m_c = np.where(
        base_valid,
        ising_magnetization(panel["count_long_short_ratio"].to_numpy(dtype=np.float64)),
        0.0,
    )
    m_w = np.where(
        base_valid,
        ising_magnetization(panel["sum_toptrader_long_short_ratio"].to_numpy(dtype=np.float64)),
        0.0,
    )
    raw_dipole = m_w - m_c

    if raw_dipole_diag:
        dipole = raw_dipole
        eff_valid = base_valid
    else:
        carry_win = max(24, 336 // tf_hours)  # Fixed 14-day physical window.
        dipole, eff_valid = rolling_carry_residual(
            dipole=raw_dipole,
            funding=panel["last_funding_rate"].to_numpy(dtype=np.float64),
            prem_close=panel["prem_close"].to_numpy(dtype=np.float64),
            valid=base_valid,
            win_len=carry_win,
            ridge_lambda=cfg.ridge_lambda,
            eps=cfg.eps,
        )

    w_fast = max(3, params.w_slow // 8)
    oi_slow = ewma_mean_causal(oi, base_valid, params.w_slow)
    h_t = ewma_mean_causal(f_arr, base_valid, w_fast)

    if atr_ablation:
        tr_norm = true_range_norm(panel, cfg.eps)
        d_fast = ewma_mean_causal(tr_norm, base_valid, w_fast)
        d_slow = ewma_mean_causal(tr_norm, base_valid, params.w_slow)
    else:
        c_turn = np.where(base_valid & (oiv > cfg.eps), q_vol / np.maximum(oiv, cfg.eps), 0.0)
        d_fast = ewma_mean_causal(c_turn, base_valid, w_fast)
        d_slow = ewma_mean_causal(c_turn, base_valid, params.w_slow)

    a_t = np.maximum(cfg.a_min, d_fast / (d_slow + cfg.eps))
    log_oi = np.zeros(len(panel), dtype=np.float64)
    oi_ok = eff_valid & (oi > cfg.eps) & (oi_slow > cfg.eps)
    log_oi[oi_ok] = np.maximum(0.0, np.log(oi[oi_ok] / oi_slow[oi_ok]))
    lam_t = log_oi * np.abs(dipole)
    big_lambda = (lam_t * lam_t) / (4.0 * a_t)

    # Positive-only causal quantile buffer prevents zero-collapse during deleveraging regimes.
    pos_mask = eff_valid & (big_lambda > 0.0)
    lam_crit, q_ready = causal_filtered_quantile(
        big_lambda, pos_mask, capacity=120, min_samples=30, q=params.q_crit
    )
    return {
        "valid": eff_valid,
        "ready": eff_valid & q_ready,
        "big_lambda": big_lambda,
        "lam_crit": lam_crit,
        "dipole": dipole,
        "h_t": h_t,
        "oi": oi,
        "oi_slow": oi_slow,
    }


def make_decide_r2_h3(
    params: R2H3Params,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create R2-H3 single-source transition function."""
    h_c = params.h_c

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if not bool(feat["ready"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        h_t = float(feat["h_t"][idx])
        oi_t = float(feat["oi"][idx])
        oi_s = float(feat["oi_slow"][idx])

        if state.pos != PositionState.FLAT:
            if (int(state.pos) * h_t) <= 0.0 or oi_t <= oi_s:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        bl_t = float(feat["big_lambda"][idx])
        lc_t = float(feat["lam_crit"][idx])
        dip_t = float(feat["dipole"][idx])
        if bl_t > lc_t and dip_t != 0.0:
            direction = sign_nonzero(dip_t)
            if (direction * h_t) > h_c:
                target = PositionState(direction)
                return (target, StrategyState(pos=target))
        return (PositionState.FLAT, state)

    return decide
