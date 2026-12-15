"""Unit tests verifying:
- Theorem 1 (Minimax Leaderboard Guarantee & Menu Collapse) against BOTH reduced LP and an
  independent full-coupling LP oracle over joint tables Q_j(y, x, z).
- Theorem 2 (Budgeted Minimax Frontier & Active-Contact Breaking of Menu Collapse): exact
  finite-breakpoint dual vs LP, Astra's 3-specialist counterexample, tiny-d edge case (1e-14),
  equal-price, zero-gain, atoms, and endpoint saturation (B=0, B=B_max, B>B_max).
- Theorem 3 (Blackwell Option-Value Factorization + shared-blind-spot separation + strict floor budgets).
"""

from __future__ import annotations

import math
import random
import numpy as np

from openadapt_evals.prism.second_opinion import (
    active_contact_breaks_menu_collapse,
    evaluate_pairwise_second_opinion,
    floor_budget_mask,
    full_coupling_minimax_oracle_lp,
    minimax_budgeted_frontier_dual,
    minimax_budgeted_frontier_lp,
    minimax_leaderboard_guarantee_constant_price,
    minimax_leaderboard_guarantee_lp,
)


def test_theorem1_constant_price_matches_reduced_and_full_coupling_lp() -> None:
    """Verify Theorem 1 closed-form G* against:
    (a) 30 independent reduced HiGHS LPs (1e-8), and
    (b) 20 independent FULL-COUPLING joint-table LPs over Q_j(y, x, z) (1e-10).
    """
    rng = random.Random(202702)
    for _ in range(30):
        M = rng.randint(5, 15)
        J = rng.randint(1, 6)
        p_raw = [rng.uniform(0.1, 2.0) for _ in range(M)]
        p_x = [v / sum(p_raw) for v in p_raw]
        r_x = [rng.uniform(0.0, 0.5) for _ in range(M)]
        R_list = [rng.uniform(0.02, 0.45) for _ in range(J)]
        c_list = [rng.uniform(0.0, 0.25) for _ in range(J)]
        c_mat = [[c_list[j]] * M for j in range(J)]

        g_closed, _ = minimax_leaderboard_guarantee_constant_price(r_x, p_x, R_list, c_list)
        g_lp = minimax_leaderboard_guarantee_lp(r_x, p_x, R_list, c_mat)
        assert abs(g_closed - g_lp) < 1e-8, f"Mismatch: closed={g_closed} vs lp={g_lp}"

    # Independent full-coupling oracle verification over explicit joint marginals P(Y, X) and P(Y, Z_j)
    np_rng = np.random.default_rng(202706)
    for _ in range(20):
        M = int(np_rng.integers(3, 6))
        J = int(np_rng.integers(1, 4))
        a = float(np_rng.uniform(0.6, 2.0))
        b = float(np_rng.uniform(0.6, 2.0))
        p_y1 = float(np_rng.uniform(0.25, 0.75))
        p_y0 = 1.0 - p_y1

        p_x_given_y0 = np_rng.dirichlet(np.ones(M))
        p_x_given_y1 = np_rng.dirichlet(np.ones(M))
        p_yx = np.vstack([p_y0 * p_x_given_y0, p_y1 * p_x_given_y1])
        p_x = p_yx[0] + p_yx[1]
        r_x = np.minimum(a * p_yx[0], b * p_yx[1]) / p_x

        p_yz_list = []
        R_list = []
        c_list = []
        for _ in range(J):
            K = int(np_rng.integers(2, 5))
            p_yz = np.vstack([p_y0 * np_rng.dirichlet(np.ones(K)), p_y1 * np_rng.dirichlet(np.ones(K))])
            p_yz_list.append(p_yz)
            R_list.append(float(np.sum(np.minimum(a * p_yz[0], b * p_yz[1]))))
            c_list.append(float(np_rng.uniform(0.0, 0.25)))

        g_closed, _ = minimax_leaderboard_guarantee_constant_price(r_x, p_x, R_list, c_list)
        g_full = full_coupling_minimax_oracle_lp(p_yx, p_yz_list, c_list, a=a, b=b)
        assert abs(g_closed - g_full) < 1e-10, f"Full-coupling mismatch: closed={g_closed} vs full={g_full}"


