"""Centered Welford causal primitives and ultra-minimal phase-transition hypotheses."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import numpy as np
import pandas as pd

from research.phase_transition.config import (
    B1Params,
    B2Params,
    H1Params,
    H2Params,
    H4Params,
    TournamentConfig,
)
from research.phase_transition.simulator import PositionState, StrategyState


LN2 = math.log(2.0)


def sign_nonzero(val: float) -> int:
    """Return +1, -1, or 0 without numpy scalar overhead."""
    if val > 0.0:
        return 1
    if val < 0.0:
        return -1
    return 0


def taker_ofi(quote_vol: np.ndarray, taker_buy_quote_vol: np.ndarray, eps: float) -> np.ndarray:
    """Normalized taker order-flow imbalance f_t in [-1, 1], 0 when quote_vol <= eps."""
    q = quote_vol.astype(np.float64, copy=False)
    qb = taker_buy_quote_vol.astype(np.float64, copy=False)
    out = np.zeros_like(q, dtype=np.float64)
    mask = np.isfinite(q) & np.isfinite(qb) & (q > eps)
    out[mask] = np.clip((2.0 * qb[mask] - q[mask]) / q[mask], -1.0, 1.0)
    return out


def ising_magnetization(lsr: np.ndarray) -> np.ndarray:
    """Exact Ising spin magnetization m = (LSR - 1) / (LSR + 1) in (-1, 1)."""
    arr = lsr.astype(np.float64, copy=False)
    out = np.zeros_like(arr, dtype=np.float64)
    mask = np.isfinite(arr) & (arr > 0.0)
    out[mask] = (arr[mask] - 1.0) / (arr[mask] + 1.0)
    return out


def ewma_mean_causal(values: np.ndarray, valid: np.ndarray, window: int) -> np.ndarray:
    """Normalized causal exponential moving mean; freezes cleanly on invalid bars."""
    n_rows = len(values)
    alpha = 2.0 / (window + 1.0)
    decay = 1.0 - alpha
    out = np.zeros(n_rows, dtype=np.float64)
    vals = values.tolist()
    valids = valid.tolist()
    s_w = 0.0
    mu = 0.0
    for i in range(n_rows):
        if valids[i]:
            x = vals[i]
            if math.isfinite(x):
                s_w = decay * s_w + 1.0
                mu = mu + (x - mu) / s_w
        out[i] = mu
    return out


def ewma_welford_bivariate(
    u_arr: np.ndarray,
    v_arr: np.ndarray,
    valid: np.ndarray,
    window: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Centered weighted Welford/Pebay EWMA moments (zero catastrophic cancellation).

    Returns (mu_u, mu_v, var_u, var_v, cov_uv, valid_count).
    """
    n_rows = len(u_arr)
    alpha = 2.0 / (window + 1.0)
    decay = 1.0 - alpha

    mu_u_out = np.zeros(n_rows, dtype=np.float64)
    mu_v_out = np.zeros(n_rows, dtype=np.float64)
    var_u_out = np.zeros(n_rows, dtype=np.float64)
    var_v_out = np.zeros(n_rows, dtype=np.float64)
    cov_out = np.zeros(n_rows, dtype=np.float64)
    cnt_out = np.zeros(n_rows, dtype=np.int64)

    u_list = u_arr.tolist()
    v_list = v_arr.tolist()
    valids = valid.tolist()

    s_w = 0.0
    mu_u = 0.0
    mu_v = 0.0
    m_uu = 0.0
    m_vv = 0.0
    m_uv = 0.0
    cnt = 0

    for i in range(n_rows):
        if valids[i]:
            u_val = u_list[i]
            v_val = v_list[i]
            if math.isfinite(u_val) and math.isfinite(v_val):
                cnt += 1
                s_w = decay * s_w + 1.0
                inv_s = 1.0 / s_w
                du_old = u_val - mu_u
                dv_old = v_val - mu_v
                mu_u = mu_u + du_old * inv_s
                mu_v = mu_v + dv_old * inv_s
                du_new = u_val - mu_u
                dv_new = v_val - mu_v
                m_uu = decay * m_uu + du_old * du_new
                m_vv = decay * m_vv + dv_old * dv_new
                m_uv = decay * m_uv + du_old * dv_new
        mu_u_out[i] = mu_u
        mu_v_out[i] = mu_v
        if s_w > 0.0:
            var_u_out[i] = max(0.0, m_uu / s_w)
            var_v_out[i] = max(0.0, m_vv / s_w)
            cov_out[i] = m_uv / s_w
        cnt_out[i] = cnt

    return (mu_u_out, mu_v_out, var_u_out, var_v_out, cov_out, cnt_out)


