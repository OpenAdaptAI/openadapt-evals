"""Adaptive settle / retry / escalate control for ambiguous GUI commits.

Model (one *episode* per ambiguous, non-idempotent commit, e.g. a save that
returned HTTP 502 or a worker that crashed after clicking Save):

* Y ~ Bernoulli(p)        -- 1 if the write reached the backend and will commit.
* D ~ F, independent of Y -- commit visibility delay (seconds after the click).
* V = D if Y = 1 else +inf -- time at which read-back first shows the record.

The agent polls a valid read-back channel on a finite grid
0 = t_0 < t_1 < ... < t_K = T_max. If the record appears, the episode ends as
COMMITTED (no silent error, no duplicate). If it is still absent at the chosen
settle horizon t, the agent either RETRIES (cost c_act, plus c_dup if the first
write lands later) or ESCALATES to a person (cost c_esc, state HELD_UNCERTAIN).
Waiting costs c_wait per second.

Posterior risk that the first write is still in flight given absence at t:

    q(t; p, S) = p S(t) / (p S(t) + 1 - p),   S = 1 - F.

Retry beats escalation at t iff q(t) < tau* = (c_esc - c_act) / c_dup.

Feedback assumption used by the learner (Theorem 2 in theory_and_proofs.tex):
read-back is side-effect free, so the runtime keeps polling until T_max in the
background whatever the decision was. After each episode the learner sees the
outcome label Y_n (from the person's resolution or the later duplicate audit)
and, if Y_n = 1, which grid cell D_n fell in (or "> T_max"). Censoring is then
at the fixed T_max, so for every t < T_max the event {D > t} is observed
exactly and no survival-analysis correction is needed. A Kaplan-Meier option
(`censoring="policy"`) handles the harder case where background polling stops
at the decision time t_n.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np

RETRY = "RETRY"
ESCALATE = "ESCALATE"
ACCEPT = "ACCEPT"  # claim done without evidence; only NeverRetryPolicy uses it
COMMITTED = "COMMITTED"


# ---------------------------------------------------------------------------
# Costs, grid, closed-form quantities
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Costs:
    c_dup: float = 10.0
    c_esc: float = 1.0
    c_wait: float = 0.005
    c_act: float = 0.05
    c_loss: Optional[float] = None  # silent-error cost; defaults to c_dup

    @property
    def loss(self) -> float:
        return self.c_dup if self.c_loss is None else self.c_loss

    @property
    def tau(self) -> float:
        """Retry threshold tau* = (c_esc - c_act) / c_dup."""
        return (self.c_esc - self.c_act) / self.c_dup

    def lipschitz(self, t_max: float) -> float:
        """L = c_wait T_max + max(c_esc, c_act + c_dup); also the cost range."""
        return self.c_wait * t_max + max(self.c_esc, self.c_act + self.c_dup)


def make_grid(t_max: float = 60.0, step: float = 1.0) -> np.ndarray:
    k = int(round(t_max / step))
    return np.linspace(0.0, k * step, k + 1)


def posterior_risk(p: float, s: np.ndarray | float) -> np.ndarray | float:
    """q(t) = p S(t) / (p S(t) + 1 - p). Increasing in p and in S."""
    s = np.asarray(s, dtype=float)
    num = p * s
    den = num + (1.0 - p)
    with np.errstate(invalid="ignore", divide="ignore"):
        q = np.where(den > 0, num / np.where(den > 0, den, 1.0), 0.0)
    return q if q.ndim else float(q)


def cost_table(p: float, s_grid: np.ndarray, grid: np.ndarray, costs: Costs):
    """Exact expected cost J(t_j, a) for every grid horizon and terminal action.

    With polling on the grid, the agent detects V in (t_{k-1}, t_k] at t_k, so
        E[wait up to t_j] = sum_{k<=j} (t_k - t_{k-1}) P(V > t_{k-1}),
        P(V > t) = a(t) = 1 - p + p S(t),  P(Y=1, D>t) = u(t) = p S(t),
        J(t_j, RET) = c_wait W_j + c_act a_j + c_dup u_j,
        J(t_j, ESC) = c_wait W_j + c_esc a_j.
    Returns (J_ret, J_esc, a, u).
    """
    s_grid = np.clip(np.asarray(s_grid, dtype=float), 0.0, 1.0)
    a = 1.0 - p + p * s_grid
    u = p * s_grid
    return _cost_from_au(a, u, grid, costs) + (a, u)


def _cost_from_au(a, u, grid, costs):
    dt = np.diff(grid)
    wait = np.concatenate([[0.0], np.cumsum(dt * a[:-1])])
    j_ret = costs.c_wait * wait + costs.c_act * a + costs.c_dup * u
    j_esc = costs.c_wait * wait + costs.c_esc * a
    return j_ret, j_esc


# ---------------------------------------------------------------------------
# Delay distributions (survival functions + samplers)
# ---------------------------------------------------------------------------


@dataclass
class Delay:
    name: str
    survival: Callable[[np.ndarray], np.ndarray]
    sample: Callable[[np.random.Generator, int], np.ndarray]


def exponential_delay(mean: float = 5.0) -> Delay:
    return Delay(
        f"Exp(mean={mean:g}s)",
        lambda t: np.exp(-np.asarray(t, float) / mean),
        lambda rng, n: rng.exponential(mean, n),
    )


def _lognormal_surv(t, median, sigma):
    from scipy.special import erfc

    t = np.asarray(t, float)
    out = np.ones_like(t)
    pos = t > 0
    z = (np.log(t[pos]) - math.log(median)) / (sigma * math.sqrt(2.0))
    out[pos] = 0.5 * erfc(z)
    return out


def lognormal_delay(median: float = 4.0, sigma: float = 1.5) -> Delay:
    mu = math.log(median)

    def surv(t):
        return _lognormal_surv(t, median, sigma)

    return Delay(
        f"Lognormal(median={median:g}s,sigma={sigma:g})",
        surv,
        lambda rng, n: rng.lognormal(mu, sigma, n),
    )


def bimodal_delay(fast: float = 3.0, slow: float = 45.0, w_fast: float = 0.8,
                  jitter: float = 0.1) -> Delay:
    """80% around 3 s and 20% around 45 s (lognormal jitter around each mode)."""
    def surv(t):
        return (w_fast * _lognormal_surv(t, fast, jitter)
                + (1 - w_fast) * _lognormal_surv(t, slow, jitter))

    def sample(rng, n):
        m = np.where(rng.random(n) < w_fast, fast, slow)
        return m * np.exp(jitter * rng.standard_normal(n))

    return Delay(f"Bimodal({w_fast:.0%} {fast:g}s / {1 - w_fast:.0%} {slow:g}s)",
                 surv, sample)


# ---------------------------------------------------------------------------
# Episode simulation
# ---------------------------------------------------------------------------


@dataclass
class Decision:
    """Pre-episode plan: settle horizon index j and terminal action if absent."""
    j: int
    action: str  # RETRY, ESCALATE or ACCEPT
    poll: bool = True  # False => single probe at t_j (no early detection)


@dataclass
class Outcome:
    cost: float
    duplicate: bool
    silent_error: bool
    escalated: bool
    retried: bool
    committed_seen: bool
    latency: float


def run_episode(dec: Decision, y: int, d: float, grid: np.ndarray,
                costs: Costs) -> Outcome:
    t = grid[dec.j]
    v = d if y == 1 else math.inf
    if dec.poll:
        k = int(np.searchsorted(grid, v, side="left")) if v <= t else None
        if k is not None:
            t_seen = grid[k]
            return Outcome(costs.c_wait * t_seen, False, False, False, False,
                           True, t_seen)
    elif v <= t:
        return Outcome(costs.c_wait * t, False, False, False, False, True, t)
    wait = costs.c_wait * t
    if dec.action == RETRY:
        dup = y == 1
        return Outcome(wait + costs.c_act + costs.c_dup * dup, dup, False,
                       False, True, False, t)
    if dec.action == ESCALATE:
        return Outcome(wait + costs.c_esc, False, False, True, False, False, t)
    if dec.action == ACCEPT:
        silent = y == 0
        return Outcome(wait + costs.loss * silent, False, silent, False, False,
                       False, t)
    raise ValueError(dec.action)


def expected_decision_cost(dec: Decision, p: float, s_grid: np.ndarray,
                           grid: np.ndarray, costs: Costs) -> float:
    """Exact expected cost of a plan under true (p, S) (for pseudo-regret)."""
    s_grid = np.clip(s_grid, 0.0, 1.0)
    j = dec.j
    a_j = 1.0 - p + p * s_grid[j]
    u_j = p * s_grid[j]
    if dec.poll:
        j_ret, j_esc, a, u = cost_table(p, s_grid, grid, costs)
        base = j_ret[j] - costs.c_act * a_j - costs.c_dup * u_j
    else:
        base = costs.c_wait * grid[j]
    if dec.action == RETRY:
        return base + costs.c_act * a_j + costs.c_dup * u_j
    if dec.action == ESCALATE:
        return base + costs.c_esc * a_j
    if dec.action == ACCEPT:
        return base + costs.loss * (a_j - u_j)  # P(absent and Y = 0) = 1 - p
    raise ValueError(dec.action)


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


class Policy:
    name = "policy"

    def __init__(self, grid: np.ndarray, costs: Costs):
        self.grid = grid
        self.costs = costs

    def decide(self) -> Decision:  # pragma: no cover - interface
        raise NotImplementedError

    def update(self, y: int, d: float, outcome: Outcome) -> None:
        """Receive the episode label (Y, D) under the feedback assumption."""

    def set_truth(self, p: float, s_grid: np.ndarray) -> None:
        """Only the clairvoyant oracle uses this."""


class NeverRetryPolicy(Policy):
    """Submit once, never retry, no read-back: claims done (silent error if Y=0)."""
    name = "Never-Retry"

    def decide(self):
        return Decision(0, ACCEPT, poll=False)


class AlwaysRetryPolicy(Policy):
    """Retry-on-502: re-submit immediately without read-back."""
    name = "Always-Retry"

    def decide(self):
        return Decision(0, RETRY, poll=False)


class AlwaysEscalatePolicy(Policy):
    name = "Always-Escalate"

    def decide(self):
        return Decision(0, ESCALATE, poll=False)


class NeverRetryReadBackEscalatePolicy(Policy):
    """One read-back probe after `probe_s` seconds; escalate if absent."""
    name = "ReadBack-Once+Escalate"

    def __init__(self, grid, costs, probe_s: float = 5.0):
        super().__init__(grid, costs)
        self.j = int(np.argmin(np.abs(grid - probe_s)))

    def decide(self):
        return Decision(self.j, ESCALATE, poll=False)


class StaticCommitJITPolicy(Policy):
    """Shipped BoundedSettleAndReconcile: poll up to the budget, never blind
    retry, escalate as HELD_UNCERTAIN / COMPLETED_UNVERIFIED."""
    name = "Static CommitJIT (30s)"

    def __init__(self, grid, costs, budget_s: float = 30.0):
        super().__init__(grid, costs)
        self.j = int(np.argmin(np.abs(grid - budget_s)))

    def decide(self):
        return Decision(self.j, ESCALATE)


class LimboGuiPolicy(Policy):
    """LIMBO bounded-wait escape with an assumed bound: wait Delta_hat, then
    retry if read-back is absent. This is the retry branch of the v3 Theorem 1
    sufficiency proof; it duplicates whenever the true delay exceeds Delta_hat."""
    name = "LIMBO-GUI (wait 30s, retry)"

    def __init__(self, grid, costs, delta_hat_s: float = 30.0):
        super().__init__(grid, costs)
        self.j = int(np.argmin(np.abs(grid - delta_hat_s)))

    def decide(self):
        return Decision(self.j, RETRY)


def oracle_plan(p: float, s_grid: np.ndarray, grid: np.ndarray, costs: Costs):
    """Bayes-optimal observation-only plan (Lemma 1): argmin over (t, a)."""
    j_ret, j_esc, a, u = cost_table(p, s_grid, grid, costs)
    q = np.where(a > 0, u / np.where(a > 0, a, 1.0), 0.0)
    # Pointwise best terminal action; equals the threshold rule q < tau*.
    best = np.where(q < costs.tau, j_ret, j_esc)
    j = int(np.argmin(best))
    action = RETRY if q[j] < costs.tau else ESCALATE
    return Decision(j, action), float(best[j]), q


class ClairvoyantOraclePolicy(Policy):
    """Knows (p, S). Settles at t* = argmin_t min(J(t,RET), J(t,ESC)) and
    retries iff q(t*) < tau*."""
    name = "Clairvoyant Oracle"

    def __init__(self, grid, costs, p: float = None, s_fn: Callable = None):
        super().__init__(grid, costs)
        if p is not None:
            self.set_truth(p, s_fn(grid))

    def set_truth(self, p, s_grid):
        if getattr(self, "s_grid", None) is s_grid and self.p == p:
            return
        self.p, self.s_grid = p, s_grid
        self.plan, self.value, self.q = oracle_plan(p, self.s_grid, self.grid,
                                                    self.costs)

    def decide(self):
        return self.plan


# ---------------------------------------------------------------------------
# Confidence bounds
# ---------------------------------------------------------------------------


def hoeffding_radius(n_eff: float, delta: float) -> float:
    """Two-sided Hoeffding: P(|mean - mu| > r) <= delta."""
    if n_eff <= 0:
        return math.inf
    return math.sqrt(math.log(2.0 / delta) / (2.0 * n_eff))


def dkw_radius(n_eff: float, delta: float) -> float:
    """Massart's DKW: P(sup_t |F_n - F| > r) <= delta."""
    if n_eff <= 0:
        return math.inf
    return math.sqrt(math.log(2.0 / delta) / (2.0 * n_eff))


