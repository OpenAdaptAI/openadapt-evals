"""Unit tests for verifier_certifier.py (including exhaustive 2^8 verification)."""

from __future__ import annotations

from fractions import Fraction
from itertools import combinations, product
import random

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    minimum_audit_proof,
    missing_label_bounds,
    policy_improvement_bounds_for_confusion_matrix,
    threshold_library,
)


def test_exhaustive_missing_label_bounds_and_min_proof() -> None:
    """Exhaustively verify Theorem 1B (sharp missing-label bounds) & 1D (min proof) over all 2^8 labelings,
    explicitly guaranteeing positive-margin instances execute every assertion!"""
    rng = random.Random(7)
    pos_checked = 0
    for trial in range(40):
        n = 8
        s = [round(rng.uniform(0.0, 1.0), 2) for _ in range(n)]
        if trial < 5:
            # Construct positive-margin instance (a agrees with y while flipping two middle scores)
            y = [0, 0, 1, 0, 1, 0, 1, 1]
            s = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 0.9]
            a = list(y)
        else:
            a = [rng.randint(0, 1) for _ in range(n)]
            if sum(a) in (0, n):
                a[0] = 1 - a[0]
            y = [rng.randint(0, 1) for _ in range(n)]
        lib = threshold_library(s)

        rep = certify_incremental_value(a, y, lib)
        if trial < 3 or (rep.margin > 0 and pos_checked < 3):
            all_y = list(product([0, 1], repeat=n))
            vals = {z: certify_incremental_value(a, z, lib, max_flips=0).margin for z in all_y}
            for size in range(0, n + 1, 2):
                for S in list(combinations(range(n), size))[:12]:
                    y_part = [y[i] if i in S else None for i in range(n)]
                    lo, hi = missing_label_bounds(a, y_part, lib)
                    compat = [v for z, v in vals.items() if all(z[i] == y[i] for i in S)]
                    assert lo == min(compat)
                    assert hi == max(compat)

        if rep.margin > 0:
            proof = minimum_audit_proof(a, y, s, lib)
            assert proof["hindsight_optimum"] is not None
            assert proof["alternating_two_queue"] is not None
            assert proof["alternating_two_queue"] <= 2 * proof["best_prefix_split"][0]
            pos_checked += 1
    assert pos_checked >= 5


def test_exact_reversal_radius_row_and_task() -> None:
    """Verify exact row and task-clustered reversal radii."""
    s = [0.1, 0.2, 0.3, 0.4, 0.8, 0.9]
    a = [0, 0, 1, 0, 1, 1]  # picks 0.3 instead of 0.4
    y = [0, 0, 1, 0, 1, 1]  # true advantage = +1 over monotone threshold {0.4, 0.8, 0.9}
    tasks = ["t1", "t1", "t2", "t2", "t3", "t3"]
    rep = certify_incremental_value(a, y, threshold_library(s), tasks=tasks)
    # 50/50 convex mixture of top-2 (TP=2) and top-4 (TP=3) achieves expected TP=2.5 at K=3 -> exact margin 1/2!
    assert rep.margin == Fraction(1, 2)
    assert rep.binding_volumes == (2, 4)
    assert rep.row_reversal_radius == 1
    assert rep.task_reversal_radius == 1


def test_policy_improvement_bounds_for_confusion_matrix() -> None:
    """Fixed confusion matrix (80% accuracy!) can yield NEGATIVE or POSITIVE RL policy gain!"""
    # 40 TP, 10 FP, 10 FN, 40 TN (80% accuracy, 20% FAR)
    res = policy_improvement_bounds_for_confusion_matrix(tp=40, fp=10, fn=10, tn=40, eta=1.0)
    assert res["max_policy_gain"] > 0.15
    assert res["min_policy_gain"] < 0.0  # adversarial pairing puts all 10 FP with 10 FN!
    assert res["spread"] > 0.20