def test_theorem2_budgeted_frontier_exact_dual_and_active_contact_edge_cases() -> None:
    """Verify Theorem 2:
    1. Exact finite-breakpoint dual matches LP across 30 random menus (1e-10).
    2. Referee's tiny-d edge case (d=1e-14, B=5e-15 -> exact 0.15).
    3. Referee's 3-specialist counterexample (d=[1,2,3], R=[0.20, 0.125, 0.05], r=0.5):
       breaks on (1,2) and (2,3), does NOT break at interior contact B=2.
    4. Pareto-incomparable non-breaking example (d=[1,2], R=[0.4, 0.1], r=0.5): never breaks.
    5. Endpoints B=0, B=B_max, B>B_max, equal prices, zero gain, and discrete atoms.
    """
    rng = random.Random(202705)
    for _ in range(30):
        M = rng.randint(4, 10)
        J = rng.randint(2, 5)
        p_raw = [rng.uniform(0.2, 2.0) for _ in range(M)]
        p_x = [v / sum(p_raw) for v in p_raw]
        r_x = [rng.uniform(0.0, 0.5) for _ in range(M)]
        R_list = [rng.uniform(0.01, 0.35) for _ in range(J)]
        d_list = [rng.uniform(0.5, 5.0) for _ in range(J)]
        B = rng.uniform(0.1, 2.5)
        g_lp, _ = minimax_budgeted_frontier_lp(r_x, p_x, R_list, d_list, B)
        g_dual = minimax_budgeted_frontier_dual(r_x, p_x, R_list, d_list, B)
        assert abs(g_lp - g_dual) < 1e-10, f"Budgeted mismatch: lp={g_lp} vs dual={g_dual}"

        g_single_max = max(minimax_budgeted_frontier_dual(r_x, p_x, [R_list[j]], [d_list[j]], B) for j in range(J))
        breaks_char, _, pair = active_contact_breaks_menu_collapse(r_x, p_x, R_list, d_list, B)
        strictly_greater = (g_dual - g_single_max) > 1e-8
        assert breaks_char == strictly_greater, f"Active-contact mismatch at B={B}: char={breaks_char}, gap={g_dual - g_single_max}"
        if breaks_char and pair is not None:
            j1, j2 = pair
            assert (d_list[j1] - d_list[j2]) * (R_list[j1] - R_list[j2]) < 0.0

    # Referee's tiny-d edge case: exact 0.15 (previously failed under 1e-12 denominator floor)
    g_tiny = minimax_budgeted_frontier_dual([0.5], [1.0], [0.2], [1e-14], 5e-15)
    assert abs(g_tiny - 0.15) < 1e-12, f"Expected 0.15, got {g_tiny}"

    # Referee's 3-specialist counterexample: d=[1,2,3], R=[0.20, 0.125, 0.05], r=0.5
    r3, p3, R3, d3 = [0.5], [1.0], [0.20, 0.125, 0.05], [1.0, 2.0, 3.0]
    assert active_contact_breaks_menu_collapse(r3, p3, R3, d3, 1.5)[0] is True
    assert active_contact_breaks_menu_collapse(r3, p3, R3, d3, 2.0)[0] is False  # interior contact!
    assert active_contact_breaks_menu_collapse(r3, p3, R3, d3, 2.5)[0] is True
    assert abs(minimax_budgeted_frontier_dual(r3, p3, R3, d3, 2.0) - 0.375) < 1e-12

    # Pareto-incomparable non-breaking example: d=[1,2], R=[0.4, 0.1], r=0.5
    for B_test in (0.0, 0.5, 1.0, 1.5, 2.0, 3.0):
        assert active_contact_breaks_menu_collapse([0.5], [1.0], [0.4, 0.1], [1.0, 2.0], B_test)[0] is False

    # Equal-price, zero-gain, and endpoint saturation (B=0, B=B_max, B>B_max)
    assert minimax_budgeted_frontier_dual([0.5], [1.0], [0.2, 0.1], [2.0, 2.0], 1.0) == minimax_budgeted_frontier_dual([0.5], [1.0], [0.1], [2.0], 1.0)
    assert minimax_budgeted_frontier_dual([0.3], [1.0], [0.4, 0.5], [1.0, 2.0], 1.5) == 0.0
    assert minimax_budgeted_frontier_dual([0.5], [1.0], [0.20, 0.05], [1.0, 3.0], 0.0) == 0.0
    assert abs(minimax_budgeted_frontier_dual([0.5], [1.0], [0.20, 0.05], [1.0, 3.0], 3.0) - 0.45) < 1e-12
    assert abs(minimax_budgeted_frontier_dual([0.5], [1.0], [0.20, 0.05], [1.0, 3.0], 5.0) - 0.45) < 1e-12


