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
    adaptive_cascade_collapse_common_price,
    evaluate_pairwise_second_opinion,
    floor_budget_mask,
    full_coupling_minimax_oracle_lp,
    linial_nisan_small_menu_bound,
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
    # Include deliberately informative positive-gain cases (asymmetric losses, sharp/deterministic Z)
    np_rng = np.random.default_rng(202706)
    pos_gain_cases = 0
    for idx in range(25):
        M = int(np_rng.integers(3, 6))
        J = int(np_rng.integers(1, 4))
        a = float(np_rng.uniform(0.5, 2.5))
        b = float(np_rng.uniform(0.5, 2.5))
        p_y1 = float(np_rng.uniform(0.25, 0.75))
        p_y0 = 1.0 - p_y1

        p_x_given_y0 = np_rng.dirichlet(np.ones(M) * 2.0)
        p_x_given_y1 = np_rng.dirichlet(np.ones(M) * 2.0)
        p_yx = np.vstack([p_y0 * p_x_given_y0, p_y1 * p_x_given_y1])
        p_x = p_yx[0] + p_yx[1]
        r_x = np.minimum(a * p_yx[0], b * p_yx[1]) / p_x

        p_yz_list = []
        R_list = []
        c_list = []
        for j in range(J):
            if idx < 15 and j == 0:
                # Highly informative / near-deterministic specialist -> guarantees positive gain!
                eps = 0.0 if idx < 5 else float(np_rng.uniform(0.01, 0.08))
                p_yz = np.array([[p_y0 * (1.0 - eps), p_y0 * eps], [p_y1 * eps, p_y1 * (1.0 - eps)]])
                c_val = float(np_rng.uniform(0.0, 0.05))
            else:
                K = int(np_rng.integers(2, 5))
                p_yz = np.vstack([p_y0 * np_rng.dirichlet(np.ones(K)), p_y1 * np_rng.dirichlet(np.ones(K))])
                c_val = float(np_rng.uniform(0.0, 0.25))
            p_yz_list.append(p_yz)
            R_list.append(float(np.sum(np.minimum(a * p_yz[0], b * p_yz[1]))))
            c_list.append(c_val)

        g_closed, _ = minimax_leaderboard_guarantee_constant_price(r_x, p_x, R_list, c_list)
        g_full = full_coupling_minimax_oracle_lp(p_yx, p_yz_list, c_list, a=a, b=b)
        if g_closed > 1e-4:
            pos_gain_cases += 1
        assert abs(g_closed - g_full) < 1e-10, f"Full-coupling mismatch: closed={g_closed} vs full={g_full}"
    assert pos_gain_cases >= 15, f"Expected >=15 informative positive-gain full-coupling cases, got {pos_gain_cases}"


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

    # Referee's tiny-d edge case AND rescaled active-contact scale-invariance check!
    g_tiny = minimax_budgeted_frontier_dual([0.5], [1.0], [0.2], [1e-14], 5e-15)
    assert abs(g_tiny - 0.15) < 1e-12, f"Expected 0.15, got {g_tiny}"
    breaks_tiny, lam_tiny, pair_tiny = active_contact_breaks_menu_collapse(
        [0.5], [1.0], [0.20, 0.05], [1e-14, 3e-14], 2e-14
    )
    assert breaks_tiny is True and pair_tiny == (0, 1) and lam_tiny is not None and abs(lam_tiny - 7.5e12) < 1e6

    # Referee's nondegenerate atom test: r=(0.05, 0.5), p=(0.5, 0.5), d=(1, 3), R=(0.1, 0.05)
    # At lam=0.05: I_1=[0.5, 1.0], I_2={1.5}, so strict-breaking gap is precisely (1.0, 1.5)!
    r_at, p_at, R_at, d_at = [0.05, 0.5], [0.5, 0.5], [0.1, 0.05], [1.0, 3.0]
    assert active_contact_breaks_menu_collapse(r_at, p_at, R_at, d_at, 0.75)[0] is False
    assert active_contact_breaks_menu_collapse(r_at, p_at, R_at, d_at, 1.0)[0] is False
    assert active_contact_breaks_menu_collapse(r_at, p_at, R_at, d_at, 1.25)[0] is True
    assert active_contact_breaks_menu_collapse(r_at, p_at, R_at, d_at, 1.5)[0] is False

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


