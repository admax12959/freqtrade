import itertools
import math
import statistics

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.prob_model import (
    DEFAULT_TIERS,
    AdverseExitModel,
    AllocationCandidate,
    BetaPosterior,
    BudgetConfig,
    allocate,
    build_ladder,
    empirical_quantile,
    expected_value,
    robust_sigma,
    trailing_stop_pnl,
    validate_tiers,
)


finite = st.floats(-1.0, 1.0)
z_samples = st.lists(st.floats(0.0, 50.0), min_size=30, max_size=200)
alpha = st.floats(0.001, 0.999)


# ---- sigma, quantiles, ladder ------------------------------------------------

@given(st.lists(finite, min_size=1, max_size=100), st.floats(0.1, 100.0))
def test_robust_sigma_floor_and_scale_equivariance(rs, c):
    s = robust_sigma(rs)
    assert s >= 1e-4
    raw = robust_sigma(rs, floor=1e-300)
    assume(raw > 1e-200)
    assert math.isclose(robust_sigma([c * r for r in rs], floor=1e-300), c * raw, rel_tol=1e-9, abs_tol=1e-300)


def test_robust_sigma_ignores_a_single_crash_print():
    calm = [0.01 * ((-1) ** k) * (1 + k % 3) for k in range(99)]
    assert math.isclose(robust_sigma(calm + [-0.9]), robust_sigma(calm + [0.01]), rel_tol=0.1)


@given(z_samples, alpha, alpha)
def test_quantile_monotone_and_bounded(z, a1, a2):
    lo, hi = sorted((a1, a2))
    q1, q2 = empirical_quantile(z, lo), empirical_quantile(z, hi)
    assert min(z) <= q1 <= q2 <= max(z)


@given(st.lists(st.floats(0.0, 50.0), min_size=30, max_size=120), st.integers(1, 99))
def test_quantile_matches_stdlib_type7(z, k):
    expected = statistics.quantiles(z, n=100, method="inclusive")[k - 1]
    assert math.isclose(empirical_quantile(z, k / 100), expected, rel_tol=1e-9, abs_tol=1e-9)


def test_quantile_requires_min_samples():
    with pytest.raises(ValueError):
        empirical_quantile([1.0] * 29, 0.5)
    with pytest.raises(ValueError):
        empirical_quantile([1.0] * 30 + [math.nan], 0.5)


@given(z_samples, st.floats(1e-4, 0.2), st.floats(1.0, 1e5))
def test_ladder_is_monotone_and_bounded(z, sigma, ref):
    rungs = build_ladder(ref, sigma, z)
    for r in rungs:
        assert 0.01 <= r.depth <= 0.60 and 0.0 < r.limit_price < ref
    for a, b in itertools.pairwise(rungs):
        assert a.depth <= b.depth and a.limit_price >= b.limit_price


def test_ladder_rejects_non_increasing_alphas():
    with pytest.raises(ValueError):
        build_ladder(1.0, 0.01, [1.0] * 30, alphas=(0.99, 0.95))


# ---- Beta posterior and EV gate ------------------------------------------------

counts = st.floats(0.01, 1e12)


@given(counts, counts)
def test_beta_moments_bounded(a, b):
    post = BetaPosterior(a, b)
    assert 0.0 < post.mean < 1.0
    assert 0.0 <= post.lcb() <= post.mean
    assert math.isfinite(post.std)


@given(st.floats(0.01, 1e6), st.floats(0.01, 1e6))
def test_beta_update_monotonicity(a, b):
    post = BetaPosterior(a, b)
    win, loss = post.update(True), post.update(False)
    assert win.mean > post.mean > loss.mean
    assert win.lcb() >= post.lcb() >= loss.lcb()


def test_cold_start_is_fail_closed():
    assert BetaPosterior().lcb() == 0.0
    assert math.isclose(BetaPosterior().mean, 1.0 / 3.0)


ev_inputs = st.tuples(st.floats(1e-4, 0.5), st.floats(1e-4, 0.5), st.floats(0.0, 0.05))


@given(st.floats(0.01, 1e6), st.floats(0.01, 1e6), ev_inputs)
def test_ev_lcb_never_exceeds_ev_hat(a, b, ev):
    post = BetaPosterior(a, b)
    assert expected_value(post.lcb(), *ev) <= expected_value(post.mean, *ev) + 1e-15


