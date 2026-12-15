"""Unit tests for verifier_certifier.py with true exhaustive enumeration over distinct random instances."""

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


def test_exhaustive_bounds_and_hindsight_minimality_distinct_instances() -> None:
    """Brute-force verify Theorem 1.2 (all 2^7 labelings & all 2^7 reveal subsets) AND
    Theorem 1.4 (hindsight minimum cardinality + online 2-approximation) on 6 distinct positive-margin instances."""
    rng = random.Random(2027)
    checked = 0
    seen_instances: set[tuple] = set()
    n = 7

    while checked < 6:
        s = [round(rng.uniform(0.0, 1.0), 2) for _ in range(n)]
        a = [rng.randint(0, 1) for _ in range(n)]
        y = [rng.randint(0, 1) for _ in range(n)]
        if sum(a) in (0, n):
            continue
        key = (tuple(s), tuple(a), tuple(y))
        if key in seen_instances:
            continue
        lib = threshold_library(s)
        rep = certify_incremental_value(a, y, lib)
        if rep.margin <= 0:
            continue
        seen_instances.add(key)

        # Exhaustive enumeration over all 2^7 = 128 completions
        all_y = list(product([0, 1], repeat=n))
        vals = {z: certify_incremental_value(a, z, lib, max_flips=0).margin for z in all_y}

        # Exhaustive enumeration over ALL 2^7 = 128 reveal subsets S
        min_cert_size = n
        for size in range(n + 1):
            for S in combinations(range(n), size):
                y_part = [y[i] if i in S else None for i in range(n)]
                lo, hi = missing_label_bounds(a, y_part, lib)
                compat = [v for z, v in vals.items() if all(z[i] == y[i] for i in S)]
                assert lo == min(compat)
                assert hi == max(compat)
                if lo > 0:
                    min_cert_size = min(min_cert_size, size)

        # Verify Theorem 1.4: agreeing-row prefix solver matches true brute-force minimum cardinality!
        proof = minimum_audit_proof(a, y, s, lib)
        assert proof["hindsight_optimum"] is not None
        assert proof["hindsight_optimum"][0] == min_cert_size
        assert proof["alternating_two_queue"] is not None
        assert proof["alternating_two_queue"] <= 2 * proof["best_prefix_split"][0]
        checked += 1

    assert checked == 6


def test_exact_reversal_radius_row_and_task() -> None:
    """Verify exact row and task-clustered reversal radii."""
    s = [0.1, 0.2, 0.3, 0.4, 0.8, 0.9]
    a = [0, 0, 1, 0, 1, 1]
    y = [0, 0, 1, 0, 1, 1]
    tasks = ["t1", "t1", "t2", "t2", "t3", "t3"]
    rep = certify_incremental_value(a, y, threshold_library(s), tasks=tasks)
    assert rep.margin == Fraction(1, 2)
    assert rep.binding_volumes == (2, 4)
    assert rep.row_reversal_radius == 1
    assert rep.task_reversal_radius == 1


def test_policy_improvement_bounds_for_confusion_matrix() -> None:
    """Fixed confusion matrix (80% accuracy) can yield negative or positive RL policy gain."""
    res = policy_improvement_bounds_for_confusion_matrix(tp=40, fp=10, fn=10, tn=40, eta=1.0)
    assert res["max_policy_gain"] > 0.15
    assert res["min_policy_gain"] < 0.0
    assert res["spread"] > 0.20