def test_theorem4_linial_nisan_bounds_and_corollary1_adaptive_collapse() -> None:
    """Verify Theorem 4 exact C_{J,k} constants (including J=27 RewardBench menu) and
    Corollary 1 arbitrary-depth adaptive cascade collapse at common price c."""
    # Exact closed forms: C_{J,1} = J, C_{J,2} = floor((J+1)^2/4)/J, C_{J,J} = 1
    for J in (5, 10, 27):
        c1, _ = linial_nisan_small_menu_bound(J, 1)
        c2, _ = linial_nisan_small_menu_bound(J, 2)
        cJ, _ = linial_nisan_small_menu_bound(J, J)
        assert abs(c1 - float(J)) < 1e-9
        assert abs(c2 - ((J + 1) ** 2 // 4) / float(J)) < 1e-9
        assert abs(cJ - 1.0) < 1e-9
    # Verify RewardBench J=27 table values: k=1 -> 27.0, k=2 -> 196/27 (7.259259...), k=3 -> 3.600
    c27_2, _ = linial_nisan_small_menu_bound(27, 2)
    c27_3, _ = linial_nisan_small_menu_bound(27, 3)
    assert abs(c27_2 - 196.0 / 27.0) < 1e-9
    assert abs(c27_3 - 3.6) < 1e-3

    # Verify Corollary 1 matches Theorem 1 constant-price formula when c_j == c
    rng = random.Random(202707)
    for _ in range(20):
        M = rng.randint(4, 10)
        J = rng.randint(2, 6)
        p_raw = [rng.uniform(0.1, 2.0) for _ in range(M)]
        p_x = [v / sum(p_raw) for v in p_raw]
        r_x = [rng.uniform(0.0, 0.5) for _ in range(M)]
        R_list = [rng.uniform(0.02, 0.45) for _ in range(J)]
        c = rng.uniform(0.0, 0.25)
        g_adapt = adaptive_cascade_collapse_common_price(r_x, p_x, R_list, c)
        g_t1, _ = minimax_leaderboard_guarantee_constant_price(r_x, p_x, R_list, [c] * J)
        assert abs(g_adapt - g_t1) < 1e-12


def test_primal_budgeted_lp_tiny_price_scaling():
    """Regression test for tiny-price AND mixed-scale LP scaling."""
    from openadapt_evals.prism.second_opinion import (
        minimax_budgeted_frontier_dual,
        minimax_budgeted_frontier_lp,
        solve_aligned_table_policy,
    )

    # 1. Single tiny-price partner
    val_dual = minimax_budgeted_frontier_dual([0.5], [1.0], [0.2], [1e-14], 5e-15)
    val_lp, q_mat = minimax_budgeted_frontier_lp([0.5], [1.0], [0.2], [1e-14], 5e-15)
    assert abs(val_dual - 0.15) < 1e-12
    assert abs(val_lp - 0.15) < 1e-12
    assert abs(float(q_mat[0, 0]) - 0.5) < 1e-9

    # 2. Mixed-scale partners: d = (1e-14, 1.0), R = (0.2, 0.5), B = 5e-15
    val_dual_m = minimax_budgeted_frontier_dual([0.5], [1.0], [0.2, 0.5], [1e-14, 1.0], 5e-15)
    val_lp_m, q_mat_m = minimax_budgeted_frontier_lp([0.5], [1.0], [0.2, 0.5], [1e-14, 1.0], 5e-15)
    assert abs(val_dual_m - 0.15) < 1e-12
    assert abs(val_lp_m - 0.15) < 1e-12
    assert abs(float(q_mat_m[0, 0]) - 0.5) < 1e-9
    assert float(q_mat_m[1, 0]) <= 1e-12

    # 3. Aligned-table solver with mixed-scale conditional costs
    gain_a, spend_a, q_a = solve_aligned_table_policy(
        [1.0], [[0.30, 0.0]], budget=5e-15, c_hj=[[1e-14, 1.0]]
    )
    assert abs(gain_a - 0.15) < 1e-12
    assert spend_a <= 5e-15 * (1.0 + 1e-6)
    assert abs(float(q_a[0, 0]) - 0.5) < 1e-9

    # 4. Single partner with price=1.0, B=5e-13 (must NOT be pruned to 0!)
    gain_b, spend_b, q_b = solve_aligned_table_policy(
        [1.0], [[0.30]], budget=5e-13, c_hj=[[1.0]]
    )
    assert abs(gain_b - 1.5e-13) < 1e-20
    assert abs(spend_b - 5e-13) < 1e-20
    assert abs(float(q_b[0, 0]) - 5e-13) < 1e-20

    # 5. Zero budget with a free positive-gain action (c=0, D=0.25) must attain 0.25!
    gain_z, spend_z, q_z = solve_aligned_table_policy(
        [1.0], [[0.25, 0.40]], budget=0.0, c_hj=[[0.0, 1.0]]
    )
    assert abs(gain_z - 0.25) < 1e-12
    assert spend_z == 0.0
    assert abs(float(q_z[0, 0]) - 1.0) < 1e-12 and float(q_z[0, 1]) == 0.0


def test_aligned_table_solver_and_2beps_regret_tightness():
    """Verify Leaderboard 2.0 aligned-table solver: safe abstention, conditional costs,
    and tight 2*B*eps regret witness (Theorem 4 Part 3)."""
    from openadapt_evals.prism.second_opinion import solve_aligned_table_policy

    # 1. Safe abstention on negative cells + heterogeneous conditional costs
    w = [0.5, 0.5]
    D = [[-0.05, 0.10], [0.20, -0.02]]
    C = [[1.0, 2.0], [1.0, 1.0]]
    gain, spend, q = solve_aligned_table_policy(w, D, budget=1.0, c_hj=C)
    assert q[0, 0] < 1e-9 and q[1, 1] < 1e-9  # never calls negative-gain cells
    assert abs(spend - 1.0) < 1e-9
    # Cell 1 (D=0.20, C=1.0) has higher gain/cost (0.20) than Cell 0 j=1 (0.10/2.0=0.05):
    # spend 0.5 on cell 1 (gain 0.10), remaining 0.5 on cell 0 j=1 (q=0.5, gain 0.025)
    assert abs(gain - 0.125) < 1e-9

    # 2. Tight 2*B*eps regret witness: 1 cell, 2 partners, strictly |D_hat - D_true| <= eps
    eps = 0.03
    delta = 1e-5
    B = 0.25
    D_true = [[2.0 * (eps - delta), 0.0]]
    D_hat = [[eps - 2.0 * delta, eps]]
    assert np.max(np.abs(np.array(D_hat) - np.array(D_true))) <= eps + 1e-12
    opt_true, _, _ = solve_aligned_table_policy([1.0], D_true, budget=B)
    _, _, q_hat = solve_aligned_table_policy([1.0], D_hat, budget=B)
    val_hat_under_true = float(q_hat[0, 0] * D_true[0][0] + q_hat[0, 1] * D_true[0][1])
    regret = opt_true - val_hat_under_true
    assert abs(regret - 2.0 * B * (eps - delta)) < 1e-9


def test_menu_compression_gamma_k():
    """Verify exact Gamma_k compression diagnostic against explicit multi-budget LP sweep."""
    from openadapt_evals.prism.second_opinion import (
        menu_compression_gamma_k,
        solve_aligned_table_policy,
    )

    # Non-additive 2x2 reversal: D = [[0.24, 0.0], [0.0, 0.24]], equal weights
    w = [0.5, 0.5]
    D = [[0.24, 0.0], [0.0, 0.24]]
    g1, sub1 = menu_compression_gamma_k(w, D, k=1)
    g2, sub2 = menu_compression_gamma_k(w, D, k=2)
    assert abs(g1 - 0.12) < 1e-12 and len(sub1) == 1
    assert abs(g2 - 0.0) < 1e-12 and sub2 == (0, 1)

    # Cross-check against explicit budget sweep sup_B [F_J(B) - F_S(B)]
    for B in (0.2, 0.5, 1.0):
        f_full, _, _ = solve_aligned_table_policy(w, D, budget=B)
        f_sub, _, _ = solve_aligned_table_policy(w, D, budget=B, submenu=list(sub1))
        assert f_full - f_sub <= g1 + 1e-12
    f_full1, _, _ = solve_aligned_table_policy(w, D, budget=1.0)
    f_sub1, _, _ = solve_aligned_table_policy(w, D, budget=1.0, submenu=list(sub1))
    assert abs((f_full1 - f_sub1) - g1) < 1e-12

    # Adding a dominant specialist (0.30, 0.30) collapses Gamma_1 to 0!
    D_exp = [[0.24, 0.0, 0.30], [0.0, 0.24, 0.30]]
    g1_exp, sub1_exp = menu_compression_gamma_k(w, D_exp, k=1)
    assert abs(g1_exp - 0.0) < 1e-12 and sub1_exp == (2,)

    # Edge cases: J=0, k=0, and all-zero deduplicated greedy fallback
    g_empty, sub_empty = menu_compression_gamma_k([1.0], np.zeros((1, 0)), k=0)
    assert g_empty == 0.0 and sub_empty == ()
    g_zero, sub_zero = menu_compression_gamma_k([0.5, 0.5], np.zeros((2, 5)), k=3, exact=False)
    assert g_zero == 0.0 and len(set(sub_zero)) == 3

    # Exact MILP vs greedy counterexample (H=7, J=79, k=3 -> comb(79,3) = 79,079 > 50,000):
    # Partner 0 covers cells {0,1,2,3} with 0.25 (total 4/7 * 0.25), while partners {1,2,3}
    # partition all 7 cells ({0,1,4}, {2,5}, {3,6}) with 0.25 -> exact Gamma_3 = 0.0,
    # whereas greedy picks partner 0 first and cannot cover all 7 cells in 3 picks!
    w7 = np.ones(7) / 7.0
    D7 = np.zeros((7, 79))
    D7[[0, 1, 2, 3], 0] = 0.25
    D7[[0, 1, 4], 1] = 0.25
    D7[[2, 5], 2] = 0.25
    D7[[3, 6], 3] = 0.25
    g_greedy, sub_greedy = menu_compression_gamma_k(w7, D7, k=3, exact=False)
    assert g_greedy > 0.03 and len(set(sub_greedy)) == 3
    g_exact, sub_exact = menu_compression_gamma_k(w7, D7, k=3, exact=True)
    assert abs(g_exact - 0.0) < 1e-12 and sub_exact == (1, 2, 3)

    # Tiny-scale (1e-6) regression test for MILP objective normalization
    g_tiny, sub_tiny = menu_compression_gamma_k(w7, D7 * 1e-6, k=3, exact=True)
    assert abs(g_tiny - 0.0) < 1e-18 and sub_tiny == (1, 2, 3)


def test_adaptive_price_ratio_bound_and_identifiability_scaling() -> None:
    """Regression tests for Theorem 12 price-ratio bound (including NaN rejection) and
    Proposition 3 identifiability_certificate_interval (including tiny-scale s=1e-12 columns)."""
    import pytest
    from openadapt_evals.prism.second_opinion import (
        adaptive_price_ratio_bound,
        identifiability_certificate_interval,
    )

    assert abs(adaptive_price_ratio_bound(0.5, 1.0) - 0.0) < 1e-15
    assert abs(adaptive_price_ratio_bound(0.5, 2.0) - 0.0625) < 1e-15
    assert abs(adaptive_price_ratio_bound(0.5, float("inf")) - 0.125) < 1e-15
    with pytest.raises(ValueError):
        adaptive_price_ratio_bound(0.5, float("nan"))
    with pytest.raises(ValueError):
        adaptive_price_ratio_bound(float("nan"), 2.0)

    # Astra's s=1e-12 scaling counterexample: A = [[1, s], [1, -s]], v = [1, -1] => z = [0, 0]
    for s in (1.0, 1e-12):
        A = [[1.0, s], [1.0, -s]]
        bar_v, lo, hi, z = identifiability_certificate_interval(A, [1.0, -1.0], delta=0.5)
        assert abs(bar_v) < 1e-15 and abs(lo) < 1e-12 and abs(hi) < 1e-12 and np.max(np.abs(z)) < 1e-12

    # Probability normalization safeguard: constant payoff v=[1, 1] must have zero radius even
    # when caller omits the constant-ones column from A (e.g. A=[[1], [0]]).
    bar_c, lo_c, hi_c, z_c = identifiability_certificate_interval([[1.0], [0.0]], [1.0, 1.0], delta=0.5)
    assert abs(bar_c - 1.0) < 1e-15 and abs(lo_c - 1.0) < 1e-12 and abs(hi_c - 1.0) < 1e-12 and abs(float(np.sum(z_c))) < 1e-12

    # Tiny-scale objective (1e-12) & nonfinite input rejection
    bar_t, lo_t, hi_t, _ = identifiability_certificate_interval([[1.0], [1.0]], [1e-12, -1e-12], delta=0.5)
    assert abs(bar_t) < 1e-24 and abs(lo_t - (-5e-13)) < 1e-20 and abs(hi_t - 5e-13) < 1e-20
    with pytest.raises(ValueError):
        identifiability_certificate_interval([[1.0, float("nan")], [1.0, 0.0]], [1.0, -1.0], delta=0.5)
    with pytest.raises(ValueError):
        identifiability_certificate_interval([[1.0], [1.0]], [float("inf"), 0.0], delta=0.5)


def test_two_group_lehmer_codec_and_assignment_regret() -> None:
    """Verify canonical Lehmer codec interoperability (leaderboard_audit <-> verify_v13_lcb_codec),
    exact bit counts (M=28 -> 98 bits, M=25 -> 84 bits, M=57 -> 255 bits), packed-byte serialization,
    exact-Fraction CSV unit/percent equivalence preserving ties, fractional quotas (e.g., 88.5),
    archived LCB/LiveBench integers, boundary quotas, and all 3 LP reweighting verdicts."""
    import json
    import sys
    from fractions import Fraction
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    scripts_dir = str(repo_root / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from leaderboard_audit import (
        _normalize_csv_scores,
        decode_contrast_permutation,
        decode_two_group_allocation,
        encode_contrast_permutation,
        exact_assignment_minimax_regret,
        pack_lehmer_bytes,
        run_reweighting_audit,
        unpack_lehmer_bytes,
    )
    import verify_v13_lcb_codec as lcb_codec

    # 1. Exact bit counts, packed-byte round trip, cross-module interoperability, ties, unequal capacities
    rng = np.random.default_rng(2027)
    for M, expected_bits, expected_bytes in [(28, 98, 13), (25, 84, 11), (57, 255, 32)]:
        c = rng.uniform(-1.0, 1.0, size=M).tolist()
        if M == 25:
            c[3] = c[1]  # explicit tie
            c[7] = c[1]
        code, n_bits, _ = encode_contrast_permutation(c)
        assert n_bits == expected_bits
        assert code == lcb_codec.encode(c)
        packed = pack_lehmer_bytes(code, M)
        assert len(packed) == expected_bytes
        ranks_cli = unpack_lehmer_bytes(packed, M)
        ranks_lcb = lcb_codec.decode(code, M)
        assert ranks_cli == ranks_lcb == decode_contrast_permutation(code, M)
        n_a, n_b = 7, 19
        for q in (0, 5, 7, 13, 19, 26):
            for i in range(min(M, 8)):
                for j in range(min(M, 8)):
                    if i == j:
                        continue
                    xa, xb = decode_two_group_allocation(ranks_cli, i, j, n_a, n_b, float(q))
                    xa2, xb2 = lcb_codec.route(ranks_lcb, i, j, n_a, n_b, q)
                    assert xa == xa2 and xb == xb2 and abs((xa + xb) - q) < 1e-12
                    if c[j] > c[i]:
                        assert xa == float(min(n_a, q))
                    elif c[j] < c[i]:
                        assert xa == float(max(0, q - n_b))

    # 2. Exact-Fraction CSV normalization: unit [0,1] and percent [0,100] preserve exact ties identically
    rows_unit = [
        {"group": "A", "m0": "0.1", "m1": "0.3", "m2": "0.3"},
        {"group": "A", "m0": "0.2", "m1": "0.1", "m2": "0.1"},
        {"group": "B", "m0": "0.0", "m1": "0.1", "m2": "0.1"},
        {"group": "B", "m0": "0.0", "m1": "0.0", "m2": "0.0"},
    ]
    rows_pct = [
        {"group": r["group"], "m0": str(float(r["m0"]) * 100), "m1": str(float(r["m1"]) * 100), "m2": str(float(r["m2"]) * 100)}
        for r in rows_unit
    ]
    nu, su = _normalize_csv_scores(rows_unit, ["m0", "m1", "m2"], "auto")
    npct, sp = _normalize_csv_scores(rows_pct, ["m0", "m1", "m2"], "auto")
    assert su == "unit" and sp == "percent" and nu == npct
    cu = [(nu[m][0] + nu[m][1]) / 2 - (nu[m][2] + nu[m][3]) / 2 for m in ("m0", "m1", "m2")]
    assert cu[0] == cu[1] == cu[2] == Fraction(3, 20)  # exact tie preserved (fails in IEEE-754 float!)

    # 3. Verify ACTUAL archived LiveCodeBench 98-bit integer and LiveBench 32-byte packed messages
    lcb_json = json.loads((repo_root / "docs/eval_results/icml2027_v13_lcb_contrast_results.json").read_text())
    lcb_code = int(lcb_json["codec"]["code"])
    assert unpack_lehmer_bytes(pack_lehmer_bytes(lcb_code, 28), 28) == lcb_codec.decode(lcb_code, 28)
    assert lcb_json["codec"]["bits"] == 98

    lb_json = json.loads((repo_root / "docs/eval_results/icml2027_v13_livebench_confirmation_dec2026.json").read_text())
    for panel_key in ("disjoint_if_vs_language", "coding_vs_language_with_lcb_overlap"):
        lb_code = int(lb_json[panel_key]["lehmer_code"])
        lb_bytes = bytes.fromhex(lb_json[panel_key]["packed_hex"])
        assert len(lb_bytes) == 32 and lb_json[panel_key]["optimal_report_bits"] == 255
        assert unpack_lehmer_bytes(lb_bytes, 57) == lcb_codec.decode(lb_code, 57)

    rb_json = json.loads((repo_root / "docs/eval_results/icml2027_v133_routerbench_prospective_dec2026.json").read_text())
    rb_code = int(rb_json["meta"]["lehmer_code"])
    rb_bytes = bytes.fromhex(rb_json["meta"]["packed_hex"])
    assert len(rb_bytes) == 4 and rb_json["meta"]["optimal_report_bits"] == 26
    assert unpack_lehmer_bytes(rb_bytes, 11) == lcb_codec.decode(rb_code, 11)

    # 4. Exact LiveCodeBench August Hard witness (3/13), boundary quotas, and exact fractional quota (88.5)
    lcb = exact_assignment_minimax_regret([1] * 14 + [0] * 12, n_a=13, n_b=13, quota=13)
    assert lcb["status"] == "Insufficient" and lcb["regret_fraction"] == "3/13"
    assert exact_assignment_minimax_regret([1] * 14 + [0] * 12, n_a=13, n_b=13, quota=0)["status"] == "Supported"
    assert exact_assignment_minimax_regret([1] * 14 + [0] * 12, n_a=13, n_b=13, quota=26)["status"] == "Supported"
    frac_q = exact_assignment_minimax_regret([1] * 80 + [0] * 97, n_a=89, n_b=88, quota=Fraction(177, 2))
    assert frac_q["status"] == "Insufficient" and frac_q["regret_fraction"] != "0"

    # 5. Reweighting LP audit via CLI backend exercises all 3 verdicts + scale invariance at 1e-12 + budget bounds
    rows_supp = [{"group": "A", "inc": "0", "spec": "1"}] * 4 + [{"group": "B", "inc": "0", "spec": "0"}] * 4
    assert run_reweighting_audit(rows_supp, "group", "inc", "spec", budget_frac=0.5, delta=0.5, tol=0.0)["status"] == "Supported"
    rows_ambig = (
        [{"group": "A", "inc": "0", "spec": "1"}] * 3
        + [{"group": "A", "inc": "0", "spec": "0"}] * 2
        + [{"group": "B", "inc": "0", "spec": "1"}] * 2
        + [{"group": "B", "inc": "0", "spec": "0"}] * 3
    )
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=0.5, delta=1.0, tol=0.0)["status"] == "Insufficient"
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=0.5, delta=1.0, tol=0.5)["status"] == "Unresolved"
    # Scale invariance: 1e-12 rescaled ambiguous example must STILL return Insufficient at tol=0 (never Supported!)
    rows_tiny = [
        {"group": r["group"], "inc": "0", "spec": "1e-12" if r["spec"] == "1" else "0"}
        for r in rows_ambig
    ]
    rw_tiny = run_reweighting_audit(rows_tiny, "group", "inc", "spec", budget_frac=0.5, delta=1.0, tol=0.0)
    assert rw_tiny["status"] == "Insufficient" and rw_tiny["regret_lb_pp"] > 0.0
    # Tiny interior budgets (1e-15 and 1-1e-15) and barely-past-critical delta (nextafter(0.25, 1.0)) in both row orders
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=Fraction(1, 10**15), delta=1.0, tol=0.0)["status"] != "Supported"
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=Fraction(10**15 - 1, 10**15), delta=1.0, tol=0.0)["status"] != "Supported"
    delta_next = math.nextafter(0.25, 1.0)
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=0.5, delta=delta_next, tol=0.0)["status"] == "Unresolved"
    assert run_reweighting_audit(list(reversed(rows_ambig)), "group", "inc", "spec", budget_frac=0.5, delta=delta_next, tol=0.0)["status"] == "Unresolved"
    assert run_reweighting_audit(rows_ambig, "group", "inc", "spec", budget_frac=0.5, delta=0.25 + 1e-13, tol=0.0)["status"] != "Supported"
    # Invalid budget > 1 must raise ValueError and be rejected by --demo-lcb
    import pytest
    with pytest.raises(ValueError):
        run_reweighting_audit(rows_supp, "group", "inc", "spec", budget_frac=1.5, delta=0.5, tol=0.0)
    import subprocess as _sub
    cli_path = str(repo_root / "scripts" / "leaderboard_audit.py")
    assert _sub.run([sys.executable, cli_path, "--demo-lcb", "--budget", "1.5"], capture_output=True).returncode != 0
    # Exact Fraction preservation in decode_two_group_allocation
    xa_f, xb_f = decode_two_group_allocation([0, 1], 0, 1, 89, 88, Fraction(177, 2))
    assert xa_f == Fraction(177, 2) and xb_f == Fraction(0)

    # 6. End-to-end CLI main() CSV regression test (unit & percent scales produce identical code & exact regret)
    import csv as _csv
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p_unit = Path(td) / "u.csv"
        p_pct = Path(td) / "p.csv"
        for p, rows_src in [(p_unit, rows_unit), (p_pct, rows_pct)]:
            with p.open("w", newline="") as fh:
                w = _csv.DictWriter(fh, fieldnames=["group", "m0", "m1", "m2"])
                w.writeheader()
                w.writerows(rows_src)
        cli = str(repo_root / "scripts" / "leaderboard_audit.py")
        out_u = json.loads(subprocess.check_output([sys.executable, cli, "--scores", str(p_unit), "--incumbent", "m0", "--specialist", "m1", "--budget", "0.5"]))
        out_p = json.loads(subprocess.check_output([sys.executable, cli, "--scores", str(p_pct), "--incumbent", "m0", "--specialist", "m1", "--budget", "0.5"]))
        assert out_u["lehmer_code"] == out_p["lehmer_code"]
        assert out_u["packed_hex"] == out_p["packed_hex"]
        assert out_u["assignment_audit"]["regret_fraction"] == out_p["assignment_audit"]["regret_fraction"]


