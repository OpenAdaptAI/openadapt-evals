"""Unit tests for O(L) upper-hull certification, Split-Sample Composite-Hull Betting E-Processes,
and Cost-Sensitive Interval Routing DP."""

from __future__ import annotations

import random

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    threshold_library,
)
from openadapt_evals.prism.verifier_eprocess_and_routing import (
    evaluate_interval_router,
    exact_upper_hull_margin,
    fit_interval_router,
    split_sample_composite_hull_eprocess,
)


def test_exact_upper_hull_matches_contrast_certifier() -> None:
    """Verify O(L) exact integer upper-hull margin matches O(L^2) exact contrast certifier
    across 30 random continuous and tie-heavy instances."""
    rng = random.Random(12345)
    for n in (7, 20, 60):
        for tie_heavy in (False, True):
            for _ in range(5):
                s = [rng.choice([0.1, 0.2, 0.5, 0.8]) if tie_heavy else round(rng.uniform(0, 1), 3) for _ in range(n)]
                a = [rng.randint(0, 1) for _ in range(n)]
                y = [rng.randint(0, 1) for _ in range(n)]
                if sum(a) in (0, n):
                    continue
                m_fast = exact_upper_hull_margin(a, y, s)
                m_ref = certify_incremental_value(a, y, threshold_library(s), max_flips=0).margin
                assert m_fast == m_ref


def test_split_sample_eprocess_nontrivial_null_and_alt_power() -> None:
    """Verify Theorem 3 on a NON-TRIVIAL null where candidate policy 'a' is NOT in the threshold library:
    1. Under H0 (a is a noisy/independent policy with the same approval rate as the cheap score threshold,
       so a does NOT lie in the library and E_t genuinely fluctuates > 1 on some trials),
       anytime-valid Type-I error stays <= alpha across 400 independent i.i.d. trials.
    2. Under H1 (a has strictly better discriminative signal than s), e-process rejects cleanly at alpha=0.01.
    """
    alpha = 0.05
    n_null_trials = 400
    false_rejects = 0
    saw_e_gt_1 = 0
    rng = random.Random(777)

    for _ in range(n_null_trials):
        # Calibration split (n=100)
        s_cal = [rng.uniform(0.0, 1.0) for _ in range(100)]
        # Candidate 'a' is NOT a function of s_cal alone: mixes s with independent noise u
        a_cal = [1 if (0.5 * sv + 0.5 * rng.uniform(0.0, 1.0)) >= 0.5 else 0 for sv in s_cal]
        # Untouched i.i.d. test split (n=150): Y depends ONLY on s (so optimal s-threshold dominates noisy 'a'!)
        s_te = [rng.uniform(0.0, 1.0) for _ in range(150)]
        y_te = [1 if rng.random() < sv else 0 for sv in s_te]
        a_te = [1 if (0.5 * sv + 0.5 * rng.uniform(0.0, 1.0)) >= 0.5 else 0 for sv in s_te]
        res = split_sample_composite_hull_eprocess(
            a_cal, s_cal, a_te, y_te, s_te, alpha=alpha, max_bet=0.4, n_thresholds=10
        )
        if res.max_evalue > 1.01:
            saw_e_gt_1 += 1
        if res.rejected:
            false_rejects += 1

    # Confirm test is non-vacuous (wealth genuinely fluctuates above 1) AND Type-I error <= alpha
    assert saw_e_gt_1 > 20, f"Null test looks vacuous: only {saw_e_gt_1} trials had maxE > 1.01"
    assert false_rejects / n_null_trials <= alpha + 0.02, f"Type-I error too high: {false_rejects}/{n_null_trials}"

    # Alternative: cheap score is uninformative, upgraded verifier is 90% accurate
    s_cal_a = [rng.uniform(0.0, 1.0) for _ in range(100)]
    a_cal_a = [rng.randint(0, 1) for _ in range(100)]
    s_te_a = [rng.uniform(0.0, 1.0) for _ in range(400)]
    y_te_a = [rng.randint(0, 1) for _ in range(400)]
    a_te_a = [yi if rng.random() < 0.90 else (1 - yi) for yi in y_te_a]
    res_alt = split_sample_composite_hull_eprocess(
        a_cal_a, s_cal_a, a_te_a, y_te_a, s_te_a, alpha=0.01, max_bet=0.4, n_thresholds=10
    )
    assert res_alt.rejected
    assert res_alt.stopping_step is not None and res_alt.stopping_step < 400


def test_interval_router_beats_cheap_out_of_sample() -> None:
    """Verify exact IntervalRouter DP (with backpointers and consistent half-open bins)
    learns to rerank only the ambiguous tie block out-of-sample."""
    rng = random.Random(2027)

    def gen(n: int):
        s, z, y = [], [], []
        for _ in range(n):
            blk = rng.choice([0.1, 0.5, 0.9])
            yi = 0 if blk == 0.1 else (1 if blk == 0.9 else rng.randint(0, 1))
            zi = (0.9 if yi == 1 else 0.1) if rng.random() < 0.95 else (0.1 if yi == 1 else 0.9)
            s.append(blk)
            z.append(zi)
            y.append(yi)
        return s, z, y

    s_tr, z_tr, y_tr = gen(180)
    s_te, z_te, y_te = gen(180)
    router = fit_interval_router(s_tr, z_tr, y_tr, price=0.02, max_levels=10)
    assert router.rerank_bin_ranges == [(1, 1)]
    ev = evaluate_interval_router(router, s_te, z_te, y_te)
    assert ev["extra_tp_per_1000_routed"] > 10.0
    assert ev["avg_call_rate_pct"] < 20.0
    assert ev["net_obj_per_1000_routed"] > ev["net_obj_per_1000_full"]
