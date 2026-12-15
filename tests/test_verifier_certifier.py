"""Unit tests for verifier_certifier.py with independent LP oracle & exhaustive enumeration."""

from __future__ import annotations

from fractions import Fraction
from itertools import combinations, product
import random

import numpy as np
from scipy.optimize import linprog

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    minimum_audit_proof,
    missing_label_bounds,
    threshold_library,
)


def _lp_oracle_margin(a: list[int], y: list[int], lib: list[list[int]]) -> float:
    """Completely independent LP solver for min_{b in P_K} (a - b)^T y over lambda in Delta_L."""
    L = len(lib)
    K = sum(a)
    a_arr = np.asarray(a, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    B = np.asarray(list(lib), dtype=float)  # shape (L, n)
    # Objective: min_lambda sum_j lambda_j (a - b^(j))^T y = a^T y - (B @ y)^T lambda
    c = -(B @ y_arr)
    A_eq = np.vstack([np.ones(L), B.sum(axis=1)])
    b_eq = np.array([1.0, float(K)])
    res = linprog(c, A_eq=A_eq, b_eq=b_eq, bounds=(0.0, 1.0), method="highs")
    assert res.success, f"LP failed: {res.message}"
    return float(a_arr @ y_arr + res.fun)


def test_part1_independent_lp_oracle() -> None:
    """Verify Theorem 1.1 exact rational two-policy reduction against an independent HiGHS LP solver
    across 25 random instances of varying sizes (n=7, 15, 30) and tie-heavy discrete scores."""
    rng = random.Random(202701)
    checked = 0
    for n in (7, 15, 30):
        for tie_heavy in (False, True):
            for _ in range(5):
                if tie_heavy:
                    s = [rng.choice([0.0, 0.1, 0.25, 0.5, 0.8, 1.0]) for _ in range(n)]
                else:
                    s = [round(rng.uniform(0.0, 1.0), 3) for _ in range(n)]
                a = [rng.randint(0, 1) for _ in range(n)]
                y = [rng.randint(0, 1) for _ in range(n)]
                if sum(a) in (0, n):
                    continue
                lib = threshold_library(s)
                rep = certify_incremental_value(a, y, lib, max_flips=0)
                lp_val = _lp_oracle_margin(a, y, lib)
                assert abs(float(rep.margin) - lp_val) < 1e-9
                checked += 1
    assert checked >= 25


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

        all_y = list(product([0, 1], repeat=n))
        vals = {z: certify_incremental_value(a, z, lib, max_flips=0).margin for z in all_y}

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


def test_tie_heavy_exhaustive_bounds_hindsight_and_reversal_radius() -> None:
    """Brute-force verify missing-label bounds, hindsight minimality, AND exact row/task reversal radii
    on tie-heavy discrete scores (mimicking real LLM confidence scores like {0.1, 0.2, 0.5, 0.8})."""
    rng = random.Random(99)
    n = 7
    checked = 0
    while checked < 5:
        s = [rng.choice([0.1, 0.2, 0.5, 0.8]) for _ in range(n)]
        a = [rng.randint(0, 1) for _ in range(n)]
        y = [rng.randint(0, 1) for _ in range(n)]
        tasks = ["t0", "t0", "t1", "t1", "t2", "t2", "t3"]
        if sum(a) in (0, n):
            continue
        lib = threshold_library(s)
        rep = certify_incremental_value(a, y, lib, tasks=tasks, max_flips=n)
        if rep.margin <= 0:
            continue

        # Exhaustive hindsight minimum cardinality over all 2^n reveal subsets
        min_cert_size = n
        for size in range(n + 1):
            for S in combinations(range(n), size):
                y_part = [y[i] if i in S else None for i in range(n)]
                lo, _ = missing_label_bounds(a, y_part, lib)
                if lo > 0:
                    min_cert_size = min(min_cert_size, size)
        proof = minimum_audit_proof(a, y, s, lib)
        assert proof["hindsight_optimum"] is not None
        assert proof["hindsight_optimum"][0] == min_cert_size
        assert proof["alternating_two_queue"] <= 2 * proof["best_prefix_split"][0]

        # Brute-force exact row reversal radius over all 2^n flip masks
        bf_row_rad = n
        for m in range(1, n + 1):
            for flip_idx in combinations(range(n), m):
                yf = [1 - y[i] if i in flip_idx else y[i] for i in range(n)]
                if certify_incremental_value(a, yf, lib, max_flips=0).margin <= 0:
                    bf_row_rad = m
                    break
            if bf_row_rad < n:
                break
        assert rep.row_reversal_radius == bf_row_rad

        # Brute-force exact task reversal radius over all task-corruption subsets
        uniq_t = sorted(set(tasks))
        bf_task_rad = len(uniq_t)
        for m in range(1, len(uniq_t) + 1):
            found = False
            for bad_t in combinations(uniq_t, m):
                bad_idxs = [i for i, t in enumerate(tasks) if t in bad_t]
                for assign in product([0, 1], repeat=len(bad_idxs)):
                    yf = list(y)
                    for idx, val in zip(bad_idxs, assign):
                        yf[idx] = val
                    if certify_incremental_value(a, yf, lib, max_flips=0).margin <= 0:
                        bf_task_rad = m
                        found = True
                        break
                if found:
                    break
            if found:
                break
        assert rep.task_reversal_radius == bf_task_rad
        checked += 1
    assert checked == 5
