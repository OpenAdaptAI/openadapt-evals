"""The Value of a Second Opinion: Minimax Leaderboard Bounds, Budgeted Concave-Envelope
Frontiers, Blackwell Option-Value Factorization, and Calibrated 2D Posterior Cascades.

Implements:
1. Theorem 1 (Minimax Leaderboard Guarantee & Menu Collapse):
   - minimax_leaderboard_guarantee_constant_price
   - minimax_leaderboard_guarantee_lp
   - full_coupling_minimax_oracle_lp (independent joint-coupling verification oracle)
2. Theorem 2 (Budgeted Minimax Frontier & Active-Contact Breaking of Menu Collapse):
   - minimax_budgeted_frontier_lp
   - minimax_budgeted_frontier_dual (exact finite-breakpoint piecewise-affine dual solver)
   - active_contact_breaking_set (exact subdifferential characterization of Menu Collapse breaking)
3. Theorem 3 (Blackwell Option-Value Factorization & Calibrated 2D Posterior Cascades):
   - blackwell_option_value_profile
   - floor_budget_mask (strict math.floor(budget * n) with deterministic tie-breaking)
   - fit_logistic_l2 / predict_logistic / brier_and_logloss
   - evaluate_2x2_factorial_binary (canonical 2x2 factorial: Uncertainty vs. Option-Value x Delegate vs. Calibrated 2D Posterior)
   - evaluate_pairwise_second_opinion
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
import math
from typing import Any, Sequence

import numpy as np
from scipy.optimize import linprog


def minimax_leaderboard_guarantee_constant_price(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    c_list: Sequence[float],
) -> tuple[float, int | None]:
    """Exact closed-form minimax guaranteed improvement for constant prices (Theorem 1):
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
    """General input-dependent-price minimax guarantee solved via exact LP (Theorem 1):
      max_{q_j(x) >= 0, sum_j q_j(x) <= 1, q_j(x) <= lam_j}
        sum_x p(x) sum_j q_j(x) (r(x) - c_j(x)) - sum_j R_j lam_j.
    c_matrix has shape (J, M) where M = len(r_x) states of X.
    """
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    C = np.asarray(c_matrix, dtype=float)
    J, M = C.shape
    n_q = J * M
    c_obj = np.zeros(n_q + J, dtype=float)
    for j in range(J):
        for m in range(M):
            c_obj[j * M + m] = -p[m] * (r[m] - C[j, m])
        c_obj[n_q + j] = R[j]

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


