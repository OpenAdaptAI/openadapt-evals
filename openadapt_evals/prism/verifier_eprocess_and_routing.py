"""Exact O(L) Upper-Hull Certification, Composite-Hull Betting E-Processes,
and Cost-Sensitive Interval Routing DP for AI Verifiers & Reward Models.

Implements:
1. exact_upper_hull_margin: O(L) exact rational matched-volume margin D(y) via
   integer Andrew's monotone chain (no O(L^2) contrast enumeration).
2. composite_hull_eprocess: Anytime-valid game-theoretic betting e-process for the
   composite hull null H0: exists b in P_K with E[(a - b)^T Y] <= 0. By concavity
   of log E_t(b) in b over P_K, the infimum over the uncountable hull P_K is
   attained exactly at the finite two-policy vertices.
3. fit_interval_router / evaluate_interval_router: Exact O(n^2 + L^2) dynamic
   program for learning cost-sensitive score intervals where a second judge is
   invoked only when the approval boundary falls inside a reranked interval.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
import math
from typing import Any, Sequence

from openadapt_evals.prism.verifier_certifier import (
    extreme_contrasts,
    threshold_library,
)


def exact_upper_hull_margin(
    a: Sequence[int],
    y: Sequence[int],
    scores: Sequence[float],
) -> Fraction:
    """Compute exact rational D(y) = min_{b in P_K} (a - b)^T y in O(n log n + L) time.

    Uses exact integer Pool-Adjacent-Violators (Andrew's upper concave hull) over
    score-sorted blocks rather than O(L^2) contrast enumeration.
    """
    n = len(a)
    if not (len(y) == n and len(scores) == n):
        raise ValueError("a, y, scores must have identical length")
    K = sum(int(v) for v in a)
    tp_a = sum(int(ai) * int(yi) for ai, yi in zip(a, y))

    # Group by score descending
    by_s: dict[float, list[int]] = defaultdict(list)
    for s, yi in zip(scores, y):
        by_s[float(s)].append(int(yi))

    # Upper concave hull via Pool-Adjacent-Violators on (block_size, block_tp)
    hull_blocks: list[tuple[int, int]] = []
    for s in sorted(by_s.keys(), reverse=True):
        bn = len(by_s[s])
        btp = sum(by_s[s])
        while hull_blocks and hull_blocks[-1][1] * bn <= btp * hull_blocks[-1][0]:
            pn, ptp = hull_blocks.pop()
            bn += pn
            btp += ptp
        hull_blocks.append((bn, btp))

    # Evaluate exact upper hull at volume K
    cum_n = 0
    cum_tp = 0
    for bn, btp in hull_blocks:
        if K <= cum_n + bn:
            rem = K - cum_n
            hull_tp = Fraction(cum_tp, 1) + Fraction(rem * btp, bn)
            return Fraction(tp_a, 1) - hull_tp
        cum_n += bn
        cum_tp += btp
    return Fraction(tp_a - cum_tp, 1)


@dataclass(frozen=True)
class EProcessResult:
    alpha: float
    threshold: float
    final_evalue: float
    max_evalue: float
    rejected: bool
    stopping_step: int | None
    n_steps: int
    n_vertices: int
    wealth_trajectory: list[float]


def composite_hull_eprocess(
    a: Sequence[int],
    y: Sequence[int],
    scores: Sequence[float],
    order: Sequence[int] | None = None,
    tasks: Sequence[str] | None = None,
    alpha: float = 0.05,
    max_bet: float = 0.5,
    n_score_bins: int | None = None,
) -> EProcessResult:
    """Anytime-valid composite-hull betting e-process with exact two-policy vertex reduction.

    Tests H0: exists b in P_K such that E[(a - b) * Y] <= 0.
    For each step t = 1..T (either single trajectories or task clusters), each extreme
    vertex (d, q) defines a bounded zero-or-negative-mean payoff Z_t(d, q) in [-1, 1]
    under H0. With an F_{t-1}-predictable bet lambda_t in [0, max_bet],
      E_t = min_{(d,q) in C} prod_{s=1}^t (1 + lambda_s * Z_s(d, q))
    is a valid e-process (by concavity of log E_t(b) in b over P_K, the infimum over
    the entire convex hull P_K is attained exactly at the finite vertex set C).
    """
    n = len(a)
    if n_score_bins is not None and len(set(scores)) > n_score_bins:
        # Quantile-bin continuous scores so comparator library size L <= n_score_bins
        sorted_s = sorted(scores)
        edges = [sorted_s[int(i * (n - 1) / n_score_bins)] for i in range(n_score_bins + 1)]
        binned = []
        for sv in scores:
            # Find highest bin index
            lo, hi = 0, n_score_bins
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if edges[mid] <= sv:
                    lo = mid
                else:
                    hi = mid - 1
            binned.append(float(lo))
        lib_scores = binned
    else:
        lib_scores = [float(s) for s in scores]

    lib = threshold_library(lib_scores)
    cons = extreme_contrasts(a, lib)
    # Build step groups (individual rows or task clusters)
    if tasks is None:
        seq = list(order) if order is not None else list(range(n))
        groups = [[i] for i in seq]
    else:
        by_t: dict[str, list[int]] = defaultdict(list)
        seq = list(order) if order is not None else list(range(n))
        t_order: list[str] = []
        seen_t: set[str] = set()
        for i in seq:
            t = str(tasks[i])
            by_t[t].append(i)
            if t not in seen_t:
                seen_t.add(t)
                t_order.append(t)
        groups = [by_t[t] for t in t_order]

    m_verts = len(cons)
    # Precompute vertex payoffs per step: Z_t(v) = mean_{i in group_t} (d_i / q) * y_i in [-1, 1]
    # Note |d_i / q| = |a_i - b_i| <= 1 and y_i in {0, 1}, so Z_t(v) in [-1, 1] strictly!
    log_wealth = [0.0] * m_verts
    sum_z = [0.0] * m_verts
    sum_z2 = [0.0] * m_verts

    thresh = 1.0 / alpha
    log_thresh = math.log(thresh)
    wealth_traj: list[float] = []
    stopping_step: int | None = None
    max_e = 1.0

    for step_idx, grp in enumerate(groups, 1):
        g_len = float(len(grp))
        # Predictable bet lambda_t in [0, max_bet] chosen ONLY from steps 1..t-1:
        # Use conservative ONS/Kelly bet targeting the currently worst (binding) vertex!
        if step_idx == 1:
            lam = 0.0
        else:
            worst_v = min(range(m_verts), key=log_wealth.__getitem__)
            mean_est = sum_z[worst_v] / (step_idx - 1)
            var_est = max(sum_z2[worst_v] / (step_idx - 1), 1e-3)
            # Shrinkage factor for early steps to avoid over-betting
            shrink = (step_idx - 1) / (step_idx + 15.0)
            lam = max(0.0, min(max_bet, shrink * mean_est / var_est))

        min_lw = float("inf")
        for v_idx, (_, q, dv) in enumerate(cons):
            z_val = sum(dv[i] * int(y[i]) for i in grp) / (q * g_len)
            # Clamp numerically to [-1, 1] (mathematically guaranteed)
            if z_val < -1.0:
                z_val = -1.0
            elif z_val > 1.0:
                z_val = 1.0
            factor = 1.0 + lam * z_val
            if factor <= 1e-12:
                log_wealth[v_idx] = -1e9
            else:
                log_wealth[v_idx] += math.log(factor)
            sum_z[v_idx] += z_val
            sum_z2[v_idx] += z_val * z_val
            if log_wealth[v_idx] < min_lw:
                min_lw = log_wealth[v_idx]

        cur_e = math.exp(min(min_lw, 500.0)) if min_lw > -500.0 else 0.0
        wealth_traj.append(cur_e)
        if cur_e > max_e:
            max_e = cur_e
        if stopping_step is None and min_lw >= log_thresh:
            stopping_step = step_idx

    return EProcessResult(
        alpha=alpha,
        threshold=thresh,
        final_evalue=wealth_traj[-1] if wealth_traj else 1.0,
        max_evalue=max_e,
        rejected=stopping_step is not None,
        stopping_step=stopping_step,
        n_steps=len(groups),
        n_vertices=m_verts,
        wealth_trajectory=wealth_traj,
    )


def _midranks(vals: Sequence[Any]) -> list[float]:
    offset = 0
    m: dict[Any, float] = {}
    for k, cnt in sorted(Counter(vals).items()):
        m[k] = (2 * offset + cnt + 1) / 2.0
        offset += cnt
    return [m[x] for x in vals]


def _quantize_scores(scores: Sequence[float], max_levels: int) -> tuple[list[int], list[float]]:
    """Map continuous or discrete scores into <= max_levels ordered bins."""
    uniq = sorted(set(float(s) for s in scores))
    if len(uniq) <= max_levels:
        mp = {v: i for i, v in enumerate(uniq)}
        return [mp[float(s)] for s in scores], uniq
    sorted_s = sorted(float(s) for s in scores)
    n = len(sorted_s)
    edges = sorted(set(sorted_s[int(i * (n - 1) / max_levels)] for i in range(max_levels + 1)))
    # Bin i covers [edges[i], edges[i+1]) with last bin closed
    bins = []
    for s in scores:
        fv = float(s)
        lo, hi = 0, len(edges) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if edges[mid] <= fv:
                lo = mid
            else:
                hi = mid - 1
        bins.append(lo)
    return bins, edges


@dataclass(frozen=True)
class IntervalRouter:
    edges: list[float]
    rerank_intervals: list[tuple[float, float]]  # closed intervals [lo, hi] in cheap-score space
    price: float


def fit_interval_router(
    s_train: Sequence[float],
    z_train: Sequence[float],
    y_train: Sequence[int],
    price: float,
    max_levels: int = 25,
) -> IntervalRouter:
    """Exact O(n^2 + L^2) DP learning cost-sensitive intervals to rerank with second judge z.

    Maximizes sum_{K=1}^{n-1} Delta TP_K - price * (total second-judge calls across K).
    """
    n = len(y_train)
    bins, edges = _quantize_scores(s_train, max_levels=max_levels)
    L = len(edges)

    # Precompute pairwise weights W[a][b] for ordered bin pairs a <= b
    w = [[0.0] * L for _ in range(L)]
    # Sort indices by bin to keep it clean and fast
    for i in range(n):
        bi, yi, si, zi = bins[i], int(y_train[i]), float(s_train[i]), float(z_train[i])
        for j in range(i + 1, n):
            bj, yj, sj, zj = bins[j], int(y_train[j]), float(s_train[j]), float(z_train[j])
            a_b, b_b = (bi, bj) if bi <= bj else (bj, bi)
            sgn_z = (1 if zi > zj else (-1 if zi < zj else 0))
            sgn_s = (1 if si > sj else (-1 if si < sj else 0))
            gain_ij = 0.5 * (yi - yj) * (sgn_z - sgn_s)
            w[a_b][b_b] += gain_ij - 2.0 * price

    # Prefix sums so w[l][r] = total net value for all pairs with both ends in [l, r]
    for r in range(L):
        t = 0.0
        for l in range(r, -1, -1):
            t += w[l][r]
            w[l][r] = t + (w[l][r - 1] if l < r else 0.0)

    dp: list[tuple[float, list[tuple[int, int]]]] = [(0.0, [])]
    for r in range(L):
        best_val, best_route = dp[-1]
        for l in range(r + 1):
            cand = dp[l][0] + w[l][r]
            if cand > best_val + 1e-12:
                best_val = cand
                best_route = dp[l][1] + [(l, r)]
        dp.append((best_val, best_route))

    _, idx_intervals = dp[-1]
    score_intervals: list[tuple[float, float]] = []
    for l, r in idx_intervals:
        lo_val = edges[l]
        hi_val = edges[r + 1] if (r + 1 < len(edges) and len(edges) < len(set(s_train))) else edges[r]
        score_intervals.append((lo_val, hi_val))
    return IntervalRouter(edges=edges, rerank_intervals=score_intervals, price=price)


def evaluate_interval_router(
    router: IntervalRouter,
    s_test: Sequence[float],
    z_test: Sequence[float],
    y_test: Sequence[int],
) -> dict[str, float]:
    """Evaluate a learned IntervalRouter out-of-sample across all approval volumes K=1..n-1."""
    n = len(y_test)
    # Assign each test point to either its reranked interval (lo, z_i) or kept cheap score (s_i, 0)
    routed_key: list[tuple[float, float]] = []
    interval_counts: Counter[int] = Counter()
    for si, zi in zip(s_test, z_test):
        matched_idx = -1
        for idx, (lo, hi) in enumerate(router.rerank_intervals):
            if lo - 1e-12 <= si <= hi + 1e-12:
                matched_idx = idx
                break
        if matched_idx >= 0:
            lo = router.rerank_intervals[matched_idx][0]
            routed_key.append((lo, float(zi)))
            interval_counts[matched_idx] += 1
        else:
            routed_key.append((float(si), 0.0))

    r_routed = _midranks(routed_key)
    r_cheap = _midranks([float(s) for s in s_test])
    r_full = _midranks([float(z) for z in z_test])

    gain_routed = sum((rt - rs) * int(yi) for rt, rs, yi in zip(r_routed, r_cheap, y_test))
    gain_full = sum((rz - rs) * int(yi) for rz, rs, yi in zip(r_full, r_cheap, y_test))
    calls_routed = sum(cnt * (cnt - 1) for cnt in interval_counts.values())
    total_possible_calls = n * (n - 1)
    scale = 1000.0 / max(total_possible_calls, 1)
    return {
        "extra_tp_per_1000_routed": round(gain_routed * scale, 4),
        "extra_tp_per_1000_full": round(gain_full * scale, 4),
        "avg_call_rate_pct": round(100.0 * calls_routed / max(total_possible_calls, 1), 3),
        "net_obj_per_1000_routed": round((gain_routed - router.price * calls_routed) * scale, 4),
        "net_obj_per_1000_full": round((gain_full - router.price * total_possible_calls) * scale, 4),
        "n_reranked_intervals": len(router.rerank_intervals),
    }
