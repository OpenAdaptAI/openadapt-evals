"""Unit tests verifying Theorem 1 (Minimax Leaderboard Limit + Menu Collapse) and
Theorem 2 (Blackwell Option-Value Factorization + Uncertainty Cascade Regret)."""

from __future__ import annotations

import random
import numpy as np

from openadapt_evals.prism.second_opinion import (
    evaluate_pairwise_second_opinion,
    minimax_leaderboard_guarantee_constant_price,
    minimax_leaderboard_guarantee_lp,
)


def test_theorem1_constant_price_matches_independent_lp() -> None:
    """Verify closed-form G* = max(0, max_j [E(r-c_j)_+ - R_j]) matches general minimax LP
    across 30 random multi-judge menus (J = 1..6, M = 5..15 states of X)."""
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


def test_theorem2_exact_blackwell_option_value_factorization() -> None:
    """Analytically verify L(s, mu) = mu*(1-mu)*TV(P(Z|Y=1,s), P(Z|Y=0,s)) and unimodality in tau
    across 25 random conditional channel distributions P(Z | Y, s)."""
    rng = np.random.default_rng(202703)
    for _ in range(25):
        mu = float(rng.uniform(0.05, 0.95))
        K = int(rng.integers(2, 10))
        p1 = rng.dirichlet(np.ones(K))  # P(Z=z | Y=1, s)
        p0 = rng.dirichlet(np.ones(K))  # P(Z=z | Y=0, s)
        pz = mu * p1 + (1.0 - mu) * p0  # P(Z=z | s)
        nu = (mu * p1) / pz             # P(Y=1 | Z=z, s)

        def L_tau(tau: float) -> float:
            return float(np.sum(pz * np.maximum(nu - tau, 0.0)) - max(mu - tau, 0.0))

        l_at_mu = L_tau(mu)
        tv = float(0.5 * np.sum(np.abs(p1 - p0)))
        exact_rhs = mu * (1.0 - mu) * tv
        assert abs(l_at_mu - exact_rhs) < 1e-12

        # Verify global maximum over fine grid of tau in [0, 1] is attained at tau = mu
        taus = np.linspace(0.0, 1.0, 201)
        max_grid = max(L_tau(float(t)) for t in taus)
        assert l_at_mu >= max_grid - 1e-12


def test_option_value_router_beats_uncertainty_on_shared_blind_spots() -> None:
    """Constructive separation: S and Z share a hard blind spot at low gap (both 50% accurate),
    while Z rescues S on medium-gap asymmetric errors (S 60% accurate, Z 95% accurate)."""
    rng = np.random.default_rng(202704)

    def gen(n: int):
        gaps, y1, y2 = [], [], []
        for _ in range(n):
            regime = int(rng.choice([0, 1, 2], p=[0.2, 0.2, 0.6]))
            if regime == 0:  # Shared blind spot: smallest gap, BOTH judges 50% accurate (TV = 0!)
                gaps.append(float(rng.uniform(0.0, 0.2)))
                y1.append(int(rng.random() < 0.50))
                y2.append(int(rng.random() < 0.50))
            elif regime == 1:  # Asymmetric error region: medium gap, S is 60%, Z is 95%!
                gaps.append(float(rng.uniform(0.3, 0.5)))
                y1.append(int(rng.random() < 0.60))
                y2.append(int(rng.random() < 0.95))
            else:  # Easy region: large gap, S is 98%, Z is 80%
                gaps.append(float(rng.uniform(0.7, 1.0)))
                y1.append(int(rng.random() < 0.98))
                y2.append(int(rng.random() < 0.80))
        return gaps, [0.0] * n, y1, y2

    g_tr, z_tr, y1_tr, y2_tr = gen(2000)
    g_te, z_te, y1_te, y2_te = gen(2000)
    res = evaluate_pairwise_second_opinion(
        g_tr, z_tr, y1_tr, y2_tr, g_te, z_te, y1_te, y2_te, budget_frac=0.20, n_bins=5
    )
    # Uncertainty router wastes 20% budget on regime 0 (0 gain); Option-Value router targets regime 1 (+7pp!)
    assert res["option_value_minus_unc_pp"] > 5.0, f"Expected >5pp win over uncertainty, got {res}"