def full_coupling_minimax_oracle_lp(
    p_yx: np.ndarray,
    p_yz_list: Sequence[np.ndarray],
    c_list: Sequence[float],
    a: float = 1.0,
    b: float = 1.0,
) -> float:
    """Independent full-coupling minimax oracle over joint tables Q_j(y, x, z) satisfying
    exact marginal constraints sum_z Q_j(y, x, z) = P(y, x) and sum_x Q_j(y, x, z) = P(y, z).

    Directly minimizes max-policy gain:
      inf_{Q_1..Q_J in P} sup_{one-purchase pi} (R_0 - Risk(pi, Q))
      = min_{Q_j >= 0, h(x) >= 0, e_j(x,z) >= 0} sum_x h(x)
        s.t. marginal constraints on Q_j(y, x, z),
             e_j(x, z) <= a * Q_j(0, x, z),  e_j(x, z) <= b * Q_j(1, x, z),
             r_mass(x) - h(x) <= r_mass(x)  (i.e. h(x) >= 0),
             r_mass(x) - h(x) <= c_j * P(x) + sum_z e_j(x, z)  for all j, x.
    Here e_j(x, z) represents min(a Q_j(0, x, z), b Q_j(1, x, z)) (Bayes error mass at (x, z))
    and h(x) = P(x) * h_rate(x) is the guaranteed risk reduction mass at x.
    """
    p_yx = np.asarray(p_yx, dtype=float)
    assert p_yx.shape[0] == 2
    M = p_yx.shape[1]
    p_x = p_yx[0] + p_yx[1]
    r_mass = np.minimum(a * p_yx[0], b * p_yx[1])
    J = len(p_yz_list)
    K_list = [np.asarray(pz, dtype=float).shape[1] for pz in p_yz_list]

    # Variable layout:
    #   h[0..M-1]
    #   for each j: Q_j[y in {0,1}, x in M, z in K_j] (2*M*K_j vars), e_j[x in M, z in K_j] (M*K_j vars)
    offsets: list[tuple[int, int]] = []
    idx = M
    for j in range(J):
        q_off = idx
        idx += 2 * M * K_list[j]
        e_off = idx
        idx += M * K_list[j]
        offsets.append((q_off, e_off))
    n_vars = idx

    c_obj = np.zeros(n_vars, dtype=float)
    c_obj[:M] = 1.0  # minimize sum_x h(x) = E[h_rate(X)]

    # Equality constraints: marginal matching for every j
    eq_rows: list[np.ndarray] = []
    eq_rhs: list[float] = []
    for j in range(J):
        p_yz = np.asarray(p_yz_list[j], dtype=float)
        K = K_list[j]
        q_off, _ = offsets[j]
        # sum_z Q_j(y, x, z) = P(y, x)
        for y in (0, 1):
            for x in range(M):
                row = np.zeros(n_vars, dtype=float)
                base = q_off + (y * M + x) * K
                row[base : base + K] = 1.0
                eq_rows.append(row)
                eq_rhs.append(float(p_yx[y, x]))
        # sum_x Q_j(y, x, z) = P(y, z)
        for y in (0, 1):
            for z in range(K):
                row = np.zeros(n_vars, dtype=float)
                for x in range(M):
                    row[q_off + (y * M + x) * K + z] = 1.0
                eq_rows.append(row)
                eq_rhs.append(float(p_yz[y, z]))

    # Inequality constraints:
    #   e_j(x, z) - a * Q_j(0, x, z) <= 0
    #   e_j(x, z) - b * Q_j(1, x, z) <= 0
    #   -h(x) - sum_z e_j(x, z) <= c_j * P(x) - r_mass(x)
    ub_rows: list[np.ndarray] = []
    ub_rhs: list[float] = []
    for j in range(J):
        K = K_list[j]
        q_off, e_off = offsets[j]
        cj = float(c_list[j])
        for x in range(M):
            for z in range(K):
                e_idx = e_off + x * K + z
                row0 = np.zeros(n_vars, dtype=float)
                row0[e_idx] = 1.0
                row0[q_off + (0 * M + x) * K + z] = -a
                ub_rows.append(row0)
                ub_rhs.append(0.0)

                row1 = np.zeros(n_vars, dtype=float)
                row1[e_idx] = 1.0
                row1[q_off + (1 * M + x) * K + z] = -b
                ub_rows.append(row1)
                ub_rhs.append(0.0)

            row_h = np.zeros(n_vars, dtype=float)
            row_h[x] = -1.0
            row_h[e_off + x * K : e_off + (x + 1) * K] = -1.0
            ub_rows.append(row_h)
            ub_rhs.append(cj * float(p_x[x]) - float(r_mass[x]))

    bounds = [(0.0, float(r_mass[x])) for x in range(M)] + [(0.0, None)] * (n_vars - M)
    res = linprog(
        c_obj,
        A_ub=np.asarray(ub_rows, dtype=float),
        b_ub=np.asarray(ub_rhs, dtype=float),
        A_eq=np.asarray(eq_rows, dtype=float),
        b_eq=np.asarray(eq_rhs, dtype=float),
        bounds=bounds,
        method="highs",
    )
    if not res.success:
        raise RuntimeError(f"Full-coupling oracle LP failed: {res.message}")
    return max(0.0, float(res.fun))


