"""Exact Finite-Pool Certification of Verifier Improvements Under Recalibration and Label Uncertainty.

Implements four exact certification primitives (exact rational arithmetic via fractions.Fraction)
plus sharp dynamic-program bounds on downstream RL policy improvement from a fixed confusion matrix:

  1. Matched-Volume Incremental Value D(y) = min_{b in P_K} (a - b)^T y, where
     P_K = {b in conv(B) : sum_i b_i = K} and K = sum_i a_i.
     Positive D(y) certifies that upgraded verifier `a` yields strictly more true approvals
     than EVERY matched-volume mixture/recalibration of inexpensive comparators B.
  2. Sharp Missing-Label Bounds: D(y^-) <= D(y) <= D(y^+) where y^-_i = 1 - a_i and y^+_i = a_i
     on unlabeled rows (attainable with no independence assumption).
  3. Exact Reversal Radius: minimum number of adverse label flips (per-row or task-clustered)
     required to drive D(y) <= 0.
  4. Minimum Human Audit: exact offline prefix-split optimum + online 2-approximation
     alternating two-queue inspection order for monotone cheap scores.
  5. Sharp Policy-Improvement Bounds (Blueprint #2): exact min/max expected policy gain
     E_q[y] - E_p[y] under exponential tilt q proportional to p * exp(eta * r) across all
     task-grouped alignments compatible with a fixed global verifier confusion matrix (TP, FP, FN, TN).
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import accumulate
import math
from typing import Iterable, Sequence


def threshold_library(scores: Sequence[float | Fraction | tuple]) -> set[tuple[int, ...]]:
    """All monotone threshold policies {1[s_i >= t]} plus the all-zero policy."""
    n = len(scores)
    lib: set[tuple[int, ...]] = {tuple(0 for _ in range(n))}
    for v in set(scores):
        lib.add(tuple(1 if s >= v else 0 for s in scores))
    return lib


def extreme_contrasts(
    a: Sequence[int],
    library: Iterable[Sequence[int]],
) -> list[tuple[tuple[int, int], int, list[int]]]:
    """Enumerate all extreme matched-volume contrasts (l, u), denom, integer weight vector d.

    Every vertex of P_K = {b in conv(B) : sum b_i = K} is either a single policy b with sum(b) == K
    or a convex mixture of two policies (b, c) with sum(b) = l < K < u = sum(c).
    """
    k = sum(a)
    points = sorted((sum(b), tuple(int(x) for x in b)) for b in library)
    out: list[tuple[tuple[int, int], int, list[int]]] = []
    for l, b in points:
        if l == k:
            out.append(((l, l), 1, [int(v) - w for v, w in zip(a, b)]))
        if l >= k:
            continue
        for u, c in points:
            if u > k:
                den = u - l
                d = [den * int(v) - (u - k) * w - (k - l) * z for v, w, z in zip(a, b, c)]
                out.append(((l, u), den, d))
    return out


@dataclass(frozen=True)
class CertificationReport:
    """Exact finite-pool certification summary for an upgraded verifier `a` vs. comparator library."""

    n: int
    k_approvals: int
    n_contrasts: int
    margin: Fraction
    binding_volumes: tuple[int, int]
    row_reversal_radius: int
    task_reversal_radius: int
    row_margins: tuple[Fraction, ...]  # worst margin after 0..max_flips row flips
    task_margins: tuple[Fraction, ...]  # worst margin after 0..max_flips task flips


def certify_incremental_value(
    a: Sequence[int],
    y: Sequence[int],
    library: Iterable[Sequence[int]],
    tasks: Sequence[str] | None = None,
    *,
    max_flips: int = 10,
) -> CertificationReport:
    """Compute exact D(y) = min_{b in P_K} (a - b)^T y and exact row/task reversal radii."""
    n = len(a)
    if tasks is None:
        tasks = [str(i) for i in range(n)]
    cons = extreme_contrasts(a, library)
    if not cons:
        raise ValueError("Comparator library cannot span approval volume K = sum(a)")

    row_curve = [Fraction(n, 1) for _ in range(max_flips + 1)]
    task_curve = [Fraction(n, 1) for _ in range(max_flips + 1)]
    witness = (0, 0)

    for pair, den, d in cons:
        margin_num = sum(w * int(v) for w, v in zip(d, y))
        margin = Fraction(margin_num, den)
        if margin < row_curve[0]:
            witness = pair
        row_losses = [max(0, w * (2 * int(v) - 1)) for w, v in zip(d, y)]
        task_counter: Counter[str] = Counter()
        for t, w in zip(tasks, row_losses):
            task_counter[t] += w

        for curve, weights in ((row_curve, row_losses), (task_curve, list(task_counter.values()))):
            losses = sorted(weights, reverse=True)
            prefix = 0
            for m in range(max_flips + 1):
                if m > 0 and m - 1 < len(losses):
                    prefix += losses[m - 1]
                cand = Fraction(margin_num - prefix, den)
                if cand < curve[m]:
                    curve[m] = cand

    def _radius(curve: list[Fraction]) -> int:
        if curve[0] <= 0:
            return 0
        for m in range(1, len(curve)):
            if curve[m] <= 0:
                return m
        return len(curve)  # > max_flips

    return CertificationReport(
        n=n,
        k_approvals=sum(int(x) for x in a),
        n_contrasts=len(cons),
        margin=row_curve[0],
        binding_volumes=witness,
        row_reversal_radius=_radius(row_curve),
        task_reversal_radius=_radius(task_curve),
        row_margins=tuple(row_curve),
        task_margins=tuple(task_curve),
    )


def missing_label_bounds(
    a: Sequence[int],
    y_partial: Sequence[int | None],
    library: Iterable[Sequence[int]],
) -> tuple[Fraction, Fraction]:
    """Sharp finite-pool bounds [D(y^-), D(y^+)] given partially observed labels (None = unlabeled)."""
    cons = extreme_contrasts(a, library)
    y_lo = [int(v) if v is not None else (1 - int(ai)) for ai, v in zip(a, y_partial)]
    y_hi = [int(v) if v is not None else int(ai) for ai, v in zip(a, y_partial)]
    lo = min(Fraction(sum(w * v for w, v in zip(d, y_lo)), den) for _, den, d in cons)
    hi = min(Fraction(sum(w * v for w, v in zip(d, y_hi)), den) for _, den, d in cons)
    return lo, hi


def minimum_audit_proof(
    a: Sequence[int],
    y: Sequence[int],
    scores: Sequence[float],
    library: Iterable[Sequence[int]],
) -> dict[str, int | tuple[int, int, int] | None]:
    """Compute offline optimum proof size and online alternating two-queue reveal count."""
    cons = extreme_contrasts(a, library)

    def _order(side: int, hindsight: bool) -> list[int]:
        return sorted(
            (i for i in range(len(a)) if int(a[i]) == side and (not hindsight or int(a[i]) == int(y[i]))),
            key=lambda i: scores[i] if side else -scores[i],
        )

    def _best_prefix(left: list[int], right: list[int]) -> tuple[int, int, int] | None:
        needs = [0] * (len(left) + 1)
        for _, _, d in cons:
            start = sum(min(0, w) for w in d)
            r_ben = [0] + list(accumulate(abs(d[i]) * (int(a[i]) == int(y[i])) for i in right))
            l_ben = [0] + list(accumulate(abs(d[i]) * (int(a[i]) == int(y[i])) for i in left))
            for n_l, gain in enumerate(l_ben):
                needs[n_l] = max(needs[n_l], bisect_right(r_ben, -start - gain))
        feasible = [(i + j, i, j) for i, j in enumerate(needs) if j <= len(right)]
        return min(feasible) if feasible else None

    opt_hindsight = _best_prefix(_order(1, True), _order(0, True))
    opt_prefix_split = _best_prefix(_order(1, False), _order(0, False))

    left, right = _order(1, False), _order(0, False)
    seq = [g[i] for i in range(max(len(left), len(right))) for g in (left, right) if i < len(g)]
    bounds = [sum(min(0, w) for w in d) for _, _, d in cons]
    two_queue_n = None
    for count, idx in enumerate(seq, 1):
        if int(a[idx]) == int(y[idx]):
            for j, (_, _, d) in enumerate(cons):
                bounds[j] += abs(d[idx])
        if min(bounds) > 0:
            two_queue_n = count
            break

    return {
        "hindsight_optimum": opt_hindsight,
        "best_prefix_split": opt_prefix_split,
        "alternating_two_queue": two_queue_n,
    }


def policy_improvement_bounds_for_confusion_matrix(
    *,
    tp: int,
    fp: int,
    fn: int,
    tn: int,
    group_size: int = 2,
    eta: float = 1.0,
) -> dict[str, float]:
    """Sharp min/max expected policy gain E_q[y] - E_p[y] under q proportional to p * exp(eta * r)
    across all partitions of (TP, FP, FN, TN) trajectories into equal-size task groups of size `group_size`.

    For each group with k successes (y=1), r_1 true positives, and r_0 false positives, the
    exponential-tilt policy gain on that group is:
        delta(k, r1, r0) = ((e^eta - 1) * Cov_g(y, r)) / (1 + (e^eta - 1) * E_g[r]).
    Uses exact dynamic programming over cell counts for group_size == 2 (pairwise RL/DPO/GRPO).
    """
    n_total = tp + fp + fn + tn
    if group_size != 2 or n_total % 2 != 0:
        raise ValueError("Exact pairwise DP currently supports group_size == 2 and even total count.")
    n_groups = n_total // 2
    ew = math.exp(eta) - 1.0

    # Pair types (c1, c2) where cell in {0:TP(1,1), 1:FP(0,1), 2:FN(1,0), 3:TN(0,0)}
    # Within a pair of size 2:
    #   (TP, FN): y=(1,1), r=(1,0) -> Cov=0 -> gain=0 (wasted preference on equal outcomes!)
    #   (FP, TN): y=(0,0), r=(1,0) -> Cov=0 -> gain=0 (wasted preference on equal outcomes!)
    #   (TP, TN): y=(1,0), r=(1,0) -> Cov=+0.25, E[r]=0.5 -> gain = +0.25*ew / (1 + 0.5*ew) > 0
    #   (FP, FN): y=(0,1), r=(1,0) -> Cov=-0.25, E[r]=0.5 -> gain = -0.25*ew / (1 + 0.5*ew) < 0
    #   All other pairs have constant r (0,0) or (1,1) -> Cov=0 -> gain=0!
    g_pos = (0.25 * ew) / (1.0 + 0.5 * ew)
    g_neg = -g_pos

    # Exact closed-form sharp min and max over all valid matchings of (TP, FP, FN, TN):
    # Max gain maximizes # of (TP, TN) pairs (up to min(tp, tn)) while minimizing # of (FP, FN) pairs!
    # Min gain maximizes # of (FP, FN) pairs (up to min(fp, fn)) while minimizing # of (TP, TN) pairs!
    # Because any leftover items of the other types can be paired among themselves (or with same-r items)
    # whenever parity allows, let's compute the exact integer optimum over (x_pos = #(TP,TN), x_neg = #(FP,FN))!
    # Remainder counts after removing x_pos (TP,TN) and x_neg (FP,FN):
    #   r_tp = tp - x_pos, r_tn = tn - x_pos, r_fp = fp - x_neg, r_fn = fn - x_neg
    # A valid zero-gain pairing of the remaining items exists iff:
    #   (a) we can pair remaining items using ONLY zero-gain pairs:
    #       (TP,TP), (FP,FP), (FN,FN), (TN,TN), (TP,FP), (TP,FN), (FP,TN), (FN,TN)
    #   Notice the ONLY forbidden pairs for zero-gain are (TP,TN) and (FP,FN)!
    #   In a 4-vertex graph with forbidden edges {(TP,TN), (FP,FN)}, a perfect matching exists iff
    #   no single forbidden-complement set exceeds half the vertices; specifically, since self-loops
    #   (same-cell pairs) ARE allowed, ANY even-total multiset can be paired with ZERO forbidden edges
    #   EXCEPT when the only two odd-parity remaining counts are (r_tp, r_tn) with r_fp=r_fn=0
    #   or (r_fp, r_fn) with r_tp=r_tn=0!
    def _can_pair_zero_gain(rtp: int, rfp: int, rfn: int, rtn: int) -> bool:
        if min(rtp, rfp, rfn, rtn) < 0:
            return False
        if (rtp + rfp + rfn + rtn) % 2 != 0:
            return False
        # Can always pair within-cell down to parity (0 or 1 each), unless we borrow 1 from a non-zero cell
        # Actually, we only need to match the odd-parity cells using allowed cross-edges!
        # Allowed cross-edges form a 4-cycle: TP--FP--TN--FN--TP.
        # On a 4-cycle with self-loops, we can pair remaining nodes iff we can reduce all to even
        # using allowed edges. The ONLY impossible case with even sum is:
        #   - rtp odd, rtn odd, rfp==0, rfn==0 (must use forbidden TP--TN)
        #   - rfp odd, rfn odd, rtp==0, rtn==0 (must use forbidden FP--FN)
        if (rtp % 2 == 1 and rtn % 2 == 1 and rfp == 0 and rfn == 0):
            return False
        if (rfp % 2 == 1 and rfn % 2 == 1 and rtp == 0 and rtn == 0):
            return False
        return True

    best_max = -1e9
    best_min = 1e9
    for x_pos in range(min(tp, tn) + 1):
        for x_neg in range(min(fp, fn) + 1):
            if _can_pair_zero_gain(tp - x_pos, fp - x_neg, fn - x_neg, tn - x_pos):
                val = (x_pos * g_pos + x_neg * g_neg) / n_groups
                if val > best_max:
                    best_max = val
                if val < best_min:
                    best_min = val

    return {
        "n_groups": float(n_groups),
        "eta": eta,
        "min_policy_gain": round(best_min, 6),
        "max_policy_gain": round(best_max, 6),
        "spread": round(best_max - best_min, 6),
    }
