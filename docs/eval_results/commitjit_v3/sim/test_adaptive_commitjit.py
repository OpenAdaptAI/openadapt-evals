"""Tests for adaptive_commitjit: closed forms, oracle optimality, safety, regret,
LIMBO limits, ACI bound, and shift recovery."""

import math
from types import SimpleNamespace

import numpy as np
import pytest

from adaptive_commitjit import (
    ACCEPT, ESCALATE, RETRY, AdaptiveCommitJIT, AlwaysRetryPolicy,
    ClairvoyantOraclePolicy, Costs, Decision, Delay, Regime,
    StaticCommitJITPolicy, adaptive_discounted, bimodal_delay, build_policies,
    clopper_pearson, cost_table, exponential_delay, expected_decision_cost,
    hoeffding_radius, lognormal_delay, make_grid, oracle_plan, posterior_risk,
    run_episode, simulate,
)

GRID = make_grid(60.0, 1.0)


def uniform_delay(width):
    """Bounded delay: S(t) = 0 for t >= width (a certified Delta)."""
    return Delay(f"U[0,{width}]",
                 lambda t: np.clip(1 - np.asarray(t, float) / width, 0, 1),
                 lambda rng, n: rng.uniform(0, width, n))


# --------------------------------------------------------------------------
# Closed forms
# --------------------------------------------------------------------------

def test_posterior_risk_matches_bayes_monte_carlo():
    rng = np.random.default_rng(0)
    p, mean, t = 0.6, 5.0, 4.0
    n = 400_000
    y = rng.random(n) < p
    d = rng.exponential(mean, n)
    absent = ~(y & (d <= t))
    mc = (y & absent).sum() / absent.sum()
    exact = posterior_risk(p, math.exp(-t / mean))
    assert abs(mc - exact) < 4e-3


def test_posterior_risk_monotone_in_p_s_and_t():
    ps = np.linspace(0, 1, 21)
    ss = np.linspace(0, 1, 21)
    q = np.array([[posterior_risk(p, s) for s in ss] for p in ps])
    assert np.all(np.diff(q, axis=0) >= -1e-12)
    assert np.all(np.diff(q, axis=1) >= -1e-12)
    for dl in (exponential_delay(5), lognormal_delay(), bimodal_delay()):
        qt = posterior_risk(0.5, dl.survival(GRID))
        assert np.all(np.diff(qt) <= 1e-12)
    # q(t) <= p always: with no delay information, a retry is cost-safe iff p < tau*.
    assert np.all(q <= ps[:, None] + 1e-12)


def test_cost_table_exponential_closed_form():
    """Grid polling with S(t)=exp(-lam t): W_j = h[(1-p) j + p(1-r^j)/(1-r)]."""
    p, mean, h = 0.7, 5.0, 1.0
    c = Costs(c_dup=10)
    s = np.exp(-GRID / mean)
    j_ret, j_esc, a, u = cost_table(p, s, GRID, c)
    r = math.exp(-h / mean)
    j = np.arange(len(GRID))
    w = h * ((1 - p) * j + p * (1 - r ** j) / (1 - r))
    np.testing.assert_allclose(j_esc, c.c_wait * w + c.c_esc * (1 - p + p * r ** j))
    np.testing.assert_allclose(
        j_ret, c.c_wait * w + c.c_act * (1 - p + p * r ** j) + c.c_dup * p * r ** j)


@pytest.mark.parametrize("j,action", [(0, RETRY), (4, RETRY), (12, ESCALATE),
                                      (30, ESCALATE), (7, ACCEPT)])
def test_expected_cost_matches_monte_carlo(j, action):
    rng = np.random.default_rng(j)
    p, c = 0.5, Costs(c_dup=10)
    dl = exponential_delay(5)
    s = dl.survival(GRID)
    dec = Decision(j, action)
    n = 60_000
    y = rng.random(n) < p
    d = dl.sample(rng, n)
    mc = np.mean([run_episode(dec, int(y[i]), d[i], GRID, c).cost for i in range(n)])
    exact = expected_decision_cost(dec, p, s, GRID, c)
    se = 10.5 / math.sqrt(n)
    assert abs(mc - exact) < 4 * se