def test_theorem3_bits_vs_regret_and_exact_chambers() -> None:
    """Verify Theorem 3 balanced-histogram bounds (M=57), midpoint-hedging decoder regret <= eps
    (including boundary contrasts and fractional quotas), and exact chamber count r(A_{3,3}) = 102."""
    from itertools import permutations
    from scipy.optimize import linprog

    # 1. Theorem 3 balanced-histogram bounds at M=57 AND exact plotted staircase coordinates in make_v14_hero_figure
    import sys
    from pathlib import Path

    scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from make_v14_hero_figure import exact_staircase_series

    xs_fig, lbs_fig, ubs_fig = exact_staircase_series(57, eps_max_pp=21.0)
    exact_57 = (math.factorial(57) - 1).bit_length()
    assert exact_57 == 255
    for eps, exp_lb, exp_ub in [
        (0.005, 255, 255),
        (0.01, 248, 255),
        (0.05, 168, 190),
        (0.10, 122, 133),
        (0.20, 85, 91),
    ]:
        B = math.ceil(1.0 / (2.0 * eps))
        q, r = divmod(57, B)
        denom = (math.factorial(q) ** (B - r)) * (math.factorial(q + 1) ** r)
        lb = (math.factorial(57) // denom - 1).bit_length()
        ub = min(exact_57, math.ceil(57 * math.log2(B)))
        assert lb == exp_lb and ub == exp_ub
        # Verify the exact plotted staircase curve matches at eps_pp = eps * 100
        eps_pp = eps * 100.0
        # Find the right-most interval [x_left, x_right] containing eps_pp (right-closed at B=ceil(50/eps_pp))
        matched = [
            (lbs_fig[k], ubs_fig[k])
            for k in range(1, len(xs_fig) - 1, 2)
            if xs_fig[k] - 1e-12 <= eps_pp <= xs_fig[k + 1] + 1e-12 and lbs_fig[k] == lbs_fig[k + 1]
        ]
        assert (exp_lb, exp_ub) in matched, f"Plotted staircase missed ({exp_lb}, {exp_ub}) at {eps_pp} pp: {matched}"

    # 2. Verify midpoint-hedging B_eps-bin decoder achieves regret <= eps on boundary contrasts & fractional quotas
    for eps in (0.01, 0.05, 0.20):
        B = math.ceil(1.0 / (2.0 * eps))
        w = 2.0 / B
        contrasts = [-1.0, -1.0 + w, -1.0 + w + 1e-12, 0.0, 1.0 - w, 1.0]

        def bin_idx(c: float) -> int:
            if c <= -1.0 + w:
                return 0
            return min(B - 1, math.ceil((c + 1.0) / w) - 1)

        bins = [bin_idx(c) for c in contrasts]
        for n_a, n_b, q in [(13, 13, 13.0), (7, 19, 13.5), (10, 10, 10.0)]:
            x_lo, x_hi = max(0.0, q - n_b), min(float(n_a), q)
            for i, ci in enumerate(contrasts):
                for j, cj in enumerate(contrasts):
                    if i == j:
                        continue
                    x_a = x_hi if bins[j] > bins[i] else (x_lo if bins[j] < bins[i] else 0.5 * (x_lo + x_hi))
                    x_opt = x_hi if cj > ci else x_lo
                    regret = ((x_opt - x_a) * (cj - ci)) / (n_a + n_b)
                    assert regret <= eps + 1e-12

    # 3. Direct LP enumeration verifying exact chamber count r(A_{3,3}) = 102 (7 bits)
    # Fix M=3, H=3: 3 unordered pairs (0,1), (0,2), (1,2), each ordering {0,1,2} (6^3 = 216 candidates).
    s3 = list(permutations(range(3)))
    realizable = 0
    # Variables: 9 entries x_{m,h} in R^9 (double-centered via x_{2,h}=0, x_{m,2}=0 -> 4 free vars!)
    # Free vars: z = [x_{0,0}, x_{0,1}, x_{1,0}, x_{1,1}]
    def coeff(m1: int, m2: int, h1: int, h2: int) -> list[float]:
        # (x_{m2,h1} - x_{m1,h1}) - (x_{m2,h2} - x_{m1,h2})
        v = [0.0, 0.0, 0.0, 0.0]
        idx_map = {(0, 0): 0, (0, 1): 1, (1, 0): 2, (1, 1): 3}
        for (m, h), sgn in [((m2, h1), 1.0), ((m1, h1), -1.0), ((m2, h2), -1.0), ((m1, h2), 1.0)]:
            if (m, h) in idx_map:
                v[idx_map[(m, h)]] += sgn
        return v

    for p01 in s3:
        for p02 in s3:
            for p12 in s3:
                A_ub = []
                b_ub = []
                for (m1, m2), perm in [((0, 1), p01), ((0, 2), p02), ((1, 2), p12)]:
                    # perm[0] > perm[1] > perm[2] in gain Delta_{m1,m2,h}
                    for a_pos in range(2):
                        h_hi, h_lo = perm[a_pos], perm[a_pos + 1]
                        c_vec = coeff(m1, m2, h_hi, h_lo)
                        # Require c_vec . z >= 1  <=>  -c_vec . z <= -1
                        A_ub.append([-x for x in c_vec])
                        b_ub.append(-1.0)
                res = linprog([0.0, 0.0, 0.0, 0.0], A_ub=A_ub, b_ub=b_ub, bounds=(None, None), method="highs")
                if res.success:
                    realizable += 1
    assert realizable == 102 and (realizable - 1).bit_length() == 7


def test_v15_one_run_two_run_and_gram_bounds():
    """Verify v15 Track A (One-Run exact interval + Two-Run Bonferroni-free IUT LCB) and
    Track B (Gram upper bound + Stanley star-graph M-1 bits)."""
    import math
    import sys
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parent.parent / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from leaderboard_audit import one_run_headroom_interval, two_run_iut_card

    # 1. Non-negatively correlated pair: p11=0.5, p10=0.2, p01=0.1, p00=0.2 -> p01 <= sqrt(0.10) -> zero feasible
    y = [1] * 50 + [1] * 20 + [0] * 10 + [0] * 20
    z = [1] * 50 + [0] * 20 + [1] * 10 + [0] * 20
    r1 = one_run_headroom_interval(y, z)
    assert r1["zero_headroom_feasible"] is True
    assert r1["guaranteed_one_run_lb_pp"] == 0.0
    assert abs(r1["reported_oracle_gap_pp"] - 10.0) < 1e-9

    # 2. Negatively correlated pair: p11=0.0, p10=0.5, p01=0.5, p00=0.0 -> exact LB = UB = 50 pp
    y_neg = [1] * 50 + [0] * 50
    z_neg = [0] * 50 + [1] * 50
    r2 = one_run_headroom_interval(y_neg, z_neg)
    assert r2["zero_headroom_feasible"] is False
    assert abs(r2["guaranteed_one_run_lb_pp"] - 50.0) < 1e-9
    assert abs(r2["reported_oracle_gap_pp"] - 50.0) < 1e-9

    # 3. Two-run Bonferroni-free IUT Betting + Normal + EB on pure deterministic opposite specialists (200 questions)
    card = two_run_iut_card(y_neg * 2, y_neg * 2, z_neg * 2, z_neg * 2, alpha=0.05)
    assert abs(card["two_run_point_lb_pp"] - 50.0) < 1e-9
    assert card["two_run_iut_normal_lcb_pp"] > 44.0
    assert card["two_run_iut_emp_bernstein_lcb_pp"] > 30.0
    assert card["status_betting"] == "Supported"
    assert card["status_normal"] == "Supported" and card["status_emp_bernstein"] == "Supported"

    # 3b. End-to-end CLI check for --mode one-run and --mode two-run
    import json as _json
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        p1 = Path(td) / "one.csv"
        p1.write_text("group,mA,mB\n" + "\n".join(f"g,{a},{b}" for a, b in zip(y, z)) + "\n")
        out1 = subprocess.check_output(
            [sys.executable, str(scripts_dir / "leaderboard_audit.py"), "--scores", str(p1), "--mode", "one-run"],
            text=True,
        )
        j1 = _json.loads(out1)
        assert j1["zero_headroom_feasible"] is True and j1["status"] == "Unresolved"

        p2 = Path(td) / "two.csv"
        rows2 = ["inc_run1,inc_run2,spec_run1,spec_run2"] + [
            f"{a},{a},{b},{b}" for a, b in zip(y_neg * 2, z_neg * 2)
        ]
        p2.write_text("\n".join(rows2) + "\n")
        out2 = subprocess.check_output(
            [sys.executable, str(scripts_dir / "leaderboard_audit.py"), "--scores", str(p2), "--mode", "two-run"],
            text=True,
        )
        j2 = _json.loads(out2)
        assert j2["status_betting"] == "Supported" and j2["status_normal"] == "Supported"

        # 3c. Fractional inputs must be rejected in BOTH one-run and two-run modes (no silent rounding)
        p_bad = Path(td) / "bad.csv"
        p_bad.write_text("group,mA,mB\ng,0.51,0.49\ng,0.49,0.51\n")
        res_bad = subprocess.run(
            [sys.executable, str(scripts_dir / "leaderboard_audit.py"), "--scores", str(p_bad), "--mode", "one-run"],
            capture_output=True,
            text=True,
        )
        assert res_bad.returncode != 0
        p_bad2 = Path(td) / "bad2.csv"
        p_bad2.write_text("inc_run1,inc_run2,spec_run1,spec_run2\n0.51,0.51,0.49,0.49\n0.49,0.49,0.51,0.51\n")
        res_bad2 = subprocess.run(
            [sys.executable, str(scripts_dir / "leaderboard_audit.py"), "--scores", str(p_bad2), "--mode", "two-run"],
            capture_output=True,
            text=True,
        )
        assert res_bad2.returncode != 0

    # 4. Gram upper bound at M=1000, eps=0.05 (K=99) is strictly smaller than balanced-histogram LB
    M = 1000
    eps = 0.05
    K = math.ceil(1.0 / (4.0 * eps * eps)) - 1
    gram_bits = math.ceil(math.log2(math.comb(2 * M + K, K)))
    B = math.ceil(1.0 / (2.0 * eps))
    q, rem = divmod(M, B)
    means_lb = math.ceil(
        (math.lgamma(M + 1) - (B - rem) * math.lgamma(q + 1) - rem * math.lgamma(q + 2)) / math.log(2.0)
    )
    assert gram_bits < means_lb