def test_theorem3_exact_blackwell_option_value_factorization() -> None:
    """Analytically verify L(s, mu) = mu*(1-mu)*TV(P(Z|Y=1,s), P(Z|Y=0,s)) and unimodality in tau
    across 25 random conditional channel distributions P(Z | Y, s)."""
    rng = np.random.default_rng(202703)
    for _ in range(25):
        mu = float(rng.uniform(0.05, 0.95))
        K = int(rng.integers(2, 10))
        p1 = rng.dirichlet(np.ones(K))
        p0 = rng.dirichlet(np.ones(K))
        pz = mu * p1 + (1.0 - mu) * p0
        nu = (mu * p1) / pz

        def L_tau(tau: float) -> float:
            return float(np.sum(pz * np.maximum(nu - tau, 0.0)) - max(mu - tau, 0.0))

        l_at_mu = L_tau(mu)
        tv = float(0.5 * np.sum(np.abs(p1 - p0)))
        assert abs(l_at_mu - mu * (1.0 - mu) * tv) < 1e-12
        taus = np.linspace(0.0, 1.0, 201)
        assert l_at_mu >= max(L_tau(float(t)) for t in taus) - 1e-12


def test_option_value_router_beats_uncertainty_and_respects_strict_floor_budget() -> None:
    """Constructive shared-blind-spot separation + strict math.floor budget check."""
    rng = np.random.default_rng(202704)

    def gen(n: int):
        gaps, y1, y2 = [], [], []
        for _ in range(n):
            regime = int(rng.choice([0, 1, 2], p=[0.2, 0.2, 0.6]))
            if regime == 0:
                gaps.append(float(rng.uniform(0.0, 0.2)))
                y1.append(int(rng.random() < 0.50))
                y2.append(int(rng.random() < 0.50))
            elif regime == 1:
                gaps.append(float(rng.uniform(0.3, 0.5)))
                y1.append(int(rng.random() < 0.60))
                y2.append(int(rng.random() < 0.95))
            else:
                gaps.append(float(rng.uniform(0.7, 1.0)))
                y1.append(int(rng.random() < 0.98))
                y2.append(int(rng.random() < 0.80))
        return gaps, [0.0] * n, y1, y2

    g_tr, z_tr, y1_tr, y2_tr = gen(2000)
    g_te, z_te, y1_te, y2_te = gen(1999)  # odd n to verify strict floor!
    res = evaluate_pairwise_second_opinion(
        g_tr, z_tr, y1_tr, y2_tr, g_te, z_te, y1_te, y2_te, budget_frac=0.20, n_bins=5
    )
    assert res["option_value_minus_unc_pp"] > 5.0
    assert res["uncertainty_call_pct"] <= 20.0
    assert res["option_value_call_pct"] <= 20.0
    # Verify exact floor count on n=299 (must be 59, NOT 60!)
    m299 = floor_budget_mask(np.zeros(299), 0.20)
    assert int(m299.sum()) == math.floor(0.20 * 299) == 59