# --------------------------------------------------------------------------
# Oracle: threshold structure and exact optimality
# --------------------------------------------------------------------------

def test_threshold_rule_is_pointwise_bayes_optimal():
    c = Costs(c_dup=10)
    for p in (0.1, 0.5, 0.9):
        s = lognormal_delay().survival(GRID)
        j_ret, j_esc, a, u = cost_table(p, s, GRID, c)
        q = u / a
        assert np.all((j_ret < j_esc) == (q < c.tau - 1e-12) | np.isclose(j_ret, j_esc))


@pytest.mark.parametrize("dl", [exponential_delay(5), lognormal_delay(), bimodal_delay()],
                         ids=["exp", "lognormal", "bimodal"])
@pytest.mark.parametrize("p", [0.0, 0.2, 0.5, 0.8, 1.0])
@pytest.mark.parametrize("c_dup", [5, 10, 50])
def test_oracle_equals_brute_force_over_all_plans(dl, p, c_dup):
    c = Costs(c_dup=c_dup)
    s = dl.survival(GRID)
    plan, val, q = oracle_plan(p, s, GRID, c)
    brute = min(expected_decision_cost(Decision(j, a, poll), p, s, GRID, c)
                for j in range(len(GRID)) for a in (RETRY, ESCALATE)
                for poll in (True, False))
    assert val == pytest.approx(brute, abs=1e-12)
    assert (plan.action == RETRY) == (q[plan.j] < c.tau)


def test_oracle_exponential_closed_form_value():
    """Exponential: compare oracle to the analytic optimum over the grid."""
    p, mean, c = 0.5, 5.0, Costs(c_dup=10)
    r = math.exp(-1 / mean)
    j = np.arange(len(GRID))
    a = 1 - p + p * r ** j
    u = p * r ** j
    w = (1 - p) * j + p * (1 - r ** j) / (1 - r)
    best = np.minimum(c.c_wait * w + c.c_act * a + c.c_dup * u,
                      c.c_wait * w + c.c_esc * a)
    plan, val, _ = oracle_plan(p, np.exp(-GRID / mean), GRID, c)
    assert val == pytest.approx(best.min())
    assert plan.j == int(best.argmin())
    # For these costs the oracle waits then retries once q(t*) < tau*.
    assert plan.action == RETRY and plan.j > 0


# --------------------------------------------------------------------------
# LIMBO limits and the HELD_UNCERTAIN reconciliation (Theorem 1)
# --------------------------------------------------------------------------

def test_limbo_collapse_when_escalation_is_forbidden():
    """c_esc -> inf: the oracle never escalates, and its duplicate probability is
    p S(t*) > 0 whenever S(T_max) > 0 (LIMBO Prop. 1 reappears)."""
    dl = lognormal_delay()
    s = dl.survival(GRID)
    assert s[-1] > 0
    for p in (0.2, 0.5, 0.9):
        c = Costs(c_dup=10, c_esc=1e9)
        plan, _, _ = oracle_plan(p, s, GRID, c)
        assert plan.action == RETRY
        assert p * s[plan.j] > 0


def test_huge_duplicate_cost_never_retries_without_certificate():
    """c_dup -> inf with unbounded delay: retry is never chosen (HELD_UNCERTAIN)."""
    for dl in (exponential_delay(5), lognormal_delay(), bimodal_delay()):
        s = dl.survival(GRID)
        for p in (0.2, 0.5, 0.9):
            plan, _, _ = oracle_plan(p, s, GRID, Costs(c_dup=1e15))
            assert plan.action == ESCALATE


def test_known_delta_escape_retries_with_zero_duplicates():
    """Bounded delay Delta=10 s (S(10)=0): waiting Delta then retrying is
    duplicate-free even with c_dup huge; this is the only case in which the
    v3 'wait Delta, then retry' sufficiency branch is valid."""
    dl = uniform_delay(10)
    s = dl.survival(GRID)
    plan, _, q = oracle_plan(0.5, s, GRID, Costs(c_dup=1e9))
    assert plan.action == RETRY and GRID[plan.j] == 10.0 and q[plan.j] == 0.0


def test_unknown_delta_worst_case_risk_is_p():
    """sup over F of q(t) is p (F with all mass beyond T_max)."""
    for p in (0.1, 0.5, 0.99):
        assert posterior_risk(p, 1.0) == pytest.approx(p)


