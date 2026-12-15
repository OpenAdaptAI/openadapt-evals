"""Exact O(L) Upper-Hull Certification, Split-Sample Anytime-Valid Composite-Hull
Betting E-Processes, and Cost-Sensitive Interval Routing DP for AI Verifiers & Reward Models.

Implements:
1. exact_upper_hull_margin: O(L) exact rational matched-volume margin D(y) via
   integer Pool-Adjacent-Violators (no O(L^2) contrast enumeration).
2. split_sample_composite_hull_eprocess: Mathematically airtight split-sample
   anytime-valid betting e-process. Locks the comparator threshold grid, candidate
   cut, and target approval rate strictly on a disjoint calibration split, then runs
   the composite-hull betting e-process on untouched i.i.d. test clusters under the
   conditional-mean null E[Z_t(b) | F_{t-1}] <= 0.
3. fit_interval_router / evaluate_interval_router: Exact O(n^2 + L^2) dynamic
   program with O(L) backpointers and exact half-open [lo, hi) bin matching.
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
    """Compute exact rational D(y) = min_{b in P_K} (a - b)^T y in O(n log n + L) time."""
    n = len(a)
    if not (len(y) == n and len(scores) == n):
        raise ValueError("a, y, scores must have identical length")
    K = sum(int(v) for v in a)
    tp_a = sum(int(ai) * int(yi) for ai, yi in zip(a, y))

    by_s: dict[float, list[int]] = defaultdict(list)
    for s, yi in zip(scores, y):
        by_s[float(s)].append(int(yi))

    hull_blocks: list[tuple[int, int]] = []
    for s in sorted(by_s.keys(), reverse=True):
        bn = len(by_s[s])
        btp = sum(by_s[s])
        while hull_blocks and hull_blocks[-1][1] * bn <= btp * hull_blocks[-1][0]:
            pn, ptp = hull_blocks.pop()
            bn += pn
            btp += ptp
        hull_blocks.append((bn, btp))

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
    n_thresholds: int
    wealth_trajectory: list[float]


def split_sample_composite_hull_eprocess(
    a_cal: Sequence[int],
    s_cal: Sequence[float],
    a_test: Sequence[int],
    y_test: Sequence[int],
    s_test: Sequence[float],
    tasks_test: Sequence[str] | None = None,
    order_test: Sequence[int] | None = None,
    alpha: float = 0.05,
    max_bet: float = 0.4,
    n_thresholds: int = 20,
) -> EProcessResult:
    """Mathematically airtight split-sample anytime-valid composite-hull betting e-process.

    Step 1 (Calibration split, NO test labels or test scores touched):
      - Compute target approval rate p_cal = mean(a_cal).
      - Lock a fixed finite threshold library T_cal = [+inf, t_1, ..., t_m, -inf] of
        size <= n_thresholds + 2 from s_cal quantiles, and compute each threshold's
        fixed calibration approval rate v_j = mean(1[s_cal >= t_j]).
      - Construct the fixed two-policy vertex mixtures (j, r, lam_j, lam_r) satisfying
        lam_j * v_j + lam_r * v_r = p_cal. These mixture weights depend ONLY on the
        calibration split, so every vertex comparator b_v(x) = lam_j 1[s(x)>=t_j] + lam_r 1[s(x)>=t_r]
        is a FIXED deterministic function of x prior to observing any test cluster!

    Step 2 (Untouched i.i.d. test cluster stream):
      - Under H0: exists b in P_{p_cal}^{cal} with E[Z_t(b) | F_{t-1}] <= 0,
        where Z_t(b) = mean_{i in G_t} (a_i - b(s_i)) * y_i in [-1, 1].
      - For any F_{t-1}-predictable bet lambda_t in [0, max_bet],
        E_t = min_{v in V_cal} prod_{u=1}^t (1 + lambda_u * Z_u(b_v))
        is an exact valid e-process (by concavity of log E_t(b) over P_{p_cal}^{cal},
        attaining its infimum at the fixed finite vertex set V_cal).
    """
    n_cal = len(a_cal)
    p_cal = sum(int(v) for v in a_cal) / max(n_cal, 1)
    sorted_cal = sorted(float(v) for v in s_cal)
    if len(set(sorted_cal)) <= n_thresholds:
        t_grid = sorted(set(sorted_cal), reverse=True)
    else:
        idxs = [int(i * (n_cal - 1) / n_thresholds) for i in range(n_thresholds + 1)]
        t_grid = sorted(set(sorted_cal[i] for i in idxs), reverse=True)

    # Include +inf (always 0, rate 0.0) and -inf (always 1, rate 1.0) so hull is always nonempty
    thresholds = [float("inf")] + t_grid + [float("-inf")]
    rates = [sum(1 for sv in s_cal if sv >= t) / n_cal for t in thresholds]

    # Build fixed vertex mixtures: (t_lo, t_hi, lam_lo, lam_hi)
    vertices: list[tuple[float, float, float, float]] = []
    for j, rj in enumerate(rates):
        if abs(rj - p_cal) <= 1e-12:
            vertices.append((thresholds[j], thresholds[j], 1.0, 0.0))
    for j, rj in enumerate(rates):
        if rj < p_cal - 1e-12:
            for r, rr in enumerate(rates):
                if rr > p_cal + 1e-12:
                    lam_j = (rr - p_cal) / (rr - rj)
                    lam_r = (p_cal - rj) / (rr - rj)
                    vertices.append((thresholds[j], thresholds[r], lam_j, lam_r))

    # Build test cluster stream
    n_te = len(y_test)
    seq = list(order_test) if order_test is not None else list(range(n_te))
    if tasks_test is None:
        groups = [[i] for i in seq]
    else:
        by_t: dict[str, list[int]] = defaultdict(list)
        t_order: list[str] = []
        seen_t: set[str] = set()
        for i in seq:
            tk = str(tasks_test[i])
            by_t[tk].append(i)
            if tk not in seen_t:
                seen_t.add(tk)
                t_order.append(tk)
        groups = [by_t[tk] for tk in t_order]

    m_verts = len(vertices)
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
        if step_idx == 1:
            lam = 0.0
        else:
            worst_v = min(range(m_verts), key=log_wealth.__getitem__)
            mean_est = sum_z[worst_v] / (step_idx - 1)
            var_est = max(sum_z2[worst_v] / (step_idx - 1), 1e-3)
            shrink = (step_idx - 1) / (step_idx + 15.0)
            lam = max(0.0, min(max_bet, shrink * mean_est / var_est))

        min_lw = float("inf")
        for v_idx, (t1, t2, w1, w2) in enumerate(vertices):
            z_sum = 0.0
            for i in grp:
                yi = int(y_test[i])
                if yi == 0:
                    continue
                si = float(s_test[i])
                bi = w1 * (1.0 if si >= t1 else 0.0) + w2 * (1.0 if si >= t2 else 0.0)
                z_sum += float(a_test[i]) - bi
            z_val = max(-1.0, min(1.0, z_sum / g_len))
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
        n_thresholds=len(t_grid),
        wealth_trajectory=wealth_traj,
    )


def _midranks(vals: Sequence[Any]) -> list[float]:
    offset = 0
    m: dict[Any, float] = {}
    for k, cnt in sorted(Counter(vals).items()):
        m[k] = (2 * offset + cnt + 1) / 2.0
        offset += cnt
    return [m[x] for x in vals]


def _build_half_open_bins(scores: Sequence[float], max_levels: int) -> tuple[list[int], list[float], bool]:
    """Map scores into <= max_levels ordered bins.
    Returns (bin_ids, edges, is_discrete).
    If is_discrete: bin i is exact value edges[i].
    If not is_discrete: bin i is half-open [edges[i], edges[i+1]) for i < L-1, and [edges[L-1], +inf) for i == L-1
    (with bin 0 capturing (-inf, edges[1]) so every test score maps unambiguously to exactly one bin!).
    """
    uniq = sorted(set(float(s) for s in scores))
    if len(uniq) <= max_levels:
        mp = {v: i for i, v in enumerate(uniq)}
        return [mp[float(s)] for s in scores], uniq, True

    sorted_s = sorted(float(s) for s in scores)
    n = len(sorted_s)
    # Interior split points (strictly increasing)
    splits = sorted(set(sorted_s[int(i * (n - 1) / max_levels)] for i in range(1, max_levels)))
    edges = [float("-inf")] + splits + [float("inf")]  # L = len(edges) - 1 bins: [edges[b], edges[b+1])
    bins = [_assign_bin(float(s), edges, False) for s in scores]
    return bins, edges, False


def _assign_bin(sv: float, edges: list[float], is_discrete: bool) -> int:
    if is_discrete:
        # Map to nearest exact level (or exact match)
        lo, hi = 0, len(edges) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if edges[mid] <= sv:
                lo = mid
            else:
                hi = mid - 1
        return lo
    # Half-open bins [edges[b], edges[b+1]) for b in 0..len(edges)-2
    lo, hi = 0, len(edges) - 2
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if edges[mid] <= sv:
            lo = mid
        else:
            hi = mid - 1
    return lo


@dataclass(frozen=True)
class IntervalRouter:
    edges: list[float]
    is_discrete: bool
    rerank_bin_ranges: list[tuple[int, int]]  # inclusive bin index ranges [l, r]
    price: float


def fit_interval_router(
    s_train: Sequence[float],
    z_train: Sequence[float],
    y_train: Sequence[int],
    price: float,
    max_levels: int = 25,
) -> IntervalRouter:
    """Exact O(n^2 + L^2) DP with O(L) backpointers and consistent half-open [lo, hi) bins."""
    n = len(y_train)
    bins, edges, is_discrete = _build_half_open_bins(s_train, max_levels=max_levels)
    L = len(edges) if is_discrete else (len(edges) - 1)

    w = [[0.0] * L for _ in range(L)]
    for i in range(n):
        bi, yi, si, zi = bins[i], int(y_train[i]), float(s_train[i]), float(z_train[i])
        for j in range(i + 1, n):
            bj, yj, sj, zj = bins[j], int(y_train[j]), float(s_train[j]), float(z_train[j])
            a_b, b_b = (bi, bj) if bi <= bj else (bj, bi)
            sgn_z = 1 if zi > zj else (-1 if zi < zj else 0)
            sgn_s = 1 if si > sj else (-1 if si < sj else 0)
            w[a_b][b_b] += 0.5 * (yi - yj) * (sgn_z - sgn_s) - 2.0 * price

    for r in range(L):
        t = 0.0
        for l in range(r, -1, -1):
            t += w[l][r]
            w[l][r] = t + (w[l][r - 1] if l < r else 0.0)

    # O(L^2) DP with O(L) backpointers (no list copying inside recurrence!)
    dp = [0.0] * (L + 1)
    prev_l = [-1] * (L + 1)  # -1 means skip r; >=0 means rerank [l, r]
    for r in range(L):
        best_val = dp[r]
        best_l = -1
        for l in range(r + 1):
            cand = dp[l] + w[l][r]
            if cand > best_val + 1e-12:
                best_val = cand
                best_l = l
        dp[r + 1] = best_val
        prev_l[r + 1] = best_l

    # Reconstruct intervals via backpointers in O(L)
    ranges: list[tuple[int, int]] = []
    cur = L
    while cur > 0:
        pl = prev_l[cur]
        if pl == -1:
            cur -= 1
        else:
            ranges.append((pl, cur - 1))
            cur = pl
    ranges.reverse()
    return IntervalRouter(edges=edges, is_discrete=is_discrete, rerank_bin_ranges=ranges, price=price)


def evaluate_interval_router(
    router: IntervalRouter,
    s_test: Sequence[float],
    z_test: Sequence[float],
    y_test: Sequence[int],
) -> dict[str, float]:
    """Evaluate a learned IntervalRouter out-of-sample using exact matching bin boundaries."""
    n = len(y_test)
    routed_key: list[tuple[float, float]] = []
    interval_counts: Counter[int] = Counter()
    for si, zi in zip(s_test, z_test):
        b_idx = _assign_bin(float(si), router.edges, router.is_discrete)
        matched = -1
        for idx, (l, r) in enumerate(router.rerank_bin_ranges):
            if l <= b_idx <= r:
                matched = idx
                break
        if matched >= 0:
            # All points in reranked range [l, r] share lower-bin anchor l, sorted internally by z_i
            anchor = router.edges[router.rerank_bin_ranges[matched][0]]
            routed_key.append((anchor, float(zi)))
            interval_counts[matched] += 1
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
        "n_reranked_intervals": len(router.rerank_bin_ranges),
    }