def empirical_bernstein_radius(mean: float, n: float, delta: float) -> float:
    """Maurer-Pontil empirical Bernstein for [0,1] variables, two-sided."""
    if n < 2:
        return math.inf
    var = mean * (1 - mean) * n / (n - 1)
    lg = math.log(4.0 / delta)
    return math.sqrt(2 * var * lg / n) + 7 * lg / (3 * (n - 1))


def clopper_pearson_vec(k: np.ndarray, n: float, delta: float):
    """Vectorised two-sided Clopper-Pearson at level 1 - delta per entry."""
    from scipy.stats import beta as _beta

    k = np.asarray(k, float)
    if n <= 0:
        return np.zeros_like(k), np.ones_like(k)
    with np.errstate(all="ignore"):
        lo = np.where(k <= 0, 0.0, _beta.ppf(delta / 2, np.maximum(k, 1e-12),
                                             n - k + 1))
        hi = np.where(k >= n, 1.0, _beta.ppf(1 - delta / 2, k + 1,
                                             np.maximum(n - k, 1e-12)))
    return np.nan_to_num(lo, nan=0.0), np.nan_to_num(hi, nan=1.0)


def clopper_pearson(k: float, n: float, delta: float):
    """Exact two-sided Clopper-Pearson interval at level 1 - delta."""
    from scipy.stats import beta as _beta

    if n <= 0:
        return 0.0, 1.0
    lo = 0.0 if k <= 0 else float(_beta.ppf(delta / 2, k, n - k + 1))
    hi = 1.0 if k >= n else float(_beta.ppf(1 - delta / 2, k + 1, n - k))
    return lo, hi


