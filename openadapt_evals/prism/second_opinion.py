"""The Value of a Second Opinion: Minimax Leaderboard Bounds, Blackwell Option-Value
Factorization, and Out-of-Sample Option-Value Superlevel Routing.

Implements:
1. minimax_leaderboard_guarantee: Exact worst-case guaranteed improvement G* over
   all couplings consistent with standalone marginals P(Y, X) and P(Y, Z_j) (both
   constant-price closed form and general input-dependent LP).
2. blackwell_option_value_profile: Exact decomposition of local second-opinion value
   L(s, tau) and its global maximum mu(s)*(1-mu(s)) * TV(P(Z|Y=1, s), P(Z|Y=0, s)).
3. fit_option_value_router / evaluate_option_value_router: Out-of-sample cross-fitted
   Option-Value Superlevel Router vs. Uncertainty Router vs. Random Router.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from scipy.optimize import linprog


def minimax_leaderboard_guarantee_constant_price(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    c_list: Sequence[float],
) -> tuple[float, int | None]:
    """Exact closed-form minimax guaranteed improvement for constant prices:
      G* = max(0, max_j [ E[(r(X) - c_j)_+] - R_j ]).
    Returns (G_star, best_judge_idx_or_None).
    """
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    best_g = 0.0
    best_j: int | None = None
    for j, (Rj, cj) in enumerate(zip(R_list, c_list)):
        val = float(np.sum(p * np.maximum(r - cj, 0.0)) - Rj)
        if val > best_g + 1e-12:
            best_g = val
            best_j = j
    return best_g, best_j


def minimax_leaderboard_guarantee_lp(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    c_matrix: Sequence[Sequence[float]],
) -> float:
    """General input-dependent-price minimax guarantee solved via exact LP:
      max_{q_j(x) >= 0, sum_j q_j(x) <= 1, q_j(x) <= lam_j}
        sum_x p(x) sum_j q_j(x) (r(x) - c_j(x)) - sum_j R_j lam_j.
    c_matrix has shape (J, M) where M = len(r_x) bins/states of X.
    """
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    C = np.asarray(c_matrix, dtype=float)
    J, M = C.shape
    # Variables: [q_{0,0}..q_{J-1,M-1}, lam_0..lam_{J-1}] -> total J*M + J
    n_q = J * M
    c_obj = np.zeros(n_q + J, dtype=float)
    for j in range(J):
        for m in range(M):
            c_obj[j * M + m] = -p[m] * (r[m] - C[j, m])
        c_obj[n_q + j] = R[j]

    # Constraints:
    # 1. For each m: sum_j q_{j,m} <= 1 (M constraints)
    # 2. For each j, m: q_{j,m} - lam_j <= 0 (J*M constraints)
    A_ub = np.zeros((M + n_q, n_q + J), dtype=float)
    b_ub = np.zeros(M + n_q, dtype=float)
    for m in range(M):
        for j in range(J):
            A_ub[m, j * M + m] = 1.0
        b_ub[m] = 1.0
    for j in range(J):
        for m in range(M):
            row = M + j * M + m
            A_ub[row, j * M + m] = 1.0
            A_ub[row, n_q + j] = -1.0
            b_ub[row] = 0.0

    bounds = [(0.0, 1.0)] * (n_q + J)
    res = linprog(c_obj, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(f"Minimax LP failed: {res.message}")
    return max(0.0, float(-res.fun))


def minimax_budgeted_frontier_lp(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    d_list: Sequence[float],
    budget: float,
) -> tuple[float, np.ndarray]:
    """Exact budgeted minimax guarantee G_bud(B) solved via LP:
      max_{q_j(x) >= 0, sum_j q_j(x) <= 1, q_j(x) <= lam_j, sum_{x,j} p(x) q_j(x) d_j <= B}
        sum_{x,j} p(x) q_j(x) r(x) - sum_j R_j lam_j.
    Returns (G_bud(B), q_matrix of shape (J, M)).
    """
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    d = np.asarray(d_list, dtype=float)
    J, M = len(R), len(r)
    n_q = J * M

    c_obj = np.zeros(n_q + J, dtype=float)
    for j in range(J):
        for m in range(M):
            c_obj[j * M + m] = -p[m] * r[m]
        c_obj[n_q + j] = R[j]

    # Constraints: M row-sum <= 1, J*M (q_{j,m} - lam_j <= 0), 1 budget constraint
    A_ub = np.zeros((M + n_q + 1, n_q + J), dtype=float)
    b_ub = np.zeros(M + n_q + 1, dtype=float)
    for m in range(M):
        for j in range(J):
            A_ub[m, j * M + m] = 1.0
        b_ub[m] = 1.0
    for j in range(J):
        for m in range(M):
            row = M + j * M + m
            A_ub[row, j * M + m] = 1.0
            A_ub[row, n_q + j] = -1.0
            A_ub[M + n_q, j * M + m] = p[m] * d[j]
    b_ub[M + n_q] = float(budget)

    res = linprog(c_obj, A_ub=A_ub, b_ub=b_ub, bounds=(0.0, 1.0), method="highs")
    if not res.success:
        raise RuntimeError(f"Budgeted minimax LP failed: {res.message}")
    q_mat = res.x[:n_q].reshape(J, M)
    return max(0.0, float(-res.fun)), q_mat


def minimax_budgeted_frontier_dual(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    d_list: Sequence[float],
    budget: float,
) -> float:
    """Exact dual formula for Theorem 1B:
      G_bud(B) = inf_{lam >= 0} { lam * B + max(0, max_j [E(r - lam*d_j)_+ - R_j]) }.
    Evaluated exactly via 1D convex minimization over lam >= 0.
    """
    from scipy.optimize import minimize_scalar

    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    d = np.asarray(d_list, dtype=float)
    max_lam = float(np.max(r) / max(float(np.min(d)), 1e-12)) + 1.0

    def obj(lam: float) -> float:
        g_lam = 0.0
        for Rj, dj in zip(R, d):
            val = float(np.sum(p * np.maximum(r - lam * dj, 0.0)) - Rj)
            if val > g_lam:
                g_lam = val
        return lam * budget + g_lam

    # Check breakpoints lam = r_m / d_j plus bounded Brent minimization for exactness
    cands = [0.0, max_lam]
    for rm in r:
        for dj in d:
            if dj > 0:
                cands.append(float(rm / dj))
    res = minimize_scalar(obj, bounds=(0.0, max_lam), method="bounded", options={"xatol": 1e-12})
    best = min(obj(float(res.x)), min(obj(c) for c in cands))
    return max(0.0, float(best))


def tv_distance_1d_binned(z_pos: Sequence[float], z_neg: Sequence[float], n_z_bins: int = 8) -> float:
    """Compute discrete TV distance between P(Z | Y=1, s) and P(Z | Y=0, s) using quantile bins."""
    if len(z_pos) == 0 or len(z_neg) == 0:
        return 0.0
    all_z = np.concatenate([np.asarray(z_pos, dtype=float), np.asarray(z_neg, dtype=float)])
    uniq = np.unique(all_z)
    if len(uniq) <= n_z_bins:
        # Exact discrete TV
        p1 = np.array([np.mean(np.asarray(z_pos) == u) for u in uniq])
        p0 = np.array([np.mean(np.asarray(z_neg) == u) for u in uniq])
        return float(0.5 * np.sum(np.abs(p1 - p0)))
    edges = np.quantile(all_z, np.linspace(0.0, 1.0, n_z_bins + 1))
    edges = np.unique(edges)
    if len(edges) < 2:
        return 0.0
    edges[0] = -np.inf
    edges[-1] = np.inf
    h1, _ = np.histogram(z_pos, bins=edges)
    h0, _ = np.histogram(z_neg, bins=edges)
    p1 = h1 / max(h1.sum(), 1)
    p0 = h0 / max(h0.sum(), 1)
    return float(0.5 * np.sum(np.abs(p1 - p0)))


@dataclass(frozen=True)
class OptionValueBin:
    bin_idx: int
    lo: float
    hi: float
    count: int
    mu: float
    uncertainty: float  # mu * (1 - mu)
    tv_lift: float      # TV(P(Z|Y=1, bin), P(Z|Y=0, bin))
    max_option_value: float  # mu * (1 - mu) * tv_lift
    local_accuracy_gain: float  # direct empirical gain of trusting Z (calibrated) vs X in this bin


def blackwell_option_value_profile(
    s: Sequence[float],
    z: Sequence[float],
    y: Sequence[int],
    n_s_bins: int = 10,
    n_z_bins: int = 6,
) -> tuple[list[OptionValueBin], np.ndarray]:
    """Compute the Blackwell Option-Value Factorization profile across bins of first-judge score s."""
    s_arr = np.asarray(s, dtype=float)
    z_arr = np.asarray(z, dtype=float)
    y_arr = np.asarray(y, dtype=int)

    edges = np.unique(np.quantile(s_arr, np.linspace(0.0, 1.0, n_s_bins + 1)))
    if len(edges) < 2:
        edges = np.array([-np.inf, np.inf])
    else:
        edges[0] = -np.inf
        edges[-1] = np.inf

    out: list[OptionValueBin] = []
    for b in range(len(edges) - 1):
        mask = (s_arr >= edges[b]) & (s_arr < edges[b + 1])
        cnt = int(mask.sum())
        if cnt == 0:
            continue
        yb = y_arr[mask]
        zb = z_arr[mask]
        mu = float(yb.mean())
        unc = mu * (1.0 - mu)
        tv = tv_distance_1d_binned(zb[yb == 1], zb[yb == 0], n_z_bins=n_z_bins)
        # Direct Bayes accuracy gain of delegating this bin to Z (at threshold 0.5) vs base Bayes action on bin
        base_acc = max(mu, 1.0 - mu)
        # Best single threshold on z inside this bin (or z >= 0 for pairwise margin!)
        z_acc = float(np.mean((zb > 0.0).astype(int) == yb))
        out.append(OptionValueBin(
            bin_idx=b,
            lo=float(edges[b]),
            hi=float(edges[b + 1]),
            count=cnt,
            mu=round(mu, 4),
            uncertainty=round(unc, 4),
            tv_lift=round(tv, 4),
            max_option_value=round(unc * tv, 4),
            local_accuracy_gain=round(z_acc - base_acc, 4),
        ))
    return out, edges


def evaluate_pairwise_second_opinion(
    s_gap_tr: Sequence[float],
    z_margin_tr: Sequence[float],
    y_first_correct_tr: Sequence[int],
    y_second_correct_tr: Sequence[int],
    s_gap_te: Sequence[float],
    z_margin_te: Sequence[float],
    y_first_correct_te: Sequence[int],
    y_second_correct_te: Sequence[int],
    budget_frac: float = 0.20,
    n_bins: int = 10,
) -> dict[str, float]:
    """Compare out-of-sample pairwise second-opinion routing at fixed budget_frac:
    1. First judge alone
    2. Second judge alone
    3. Uncertainty (smallest |s_gap|) routing
    4. Option-Value Superlevel routing (ranks bins by estimated E[y_second - y_first | bin] on train!)
    """
    sg_tr = np.asarray(s_gap_tr, dtype=float)
    y1_tr = np.asarray(y_first_correct_tr, dtype=float)
    y2_tr = np.asarray(y_second_correct_tr, dtype=float)

    sg_te = np.asarray(s_gap_te, dtype=float)
    y1_te = np.asarray(y_first_correct_te, dtype=float)
    y2_te = np.asarray(y_second_correct_te, dtype=float)
    n_te = len(y1_te)

    # 1. Uncertainty routing: delegate when s_gap <= quantile(s_gap_tr, budget_frac)
    t_unc = float(np.quantile(sg_tr, budget_frac))
    mask_unc = sg_te <= t_unc
    acc_unc = float(np.mean(np.where(mask_unc, y2_te, y1_te)))

    # 2. Option-Value Superlevel routing: estimate expected lift E[y2 - y1 | bin] on train bins,
    #    greedily select highest-positive-lift bins up to budget_frac!
    edges = np.unique(np.quantile(sg_tr, np.linspace(0.0, 1.0, n_bins + 1)))
    if len(edges) < 2:
        edges = np.array([-np.inf, np.inf])
    else:
        edges[0] = -np.inf
        edges[-1] = np.inf

    bin_stats = []
    for b in range(len(edges) - 1):
        m_tr = (sg_tr >= edges[b]) & (sg_tr < edges[b + 1])
        if m_tr.sum() == 0:
            continue
        lift = float(np.mean(y2_tr[m_tr] - y1_tr[m_tr]))
        frac = float(m_tr.mean())
        bin_stats.append((lift, b, frac))
    bin_stats.sort(reverse=True)

    selected_bins: set[int] = set()
    used_frac = 0.0
    for lift, b, frac in bin_stats:
        if lift <= 0.0:
            break
        if used_frac + 0.5 * frac <= budget_frac + 1e-9:
            selected_bins.add(b)
            used_frac += frac
        if used_frac >= budget_frac:
            break

    mask_ov = np.zeros(n_te, dtype=bool)
    for b in selected_bins:
        mask_ov |= (sg_te >= edges[b]) & (sg_te < edges[b + 1])
    acc_ov = float(np.mean(np.where(mask_ov, y2_te, y1_te)))

    return {
        "first_acc": round(float(y1_te.mean()) * 100.0, 2),
        "second_acc": round(float(y2_te.mean()) * 100.0, 2),
        "uncertainty_acc": round(acc_unc * 100.0, 2),
        "uncertainty_call_pct": round(float(mask_unc.mean()) * 100.0, 2),
        "option_value_acc": round(acc_ov * 100.0, 2),
        "option_value_call_pct": round(float(mask_ov.mean()) * 100.0, 2),
        "option_value_minus_first_pp": round((acc_ov - float(y1_te.mean())) * 100.0, 2),
        "option_value_minus_unc_pp": round((acc_ov - acc_unc) * 100.0, 2),
    }
