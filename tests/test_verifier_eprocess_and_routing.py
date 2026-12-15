"""Unit tests for O(L) upper-hull certification, Composite-Hull Betting E-Processes,
and Cost-Sensitive Interval Routing DP."""

from __future__ import annotations

import random

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    threshold_library,
)
from openadapt_evals.prism.verifier_eprocess_and_routing import (
    composite_hull_eprocess,
    evaluate_interval_router,
    exact_upper_hull_margin,
    fit_interval_router,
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


def test_composite_hull_eprocess_null_type1_and_alt_power() -> None:
    """Verify:
    1. Under composite null (upgraded verifier is a pure threshold of cheap score + noise),
       anytime-valid Type-I error stays <= alpha across 400 independent trials.
    2. Under genuine alternative (upgraded verifier has strictly better discriminative signal),
       e-process crosses 1/alpha and rejects cleanly.
    """
    alpha = 0.05
    n_null_trials = 400
    false_rejects = 0
    rng = random.Random(777)

    for _ in range(n_null_trials):
        n = 120
        s = [rng.choice([0.1, 0.3, 0.5, 0.7, 0.9]) for _ in range(n)]
        # True label depends ONLY on cheap score s (so no policy can beat the optimal threshold of s)
        y = [1 if rng.random() < sv else 0 for sv in s]
        # Candidate policy 'a' is just s >= 0.5 (lies inside P_K -> null holds!)
        a = [1 if sv >= 0.5 else 0 for sv in s]
        if sum(a) in (0, n):
            continue
        res = composite_hull_eprocess(a, y, s, alpha=alpha, max_bet=0.4)
        if res.rejected:
            false_rejects += 1

    # Ville's inequality guarantees E[reject] <= alpha; allow small Monte Carlo margin
    assert false_rejects / n_null_trials <= alpha + 0.025, f"Type-I error too high: {false_rejects}/{n_null_trials}"

    # Alternative: cheap score is uninformative (0.5), upgraded verifier is 90% accurate
    n_alt = 400
    s_alt = [rng.choice([0.2, 0.5, 0.8]) for _ in range(n_alt)]
    y_alt = [rng.randint(0, 1) for _ in range(n_alt)]
    a_alt = [yi if rng.random() < 0.90 else (1 - yi) for yi in y_alt]
    res_alt = composite_hull_eprocess(a_alt, y_alt, s_alt, alpha=0.01, max_bet=0.5)
    assert res_alt.rejected
    assert res_alt.stopping_step is not None and res_alt.stopping_step < n_alt


def test_interval_router_beats_cheap_out_of_sample() -> None:
    """Verify exact IntervalRouter DP learns to rerank only the ambiguous tie block out-of-sample."""
    rng = random.Random(2027)
    # 3 cheap score levels: 0.1 (always neg), 0.5 (ambiguous tie where z is 95% accurate), 0.9 (always pos)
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
    # Should rerank ONLY the middle 0.5 block (not 0.1 or 0.9)
    assert router.rerank_intervals == [(0.5, 0.5)]
    ev = evaluate_interval_router(router, s_te, z_te, y_te)
    assert ev["extra_tp_per_1000_routed"] > 10.0
    assert ev["avg_call_rate_pct"] < 20.0
    assert ev["net_obj_per_1000_routed"] > ev["net_obj_per_1000_full"]