# ---------------------------------------------------------------------------
# AdaptiveCommitJIT
# ---------------------------------------------------------------------------


class AdaptiveCommitJIT(Policy):
    """Online confidence-gated settle / retry / escalate learner.

    Round n (after m = n - 1 labelled episodes), with delta_n = delta/(n(n+1)):
      p^+-, from Clopper-Pearson (default), Hoeffding or empirical Bernstein,
        each at level delta_n / 2;
      S^+-(t_k): bounds on the survival of the m_1 committed episodes at total
        level delta_n / 2, either pointwise Clopper-Pearson with a Bonferroni
        split over the K+1 grid points (s_bound="cp", default) or a DKW band
        (s_bound="dkw"); S^+ = 1, S^- = 0 when m_1 = 0;
      q^+(t) = q(t; p^+, S^+) + lambda_n   (lambda_n = 0 unless aci=True);
      a^+_k = 1 - p^-(1 - S^+_k),   u^+_k = p^+ S^+_k;
      J^+(t, RET), J^+(t, ESC) from (a^+, u^+);
      plan = argmin J^+ over {(t, ESC)} U {(t, RET): q^+(t) < tau*}.
    With no data, p^+ = 1 so q^+ = 1 and the learner escalates: exactly the
    shipped HELD_UNCERTAIN behaviour.

    discount < 1 switches to exponentially weighted counts with effective
    sample sizes (a heuristic band under drift). aci=True adds an adaptive
    conformal margin lambda_n >= 0 to q^+. A round is *exposed* if the learner
    retried, or if it escalated only because of the margin (the base gate
    admitted a cheaper retry at t_n) and the record was absent at t_n. On
    exposed rounds lambda <- clip_[0, tau*+eta](lambda + eta (Y_n - tau*)).
    For any data sequence (Proposition 3), over exposed rounds without upper
    clipping, which include every real retry,
        sum (Y_n - tau*) <= (tau* + eta) / eta.
    Counting withheld retries lets the margin shrink again after a shift, so
    the gate does not lock shut.
    """

    name = "AdaptiveCommitJIT"

    def __init__(self, grid, costs, delta: float = 0.05, p_bound: str = "beta",
                 s_bound: str = "cp",
                 discount: float = 1.0, aci: bool = False, aci_eta: float = 0.05,
                 censoring: str = "fixed", anytime: bool = True):
        super().__init__(grid, costs)
        self.delta = delta
        self.p_bound = p_bound
        self.s_bound = s_bound
        self.discount = discount
        self.aci = aci
        self.eta = aci_eta
        self.censoring = censoring
        self.anytime = anytime
        k = len(grid)
        # Committed-delay histogram: bin k < K holds D in (t_{k-1}, t_k]
        # (bin 0 holds D <= 0); bin K holds D > T_max.
        self.hist = np.zeros(k + 1)
        self.w = self.w2 = 0.0        # sum of weights / squared weights (all)
        self.wy = 0.0                 # weighted count of Y = 1
        self.w1 = self.w1sq = 0.0     # committed-only weights
        # Kaplan-Meier state for policy-dependent censoring.
        self.km_events = np.zeros(k + 1)
        self.km_censor = np.zeros(k + 1)
        self.n = 0                    # labelled episodes so far
        self.lam = 0.0
        self.aci_sum = 0.0
        self.last = None
        if not 0 < costs.tau:
            raise ValueError("need c_esc > c_act so that tau* > 0")

    # -- confidence envelopes ------------------------------------------------
    def _delta_n(self) -> float:
        r = self.n + 1
        return self.delta / (r * (r + 1)) if self.anytime else self.delta

    def bounds(self):
        dn = self._delta_n()
        k = len(self.grid)
        if self.w <= 0:
            p_lo, p_hi, p_hat = 0.0, 1.0, float("nan")
        else:
            n_eff = self.w ** 2 / self.w2
            p_hat = self.wy / self.w
            if self.p_bound == "beta":
                # Exact binomial inversion; its interval lies inside the
                # Hoeffding interval, so Theorem 2's width bounds still apply.
                # Under discounting, effective counts make this a heuristic.
                p_lo, p_hi = clopper_pearson(p_hat * n_eff, n_eff, dn / 2)
            else:
                if self.p_bound == "bernstein":
                    r = empirical_bernstein_radius(p_hat, n_eff, dn / 2)
                else:
                    r = hoeffding_radius(n_eff, dn / 2)
                p_lo, p_hi = max(0.0, p_hat - r), min(1.0, p_hat + r)
        s_hat, s_lo, s_hi = self._survival_bounds(dn / 2)
        return p_hat, p_lo, p_hi, s_hat, s_lo, s_hi

    def _survival_bounds(self, delta):
        k = len(self.grid)
        if self.censoring == "policy":
            return self._km_bounds(delta)
        if self.w1 <= 0:
            return np.full(k, np.nan), np.zeros(k), np.ones(k)
        # S_hat(t_j) = weight of committed D > t_j / total committed weight.
        tail = np.cumsum(self.hist[::-1])[::-1]  # tail[i] = sum_{b >= i}
        s_hat = tail[1:] / self.w1                 # D > t_j  <=> bin >= j+1
        n_eff = self.w1 ** 2 / self.w1sq
        if self.s_bound == "cp":
            # Pointwise exact binomial bounds, Bonferroni over the K+1 grid
            # points. Width <= Hoeffding radius at level delta/(K+1), and much
            # tighter than DKW in the tail where S(t) is near 0.
            lo, hi = clopper_pearson_vec(s_hat * n_eff, n_eff, delta / k)
            return s_hat, lo, hi
        r = dkw_radius(n_eff, delta)
        return s_hat, np.clip(s_hat - r, 0, 1), np.clip(s_hat + r, 0, 1)

    def _km_bounds(self, delta):
        """Kaplan-Meier on committed episodes, censored at the decision time.
        Pointwise-Greenwood band widened by a union bound over the grid; where
        the risk set is empty the upper envelope is 1 (no extrapolation)."""
        from scipy.stats import norm

        k = len(self.grid)
        at_risk = np.cumsum((self.km_events + self.km_censor)[::-1])[::-1]
        s = np.ones(k)
        var_acc = np.zeros(k)
        cur, acc = 1.0, 0.0
        z = norm.ppf(1 - delta / (2 * k))
        hi = np.ones(k)
        lo = np.zeros(k)
        for j in range(k):
            # events in bin j (D in (t_{j-1}, t_j]) with risk set at bin j.
            n_r, e = at_risk[j], self.km_events[j]
            if n_r <= 0:
                s[j:] = cur
                break
            if e > 0:
                cur *= 1 - e / n_r
                if n_r > e:
                    acc += e / (n_r * (n_r - e))
                else:
                    acc = math.inf
            s[j] = cur
            se = cur * math.sqrt(acc) if math.isfinite(acc) else 1.0
            hi[j] = min(1.0, cur + z * se + 1.0 / max(n_r, 1.0))
            lo[j] = max(0.0, cur - z * se - 1.0 / max(n_r, 1.0))
        return s, lo, hi

    # -- decision ------------------------------------------------------------
    def plan_with_bounds(self):
        p_hat, p_lo, p_hi, s_hat, s_lo, s_hi = self.bounds()
        q_base = posterior_risk(p_hi, s_hi)
        q_hi = q_base + self.lam
        a_hi = 1.0 - p_lo * (1.0 - s_hi)
        u_hi = p_hi * s_hi
        j_ret0, j_esc = _cost_from_au(a_hi, u_hi, self.grid, self.costs)
        j_ret = np.where(q_hi < self.costs.tau, j_ret0, np.inf)
        jr, je = int(np.argmin(j_ret)), int(np.argmin(j_esc))
        dec = Decision(jr, RETRY) if j_ret[jr] < j_esc[je] else Decision(je, ESCALATE)
        # ACI exposure: a retry taken, or one withheld only by the margin
        # (base gate admits a retry at t_n that is cheaper than escalating).
        j = dec.j
        blocked = (dec.action == ESCALATE and q_base[j] < self.costs.tau
                   and q_hi[j] >= self.costs.tau and j_ret0[j] < j_esc[j])
        self._pending = dict(blocked=bool(blocked))
        self.last = dict(p_hi=p_hi, p_lo=p_lo, s_hi=s_hi, q_hi=q_hi,
                         J_upper=min(j_ret[jr], j_esc[je]))
        return dec

    def decide(self):
        return self.plan_with_bounds()

    # -- learning ------------------------------------------------------------
    def update(self, y, d, outcome):
        g = self.discount
        if g < 1.0:
            self.hist *= g
            self.w *= g
            self.w2 *= g * g
            self.wy *= g
            self.w1 *= g
            self.w1sq *= g * g
        self.w += 1.0
        self.w2 += 1.0
        self.wy += y
        self.n += 1
        if y == 1:
            self.w1 += 1.0
            self.w1sq += 1.0
            b = len(self.grid) if d > self.grid[-1] else int(
                np.searchsorted(self.grid, d, side="left"))
            self.hist[b] += 1.0
            if self.censoring == "policy":
                horizon = outcome.latency
                if d <= horizon:
                    self.km_events[b] += 1
                else:
                    # Known D > horizon = t_j: at risk through bin j only.
                    jc = int(np.searchsorted(self.grid, horizon, side="left"))
                    self.km_censor[min(jc, len(self.grid))] += 1
        if self.aci:
            tau = self.costs.tau
            pend = getattr(self, "_pending", None) or {}
            exposed = outcome.retried or (pend.get("blocked", False)
                                          and not outcome.committed_seen)
            if exposed:
                # Y_n = 1 with the record absent at t_n means the retry did (or
                # would) duplicate.
                g_n = float(y == 1) - tau
                raw = self.lam + self.eta * g_n
                if raw <= tau + self.eta:  # Proposition 3 sums these rounds
                    self.aci_sum += g_n
                self.lam = min(tau + self.eta, max(0.0, raw))
            self._pending = None