def test_fresh_learner_is_held_uncertain():
    c = Costs(c_dup=10)
    learner = AdaptiveCommitJIT(GRID, c)
    dec = learner.decide()
    assert dec.action == ESCALATE
    assert learner.last["p_hi"] == 1.0


# --------------------------------------------------------------------------
# Confidence bounds used in the proof
# --------------------------------------------------------------------------

def test_clopper_pearson_inside_hoeffding():
    rng = np.random.default_rng(1)
    for _ in range(300):
        n = int(rng.integers(1, 3000))
        k = int(rng.integers(0, n + 1))
        delta = float(rng.choice([1e-1, 1e-3, 1e-8]))
        lo, hi = clopper_pearson(k, n, delta)
        r = hoeffding_radius(n, delta)
        assert hi <= min(1.0, k / n + r) + 1e-9
        assert lo >= max(0.0, k / n - r) - 1e-9


def test_confidence_envelope_coverage():
    """Empirical frequency of {p in [p-,p+] and S in [S-,S+] on the grid}."""
    rng = np.random.default_rng(2)
    dl, p, c = lognormal_delay(), 0.4, Costs(c_dup=10)
    s_true = dl.survival(GRID)
    o = SimpleNamespace(duplicate=False, retried=False, latency=0.0)
    misses = 0
    trials = 200
    for _ in range(trials):
        learner = AdaptiveCommitJIT(GRID, c, delta=0.2, anytime=False)
        y = rng.random(150) < p
        d = dl.sample(rng, 150)
        for i in range(150):
            learner.update(int(y[i]), float(d[i]), o)
        _, p_lo, p_hi, _, s_lo, s_hi = learner.bounds()
        ok = p_lo <= p <= p_hi and np.all(s_lo <= s_true + 1e-12) and np.all(s_true <= s_hi + 1e-12)
        misses += not ok
    assert misses / trials <= 0.2


def test_kaplan_meier_handles_policy_censoring():
    rng = np.random.default_rng(3)
    c = Costs(c_dup=10)
    dl = exponential_delay(8)
    learner = AdaptiveCommitJIT(GRID, c, censoring="policy", delta=0.1, anytime=False)
    for _ in range(4000):
        d = float(dl.sample(rng, 1)[0])
        horizon = float(rng.choice([10.0, 20.0, 60.0]))
        learner.update(1, d, SimpleNamespace(duplicate=False, retried=False,
                                             latency=min(horizon, GRID[np.searchsorted(GRID, d)] if d <= 60 else 60.0)))
    s_hat, s_lo, s_hi = learner._survival_bounds(0.05)
    s_true = dl.survival(GRID)
    assert np.max(np.abs(s_hat[:40] - s_true[:40])) < 0.04
    assert np.all(s_lo <= s_true + 1e-9) and np.all(s_true <= s_hi + 1e-9)


# --------------------------------------------------------------------------
# Theorem 2: safety and regret
# --------------------------------------------------------------------------

REGIMES = [(p, dl, cd) for p in (0.2, 0.5, 0.8)
           for dl in (exponential_delay(5), lognormal_delay(), bimodal_delay())
           for cd in (5, 10)]


@pytest.mark.parametrize("p,dl,c_dup", REGIMES)
def test_anytime_duplicate_safety(p, dl, c_dup):
    """Every retry the learner takes has true posterior risk below tau*."""
    c = Costs(c_dup=c_dup)
    for seed in range(2):
        learner = AdaptiveCommitJIT(GRID, c, delta=0.05)
        out = simulate([learner], Regime([(0, p, dl)]), 1500, seed, GRID, c,
                       record_q=True)["AdaptiveCommitJIT"]
        assert all(q < c.tau for q in out["q_true_at_retry"])
        assert out["silent"].sum() == 0