def _cand(sym="X", tier=0, p=0.8, mu=0.04, loss=0.03, c=0.006, tail=None, ev_min=0.0):
    return AllocationCandidate(sym, tier, p, mu, loss, c, tail if tail is not None else max(0.15, loss) + c, ev_min)


@given(st.floats(0.0, 1.0, exclude_max=True), ev_inputs)
def test_gate_and_kelly(p, ev):
    mu, loss, c = ev
    cand = _cand(p=p, mu=mu, loss=loss, c=c)
    assert cand.is_eligible == (cand.ev_lcb > 0.0)
    f = cand.kelly_fraction()
    if not cand.is_eligible or mu <= c:
        assert f == 0.0
        return
    b, loss_net = mu - c, loss + c
    assert 0.0 < f < 1.0 / loss_net

    def growth(x):
        return p * math.log1p(x * b) + (1 - p) * math.log1p(-x * loss_net)

    for x in (0.9 * f, 1.1 * f):
        if x * loss_net < 1.0:
            assert growth(f) >= growth(x) - 1e-12


@given(st.floats(0.0, 1.0, exclude_max=True), ev_inputs, st.floats(-0.5, 0.05))
def test_kelly_is_never_negative_and_negative_ev_min_is_rejected(p, ev, ev_min):
    # Regression: a negative ev_min admitted negative-EV rungs whose negative Kelly size
    # offset the budget sums and let positive rungs breach both global caps.
    mu, loss, c = ev
    if ev_min < 0.0:
        with pytest.raises(ValueError):
            _cand(p=p, mu=mu, loss=loss, c=c, ev_min=ev_min)
        return
    cand = _cand(p=p, mu=mu, loss=loss, c=c, ev_min=ev_min)
    assert cand.kelly_fraction() >= 0.0
    assert (cand.kelly_fraction() > 0.0) <= (cand.ev_lcb > 0.0)


def test_tail_loss_must_cover_expected_loss():
    with pytest.raises(ValueError):
        _cand(loss=0.05, c=0.01, tail=0.05)


# ---- comonotone crash budget -------------------------------------------------------

candidate = st.builds(
    _cand,
    sym=st.sampled_from("ABCDEFGH"),
    tier=st.integers(0, 2),
    p=st.floats(0.0, 1.0),
    mu=st.floats(1e-4, 0.3),
    loss=st.floats(1e-4, 0.3),
    c=st.floats(0.0, 0.02),
    tail=st.just(None),
    ev_min=st.floats(0.0, 0.05),
)
cfgs = st.builds(
    BudgetConfig,
    gamma_kelly=st.floats(0.01, 1.0),
    w_symbol_max=st.floats(0.01, 1.0),
    e_max_frac=st.floats(0.01, 5.0),
    l_max_port=st.floats(0.01, 1.0),
    min_notional=st.floats(0.0, 10.0),
)


def _unique(cands):
    seen, out = set(), []
    for c in cands:
        if (c.symbol, c.tier) not in seen:
            seen.add((c.symbol, c.tier))
            out.append(c)
    return out


@given(st.lists(candidate, max_size=24), st.floats(1.0, 1e9), cfgs, st.floats(0.0, 2.0), st.floats(0.0, 2.0))
def test_budget_conservation(cands, equity, cfg, used_n, used_l):
    cands = _unique(cands)
    used_notional, used_tail = used_n * equity, used_l * equity * cfg.l_max_port
    alloc = allocate(cands, equity, cfg, used_notional, used_tail)
    vals = [alloc[(c.symbol, c.tier)] for c in cands]
    assert all(v >= 0.0 for v in vals)
    assert math.fsum(vals) <= max(0.0, cfg.e_max_frac * equity - used_notional)
    # All positions realise their worst case at once (comonotone crash): still inside the budget.
    assert math.fsum(v * c.tail_loss for v, c in zip(vals, cands, strict=False)) <= max(0.0, cfg.l_max_port * equity - used_tail)
    for sym in {c.symbol for c in cands}:
        assert math.fsum(alloc[(c.symbol, c.tier)] for c in cands if c.symbol == sym) <= cfg.w_symbol_max * equity
    for c, v in zip(cands, vals, strict=False):
        if not c.is_eligible:
            assert v == 0.0
        assert v <= cfg.gamma_kelly * c.kelly_fraction() * equity * (1 + 1e-12)