def minimax_budgeted_frontier_lp(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    d_list: Sequence[float],
    budget: float,
) -> tuple[float, np.ndarray]:
    """Exact budgeted minimax guarantee G_bud(B) solved via LP (Theorem 2):
      max_{q_j(x) >= 0, sum_j q_j(x) <= 1, q_j(x) <= tau_j, sum_{x,j} p(x) q_j(x) d_j <= B}
        sum_{x,j} p(x) q_j(x) r(x) - sum_j R_j tau_j.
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

    A_ub = np.zeros((M + n_q + 1, n_q + J), dtype=float)
    b_ub = np.zeros(M + n_q + 1, dtype=float)
    for m in range(M):
        for j in range(J):
            A_ub[m, j * M + m] = 1.0
        b_ub[m] = 1.0
    B = float(budget)
    if B <= 0.0:
        return 0.0, np.zeros((J, M), dtype=float)
    # Normalize the spend constraint by B (not max(d)) so mixed-scale prices
    # (e.g., d = [1e-14, 1.0] at B = 5e-15) never lose precision in HiGHS.
    # Also tighten variable upper bounds to min(1.0, B / (p[m] * d[j])).
    bounds: list[tuple[float, float]] = []
    for j in range(J):
        for m in range(M):
            row = M + j * M + m
            A_ub[row, j * M + m] = 1.0
            A_ub[row, n_q + j] = -1.0
            unit_cost = p[m] * d[j]
            if unit_cost > 0.0:
                ub = min(1.0, B / unit_cost)
                # Only zero out astronomically infeasible entries where even max precision vanishes
                if unit_cost > 1e14 * B:
                    ub = 0.0
                    A_ub[M + n_q, j * M + m] = 0.0
                else:
                    A_ub[M + n_q, j * M + m] = unit_cost / B
            else:
                ub = 1.0
                A_ub[M + n_q, j * M + m] = 0.0
            bounds.append((0.0, ub))
    for _ in range(J):
        bounds.append((0.0, 1.0))
    b_ub[M + n_q] = 1.0

    res = linprog(c_obj, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(f"Budgeted minimax LP failed: {res.message}")
    q_mat = res.x[:n_q].reshape(J, M)
    realized_spend = float(np.sum(q_mat * (d[:, None] * p[None, :])))
    if realized_spend > B * (1.0 + 1e-6) + 1e-300:
        raise RuntimeError(
            f"Budgeted minimax LP violated spend budget: {realized_spend} > {B}"
        )
    return max(0.0, float(-res.fun)), q_mat


def _dual_candidate_breakpoints(
    r_asc: np.ndarray, p_asc: np.ndarray, R: np.ndarray, d: np.ndarray
) -> list[float]:
    """Enumerate all finite breakpoints of the piecewise-affine convex dual
    g(lam) = max(0, max_j [E(r - lam*d_j)_+ - R_j]) on [0, inf)."""
    J = len(R)
    P_suf = np.zeros(len(r_asc) + 1, dtype=float)
    PR_suf = np.zeros(len(r_asc) + 1, dtype=float)
    P_suf[:-1] = np.cumsum(p_asc[::-1])[::-1]
    PR_suf[:-1] = np.cumsum((p_asc * r_asc)[::-1])[::-1]

    kinks = [0.0]
    pos_r = r_asc[r_asc > 0.0]
    for dj in d:
        if dj > 0.0 and pos_r.size > 0:
            kinks.extend((pos_r / dj).tolist())
    taus = np.unique(np.asarray(kinks, dtype=float))

    cands = taus.tolist()
    for k in range(len(taus) - 1):
        lo, hi = float(taus[k]), float(taus[k + 1])
        mid = 0.5 * (lo + hi)
        if not (lo < mid < hi):
            continue
        a = np.empty(J, dtype=float)
        s = np.empty(J, dtype=float)
        for j in range(J):
            if d[j] == 0.0:
                a[j] = PR_suf[0] - R[j]
                s[j] = 0.0
            else:
                idx = int(np.searchsorted(r_asc, mid * d[j], side="right"))
                a[j] = PR_suf[idx] - R[j]
                s[j] = d[j] * P_suf[idx]
                if s[j] > 0.0:
                    lam_zero = a[j] / s[j]
                    if lo < lam_zero < hi:
                        cands.append(float(lam_zero))
        for j1 in range(J):
            for j2 in range(j1 + 1, J):
                ds = s[j1] - s[j2]
                if ds != 0.0:
                    lam_int = (a[j1] - a[j2]) / ds
                    if lo < lam_int < hi:
                        cands.append(float(lam_int))
    return cands


def minimax_budgeted_frontier_dual(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    d_list: Sequence[float],
    budget: float,
) -> float:
    """Exact finite-breakpoint evaluation of Theorem 2's dual:
      G_bud(B) = min_{lam >= 0} { lam * B + max(0, max_j [E(r - lam * d_j)_+ - R_j]) }.
    No numerical scalar minimization and no artificial denominator floor.
    """
    B = float(budget)
    if B < 0.0:
        raise ValueError(f"budget must be nonnegative, got {B}")
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    d = np.asarray(d_list, dtype=float)
    if len(R) == 0:
        return 0.0
    if np.any(d < 0.0):
        raise ValueError("costs d_list must be nonnegative")

    order = np.argsort(r)
    r_asc = r[order]
    p_asc = p[order]
    cands = _dual_candidate_breakpoints(r_asc, p_asc, R, d)

    def obj(lam: float) -> float:
        g_lam = 0.0
        for Rj, dj in zip(R, d):
            val = float(np.sum(p * np.maximum(r - lam * dj, 0.0)) - Rj)
            if val > g_lam:
                g_lam = val
        return lam * B + g_lam

    best = min(obj(c) for c in cands)
    return max(0.0, float(best))


def active_contact_breaks_menu_collapse(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    d_list: Sequence[float],
    budget: float,
    tol: float = 1e-10,
) -> tuple[bool, float | None, tuple[int, int] | None]:
    """Check Theorem 2 Part 3's exact active-contact characterization (scale-invariant):
    Menu Collapse strictly breaks at B iff there exists lam > 0 with g(lam) > 0 such that
      B in conv(U_{j in A_lam} I_j(lam)) \\ U_{j in A_lam} I_j(lam),
    where A_lam = {j : g_j(lam) = g(lam)} and I_j(lam) = [d_j P(r > lam d_j), d_j P(r >= lam d_j)].
    Normalizes price/budget scale before comparing contacts so arbitrary positive units are exact.
    Returns (breaks, witnessing_lam_in_original_units, (j1, j2) bracketing specialists or None).
    """
    B_raw = float(budget)
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    R = np.asarray(R_list, dtype=float)
    d_raw = np.asarray(d_list, dtype=float)
    if len(R) < 2 or B_raw <= 0.0:
        return False, None, None
    scale = float(max(np.max(d_raw), B_raw))
    if scale <= 0.0:
        return False, None, None

    # Normalize prices and budget by scale (g(lam_raw) = g_norm(lam_raw * scale) identically!)
    d = d_raw / scale
    B = B_raw / scale
    r_scale = float(max(np.max(np.abs(r)), 1.0))
    g_tol = tol * r_scale
    b_tol = tol

    order = np.argsort(r)
    cands = _dual_candidate_breakpoints(r[order], p[order], R, d)

    for lam in cands:
        if lam <= tol * r_scale:
            continue
        g_vals = np.array([max(0.0, float(np.sum(p * np.maximum(r - lam * dj, 0.0)) - Rj)) for Rj, dj in zip(R, d)])
        g_max = float(np.max(g_vals))
        if g_max <= g_tol:
            continue
        active = [j for j in range(len(R)) if g_max - g_vals[j] <= g_tol]
        if len(active) < 2:
            continue
        intervals: list[tuple[float, float, int]] = []
        for j in active:
            thresh = lam * d[j]
            lo_j = float(d[j] * np.sum(p[r > thresh + g_tol]))
            hi_j = float(d[j] * np.sum(p[r >= thresh - g_tol]))
            intervals.append((lo_j, hi_j, j))
        conv_lo = min(iv[0] for iv in intervals)
        conv_hi = max(iv[1] for iv in intervals)
        if not (conv_lo + b_tol < B < conv_hi - b_tol):
            continue
        if any(lo_j - b_tol <= B <= hi_j + b_tol for lo_j, hi_j, _ in intervals):
            continue
        below = [iv for iv in intervals if iv[1] < B - b_tol]
        above = [iv for iv in intervals if iv[0] > B + b_tol]
        if below and above:
            j1 = max(below, key=lambda iv: iv[1])[2]
            j2 = min(above, key=lambda iv: iv[0])[2]
            return True, float(lam / scale), (j1, j2)
    return False, None, None


def adaptive_cascade_collapse_common_price(
    r_x: Sequence[float],
    p_x: Sequence[float],
    R_list: Sequence[float],
    c: float,
) -> float:
    """Exact minimax guaranteed risk reduction for arbitrary-depth adaptive cascades at
    common per-call price c >= 0 (Corollary 1):
      G_adapt(c) = max(0, E[(r(X) - c)_+] - min_j R_j).
    """
    r = np.asarray(r_x, dtype=float)
    p = np.asarray(p_x, dtype=float)
    p = p / p.sum()
    if len(R_list) == 0:
        return 0.0
    return max(0.0, float(np.sum(p * np.maximum(r - float(c), 0.0)) - min(float(v) for v in R_list)))


def linial_nisan_small_menu_bound(J: int, k: int) -> tuple[float, np.ndarray]:
    """Exact optimal worst-case ambiguity ratio C_{J,k} for order-k small-menu reports (Theorem 4):
      C_{J,k} = min_{deg(p) <= k, p(0) = 0} { C : 1 <= p(n) <= C for n = 1..J }.
    Solved exactly via HiGHS LP in binomial basis p(n) = sum_{s=1}^k c_s * binom(n, s).
    Returns (C_{J,k}, polynomial_coeffs_in_binomial_basis).
    """
    if J < 1 or k < 1 or k > J:
        raise ValueError(f"Require 1 <= k <= J, got J={J}, k={k}")
    # Variables: [c_1..c_k, C]
    c_obj = np.zeros(k + 1, dtype=float)
    c_obj[k] = 1.0
    # Constraints for n = 1..J:
    #   -p(n) <= -1  (i.e. p(n) >= 1)
    #    p(n) - C <= 0  (i.e. p(n) <= C)
    A_ub = np.zeros((2 * J, k + 1), dtype=float)
    b_ub = np.zeros(2 * J, dtype=float)
    for idx, n_val in enumerate(range(1, J + 1)):
        for s in range(1, k + 1):
            b_ns = float(math.comb(n_val, s))
            A_ub[idx, s - 1] = -b_ns
            A_ub[J + idx, s - 1] = b_ns
        b_ub[idx] = -1.0
        A_ub[J + idx, k] = -1.0
        b_ub[J + idx] = 0.0
    bounds = [(None, None)] * k + [(1.0, None)]
    res = linprog(c_obj, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(f"Linial-Nisan LP failed: {res.message}")
    return float(res.x[k]), res.x[:k].copy()


def floor_budget_mask(scores: Sequence[float], budget: float, seed: int = 2027) -> np.ndarray:
    """Select EXACT rational floor(budget * n) lowest-score items with deterministic tie-breaking."""
    sc = np.asarray(scores, dtype=float)
    n = len(sc)
    k = int((Decimal(str(budget)) * Decimal(n)).to_integral_value(rounding=ROUND_FLOOR))
    if k <= 0:
        return np.zeros(n, dtype=bool)
    if k >= n:
        return np.ones(n, dtype=bool)
    rng = np.random.default_rng(seed)
    tie_break = rng.random(n)
    order = np.lexsort((tie_break, sc))
    mask = np.zeros(n, dtype=bool)
    mask[order[:k]] = True
    return mask


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def fit_logistic_l2(X: np.ndarray, y: np.ndarray, l2: float = 1e-2, max_iter: int = 25) -> np.ndarray:
    """Exact L2-regularized Newton-Raphson logistic regression (unpenalized intercept)."""
    n, d = X.shape
    Xb = np.column_stack([np.ones(n, dtype=float), X])
    w = np.zeros(d + 1, dtype=float)
    reg = np.eye(d + 1, dtype=float) * l2
    reg[0, 0] = 1e-8
    for _ in range(max_iter):
        p = _sigmoid(Xb @ w)
        g = Xb.T @ (p - y) + reg @ w
        W = np.maximum(p * (1.0 - p), 1e-9)
        H = (Xb.T * W) @ Xb + reg
        try:
            step = np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(H, g, rcond=None)[0]
        w -= step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return w


def predict_logistic(X: np.ndarray, w: np.ndarray) -> np.ndarray:
    Xb = np.column_stack([np.ones(len(X), dtype=float), X])
    return _sigmoid(Xb @ w)


def brier_and_logloss(p: Sequence[float], y: Sequence[float]) -> tuple[float, float]:
    p_c = np.clip(np.asarray(p, dtype=float), 1e-6, 1.0 - 1e-6)
    y_a = np.asarray(y, dtype=float)
    brier = float(np.mean((p_c - y_a) ** 2))
    ll = float(-np.mean(y_a * np.log(p_c) + (1.0 - y_a) * np.log(1.0 - p_c)))
    return brier, ll


def tv_distance_1d_binned(z_pos: Sequence[float], z_neg: Sequence[float], n_z_bins: int = 8) -> float:
    """Compute discrete TV distance between P(Z | Y=1, s) and P(Z | Y=0, s) using quantile bins."""
    if len(z_pos) == 0 or len(z_neg) == 0:
        return 0.0
    all_z = np.concatenate([np.asarray(z_pos, dtype=float), np.asarray(z_neg, dtype=float)])
    uniq = np.unique(all_z)
    if len(uniq) <= n_z_bins:
        p1 = np.array([np.mean(np.asarray(z_pos) == u) for u in uniq])
        p0 = np.array([np.mean(np.asarray(z_neg) == u) for u in uniq])
        return float(0.5 * np.sum(np.abs(p1 - p0)))
    edges = np.unique(np.quantile(all_z, np.linspace(0.0, 1.0, n_z_bins + 1)))
    if len(edges) < 2:
        return 0.0
    edges[0], edges[-1] = -np.inf, np.inf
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
    uncertainty: float
    tv_lift: float
    max_option_value: float
    local_accuracy_gain: float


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
        edges[0], edges[-1] = -np.inf, np.inf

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
        base_acc = max(mu, 1.0 - mu)
        z_acc = float(np.mean((zb > 0.0).astype(int) == yb))
        out.append(OptionValueBin(
            bin_idx=b, lo=float(edges[b]), hi=float(edges[b + 1]), count=cnt,
            mu=round(mu, 4), uncertainty=round(unc, 4), tv_lift=round(tv, 4),
            max_option_value=round(unc * tv, 4), local_accuracy_gain=round(z_acc - base_acc, 4),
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
    seed: int = 2027,
) -> dict[str, float]:
    """Compare out-of-sample pairwise second-opinion routing at strict floor(budget_frac * n_te):
    1. First judge alone
    2. Second judge alone
    3. Fixed Uncertainty routing (strict floor budget)
    4. Option-Value Superlevel routing (strict floor budget)
    """
    sg_tr = np.asarray(s_gap_tr, dtype=float)
    y1_tr = np.asarray(y_first_correct_tr, dtype=float)
    y2_tr = np.asarray(y_second_correct_tr, dtype=float)

    sg_te = np.asarray(s_gap_te, dtype=float)
    y1_te = np.asarray(y_first_correct_te, dtype=float)
    y2_te = np.asarray(y_second_correct_te, dtype=float)
    n_te = len(y1_te)
    max_k = int((Decimal(str(budget_frac)) * Decimal(n_te)).to_integral_value(rounding=ROUND_FLOOR))

    mask_unc = floor_budget_mask(sg_te, budget_frac, seed=seed)
    acc_unc = float(np.mean(np.where(mask_unc, y2_te, y1_te)))

    edges = np.unique(np.quantile(sg_tr, np.linspace(0.0, 1.0, n_bins + 1)))
    if len(edges) < 2:
        edges = np.array([-np.inf, np.inf])
    else:
        edges[0], edges[-1] = -np.inf, np.inf
    n_b = len(edges) - 1

    bin_lifts = np.full(n_b, -1e9)
    for b in range(n_b):
        m_tr = (sg_tr >= edges[b]) & (sg_tr < edges[b + 1])
        if m_tr.sum() > 0:
            bin_lifts[b] = float(np.mean(y2_tr[m_tr] - y1_tr[m_tr]))

    te_bins = np.clip(np.searchsorted(edges[1:-1], sg_te, side="right"), 0, n_b - 1)
    te_scores = bin_lifts[te_bins]
    pos_idx = np.where(te_scores > 0.0)[0]
    mask_ov = np.zeros(n_te, dtype=bool)
    if len(pos_idx) > 0 and max_k > 0:
        if len(pos_idx) <= max_k:
            mask_ov[pos_idx] = True
        else:
            rng = np.random.default_rng(seed)
            tb = rng.random(len(pos_idx))
            order = np.lexsort((tb, sg_te[pos_idx], -te_scores[pos_idx]))
            mask_ov[pos_idx[order[:max_k]]] = True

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


def solve_aligned_table_policy(
    w_h: Sequence[float],
    D_hj: Sequence[Sequence[float]],
    budget: float,
    c_hj: Sequence[Sequence[float]] | None = None,
    submenu: Sequence[int] | None = None,
) -> tuple[float, float, np.ndarray]:
    """Leaderboard 2.0 reference solver for an aligned cell-by-partner table (Theorem 4):
      max_{q_{hj} >= 0}  sum_{h, j in A} w_h q_{hj} D_{hj}
      s.t.               sum_{j in A} q_{hj} <= 1              for all h
                         sum_{h, j in A} w_h q_{hj} c_{hj} <= budget
    Supports signed gains D_{hj} (automatically abstaining on negative cells) and
    either unit costs (c_hj=None) or heterogeneous conditional escalated-case costs c_hj.
    Returns (optimal_gain, realized_spend, q_matrix of shape (H, J)).
    """
    w = np.asarray(w_h, dtype=float)
    w = w / w.sum()
    D = np.asarray(D_hj, dtype=float)
    H, J = D.shape
    C = np.ones((H, J), dtype=float) if c_hj is None else np.asarray(c_hj, dtype=float)
    if C.shape != (H, J):
        raise ValueError(f"c_hj shape {C.shape} must match D_hj shape {(H, J)}")
    active = list(range(J)) if submenu is None else [int(j) for j in submenu]
    B = float(budget)
    if not active or B < 0.0:
        return 0.0, 0.0, np.zeros((H, J), dtype=float)
    if B == 0.0:
        # At zero budget, free actions (c_{hj} == 0) with positive gain are still feasible!
        q_full = np.zeros((H, J), dtype=float)
        for h in range(H):
            free_pos = [(D[h, j], j) for j in active if C[h, j] == 0.0 and D[h, j] > 0.0]
            if free_pos:
                _, best_j = max(free_pos)
                q_full[h, best_j] = 1.0
        opt_gain = float(np.sum(w[:, None] * q_full * D))
        return opt_gain, 0.0, q_full

    n_a = len(active)
    n_vars = H * n_a
    c_obj = np.zeros(n_vars, dtype=float)
    A_ub = np.zeros((H + 1, n_vars), dtype=float)
    b_ub = np.zeros(H + 1, dtype=float)
    bounds: list[tuple[float, float]] = []

    for h in range(H):
        b_ub[h] = 1.0
        for idx_a, j in enumerate(active):
            col = h * n_a + idx_a
            c_obj[col] = -w[h] * D[h, j]
            A_ub[h, col] = 1.0
            unit_cost = w[h] * C[h, j]
            if unit_cost > 0.0:
                ub = min(1.0, B / unit_cost)
                if unit_cost > 1e14 * B:
                    ub = 0.0
                    A_ub[H, col] = 0.0
                else:
                    A_ub[H, col] = unit_cost / B
            else:
                ub = 1.0
                A_ub[H, col] = 0.0
            bounds.append((0.0, ub))
    b_ub[H] = 1.0

    res = linprog(c_obj, A_ub=A_ub, b_ub=b_ub, bounds=bounds, method="highs")
    if not res.success:
        raise RuntimeError(f"Aligned table LP failed: {res.message}")

    q_full = np.zeros((H, J), dtype=float)
    q_sub = res.x.reshape(H, n_a)
    for idx_a, j in enumerate(active):
        q_full[:, j] = q_sub[:, idx_a]

    opt_gain = float(np.sum(w[:, None] * q_full * D))
    realized_spend = float(np.sum(w[:, None] * q_full * C))
    if realized_spend > B * (1.0 + 1e-6) + 1e-300:
        raise RuntimeError(
            f"Aligned table LP violated spend budget: {realized_spend} > {B}"
        )
    return opt_gain, realized_spend, q_full


def menu_compression_gamma_k(
    w_h: Sequence[float],
    D_hj: Sequence[Sequence[float]],
    k: int = 1,
    *,
    exact: bool = True,
) -> tuple[float, tuple[int, ...]]:
    """Worst-budget loss Gamma_k from retaining at most k specialists under
    equal positive cell charges (Corollary 2 / Theorem 5 compression diagnostic):
      Gamma_k = min_{|S| <= k} sum_h w_h [max_j D_{hj}^+ - max_{j in S} D_{hj}^+].

    Exactness guarantees:
    - k <= 0, k >= J, H == 0, or J == 0: O(H * J) exact.
    - k == 1: O(H * J) exact.
    - comb(J, k) <= 50,000: exact brute-force enumeration.
    - comb(J, k) > 50,000 and exact=True: solves the exact facility-location MILP
      via scipy.optimize.milp (HiGHS). Raises RuntimeError if scipy.optimize.milp
      is unavailable or fails to find an optimal solution.
    - exact=False: returns a deduplicated greedy submodular upper bound on Gamma_k.
    Returns (gamma_k, best_subset_indices).
    """
    from itertools import combinations
    from math import comb

    w = np.asarray(w_h, dtype=float)
    D_pos = np.maximum(0.0, np.asarray(D_hj, dtype=float))
    if D_pos.ndim != 2:
        raise ValueError(f"D_hj must be 2D (H, J), got shape {D_pos.shape}")
    H, J = D_pos.shape
    if H == 0 or J == 0:
        return 0.0, ()
    w_sum = float(w.sum())
    if w_sum <= 0.0:
        raise ValueError("w_h must have strictly positive sum")
    w = w / w_sum

    full_max = np.max(D_pos, axis=1)
    full_val = float(np.sum(w * full_max))

    if k <= 0:
        return max(0.0, full_val), ()
    if k >= J:
        return 0.0, tuple(range(J))

    if k == 1:
        vals = w @ D_pos  # shape (J,)
        best_j = int(np.argmax(vals))
        return max(0.0, full_val - float(vals[best_j])), (best_j,)

    if exact and comb(J, k) <= 50000:
        best_val = -1.0
        best_sub: tuple[int, ...] = tuple(range(k))
        for sub in combinations(range(J), k):
            v = float(np.sum(w * np.max(D_pos[:, sub], axis=1)))
            if v > best_val:
                best_val = v
                best_sub = sub
        return max(0.0, full_val - best_val), best_sub

    if exact:
        try:
            from scipy.optimize import Bounds, LinearConstraint, milp
            from scipy.sparse import csc_matrix
        except ImportError as exc:
            raise RuntimeError(
                f"Exact Gamma_k with comb({J}, {k}) > 50000 requires scipy.optimize.milp "
                "(pass exact=False for a greedy upper bound)."
            ) from exc

        # Variables: z_0..z_{J-1} (binary), x_{h,j} (continuous in [0,1]) for h in [H], j in [J]
        # Maximize sum_{h,j} (w_h * D_pos[h,j] / scale) * x_{h,j}
        # Normalize objective coefficients so tiny-scale gains (e.g. 1e-6) do not fall below
        # HiGHS feasibility/optimality tolerances.
        weighted = w[:, None] * D_pos
        obj_scale = float(np.max(weighted))
        if obj_scale <= 0.0:
            return 0.0, tuple(range(k))
        n_x = H * J
        n_vars = J + n_x
        c = np.zeros(n_vars, dtype=float)
        c[J:] = -(weighted / obj_scale).ravel()

        rows: list[int] = []
        cols: list[int] = []
        data: list[float] = []
        ub_list: list[float] = []
        row_idx = 0

        # sum_j z_j <= k
        for j in range(J):
            rows.append(row_idx)
            cols.append(j)
            data.append(1.0)
        ub_list.append(float(k))
        row_idx += 1

        # sum_j x_{h,j} <= 1 for each h
        for h in range(H):
            base = J + h * J
            for j in range(J):
                rows.append(row_idx)
                cols.append(base + j)
                data.append(1.0)
            ub_list.append(1.0)
            row_idx += 1

        # x_{h,j} - z_j <= 0 for each (h, j)
        for h in range(H):
            base = J + h * J
            for j in range(J):
                rows.extend((row_idx, row_idx))
                cols.extend((base + j, j))
                data.extend((1.0, -1.0))
                ub_list.append(0.0)
                row_idx += 1

        A = csc_matrix((data, (rows, cols)), shape=(row_idx, n_vars))
        integrality = np.zeros(n_vars, dtype=int)
        integrality[:J] = 1
        res = milp(
            c=c,
            integrality=integrality,
            bounds=Bounds(np.zeros(n_vars), np.ones(n_vars)),
            constraints=LinearConstraint(A, -np.inf, np.array(ub_list)),
        )
        if not res.success or res.x is None:
            raise RuntimeError(f"Exact MILP for Gamma_k failed: {res.message}")
        chosen = tuple(sorted(j for j in range(J) if res.x[j] > 0.5))
        if len(chosen) < k:
            for j in range(J):
                if j not in chosen:
                    chosen = tuple(sorted(chosen + (j,)))
                    if len(chosen) == k:
                        break
        opt_val = float(np.sum(w * np.max(D_pos[:, chosen], axis=1))) if chosen else 0.0
        return max(0.0, full_val - opt_val), chosen

    # Deduplicated greedy submodular maximization upper bound (exact=False)
    chosen_list: list[int] = []
    chosen_set: set[int] = set()
    cur_max = np.zeros(H, dtype=float)
    for _ in range(k):
        best_j = -1
        best_gain = -1.0
        for j in range(J):
            if j in chosen_set:
                continue
            val = float(np.sum(w * np.maximum(cur_max, D_pos[:, j])))
            if val > best_gain:
                best_gain = val
                best_j = j
        chosen_list.append(best_j)
        chosen_set.add(best_j)
        cur_max = np.maximum(cur_max, D_pos[:, best_j])
    return max(0.0, full_val - float(np.sum(w * cur_max))), tuple(sorted(chosen_list))


def adaptive_price_ratio_bound(rho: float, kappa: float) -> float:
    """Sharp universal upper bound on G_seq(B) - G_1(B) for arbitrary-depth adaptive
    querying under heterogeneous positive prices with within-state price ratio
    kappa = max_x [max_j d_j(x) / min_j d_j(x)] >= 1 and max binary Bayes risk
    rho = ab / (a + b) > 0:
        G_seq(B) - G_1(B) <= (rho / 4) * (1 - 1 / kappa).
    """
    rho_f = float(rho)
    kappa_f = float(kappa)
    if not np.isfinite(rho_f) or rho_f < 0.0:
        raise ValueError(f"rho must be finite and nonnegative, got {rho}")
    if np.isnan(kappa_f) or kappa_f < 1.0 - 1e-12:
        raise ValueError(f"kappa must be >= 1 (or +inf), got {kappa}")
    if np.isinf(kappa_f):
        return 0.25 * rho_f
    k = max(1.0, kappa_f)
    return 0.25 * rho_f * (1.0 - 1.0 / k)


def identifiability_certificate_interval(
    A: Sequence[Sequence[float]],
    v: Sequence[float],
    delta: float = 0.5,
) -> tuple[float, float, float, np.ndarray]:
    """Exact identifiability interval for policy contrast v under [1-delta, 1+delta]
    reweightings preserving all reported summary columns A (A^T z = 0, ||z||_inf <= 1):
        [bar_v - radius, bar_v + radius],  where radius = (delta / n) * max_{A^T z = 0, |z|<=1} v^T z.
    Normalizes nonzero columns of A before solving and verifies equality residuals.
    Returns (bar_v, lo, hi, z_opt).
    """
    from scipy.optimize import linprog

    A_mat = np.asarray(A, dtype=float)
    v_vec = np.asarray(v, dtype=float).reshape(-1)
    n = len(v_vec)
    if A_mat.ndim != 2 or A_mat.shape[0] != n:
        raise ValueError(f"A must have shape (n, m) with n={n}, got {A_mat.shape}")
    if not np.all(np.isfinite(A_mat)):
        raise ValueError("A must contain only finite values")
    if not np.all(np.isfinite(v_vec)):
        raise ValueError("v must contain only finite values")
    if not (0.0 <= delta <= 1.0) or not np.isfinite(delta):
        raise ValueError(f"delta must be finite in [0, 1], got {delta}")
    bar_v = float(np.mean(v_vec))
    if delta == 0.0 or n == 0:
        return bar_v, bar_v, bar_v, np.zeros(n, dtype=float)

    v_scale = float(np.max(np.abs(v_vec)))
    if v_scale == 0.0:
        return bar_v, bar_v, bar_v, np.zeros(n, dtype=float)
    v_norm = v_vec / v_scale

    # Always enforce probability normalization (1^T z = 0) so w^+ = (1 + delta z)/n sums to 1
    # even if the caller did not include an explicit constant-ones column in A.
    A_with_ones = np.column_stack([np.ones(n, dtype=float), A_mat])

    # Normalize each nonzero column of A by its infinity norm so tiny-scale columns (e.g. 1e-12)
    # cannot slip below HiGHS primal feasibility tolerances.
    col_norms = np.max(np.abs(A_with_ones), axis=0)
    nz = col_norms > 0.0
    A_norm = A_with_ones[:, nz] / col_norms[nz]

    res = linprog(
        c=-v_norm,
        A_eq=A_norm.T,
        b_eq=np.zeros(A_norm.shape[1], dtype=float),
        bounds=(-1.0, 1.0),
        method="highs",
    )
    if not res.success or res.x is None:
        raise RuntimeError(f"Identifiability LP failed: {res.message}")
    z_opt = np.asarray(res.x, dtype=float)
    max_resid = float(np.max(np.abs(A_norm.T @ z_opt)))
    if max_resid > 1e-7:
        raise RuntimeError(f"Identifiability LP violated normalized equality constraints: max_resid={max_resid}")
    radius = (float(delta) / n) * float(v_vec @ z_opt)
    radius = max(0.0, radius)
    return bar_v, bar_v - radius, bar_v + radius, z_opt