def _true_range_norm(panel: pd.DataFrame, eps: float) -> np.ndarray:
    """Normalized true range TR_t / C_prev using last valid close (open[0] on first bar)."""
    highs = panel["high"].to_numpy(dtype=np.float64).tolist()
    lows = panel["low"].to_numpy(dtype=np.float64).tolist()
    opens = panel["open"].to_numpy(dtype=np.float64).tolist()
    closes = panel["close"].to_numpy(dtype=np.float64).tolist()
    valids = panel["kline_valid"].to_numpy(dtype=bool).tolist()
    n_rows = len(highs)
    out = np.zeros(n_rows, dtype=np.float64)
    c_prev = 0.0
    has_prev = False
    for i in range(n_rows):
        if valids[i]:
            ref = c_prev if has_prev else opens[i]
            tr = max(highs[i] - lows[i], abs(highs[i] - ref), abs(lows[i] - ref))
            out[i] = tr / max(ref, eps)
            c_prev = closes[i]
            has_prev = True
    return out


# ---------------------------------------------------------------------------
# H2: Fluctuation-Dissipation Violation & Negative Susceptibility (+ Pearson)
# ---------------------------------------------------------------------------


def compute_features_h2(
    panel: pd.DataFrame,
    params: H2Params,
    cfg: TournamentConfig,
    *,
    pearson_ablation: bool = False,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for H2 or H2_ablation_pearson."""
    k_valid = panel["kline_valid"].to_numpy(dtype=bool)
    p_valid = panel["prem_valid"].to_numpy(dtype=bool)
    valid = k_valid & p_valid

    f_arr = taker_ofi(
        panel["quote_volume"].to_numpy(dtype=np.float64),
        panel["taker_buy_quote_volume"].to_numpy(dtype=np.float64),
        cfg.eps,
    )
    prem_o = panel["prem_open"].to_numpy(dtype=np.float64)
    prem_h = panel["prem_high"].to_numpy(dtype=np.float64)
    prem_l = panel["prem_low"].to_numpy(dtype=np.float64)
    prem_c = panel["prem_close"].to_numpy(dtype=np.float64)
    db = np.where(valid, prem_c - prem_o, 0.0)
    rng_sq = np.where(valid, (prem_h - prem_l) ** 2, 0.0)

    open_arr = panel["open"].to_numpy(dtype=np.float64)
    close_arr = panel["close"].to_numpy(dtype=np.float64)
    ret = np.zeros(len(panel), dtype=np.float64)
    ret[valid] = np.log(close_arr[valid] / open_arr[valid])

    _, mu_f, var_db, var_f, cov_bf, valid_cnt = ewma_welford_bivariate(
        db, f_arr, valid, params.window
    )
    t_b = ewma_mean_causal(rng_sq, valid, params.window)
    r_ewma = ewma_mean_causal(ret, valid, params.window)

    denom_b = var_db if pearson_ablation else t_b
    x_val = np.zeros(len(panel), dtype=np.float64)
    good = (var_f > cfg.eps) & (denom_b > cfg.eps)
    x_val[good] = cov_bf[good] / np.sqrt(var_f[good] * denom_b[good])

    return {
        "valid": valid,
        "valid_count": valid_cnt,
        "x_fdt": x_val,
        "r_ewma": r_ewma,
        "mu_f": mu_f,
    }


def make_decide_h2(
    params: H2Params,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create H2 single-source strategy transition function."""
    warmup = 2 * params.window
    exit_band = 0.25 * min(params.theta_high, params.theta_neg)
    th_hi = params.theta_high
    th_neg = params.theta_neg

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if int(feat["valid_count"][idx]) < warmup:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        x_t = float(feat["x_fdt"][idx])
        if state.pos != PositionState.FLAT:
            if abs(x_t) < exit_band or (state.entry_zone * x_t) <= 0.0:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        r_t = float(feat["r_ewma"][idx])
        mf_t = float(feat["mu_f"][idx])
        if x_t < -th_neg and r_t != 0.0 and mf_t != 0.0:
            target = PositionState(sign_nonzero(r_t))
            return (target, StrategyState(pos=target, entry_zone=-1))
        if x_t > th_hi and mf_t != 0.0:
            target = PositionState(sign_nonzero(mf_t))
            return (target, StrategyState(pos=target, entry_zone=1))
        return (PositionState.FLAT, state)

    return decide


# ---------------------------------------------------------------------------
# H1: Landau phi^6 Subcritical First-Order Phase Transition (+ ATR ablation)
# ---------------------------------------------------------------------------


def compute_features_h1(
    panel: pd.DataFrame,
    params: H1Params,
    cfg: TournamentConfig,
    *,
    atr_ablation: bool = False,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for H1 or H1_ablation_atr."""
    valid = panel["kline_valid"].to_numpy(dtype=bool) & panel["metrics_valid"].to_numpy(dtype=bool)
    f_arr = taker_ofi(
        panel["quote_volume"].to_numpy(dtype=np.float64),
        panel["taker_buy_quote_volume"].to_numpy(dtype=np.float64),
        cfg.eps,
    )
    oi = np.where(valid, panel["sum_open_interest"].to_numpy(dtype=np.float64), 0.0)
    oiv = np.where(valid, panel["sum_open_interest_value"].to_numpy(dtype=np.float64), 0.0)
    q_vol = np.where(valid, panel["quote_volume"].to_numpy(dtype=np.float64), 0.0)
    m_c = np.where(
        valid,
        ising_magnetization(panel["count_long_short_ratio"].to_numpy(dtype=np.float64)),
        0.0,
    )

    oi_slow = ewma_mean_causal(oi, valid, params.w_slow)
    h_t = ewma_mean_causal(f_arr, valid, params.w_fast)

    if atr_ablation:
        tr_norm = _true_range_norm(panel, cfg.eps)
        d_fast = ewma_mean_causal(tr_norm, valid, params.w_fast)
        d_slow = ewma_mean_causal(tr_norm, valid, params.w_slow)
    else:
        c_turn = np.where(valid & (oiv > cfg.eps), q_vol / np.maximum(oiv, cfg.eps), 0.0)
        d_fast = ewma_mean_causal(c_turn, valid, params.w_fast)
        d_slow = ewma_mean_causal(c_turn, valid, params.w_slow)

    a_t = np.maximum(cfg.a_min, d_fast / (d_slow + cfg.eps))
    log_oi = np.zeros(len(panel), dtype=np.float64)
    oi_ok = valid & (oi > cfg.eps) & (oi_slow > cfg.eps)
    log_oi[oi_ok] = np.maximum(0.0, np.log(oi[oi_ok] / oi_slow[oi_ok]))
    lam_t = log_oi * np.abs(m_c)
    big_lambda = (lam_t * lam_t) / (4.0 * a_t)
    valid_cnt = np.cumsum(valid, dtype=np.int64)

    return {
        "valid": valid,
        "valid_count": valid_cnt,
        "big_lambda": big_lambda,
        "h_t": h_t,
        "m_c": m_c,
        "oi": oi,
        "oi_slow": oi_slow,
    }


def make_decide_h1(
    params: H1Params,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create H1 single-source strategy transition function."""
    warmup = params.w_slow
    lam_c = params.lambda_c
    h_c = params.h_c

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if int(feat["valid_count"][idx]) < warmup:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        h_t = float(feat["h_t"][idx])
        oi_t = float(feat["oi"][idx])
        oi_s = float(feat["oi_slow"][idx])

        if state.pos != PositionState.FLAT:
            if (int(state.pos) * h_t) <= 0.0 or oi_t <= oi_s:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        mc_t = float(feat["m_c"][idx])
        bl_t = float(feat["big_lambda"][idx])
        if mc_t != 0.0 and bl_t > lam_c:
            direction = -sign_nonzero(mc_t)
            if (direction * h_t) > h_c:
                target = PositionState(direction)
                return (target, StrategyState(pos=target))
        return (PositionState.FLAT, state)

    return decide


# ---------------------------------------------------------------------------
# H4: Two-Sublattice Ising Frustration & Trade-Size Percolation (+ Confounder)
# ---------------------------------------------------------------------------


def _rolling_carry_residual(
    dipole: np.ndarray,
    funding: np.ndarray,
    prem_close: np.ndarray,
    valid: np.ndarray,
    win_len: int,
    ridge_lambda: float,
    eps: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Strictly causal 4W rolling 3x3 Ridge residual of (m_W - m_C) on [1, funding, prem].

    Fits on strictly preceding win_len valid observations [k - win_len .. k - 1],
    computes 1-step-ahead residual at k, and rescales by historical std_y / rmse.
    """
    n_rows = len(dipole)
    out = np.zeros(n_rows, dtype=np.float64)
    out_valid = np.zeros(n_rows, dtype=bool)

    y_list = dipole.tolist()
    f_list = funding.tolist()
    p_list = prem_close.tolist()
    v_list = valid.tolist()

    ring_x = np.zeros((win_len, 3), dtype=np.float64)
    ring_y = np.zeros(win_len, dtype=np.float64)
    xtx = np.zeros((3, 3), dtype=np.float64)
    xty = np.zeros(3, dtype=np.float64)
    reg = ridge_lambda * np.eye(3, dtype=np.float64)
    y_sum = 0.0
    y_sq_sum = 0.0
    count = 0
    ptr = 0

    for i in range(n_rows):
        if not v_list[i]:
            continue
        yi = y_list[i]
        fi = f_list[i]
        pi = p_list[i]
        if not (math.isfinite(yi) and math.isfinite(fi) and math.isfinite(pi)):
            continue

        if count >= win_len:
            beta = np.linalg.solve(xtx + reg, xty)
            pred = float(beta[0] + beta[1] * fi + beta[2] * pi)
            resid = yi - pred
            mean_y = y_sum / win_len
            var_y = max(0.0, (y_sq_sum / win_len) - mean_y * mean_y)
            # In-window MSE from sufficient statistics: (y'y - 2 beta'X'y + beta'X'X beta) / W.
            sse = y_sq_sum - 2.0 * float(beta @ xty) + float(beta @ xtx @ beta)
            rmse = math.sqrt(max(sse / win_len, eps))
            std_y = math.sqrt(max(var_y, eps))
            scale = min(5.0, max(1.0, std_y / rmse))
            out[i] = resid * scale
            out_valid[i] = True

            # Evict oldest sample from ring buffer.
            old_x = ring_x[ptr]
            old_y = float(ring_y[ptr])
            xtx -= np.outer(old_x, old_x)
            xty -= old_x * old_y
            y_sum -= old_y
            y_sq_sum -= old_y * old_y

        new_x = np.array([1.0, fi, pi], dtype=np.float64)
        ring_x[ptr] = new_x
        ring_y[ptr] = yi
        xtx += np.outer(new_x, new_x)
        xty += new_x * yi
        y_sum += yi
        y_sq_sum += yi * yi
        count += 1
        ptr = (ptr + 1) % win_len

        # Periodic exact recomputation to prevent sliding float drift.
        if count >= win_len and (count % 512) == 0:
            xtx = ring_x.T @ ring_x
            xty = ring_x.T @ ring_y
            y_sum = float(np.sum(ring_y))
            y_sq_sum = float(np.sum(ring_y * ring_y))

    return (out, out_valid)


def compute_features_h4(
    panel: pd.DataFrame,
    params: H4Params,
    cfg: TournamentConfig,
    *,
    carry_residual: bool = False,
) -> dict[str, np.ndarray]:
    """Compute strictly causal features for H4, H4_ablation_no_perc, or H4_carry_residual."""
    base_valid = panel["kline_valid"].to_numpy(dtype=bool) & panel["metrics_valid"].to_numpy(
        dtype=bool
    )
    f_arr = taker_ofi(
        panel["quote_volume"].to_numpy(dtype=np.float64),
        panel["taker_buy_quote_volume"].to_numpy(dtype=np.float64),
        cfg.eps,
    )
    oi = np.where(base_valid, panel["sum_open_interest"].to_numpy(dtype=np.float64), 0.0)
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
    dipole = m_w - m_c

    if carry_residual:
        funding = panel["last_funding_rate"].to_numpy(dtype=np.float64)
        prem_c = panel["prem_close"].to_numpy(dtype=np.float64)
        reg_valid = (
            base_valid
            & panel["prem_valid"].to_numpy(dtype=bool)
            & np.isfinite(funding)
            & np.isfinite(prem_c)
        )
        dipole, res_valid = _rolling_carry_residual(
            dipole=dipole,
            funding=funding,
            prem_close=prem_c,
            valid=reg_valid,
            win_len=4 * params.window,
            ridge_lambda=cfg.ridge_lambda,
            eps=cfg.eps,
        )
        valid = res_valid
    else:
        valid = base_valid

    p_prob = np.clip((1.0 + m_c) * 0.5, cfg.eps, 1.0 - cfg.eps)
    b_frag = np.clip(
        1.0 + (p_prob * np.log(p_prob) + (1.0 - p_prob) * np.log(1.0 - p_prob)) / LN2,
        0.0,
        1.0,
    )
    oi_ewma = ewma_mean_causal(oi, base_valid, params.window)
    log_oi = np.zeros(len(panel), dtype=np.float64)
    oi_ok = valid & (oi > cfg.eps) & (oi_ewma > cfg.eps)
    log_oi[oi_ok] = np.maximum(0.0, np.log(oi[oi_ok] / oi_ewma[oi_ok]))
    phi_t = dipole * b_frag * log_oi

    q_vol = np.where(base_valid, panel["quote_volume"].to_numpy(dtype=np.float64), 0.0)
    cnt_trades = np.maximum(panel["count"].to_numpy(dtype=np.float64), 1.0)
    q_bar = np.where(base_valid, q_vol / cnt_trades, 0.0)
    q_bar_ewma = ewma_mean_causal(q_bar, base_valid, params.window)
    rho_perc = np.where(base_valid, q_bar / (q_bar_ewma + cfg.eps), 0.0)
    valid_cnt = np.cumsum(valid, dtype=np.int64)

    return {
        "valid": valid,
        "valid_count": valid_cnt,
        "phi_t": phi_t,
        "b_frag": b_frag,
        "rho_perc": rho_perc,
        "f_arr": f_arr,
        "oi": oi,
        "oi_ewma": oi_ewma,
    }


def make_decide_h4(
    params: H4Params,
    *,
    use_percolation: bool = True,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """Create H4 or H4_ablation_no_perc single-source strategy transition function."""
    warmup = 2 * params.window
    phi_c = params.phi_c
    gamma = params.gamma

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        if int(feat["valid_count"][idx]) < warmup:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))

        oi_t = float(feat["oi"][idx])
        oi_e = float(feat["oi_ewma"][idx])
        b_t = float(feat["b_frag"][idx])

        if state.pos != PositionState.FLAT:
            if oi_t < oi_e or b_t < (0.5 * state.entry_fragility):
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)

        phi_t = float(feat["phi_t"][idx])
        f_t = float(feat["f_arr"][idx])
        perc_ok = (not use_percolation) or (float(feat["rho_perc"][idx]) > gamma)
        if abs(phi_t) > phi_c and perc_ok:
            direction = sign_nonzero(phi_t)
            if (direction * f_t) > 0.0:
                target = PositionState(direction)
                return (target, StrategyState(pos=target, entry_fragility=b_t))
        return (PositionState.FLAT, state)

    return decide


# ---------------------------------------------------------------------------
# Baselines: B0 (Buy & Hold), B1 (Price Momentum), B2 (Taker OFI Momentum)
# ---------------------------------------------------------------------------


def compute_features_b0(panel: pd.DataFrame) -> dict[str, np.ndarray]:
    """B0 Buy & Hold features."""
    return {"valid": panel["kline_valid"].to_numpy(dtype=bool)}


def make_decide_b0() -> Callable[
    [StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]
]:
    """Always LONG once kline is valid."""

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]):
            return (state.pos, state)
        return (PositionState.LONG, StrategyState(pos=PositionState.LONG))

    return decide


def compute_features_b1(
    panel: pd.DataFrame,
    params: B1Params,
    cfg: TournamentConfig,
) -> dict[str, np.ndarray]:
    """B1 minimal causal price momentum baseline."""
    valid = panel["kline_valid"].to_numpy(dtype=bool)
    open_arr = panel["open"].to_numpy(dtype=np.float64)
    close_arr = panel["close"].to_numpy(dtype=np.float64)
    ret = np.zeros(len(panel), dtype=np.float64)
    ret[valid] = np.log(close_arr[valid] / open_arr[valid])
    mu_r, _, var_r, _, _, valid_cnt = ewma_welford_bivariate(ret, ret, valid, params.window)
    z_r = mu_r / (np.sqrt(var_r) + cfg.eps)
    return {"valid": valid, "valid_count": valid_cnt, "z_r": z_r, "mu_r": mu_r}


def make_decide_b1(
    params: B1Params,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """B1 entry on |z_r| > z_c, exit on zero-cross."""
    warmup = 2 * params.window
    z_c = params.z_c

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]) or int(feat["valid_count"][idx]) < warmup:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        z_t = float(feat["z_r"][idx])
        if state.pos != PositionState.FLAT:
            if (int(state.pos) * z_t) <= 0.0:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            return (state.pos, state)
        if abs(z_t) > z_c:
            target = PositionState(sign_nonzero(z_t))
            return (target, StrategyState(pos=target))
        return (PositionState.FLAT, state)

    return decide


def compute_features_b2(
    panel: pd.DataFrame,
    params: B2Params,
    cfg: TournamentConfig,
) -> dict[str, np.ndarray]:
    """B2 pure taker OFI momentum baseline."""
    valid = panel["kline_valid"].to_numpy(dtype=bool)
    f_arr = taker_ofi(
        panel["quote_volume"].to_numpy(dtype=np.float64),
        panel["taker_buy_quote_volume"].to_numpy(dtype=np.float64),
        cfg.eps,
    )
    h_t = ewma_mean_causal(f_arr, valid, params.window)
    valid_cnt = np.cumsum(valid, dtype=np.int64)
    return {"valid": valid, "valid_count": valid_cnt, "h_t": h_t}


def make_decide_b2(
    params: B2Params,
) -> Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]:
    """B2 entry on |h_t| > h_c (flip allowed on opposite threshold), exit on zero-cross."""
    warmup = params.window
    h_c = params.h_c

    def decide(
        state: StrategyState,
        feat: dict[str, Any],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        if not bool(feat["valid"][idx]) or int(feat["valid_count"][idx]) < warmup:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        h_t = float(feat["h_t"][idx])
        if h_t > h_c:
            return (PositionState.LONG, StrategyState(pos=PositionState.LONG))
        if h_t < -h_c:
            return (PositionState.SHORT, StrategyState(pos=PositionState.SHORT))
        if state.pos != PositionState.FLAT and (int(state.pos) * h_t) <= 0.0:
            return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
        return (state.pos, state)

    return decide


# Public aliases for Round 2 reuse without code duplication.
true_range_norm = _true_range_norm
rolling_carry_residual = _rolling_carry_residual