def test_regret_decays_and_static_policies_are_linear():
    c = Costs(c_dup=10)
    regime = Regime([(0, 0.5, bimodal_delay())])
    T = 2000
    avg = []
    lin = []
    for seed in range(4):
        pols = [AdaptiveCommitJIT(GRID, c), StaticCommitJITPolicy(GRID, c),
                AlwaysRetryPolicy(GRID, c)]
        out = simulate(pols, regime, T, seed, GRID, c)
        r = np.cumsum(out["AdaptiveCommitJIT"]["regret"])
        avg.append(r / np.arange(1, T + 1))
        lin.append(out["Static CommitJIT (30s)"]["regret"].mean())
        assert np.all(out["AdaptiveCommitJIT"]["regret"] >= -1e-12)
    avg = np.mean(avg, axis=0)
    assert avg[-1] < 0.5 * avg[199]          # R_T/T shrinks
    assert avg[-1] < 0.5 * np.mean(lin)       # and beats linear regret
    # Theorem 2 bound with delta = 0.05.
    L = c.lipschitz(GRID[-1])
    ell = math.log(4 * (len(GRID)) * T * (T + 1) / 0.05)
    assert avg[-1] * T <= L * (26 + 21 * math.sqrt(T * ell))
    # Late per-round regret is small: the learner has found the oracle plan.
    assert avg[-1] * T - avg[1499] * 1500 < 0.02 * 500


def test_oracle_has_zero_regret_and_learner_never_beats_it_in_expectation():
    c = Costs(c_dup=5)
    out = simulate(build_policies(GRID, c), Regime([(0, 0.5, exponential_delay(5))]),
                   400, 0, GRID, c)
    assert np.allclose(out["Clairvoyant Oracle"]["regret"], 0)
    for name, rec in out.items():
        if name != "Never-Retry":  # ACCEPT is outside the oracle's action set
            assert rec["regret"].min() >= -1e-12


# --------------------------------------------------------------------------
# ACI bound and shift recovery
# --------------------------------------------------------------------------

def test_aci_distribution_free_duplicate_bound_under_adversary():
    """Adversary: 400 easy episodes, then every retry turns into a duplicate."""
    c = Costs(c_dup=10)
    eta = 0.05
    learner = adaptive_discounted(GRID, c, aci_eta=eta)
    dups = retries = 0
    worst = -math.inf
    for n in range(3000):
        dec = learner.decide()
        y, d = (0, 1.0) if n < 400 else (1, 1e6)
        o = run_episode(dec, y, d, GRID, c)
        dups += o.duplicate
        retries += o.retried
        worst = max(worst, dups - c.tau * retries)
        learner.update(y, d, o)
    assert retries > 0
    assert learner.aci_sum <= (c.tau + eta) / eta + 1e-9   # Proposition 3
    assert worst <= (c.tau + eta) / eta + 1e-9
    assert learner.lam <= c.tau + eta + 1e-12


def test_aci_only_tightens_gate():
    c = Costs(c_dup=10)
    learner = adaptive_discounted(GRID, c)
    learner.lam = 0.3
    o = SimpleNamespace(duplicate=False, retried=False, latency=0.0)
    for _ in range(500):
        learner.update(0, 1.0, o)
    learner.decide()
    assert np.all(learner.last["q_hi"] >= 0.3)
    assert learner.decide().action == ESCALATE


@pytest.mark.parametrize("shift", ["p", "delta"])
def test_shift_recovery_discounted(shift):
    """After an outage shift at episode 500, the discounted+ACI learner keeps
    the post-shift duplicate rate per episode below tau* and its per-episode
    regret over episodes 1000-1500 is small."""
    c = Costs(c_dup=5)
    if shift == "p":
        regime = Regime([(0, 0.1, bimodal_delay()), (500, 0.9, bimodal_delay())])
        late_tol = 0.08
    else:
        regime = Regime([(0, 0.5, bimodal_delay(3, 45, 1.0)),
                         (500, 0.5, bimodal_delay(3, 45, 0.0))])
        late_tol = 0.02
    dups, late = [], []
    for seed in range(3):
        disc = adaptive_discounted(GRID, c, discount=0.995)
        out = simulate([disc], regime, 1500, seed, GRID, c, record_q=True)[disc.name]
        dups.append(out["dup"][500:].mean())
        late.append(out["regret"][1000:].mean())
        assert disc.lam <= c.tau + disc.eta + 1e-12
        assert out["silent"].sum() == 0
    assert max(dups) < c.tau / 10
    assert np.mean(late) < late_tol