def adaptive_discounted(grid, costs, discount: float = 0.97, **kw) -> AdaptiveCommitJIT:
    kw.setdefault("anytime", False)  # finite effective window: fixed level
    pol = AdaptiveCommitJIT(grid, costs, discount=discount, aci=True, **kw)
    pol.name = f"AdaptiveCommitJIT (γ={discount:g}, ACI)"
    return pol


ALL_BASELINES = [NeverRetryPolicy, AlwaysRetryPolicy, AlwaysEscalatePolicy,
                 NeverRetryReadBackEscalatePolicy, StaticCommitJITPolicy,
                 LimboGuiPolicy, ClairvoyantOraclePolicy]


# ---------------------------------------------------------------------------
# Simulation driver
# ---------------------------------------------------------------------------


@dataclass
class Regime:
    """Piecewise-stationary environment: list of (start_episode, p, Delay)."""
    phases: Sequence[tuple]

    def at(self, n: int):
        cur = self.phases[0]
        for ph in self.phases:
            if n >= ph[0]:
                cur = ph
        return cur[1], cur[2]


def simulate(policies: Sequence[Policy], regime: Regime, T: int, seed: int,
             grid: np.ndarray, costs: Costs, record_q: bool = False):
    """Common random numbers: every policy sees the same (Y_n, D_n).

    Records realized cost and the exact expected cost of each plan under the
    current true (p, S); pseudo-regret is expected cost minus the dynamic
    oracle value J*(p_n, S_n).
    """
    rng = np.random.default_rng(seed)
    u = rng.random(T)
    phase_of = np.array([max(i for i, ph in enumerate(regime.phases)
                             if n >= ph[0]) for n in range(T)])
    ds = np.zeros(T)
    for i, (_, p_i, dl) in enumerate(regime.phases):
        idx = np.where(phase_of == i)[0]
        if len(idx):
            ds[idx] = dl.sample(rng, len(idx))
    info = []
    for (_, p_i, dl) in regime.phases:
        s = dl.survival(grid)
        j_ret, j_esc, a, uu = cost_table(p_i, s, grid, costs)
        wait = j_esc - costs.c_esc * a  # = c_wait * E[wait up to t_j]
        info.append(dict(p=p_i, s=s, a=a, u=uu, wait=wait,
                         jstar=oracle_plan(p_i, s, grid, costs)[1]))
    ps = np.array([regime.phases[i][1] for i in phase_of])
    ys = (u < ps).astype(int)
    out = {}
    for pol in policies:
        rec = dict(cost=np.zeros(T), exp_cost=np.zeros(T), regret=np.zeros(T),
                   dup=np.zeros(T, bool), silent=np.zeros(T, bool),
                   esc=np.zeros(T, bool), retry=np.zeros(T, bool),
                   latency=np.zeros(T), q_true_at_retry=[])
        for n in range(T):
            inf = info[phase_of[n]]
            p, s = inf["p"], inf["s"]
            pol.set_truth(p, s)
            dec = pol.decide()
            o = run_episode(dec, ys[n], ds[n], grid, costs)
            j = dec.j
            base = inf["wait"][j] if dec.poll else costs.c_wait * grid[j]
            a_j, u_j = inf["a"][j], inf["u"][j]
            if dec.action == RETRY:
                ec = base + costs.c_act * a_j + costs.c_dup * u_j
            elif dec.action == ESCALATE:
                ec = base + costs.c_esc * a_j
            else:
                ec = base + costs.loss * (a_j - u_j)
            rec["cost"][n] = o.cost
            rec["exp_cost"][n] = ec
            rec["regret"][n] = ec - inf["jstar"]
            rec["dup"][n], rec["silent"][n] = o.duplicate, o.silent_error
            rec["esc"][n], rec["retry"][n] = o.escalated, o.retried
            rec["latency"][n] = o.latency
            if record_q and dec.action == RETRY:
                rec["q_true_at_retry"].append(float(posterior_risk(p, s[j])))
            pol.update(int(ys[n]), float(ds[n]), o)
        out[pol.name] = rec
    return out


def build_policies(grid, costs, include_discounted: bool = True, delta: float = 0.05):
    pols = [cls(grid, costs) for cls in ALL_BASELINES]
    pols.append(AdaptiveCommitJIT(grid, costs, delta=delta))
    if include_discounted:
        pols.append(adaptive_discounted(grid, costs, delta=delta))
    return pols