@given(st.lists(candidate, min_size=1, max_size=24), st.floats(0.01, 1.0))
def test_binding_budget_scales_every_position_by_the_same_factor(cands, l_max):
    cands = list({c.symbol: c for c in cands}.values())
    cfg = BudgetConfig(w_symbol_max=1.0, e_max_frac=100.0, l_max_port=l_max)
    alloc = allocate(cands, 1.0, cfg)
    raw = {(c.symbol, c.tier): min(cfg.gamma_kelly * c.kelly_fraction(), cfg.w_symbol_max) for c in cands}
    ratios = [alloc[k] / r for k, r in raw.items() if r > 1e-12]
    assume(ratios)
    assert all(math.isclose(r, ratios[0], rel_tol=1e-9) for r in ratios)


@given(st.integers(1, 200))
def test_more_correlated_coins_never_inflate_crash_loss(n_coins):
    cfg = BudgetConfig()
    cands = [_cand(sym=f"C{i}", tier=t) for i in range(n_coins) for t in range(3)]
    alloc = allocate(cands, 100_000.0, cfg)
    crash = math.fsum(alloc[(c.symbol, c.tier)] * c.tail_loss for c in cands)
    assert crash <= cfg.l_max_port * 100_000.0
    assert math.fsum(alloc.values()) <= cfg.e_max_frac * 100_000.0


def test_duplicate_candidates_rejected():
    with pytest.raises(ValueError):
        allocate([_cand(), _cand()], 1.0)


# ---- exits -----------------------------------------------------------------------

models = st.builds(
    AdverseExitModel,
    p_0=st.floats(0.01, 0.99),
    tau_half=st.floats(1.0, 1e4),
    lambda_adv=st.just(0.0),
    p_adverse_stop=st.floats(0.05, 0.99),
)
times = st.floats(0.0, 1e5)


@given(models, times, times)
def test_adverse_probability_monotone(model, t1, t2):
    lo, hi = sorted((t1, t2))
    assert math.isclose(model.p_rebound(0.0), model.p_0, rel_tol=1e-12)
    assert 0.0 <= model.p_adverse(lo) <= model.p_adverse(hi) <= 1.0
    assert model.target_min <= model.target_ratio(hi) <= model.target_ratio(lo) <= model.target_init + 1e-12
    if model.time_stop(lo):
        assert model.time_stop(hi)


@given(st.floats(1e-300, 1.0 - 1e-12), st.floats(1.0, 1e4))
def test_rebound_probability_has_no_cancellation_at_entry(p0, tau):
    # Regression: p_rebound = 1 - p_adverse collapsed to 0 for tiny p_0 at t = 0.
    m = AdverseExitModel(p_0=p0, tau_half=tau)
    assert math.isclose(m.p_rebound(0.0), p0, rel_tol=1e-9)
    assert math.isclose(m.target_ratio(0.0), m.target_init, rel_tol=1e-9)
    assert math.isclose(m.p_adverse(0.0) + m.p_rebound(0.0), 1.0, rel_tol=1e-12)


def test_adverse_probability_no_overflow():
    m = AdverseExitModel(p_0=0.999999)
    assert m.p_adverse(1e9) == 1.0 and m.time_stop(1e9)


def test_exit_model_rejects_inverted_hazards():
    with pytest.raises(ValueError):
        AdverseExitModel(p_0=0.5, tau_half=300.0, lambda_adv=1.0)


@given(st.floats(0.0, 1.0), st.floats(0.0, 1.0))
def test_trailing_ratchet(u1, u2):
    lo, hi = sorted((u1, u2))
    s_lo, s_hi = trailing_stop_pnl(lo), trailing_stop_pnl(hi)
    if lo < DEFAULT_TIERS[0][0]:
        assert s_lo is None
    if s_lo is not None:
        assert s_hi is not None and 0.0 < s_lo <= s_hi < hi


def test_buou_style_lock_regression_rejected():
    with pytest.raises(ValueError):
        validate_tiers(((0.003, 0.66), (0.01, 0.80), (0.03, 0.75)))


def test_trailing_stop_does_not_step_back_across_tiers():
    assert trailing_stop_pnl(0.019) is None
    assert math.isclose(trailing_stop_pnl(0.049), 0.049 * 0.50)
    assert math.isclose(trailing_stop_pnl(0.05), 0.05 * 0.70)
    assert math.isclose(trailing_stop_pnl(0.12), 0.12 * 0.85)
    assert trailing_stop_pnl(0.0499) < trailing_stop_pnl(0.05)
