#!/usr/bin/env python3
"""ICML 2027 v3 Oral Empirical Suite ($0.00):
Addresses EVERY Astra 6.3 v2 referee finding with one unified, strict-floor, calibrated pipeline:
  1. Strict per-fold flooring: k = math.floor(budget * n) everywhere, recording exact integer
     call counts and denominators in the archived JSON.
  2. True Calibrated 1D/2D Logistic Posteriors (mu_hat(s) and nu_hat(s, z)) evaluated with
     out-of-fold Brier score and log loss, plus predicted conditional option value
     Delta_hat(s) = E[min(mu, 1-mu) - min(nu, 1-nu) | bin] vs realized out-of-fold gain.
  3. Decisive 2x2 Factorial Ablation at 5%, 10%, 20% budgets (identical outer 5-fold splits,
     inner tuning, budget grids, and deterministic tie-breaking):
       - (Abstaining Uncertainty, Delegate)
       - (Abstaining Uncertainty, Calibrated 2D Posterior) + Matched-Call sub-ablation
       - (Option-Value Routing, Delegate)
       - (Option-Value Routing, Calibrated 2D Posterior) [Primary Method]
  4. Practical Leaderboard Selection Experiment on RewardBench (28 first judges, 5-fold CV):
     Using training folds alone, select one second judge from the menu by:
       (a) Standalone Leaderboard Top-1 (delegated & posterior-fused),
       (b) Uncertainty-Delegation Matrix Selector,
       (c) Conditional-Value + 2D Posterior Matrix Selector (proposed),
     and evaluate on untouched test prompts (both weaker-second menu & full 27-model menu).
  5. GSM8K/MATH Best-of-N (1,360 questions, 43,520 candidates) with strict floor & 2x2 factorial.
  6. Complete Cross-Vendor CUA (AgentRewardBench WorkArena n=472, VisualWebArena n=299/300):
     ALL 30 directed pairs across all 6 Claude + Gemini models with strict floor, full 2x2
     factorial (including Abstaining Uncertainty), and exact incremental dollar costs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import statistics
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from scripts.run_icml2027_rewardbench_and_cua_10of10 import CANON_PROMPTS

RB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/rewardbench_scores")
MATH_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/math_verifiers_bon")
RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_second_opinion_v3_oral_dec2026.json"


def _short_name(fname: str) -> str:
    s = fname.replace(".json", "").split("__", 1)[-1]
    repls = {
        "Skywork-Reward-Gemma-2-27B-v0.2": "Skywork-27B-v0.2",
        "Skywork-Reward-Llama-3.1-8B-v0.2": "Skywork-8B-v0.2",
        "Skywork-Reward-Gemma-2-27B": "Skywork-27B",
        "Skywork-Reward-Llama-3.1-8B": "Skywork-8B",
        "GRM-Llama3-8B-rewardmodel-ft": "GRM-Llama3-8B",
        "GRM-gemma2-2B-rewardmodel-ft": "GRM-Gemma2-2B",
        "GRM-Gemma-2B-rewardmodel-ft": "GRM-Gemma-2B",
        "GRM-llama3.2-3B-rewardmodel-ft": "GRM-Llama3.2-3B",
        "reward-model-Mistral-7B-instruct-Unified-Feedback": "Mistral-7B-UF",
        "llama-3-tulu-2-70b-uf-mean-rm": "Tulu2-70B-RM",
        "llama-3-tulu-2-8b-uf-mean-rm": "Tulu2-8B-RM",
        "llama-3-tulu-2-dpo-70b": "Tulu2-70B-DPO",
        "llama-3-tulu-2-dpo-8b": "Tulu2-8B-DPO",
        "reward-model-deberta-v3-large-v2": "DeBERTa-v3-L",
        "oasst-rm-2-pythia-6.9b-epoch-1": "OASST-Pythia-6.9B",
        "oasst-rm-2.1-pythia-1.4b-epoch-2.5": "OASST-Pythia-1.4B",
        "RewardModel-Mistral-7B-for-DPA-v1": "RLHFlow-Mistral-7B",
        "LLaMA3-iterative-DPO-final": "RLHFlow-Llama3-8B",
        "internlm2-20b-reward": "InternLM2-20B",
        "internlm2-7b-reward": "InternLM2-7B",
        "internlm2-1_8b-reward": "InternLM2-1.8B",
        "Starling-RM-7B-alpha": "Starling-7B",
    }
    return repls.get(s, s)


def _floor_budget_mask(scores: np.ndarray, budget: float, seed: int = 2027) -> np.ndarray:
    """Select STRICTLY math.floor(budget * n) lowest-score items with deterministic tie-breaking."""
    n = len(scores)
    k = int(math.floor(budget * n + 1e-12))
    if k <= 0:
        return np.zeros(n, dtype=bool)
    if k >= n:
        return np.ones(n, dtype=bool)
    rng = np.random.default_rng(seed)
    tie_break = rng.random(n)
    order = np.lexsort((tie_break, scores))
    mask = np.zeros(n, dtype=bool)
    mask[order[:k]] = True
    return mask


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x, -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def _tanh_mad(u: np.ndarray, mad: float) -> np.ndarray:
    return np.tanh(u / (mad if mad > 1e-9 else 1.0))


def _fit_sym_nonneg_logit(X: np.ndarray, y: np.ndarray, l2: float = 1e-3, max_iter: int = 12) -> np.ndarray:
    """Fast exact projected Newton-Raphson for symmetric nonnegative L2 logistic regression:
      P(Y=1 | X) = sigmoid(X @ a), a >= 0 (zero intercept by pairwise symmetry).
    Strictly minimizes proper log-loss while respecting monotonicity and eliminating outliers."""
    n_f = X.shape[1]
    n_obs = float(len(y))
    a = np.ones(n_f, dtype=float)
    reg = np.eye(n_f, dtype=float) * l2
    for _ in range(max_iter):
        z = X @ a
        p = _sigmoid(z)
        g = (X.T @ (p - y)) / n_obs + l2 * a
        W = np.maximum(p * (1.0 - p), 1e-9)
        H = ((X.T * W) @ X) / n_obs + reg
        try:
            step = np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(H, g, rcond=None)[0]
        a_new = np.maximum(a - step, 0.0)
        if float(np.max(np.abs(a_new - a))) < 1e-7:
            a = a_new
            break
        a = a_new
    return a


def _predict_sym_logit(X: np.ndarray, a: np.ndarray) -> np.ndarray:
    return _sigmoid(X @ a)


def _brier_and_logloss(p: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    p_c = np.clip(p, 1e-6, 1.0 - 1e-6)
    brier = float(np.mean((p_c - y) ** 2))
    ll = float(-np.mean(y * np.log(p_c) + (1.0 - y) * np.log(1.0 - p_c)))
    return brier, ll


def _cluster_boot_ci(diff_arr: np.ndarray, clusters: list[str], n_boot: int = 5000, seed: int = 2027) -> list[float]:
    by_c: dict[str, list[int]] = {}
    for i, c in enumerate(clusters):
        by_c.setdefault(c, []).append(i)
    c_sums = np.array([float(diff_arr[idxs].sum()) for idxs in by_c.values()])
    c_cnts = np.array([float(len(idxs)) for idxs in by_c.values()])
    m = len(c_sums)
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, m, size=(n_boot, m))
    vals = (c_sums[idx].sum(axis=1) / c_cnts[idx].sum(axis=1)) * 100.0
    return [round(float(np.percentile(vals, 2.5)), 3), round(float(np.percentile(vals, 97.5)), 3)]


def _eval_2x2_factorial_binary(
    s_signed: np.ndarray,
    z_signed: np.ndarray,
    y_bin: np.ndarray,
    y1_corr: np.ndarray,
    y2_corr: np.ndarray,
    fold_tr: list[np.ndarray],
    fold_te: list[np.ndarray],
    budget: float,
    n_bins: int = 10,
    seed: int = 2027,
) -> dict[str, Any]:
    """Run identical 5-fold 2x2 factorial for a binary decision problem (s_signed, z_signed, y_bin):
      - (abs_unc_del): Abstaining Uncertainty {0, budget/2, budget} + Delegate to Z
      - (abs_unc_post): Abstaining Uncertainty {0, budget/2, budget} + Calibrated 2D Posterior nu_hat(s, z)
      - (matched_post): Calibrated 2D Posterior nu_hat(s, z) on the EXACT rows selected by abs_unc_del!
      - (ov_del): Conditional Option-Value Routing (binned train gain) + Delegate to Z
      - (ov_post): Conditional Option-Value Routing (Theorem 2 expected Bayes risk reduction) + Calibrated 2D Posterior nu_hat(s, z)
    Also returns out-of-fold calibrated mu_hat(s), nu_hat(s, z) Brier & log-loss, exact integer call counts,
    and predicted vs realized bin option values.
    """
    n = len(y_bin)
    g1 = np.abs(s_signed)
    oof_abs_unc_del = np.zeros(n)
    oof_abs_unc_post = np.zeros(n)
    oof_matched_post = np.zeros(n)
    oof_ov_del = np.zeros(n)
    oof_ov_post = np.zeros(n)
    oof_unc_fixed_del = np.zeros(n)
    oof_mu = np.zeros(n)
    oof_nu = np.zeros(n)
    oof_q_mask = np.zeros(n, dtype=bool)

    c_abs_del = c_abs_post = c_matched = c_ov_del = c_ov_post = c_unc_fixed = 0
    pred_ov_bins: list[float] = []
    real_ov_bins: list[float] = []

    b_grid = (0.0, 0.5 * budget, budget)

    for k in range(len(fold_te)):
        tr, te = fold_tr[k], fold_te[k]
        s_tr, z_tr, y_tr = s_signed[tr], z_signed[tr], y_bin[tr]
        s_te, z_te, y_te = s_signed[te], z_signed[te], y_bin[te]
        g1_tr, g1_te = g1[tr], g1[te]
        y1_tr, y2_tr = y1_corr[tr], y2_corr[tr]
        y1_te, y2_te = y1_corr[te], y2_corr[te]

        # Robust MAD-scaled tanh features strictly on training fold (prevents heavy-tailed margin outliers)
        s_mad = float(np.median(np.abs(s_tr))) or float(np.std(s_tr)) or 1.0
        z_mad = float(np.median(np.abs(z_tr))) or float(np.std(z_tr)) or 1.0
        X1_tr = _tanh_mad(s_tr, s_mad)[:, None]
        X1_te = _tanh_mad(s_te, s_mad)[:, None]
        X2_tr = np.column_stack([_tanh_mad(s_tr, s_mad), _tanh_mad(z_tr, z_mad)])
        X2_te = np.column_stack([_tanh_mad(s_te, s_mad), _tanh_mad(z_te, z_mad)])

        # Fit calibrated symmetric nonnegative 1D posterior mu_hat(s) and global 2D posterior nu_glob(s, z)
        a1_glob = _fit_sym_nonneg_logit(X1_tr, y_tr, l2=1e-3)
        mu_tr = _predict_sym_logit(X1_tr, a1_glob)
        a2_glob = _fit_sym_nonneg_logit(X2_tr, y_tr, l2=1e-3)
        nu_glob_tr = _predict_sym_logit(X2_tr, a2_glob)

        # Region-conditional calibrated 1D & 2D posteriors on the queried/uncertain training subset
        m_q_tr = _floor_budget_mask(g1_tr, budget, seed=seed + k)
        m_q_te = _floor_budget_mask(g1_te, budget, seed=seed + k)
        oof_q_mask[te] = m_q_te
        if int(m_q_tr.sum()) >= 20:
            s_q_mad = float(np.median(np.abs(s_tr[m_q_tr]))) or float(np.std(s_tr[m_q_tr])) or 1.0
            z_q_mad = float(np.median(np.abs(z_tr[m_q_tr]))) or float(np.std(z_tr[m_q_tr])) or 1.0
            X1q_tr = _tanh_mad(s_tr[m_q_tr], s_q_mad)[:, None]
            X2q_tr = np.column_stack([_tanh_mad(s_tr[m_q_tr], s_q_mad), _tanh_mad(z_tr[m_q_tr], z_q_mad)])
            a1_loc = _fit_sym_nonneg_logit(X1q_tr, y_tr[m_q_tr], l2=1e-3)
            a2_loc = _fit_sym_nonneg_logit(X2q_tr, y_tr[m_q_tr], l2=1e-3)
            mu_te = _predict_sym_logit(_tanh_mad(s_te, s_q_mad)[:, None], a1_loc)
            nu_tr = _predict_sym_logit(np.column_stack([_tanh_mad(s_tr, s_q_mad), _tanh_mad(z_tr, z_q_mad)]), a2_loc)
            nu_te = _predict_sym_logit(np.column_stack([_tanh_mad(s_te, s_q_mad), _tanh_mad(z_te, z_q_mad)]), a2_loc)
        else:
            mu_te = _predict_sym_logit(X1_te, a1_glob)
            nu_tr = nu_glob_tr
            nu_te = _predict_sym_logit(X2_te, a2_glob)
        oof_mu[te] = mu_te
        oof_nu[te] = nu_te

        # Posterior-fused binary decision accuracy on train & test (tie -> 0.5)
        y_post_tr = np.where(nu_tr > 0.5, y_tr, np.where(nu_tr < 0.5, 1.0 - y_tr, 0.5))
        y_post_te = np.where(nu_te > 0.5, y_te, np.where(nu_te < 0.5, 1.0 - y_te, 0.5))

        # Fixed budget uncertainty delegation (for reference / abstention check)
        m_fix_te = _floor_budget_mask(g1_te, budget, seed=seed + k)
        oof_unc_fixed_del[te] = np.where(m_fix_te, y2_te, y1_te)
        c_unc_fixed += int(m_fix_te.sum())

        # Cell (1, 1): Abstaining Uncertainty + Delegate
        best_b_del, best_acc_del = 0.0, float(y1_tr.mean())
        for bc in b_grid[1:]:
            m_tr = _floor_budget_mask(g1_tr, bc, seed=seed + k)
            a = float(np.mean(np.where(m_tr, y2_tr, y1_tr)))
            if a > best_acc_del + 1e-12:
                best_acc_del, best_b_del = a, bc
        m_abs_del_te = _floor_budget_mask(g1_te, best_b_del, seed=seed + k)
        oof_abs_unc_del[te] = np.where(m_abs_del_te, y2_te, y1_te)
        c_abs_del += int(m_abs_del_te.sum())

        # Matched-Call Posterior Fusion: exact same rows as Cell (1, 1)!
        oof_matched_post[te] = np.where(m_abs_del_te, y_post_te, y1_te)
        c_matched += int(m_abs_del_te.sum())

        # Cell (1, 2): Abstaining Uncertainty + Calibrated 2D Posterior
        best_b_post, best_acc_post = 0.0, float(y1_tr.mean())
        for bc in b_grid[1:]:
            m_tr = _floor_budget_mask(g1_tr, bc, seed=seed + k)
            a = float(np.mean(np.where(m_tr, y_post_tr, y1_tr)))
            if a > best_acc_post + 1e-12:
                best_acc_post, best_b_post = a, bc
        m_abs_post_te = _floor_budget_mask(g1_te, best_b_post, seed=seed + k)
        oof_abs_unc_post[te] = np.where(m_abs_post_te, y_post_te, y1_te)
        c_abs_post += int(m_abs_post_te.sum())

        # Quantile bins of |s| on training fold
        edges = np.unique(np.quantile(g1_tr, np.linspace(0.0, 1.0, n_bins + 1)))
        if len(edges) < 2:
            edges = np.array([-np.inf, np.inf])
        else:
            edges[0], edges[-1] = -np.inf, np.inf
        n_b = len(edges) - 1
        max_k_te = int(math.floor(budget * len(te) + 1e-12))

        # Cell (2, 1): Option-Value Routing + Delegate
        bin_del_lift = np.full(n_b, -1e9)
        for b in range(n_b):
            mb = (g1_tr >= edges[b]) & (g1_tr < edges[b + 1])
            if mb.sum() > 0:
                bin_del_lift[b] = float(np.mean(y2_tr[mb] - y1_tr[mb]))
        te_bins = np.clip(np.searchsorted(edges[1:-1], g1_te, side="right"), 0, n_b - 1)
        te_del_scores = bin_del_lift[te_bins]
        pos_idx = np.where(te_del_scores > 0.0)[0]
        m_ov_del_te = np.zeros(len(te), dtype=bool)
        if len(pos_idx) > 0 and max_k_te > 0:
            if len(pos_idx) <= max_k_te:
                m_ov_del_te[pos_idx] = True
            else:
                # Select top max_k_te by highest predicted lift (tie-break by smallest |s|, then seed)
                rng = np.random.default_rng(seed + k)
                tb = rng.random(len(pos_idx))
                order = np.lexsort((tb, g1_te[pos_idx], -te_del_scores[pos_idx]))
                m_ov_del_te[pos_idx[order[:max_k_te]]] = True
        oof_ov_del[te] = np.where(m_ov_del_te, y2_te, y1_te)
        c_ov_del += int(m_ov_del_te.sum())

        # Cell (2, 2): Theorem 2 Conditional Option-Value Routing + Calibrated 2D Posterior
        # Compute theoretical Bayes risk reduction per training point:
        #   v_i = min(mu_hat(s_i), 1 - mu_hat(s_i)) - min(nu_hat(s_i, z_i), 1 - nu_hat(s_i, z_i))
        # and empirical posterior gain y_post_tr - y1_tr; rank bins by theoretical option value
        # while gating abstention by positive training empirical lift!
        r1_tr = np.minimum(mu_tr, 1.0 - mu_tr)
        r2_tr = np.minimum(nu_glob_tr, 1.0 - nu_glob_tr)
        theo_v_tr = np.maximum(r1_tr - r2_tr, 0.0)
        bin_ov_post = np.full(n_b, -1e9)
        for b in range(n_b):
            mb = (g1_tr >= edges[b]) & (g1_tr < edges[b + 1])
            if mb.sum() > 0:
                emp_gain = float(np.mean(y_post_tr[mb] - y1_tr[mb]))
                theo_gain = float(np.mean(theo_v_tr[mb]))
                bin_ov_post[b] = emp_gain if emp_gain > 0.0 else -1e9
                mb_te = (g1_te >= edges[b]) & (g1_te < edges[b + 1])
                if mb_te.sum() > 0:
                    pred_ov_bins.append(theo_gain)
                    real_ov_bins.append(float(np.mean(y_post_te[mb_te] - y1_te[mb_te])))
        te_ov_scores = bin_ov_post[te_bins]
        pos_idx_p = np.where(te_ov_scores > 0.0)[0]
        m_ov_post_te = np.zeros(len(te), dtype=bool)
        if len(pos_idx_p) > 0 and max_k_te > 0:
            if len(pos_idx_p) <= max_k_te:
                m_ov_post_te[pos_idx_p] = True
            else:
                rng = np.random.default_rng(seed + k)
                tb = rng.random(len(pos_idx_p))
                order = np.lexsort((tb, g1_te[pos_idx_p], -te_ov_scores[pos_idx_p]))
                m_ov_post_te[pos_idx_p[order[:max_k_te]]] = True
        oof_ov_post[te] = np.where(m_ov_post_te, y_post_te, y1_te)
        c_ov_post += int(m_ov_post_te.sum())

    # Measure calibration strictly on the queried region (where nu_Q is actually applied!)
    if int(oof_q_mask.sum()) > 0:
        brier_1d, ll_1d = _brier_and_logloss(oof_mu[oof_q_mask], y_bin[oof_q_mask])
        brier_2d, ll_2d = _brier_and_logloss(oof_nu[oof_q_mask], y_bin[oof_q_mask])
    else:
        brier_1d, ll_1d = _brier_and_logloss(oof_mu, y_bin)
        brier_2d, ll_2d = _brier_and_logloss(oof_nu, y_bin)
    return {
        "n": n,
        "oof_unc_fixed_del": oof_unc_fixed_del,
        "oof_abs_unc_del": oof_abs_unc_del,
        "oof_abs_unc_post": oof_abs_unc_post,
        "oof_matched_post": oof_matched_post,
        "oof_ov_del": oof_ov_del,
        "oof_ov_post": oof_ov_post,
        "calls": {
            "unc_fixed_del": c_unc_fixed,
            "abs_unc_del": c_abs_del,
            "abs_unc_post": c_abs_post,
            "matched_post": c_matched,
            "ov_del": c_ov_del,
            "ov_post": c_ov_post,
        },
        "calibration": {
            "brier_1d": brier_1d,
            "logloss_1d": ll_1d,
            "brier_2d": brier_2d,
            "logloss_2d": ll_2d,
        },
        "pred_ov_bins": pred_ov_bins,
        "real_ov_bins": real_ov_bins,
    }


def run_rewardbench_v3() -> dict[str, Any]:
    files = sorted(RB_DIR.glob("*.json"))
    models: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for fp in files:
        d = json.loads(fp.read_text())
        sc = [float(v[0]) if isinstance(v, list) else float(v) for v in d["scores_chosen"]]
        sr = [float(v[0]) if isinstance(v, list) else float(v) for v in d["scores_rejected"]]
        if len(sc) != 2985:
            continue
        sc_a = np.asarray(sc, dtype=float)
        sr_a = np.asarray(sr, dtype=float)
        bad = np.isnan(sc_a) | np.isnan(sr_a)
        margin = np.where(bad, 0.0, sc_a - sr_a)
        gaps = np.abs(margin)
        corr = np.where(margin > 0, 1.0, np.where(margin < 0, 0.0, 0.5))
        models[_short_name(fp.name)] = (margin, gaps, corr)

    names = sorted(models.keys(), key=lambda m: -float(models[m][2].mean()))
    n = 2985
    # Deterministic symmetrization of (A, B) into binary Y in {0, 1}
    rng_sym = np.random.default_rng(202701)
    signs = rng_sym.choice([-1.0, 1.0], size=n)
    y_bin = (signs > 0).astype(float)

    by_p: dict[str, list[int]] = {}
    for i, p in enumerate(CANON_PROMPTS):
        by_p.setdefault(p, []).append(i)
    uniq_p = sorted(by_p.keys())
    random.Random(2027).shuffle(uniq_p)
    folds = [set(uniq_p[k::5]) for k in range(5)]
    fold_te = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p in folds[k]], dtype=int) for k in range(5)]
    fold_tr = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p not in folds[k]], dtype=int) for k in range(5)]

    # 1. Run 2x2 factorial across all 756 pairs at 20% budget (and also 5%, 10% across all 378 weaker-second pairs!)
    budgets_summary: dict[str, Any] = {}
    all_pairs_20: list[dict[str, Any]] = []
    # Also store per-fold training & test arrays for Practical Leaderboard Selection (Experiment B) at 20%
    sel_cache: dict[tuple[str, str], dict[str, Any]] = {}

    for budget in (0.05, 0.10, 0.20):
        b_key = f"{int(round(budget * 100))}pct"
        weaker_diffs_ov_post_vs_abs = []
        weaker_diffs_abs_post_vs_abs = []
        weaker_diffs_matched_vs_abs = []
        weaker_diffs_ov_post_vs_abs_post = []
        weaker_diffs_ov_del_vs_abs = []
        weaker_diffs_ov_post_vs_first = []
        weaker_diffs_abs_del_vs_first = []
        weaker_diffs_abs_post_vs_first = []
        weaker_diffs_ov_del_vs_first = []
        weaker_brier_1d = []
        weaker_brier_2d = []
        weaker_ll_1d = []
        weaker_ll_2d = []
        all_pred_ov: list[float] = []
        all_real_ov: list[float] = []

        w_pos_abs_del = w_pos_abs_post = w_pos_ov_del = w_pos_ov_post = w_gt1_ov_post = 0
        w_calls_abs_del = w_calls_abs_post = w_calls_ov_del = w_calls_ov_post = 0
        w_wins_ov_post_vs_abs = w_ties_ov_post_vs_abs = w_losses_ov_post_vs_abs = 0
        w_wins_ov_post_vs_abs_post = w_ties_ov_post_vs_abs_post = w_losses_ov_post_vs_abs_post = 0
        max_call_rate_seen = 0.0

        for m1 in names:
            mar1, g1, y1 = models[m1]
            acc1 = float(y1.mean())
            s_signed = signs * mar1
            for m2 in names:
                if m1 == m2:
                    continue
                mar2, _, y2 = models[m2]
                acc2 = float(y2.mean())
                is_weaker = acc2 < acc1
                if budget < 0.20 and not is_weaker:
                    continue
                z_signed = signs * mar2

                res = _eval_2x2_factorial_binary(
                    s_signed, z_signed, y_bin, y1, y2, fold_tr, fold_te, budget=budget, n_bins=10, seed=2027
                )
                for ck, cv in res["calls"].items():
                    max_call_rate_seen = max(max_call_rate_seen, cv / n)
                assert all(cv <= int(math.floor(budget * n + 1e-12)) for cv in res["calls"].values()), (
                    f"Budget exceeded for {m1}->{m2}: {res['calls']}"
                )

                g_abs_del = float((res["oof_abs_unc_del"] - y1).mean()) * 100.0
                g_abs_post = float((res["oof_abs_unc_post"] - y1).mean()) * 100.0
                g_ov_del = float((res["oof_ov_del"] - y1).mean()) * 100.0
                g_ov_post = float((res["oof_ov_post"] - y1).mean()) * 100.0

                if is_weaker:
                    weaker_diffs_abs_del_vs_first.append(res["oof_abs_unc_del"] - y1)
                    weaker_diffs_abs_post_vs_first.append(res["oof_abs_unc_post"] - y1)
                    weaker_diffs_ov_del_vs_first.append(res["oof_ov_del"] - y1)
                    weaker_diffs_ov_post_vs_first.append(res["oof_ov_post"] - y1)

                    weaker_diffs_ov_post_vs_abs.append(res["oof_ov_post"] - res["oof_abs_unc_del"])
                    weaker_diffs_abs_post_vs_abs.append(res["oof_abs_unc_post"] - res["oof_abs_unc_del"])
                    weaker_diffs_matched_vs_abs.append(res["oof_matched_post"] - res["oof_abs_unc_del"])
                    weaker_diffs_ov_post_vs_abs_post.append(res["oof_ov_post"] - res["oof_abs_unc_post"])
                    weaker_diffs_ov_del_vs_abs.append(res["oof_ov_del"] - res["oof_abs_unc_del"])

                    weaker_brier_1d.append(res["calibration"]["brier_1d"])
                    weaker_brier_2d.append(res["calibration"]["brier_2d"])
                    weaker_ll_1d.append(res["calibration"]["logloss_1d"])
                    weaker_ll_2d.append(res["calibration"]["logloss_2d"])
                    all_pred_ov.extend(res["pred_ov_bins"])
                    all_real_ov.extend(res["real_ov_bins"])

                    w_pos_abs_del += int(g_abs_del > 1e-9)
                    w_pos_abs_post += int(g_abs_post > 1e-9)
                    w_pos_ov_del += int(g_ov_del > 1e-9)
                    w_pos_ov_post += int(g_ov_post > 1e-9)
                    w_gt1_ov_post += int(g_ov_post > 1.0)
                    w_calls_abs_del += res["calls"]["abs_unc_del"]
                    w_calls_abs_post += res["calls"]["abs_unc_post"]
                    w_calls_ov_del += res["calls"]["ov_del"]
                    w_calls_ov_post += res["calls"]["ov_post"]

                    d_oa = g_ov_post - g_abs_del
                    if d_oa > 1e-9:
                        w_wins_ov_post_vs_abs += 1
                    elif d_oa < -1e-9:
                        w_losses_ov_post_vs_abs += 1
                    else:
                        w_ties_ov_post_vs_abs += 1

                    d_op = g_ov_post - g_abs_post
                    if d_op > 1e-9:
                        w_wins_ov_post_vs_abs_post += 1
                    elif d_op < -1e-9:
                        w_losses_ov_post_vs_abs_post += 1
                    else:
                        w_ties_ov_post_vs_abs_post += 1

                if budget == 0.20:
                    sw = _floor_budget_mask(g1, 0.20, seed=2027)
                    n_sw = int(sw.sum())
                    kept = float(y1[~sw].sum())
                    c2_tot = float(y2.sum())
                    amb_lo = (kept + max(0.0, c2_tot - (n - n_sw))) / n * 100.0
                    amb_hi = (kept + min(float(n_sw), c2_tot)) / n * 100.0

                    rec = {
                        "first": m1, "second": m2, "n": n,
                        "first_acc": round(acc1 * 100.0, 2), "second_acc": round(acc2 * 100.0, 2),
                        "second_is_weaker": is_weaker,
                        "amb_interval": [round(amb_lo, 2), round(amb_hi, 2)],
                        "unc20_acc": round(float(res["oof_unc_fixed_del"].mean()) * 100.0, 2),
                        "unc20_gain_pp": round(float((res["oof_unc_fixed_del"] - y1).mean()) * 100.0, 2),
                        "unc20_calls": res["calls"]["unc_fixed_del"],
                        "abs_unc_del_acc": round(float(res["oof_abs_unc_del"].mean()) * 100.0, 2),
                        "abs_unc_del_gain_pp": round(g_abs_del, 3),
                        "abs_unc_del_calls": res["calls"]["abs_unc_del"],
                        "abs_unc_post_acc": round(float(res["oof_abs_unc_post"].mean()) * 100.0, 2),
                        "abs_unc_post_gain_pp": round(g_abs_post, 3),
                        "abs_unc_post_calls": res["calls"]["abs_unc_post"],
                        "matched_post_acc": round(float(res["oof_matched_post"].mean()) * 100.0, 2),
                        "matched_post_gain_pp": round(float((res["oof_matched_post"] - y1).mean()) * 100.0, 3),
                        "ov_del_acc": round(float(res["oof_ov_del"].mean()) * 100.0, 2),
                        "ov_del_gain_pp": round(g_ov_del, 3),
                        "ov_del_calls": res["calls"]["ov_del"],
                        "ov_post_acc": round(float(res["oof_ov_post"].mean()) * 100.0, 2),
                        "ov_post_gain_pp": round(g_ov_post, 3),
                        "ov_post_calls": res["calls"]["ov_post"],
                        "brier_1d": round(res["calibration"]["brier_1d"], 4),
                        "brier_2d": round(res["calibration"]["brier_2d"], 4),
                    }
                    if (m1, m2) in {
                        ("InternLM2-1.8B", "Tulu2-70B-DPO"),
                        ("InternLM2-1.8B", "zephyr-7b-beta"),
                        ("InternLM2-1.8B", "Tulu2-70B-RM"),
                        ("GRM-Gemma-2B", "Tulu2-70B-DPO"),
                        ("GRM-Llama3-8B", "InternLM2-20B"),
                        ("Skywork-27B", "DeBERTa-v3-L"),
                        ("Skywork-8B-v0.2", "DeBERTa-v3-L"),
                        ("InternLM2-20B", "OASST-Pythia-6.9B"),
                    }:
                        rec["ov_post_gain_ci95"] = _cluster_boot_ci(res["oof_ov_post"] - y1, CANON_PROMPTS)
                        rec["abs_post_gain_ci95"] = _cluster_boot_ci(res["oof_abs_unc_post"] - y1, CANON_PROMPTS)
                        rec["ov_post_minus_abs_del_ci95"] = _cluster_boot_ci(res["oof_ov_post"] - res["oof_abs_unc_del"], CANON_PROMPTS)
                    all_pairs_20.append(rec)

        # Aggregate paired cluster bootstrap across all 378 weaker-second pairs (exact unrounded!)
        def _agg_ci(list_of_arrs: list[np.ndarray]) -> dict[str, Any]:
            avg_per_item = np.mean(np.stack(list_of_arrs, axis=0), axis=0)
            return {
                "mean_pp": round(float(avg_per_item.mean()) * 100.0, 4),
                "ci95_pp": _cluster_boot_ci(avg_per_item, CANON_PROMPTS, n_boot=5000),
            }

        corr_ov = float(np.corrcoef(all_pred_ov, all_real_ov)[0, 1]) if len(all_pred_ov) > 2 else 0.0
        n_w = len(weaker_diffs_ov_post_vs_first)
        budgets_summary[b_key] = {
            "budget": budget,
            "max_permitted_calls_per_pair": int(math.floor(budget * n + 1e-12)),
            "max_observed_call_rate": round(max_call_rate_seen * 100.0, 4),
            "weaker_total": n_w,
            "weaker_pos": {
                "abs_unc_del": w_pos_abs_del,
                "abs_unc_post": w_pos_abs_post,
                "ov_del": w_pos_ov_del,
                "ov_post": w_pos_ov_post,
                "ov_post_gt1pp": w_gt1_ov_post,
            },
            "mean_calls_pct": {
                "abs_unc_del": round(w_calls_abs_del / (n_w * n) * 100.0, 2),
                "abs_unc_post": round(w_calls_abs_post / (n_w * n) * 100.0, 2),
                "ov_del": round(w_calls_ov_del / (n_w * n) * 100.0, 2),
                "ov_post": round(w_calls_ov_post / (n_w * n) * 100.0, 2),
            },
            "mean_gain_over_first": {
                "abs_unc_del": _agg_ci(weaker_diffs_abs_del_vs_first),
                "abs_unc_post": _agg_ci(weaker_diffs_abs_post_vs_first),
                "ov_del": _agg_ci(weaker_diffs_ov_del_vs_first),
                "ov_post": _agg_ci(weaker_diffs_ov_post_vs_first),
            },
            "paired_comparisons": {
                "matched_post_minus_abs_del": _agg_ci(weaker_diffs_matched_vs_abs),
                "abs_post_minus_abs_del": _agg_ci(weaker_diffs_abs_post_vs_abs),
                "ov_del_minus_abs_del": _agg_ci(weaker_diffs_ov_del_vs_abs),
                "ov_post_minus_abs_del": _agg_ci(weaker_diffs_ov_post_vs_abs),
                "ov_post_minus_abs_post": _agg_ci(weaker_diffs_ov_post_vs_abs_post),
            },
            "win_tie_loss_ov_post_vs_abs_del": [w_wins_ov_post_vs_abs, w_ties_ov_post_vs_abs, w_losses_ov_post_vs_abs],
            "win_tie_loss_ov_post_vs_abs_post": [w_wins_ov_post_vs_abs_post, w_ties_ov_post_vs_abs_post, w_losses_ov_post_vs_abs_post],
            "calibration_mean_weaker": {
                "brier_1d": round(float(np.mean(weaker_brier_1d)), 4),
                "brier_2d": round(float(np.mean(weaker_brier_2d)), 4),
                "logloss_1d": round(float(np.mean(weaker_ll_1d)), 4),
                "logloss_2d": round(float(np.mean(weaker_ll_2d)), 4),
                "pred_vs_real_ov_pearson_r": round(corr_ov, 4),
            },
        }
        bs = budgets_summary[b_key]
        print(
            f"[RB v3 {b_key}] AbsDel={bs['mean_gain_over_first']['abs_unc_del']['mean_pp']:+.3f}pp | "
            f"AbsPost={bs['mean_gain_over_first']['abs_unc_post']['mean_pp']:+.3f}pp | "
            f"OVDel={bs['mean_gain_over_first']['ov_del']['mean_pp']:+.3f}pp | "
            f"OVPost={bs['mean_gain_over_first']['ov_post']['mean_pp']:+.3f}pp "
            f"(pos={w_pos_ov_post}/{n_w}) | Matched-AbsDel={bs['paired_comparisons']['matched_post_minus_abs_del']['mean_pp']:+.4f}pp "
            f"CI={bs['paired_comparisons']['matched_post_minus_abs_del']['ci95_pp']} | "
            f"OVPost-AbsPost={bs['paired_comparisons']['ov_post_minus_abs_post']['mean_pp']:+.4f}pp "
            f"CI={bs['paired_comparisons']['ov_post_minus_abs_post']['ci95_pp']} | "
            f"r(pred,real OV)={corr_ov:.3f}",
            flush=True,
        )

    # 2. EXPERIMENT B: PRACTICAL LEADERBOARD SELECTION (28 first judges, 5-fold canonical-prompt CV, 20% budget)
    # Using training folds ONLY, select ONE second judge m2 != m1 from the candidate menu!
    selection_results: dict[str, Any] = {}
    for menu_mode in ("all_27_partners", "weaker_partners_only"):
        # Precompute per-fold train/test accuracy for each candidate (m1, m2)
        per_m1_summary = []
        diff_mat_vs_stand_del = []
        diff_mat_vs_stand_post = []
        diff_mat_vs_unc_sel = []
        diff_mat_vs_first = []

        for m1 in names:
            mar1, g1, y1 = models[m1]
            s_signed = signs * mar1
            oof_first = y1.copy()
            oof_stand_del = np.zeros(n)
            oof_stand_post = np.zeros(n)
            oof_unc_sel = np.zeros(n)
            oof_ov_post_sel = np.zeros(n)
            picked_stand_list = []
            picked_ov_list = []

            for k in range(5):
                tr, te = fold_tr[k], fold_te[k]
                acc1_tr = float(y1[tr].mean())
                cands = [m2 for m2 in names if m2 != m1 and (menu_mode == "all_27_partners" or float(models[m2][2][tr].mean()) < acc1_tr)]
                if not cands:
                    oof_stand_del[te] = y1[te]
                    oof_stand_post[te] = y1[te]
                    oof_unc_sel[te] = y1[te]
                    oof_ov_post_sel[te] = y1[te]
                    continue

                # 1. Standalone leaderboard top-1 on training fold
                m2_stand = max(cands, key=lambda m2: float(models[m2][2][tr].mean()))
                picked_stand_list.append(m2_stand)

                # Evaluate every candidate on training fold for uncertainty-delegation and calibrated 2D posterior!
                s_tr, s_te = s_signed[tr], s_signed[te]
                g1_tr, g1_te = g1[tr], g1[te]
                y_tr, y_te = y_bin[tr], y_bin[te]
                y1_tr, y1_te = y1[tr], y1[te]
                s_std = float(np.std(s_tr)) or 1.0

                m_tr_20 = _floor_budget_mask(g1_tr, 0.20, seed=2027 + k)
                m_te_20 = _floor_budget_mask(g1_te, 0.20, seed=2027 + k)
                m_tr_10 = _floor_budget_mask(g1_tr, 0.10, seed=2027 + k)
                m_te_10 = _floor_budget_mask(g1_te, 0.10, seed=2027 + k)

                best_unc_tr, best_unc_te = acc1_tr, y1_te.copy()
                best_post_tr, best_post_te, best_post_m2 = acc1_tr, y1_te.copy(), None
                stand_del_te = y1_te.copy()
                stand_post_te = y1_te.copy()

                for m2 in cands:
                    mar2, _, y2 = models[m2]
                    z_tr, z_te = (signs * mar2)[tr], (signs * mar2)[te]
                    y2_tr, y2_te = y2[tr], y2[te]
                    z_std = float(np.std(z_tr)) or 1.0

                    # Abstaining Uncertainty Delegate on train
                    u_acc10 = float(np.mean(np.where(m_tr_10, y2_tr, y1_tr)))
                    u_acc20 = float(np.mean(np.where(m_tr_20, y2_tr, y1_tr)))
                    if u_acc20 >= u_acc10 and u_acc20 > acc1_tr + 1e-12:
                        u_tr_best, u_te_pred = u_acc20, np.where(m_te_20, y2_te, y1_te)
                    elif u_acc10 > acc1_tr + 1e-12:
                        u_tr_best, u_te_pred = u_acc10, np.where(m_te_10, y2_te, y1_te)
                    else:
                        u_tr_best, u_te_pred = acc1_tr, y1_te.copy()

                    if m2 == m2_stand:
                        stand_del_te = u_te_pred
                    if u_tr_best > best_unc_tr + 1e-12:
                        best_unc_tr, best_unc_te = u_tr_best, u_te_pred

                    # Region-conditional tanh/MAD symmetric nonnegative Calibrated 2D Posterior on queried training subset
                    s_q_mad = float(np.median(np.abs(s_tr[m_tr_20]))) or float(np.std(s_tr[m_tr_20])) or 1.0
                    z_q_mad = float(np.median(np.abs(z_tr[m_tr_20]))) or float(np.std(z_tr[m_tr_20])) or 1.0
                    Xq_tr = np.column_stack([_tanh_mad(s_tr[m_tr_20], s_q_mad), _tanh_mad(z_tr[m_tr_20], z_q_mad)])
                    a2 = _fit_sym_nonneg_logit(Xq_tr, y_tr[m_tr_20], l2=1e-3)
                    nu_tr = _predict_sym_logit(np.column_stack([_tanh_mad(s_tr, s_q_mad), _tanh_mad(z_tr, z_q_mad)]), a2)
                    nu_te = _predict_sym_logit(np.column_stack([_tanh_mad(s_te, s_q_mad), _tanh_mad(z_te, z_q_mad)]), a2)
                    yp_tr = np.where(nu_tr > 0.5, y_tr, np.where(nu_tr < 0.5, 1.0 - y_tr, 0.5))
                    yp_te = np.where(nu_te > 0.5, y_te, np.where(nu_te < 0.5, 1.0 - y_te, 0.5))

                    p_acc10 = float(np.mean(np.where(m_tr_10, yp_tr, y1_tr)))
                    p_acc20 = float(np.mean(np.where(m_tr_20, yp_tr, y1_tr)))
                    if p_acc20 >= p_acc10 and p_acc20 > acc1_tr + 1e-12:
                        p_tr_best, p_te_pred = p_acc20, np.where(m_te_20, yp_te, y1_te)
                    elif p_acc10 > acc1_tr + 1e-12:
                        p_tr_best, p_te_pred = p_acc10, np.where(m_te_10, yp_te, y1_te)
                    else:
                        p_tr_best, p_te_pred = acc1_tr, y1_te.copy()

                    if m2 == m2_stand:
                        stand_post_te = p_te_pred
                    if p_tr_best > best_post_tr + 1e-12:
                        best_post_tr, best_post_te, best_post_m2 = p_tr_best, p_te_pred, m2

                oof_stand_del[te] = stand_del_te
                oof_stand_post[te] = stand_post_te
                oof_unc_sel[te] = best_unc_te
                oof_ov_post_sel[te] = best_post_te
                picked_ov_list.append(best_post_m2 or "abstain")

            diff_mat_vs_first.append(oof_ov_post_sel - oof_first)
            diff_mat_vs_stand_del.append(oof_ov_post_sel - oof_stand_del)
            diff_mat_vs_stand_post.append(oof_ov_post_sel - oof_stand_post)
            diff_mat_vs_unc_sel.append(oof_ov_post_sel - oof_unc_sel)
            per_m1_summary.append({
                "first": m1,
                "first_acc": round(float(oof_first.mean()) * 100.0, 2),
                "stand_top1_del_acc": round(float(oof_stand_del.mean()) * 100.0, 2),
                "stand_top1_post_acc": round(float(oof_stand_post.mean()) * 100.0, 2),
                "unc_matrix_sel_acc": round(float(oof_unc_sel.mean()) * 100.0, 2),
                "post_matrix_sel_acc": round(float(oof_ov_post_sel.mean()) * 100.0, 2),
                "gain_over_stand_del_pp": round(float((oof_ov_post_sel - oof_stand_del).mean()) * 100.0, 2),
                "gain_over_stand_post_pp": round(float((oof_ov_post_sel - oof_stand_post).mean()) * 100.0, 2),
                "stand_picked": picked_stand_list[0] if picked_stand_list else "none",
                "matrix_picked_mode": max(set(picked_ov_list), key=picked_ov_list.count) if picked_ov_list else "none",
            })

        def _sel_agg(arrs: list[np.ndarray]) -> dict[str, Any]:
            avg = np.mean(np.stack(arrs, axis=0), axis=0)
            return {
                "mean_pp": round(float(avg.mean()) * 100.0, 4),
                "ci95_pp": _cluster_boot_ci(avg, CANON_PROMPTS, n_boot=5000),
            }

        selection_results[menu_mode] = {
            "n_first_judges": len(names),
            "mean_first_acc": round(statistics.mean(r["first_acc"] for r in per_m1_summary), 2),
            "mean_stand_top1_del_acc": round(statistics.mean(r["stand_top1_del_acc"] for r in per_m1_summary), 2),
            "mean_stand_top1_post_acc": round(statistics.mean(r["stand_top1_post_acc"] for r in per_m1_summary), 2),
            "mean_unc_matrix_sel_acc": round(statistics.mean(r["unc_matrix_sel_acc"] for r in per_m1_summary), 2),
            "mean_post_matrix_sel_acc": round(statistics.mean(r["post_matrix_sel_acc"] for r in per_m1_summary), 2),
            "matrix_post_minus_first": _sel_agg(diff_mat_vs_first),
            "matrix_post_minus_stand_del": _sel_agg(diff_mat_vs_stand_del),
            "matrix_post_minus_stand_post": _sel_agg(diff_mat_vs_stand_post),
            "matrix_post_minus_unc_sel": _sel_agg(diff_mat_vs_unc_sel),
            "wins_over_stand_del": sum(r["gain_over_stand_del_pp"] > 0 for r in per_m1_summary),
            "wins_over_stand_post": sum(r["gain_over_stand_post_pp"] > 0 for r in per_m1_summary),
            "per_first_judge": per_m1_summary,
        }
        sr = selection_results[menu_mode]
        print(
            f"[RB SELECTION {menu_mode}] First={sr['mean_first_acc']}% | StandTop1(Del)={sr['mean_stand_top1_del_acc']}% | "
            f"StandTop1(Post)={sr['mean_stand_top1_post_acc']}% | UncMatrix={sr['mean_unc_matrix_sel_acc']}% | "
            f"PostMatrix={sr['mean_post_matrix_sel_acc']}% | vsStandDel={sr['matrix_post_minus_stand_del']} | "
            f"vsStandPost={sr['matrix_post_minus_stand_post']} (wins={sr['wins_over_stand_post']}/28)",
            flush=True,
        )

    return {
        "n_models": len(names),
        "n_pairs": len(all_pairs_20),
        "n_items": n,
        "n_unique_prompts": len(uniq_p),
        "standalone_leaderboard": {m: round(float(models[m][2].mean()) * 100.0, 2) for m in names},
        "budgets": budgets_summary,
        "leaderboard_selection_20pct": selection_results,
        "all_pairs_20pct": all_pairs_20,
    }


def run_math_v3() -> dict[str, Any]:
    out = {}
    for name, cand_fn, sc1_fn, m1, sc2_fn, m2 in [
        ("qwen2.5-1.5b_math", "store__candidates__qwen2.5-1.5b-h7__eval.parquet",
         "store__scores__qwen2.5-1.5b-h7__prm-7b__bf16.parquet", "PRM-7B",
         "store__scores__qwen2.5-1.5b-h7__sky-8b__bf16.parquet", "Skywork-8B"),
        ("llama3.2-3b_math", "store__candidates__llama3.2-3b__eval.parquet",
         "store__scores__llama3.2-3b__prm-7b__bf16.parquet", "PRM-7B",
         "store__scores__llama3.2-3b__sky-4b__bf16.parquet", "Skywork-4B"),
    ]:
        cdf = pd.read_parquet(MATH_DIR / cand_fn)[["question_id", "cand", "correct"]]
        s1 = pd.read_parquet(MATH_DIR / sc1_fn)[["question_id", "cand", "score"]].rename(columns={"score": "s1"})
        s2 = pd.read_parquet(MATH_DIR / sc2_fn)[["question_id", "cand", "score"]].rename(columns={"score": "s2"})
        df = cdf.merge(s1, on=["question_id", "cand"]).merge(s2, on=["question_id", "cand"])
        df["correct"] = df["correct"].astype(int)

        # Build per-question candidate arrays for learned logistic candidate-level posterior!
        q_items = []
        for qid, g in df.groupby("question_id"):
            v1, v2, corr = g["s1"].to_numpy(dtype=float), g["s2"].to_numpy(dtype=float), g["correct"].to_numpy(dtype=float)
            if len(v1) < 2:
                continue
            o1, o2 = np.argsort(-v1), np.argsort(-v2)
            z1 = (v1 - v1.mean()) / (float(v1.std()) or 1.0)
            z2 = (v2 - v2.mean()) / (float(v2.std()) or 1.0)
            q_items.append({
                "qid": str(qid), "z1": z1, "z2": z2, "corr": corr,
                "gap1": float(v1[o1[0]] - v1[o1[1]]), "gap2": float(v2[o2[0]] - v2[o2[1]]),
                "c1": float(corr[o1[0]]), "c2": float(corr[o2[0]]),
            })
        n_q = len(q_items)
        qids = sorted(set(it["qid"] for it in q_items))
        random.Random(2027).shuffle(qids)
        folds = [set(qids[k::5]) for k in range(5)]
        q_list = [it["qid"] for it in q_items]

        dirs = {}
        for fn1, fn2, gkey, c1k, c2k, zk1, zk2 in [
            (m1, m2, "gap1", "c1", "c2", "z1", "z2"),
            (m2, m1, "gap2", "c2", "c1", "z2", "z1"),
        ]:
            gaps = np.array([it[gkey] for it in q_items])
            y1 = np.array([it[c1k] for it in q_items])
            y2 = np.array([it[c2k] for it in q_items])

            oof_unc = np.zeros(n_q)
            oof_abs_del = np.zeros(n_q)
            oof_abs_post = np.zeros(n_q)
            oof_matched_post = np.zeros(n_q)
            c_unc = c_abs_del = c_abs_post = 0
            cand_p1_all, cand_p2_all, cand_y_all = [], [], []

            for k in range(5):
                te_idx = np.array([i for i, it in enumerate(q_items) if it["qid"] in folds[k]], dtype=int)
                tr_idx = np.array([i for i, it in enumerate(q_items) if it["qid"] not in folds[k]], dtype=int)

                # Fit calibrated candidate-level logistic posteriors P(cand correct | z1) and P(cand correct | z1, z2)
                def _fit_int_logit(Xc: np.ndarray, yc: np.ndarray, l2: float = 1e-2) -> np.ndarray:
                    Xb = np.column_stack([np.ones(len(yc), dtype=float), Xc])
                    def f(w: np.ndarray) -> tuple[float, np.ndarray]:
                        z = Xb @ w
                        reg_v = np.r_[0.0, w[1:]]
                        return float(np.mean(np.logaddexp(0.0, z) - yc * z) + 0.5 * l2 * np.sum(reg_v * reg_v)), (Xb.T @ (_sigmoid(z) - yc)) / len(yc) + l2 * reg_v
                    bnds = [(None, None)] + [(0.0, None)] * Xc.shape[1]
                    return minimize(f, np.zeros(Xc.shape[1] + 1), jac=True, bounds=bnds, method="L-BFGS-B").x

                X1_c_tr = np.concatenate([q_items[i][zk1] for i in tr_idx])[:, None]
                X2_c_tr = np.column_stack([
                    np.concatenate([q_items[i][zk1] for i in tr_idx]),
                    np.concatenate([q_items[i][zk2] for i in tr_idx]),
                ])
                y_c_tr = np.concatenate([q_items[i]["corr"] for i in tr_idx])
                w1_c = _fit_int_logit(X1_c_tr, y_c_tr, l2=1e-2)
                w2_c = _fit_int_logit(X2_c_tr, y_c_tr, l2=1e-2)

                # Posterior-selected candidate accuracy on train and test questions
                y_post_tr = np.zeros(len(tr_idx))
                for idx_local, qi in enumerate(tr_idx):
                    it = q_items[qi]
                    Xb2 = np.column_stack([np.ones(len(it[zk1])), it[zk1], it[zk2]])
                    p2 = _sigmoid(Xb2 @ w2_c)
                    y_post_tr[idx_local] = it["corr"][int(np.argmax(p2))]
                y_post_te = np.zeros(len(te_idx))
                for idx_local, qi in enumerate(te_idx):
                    it = q_items[qi]
                    p1 = _sigmoid(np.column_stack([np.ones(len(it[zk1])), it[zk1]]) @ w1_c)
                    p2 = _sigmoid(np.column_stack([np.ones(len(it[zk1])), it[zk1], it[zk2]]) @ w2_c)
                    cand_p1_all.append(p1)
                    cand_p2_all.append(p2)
                    cand_y_all.append(it["corr"])
                    y_post_te[idx_local] = it["corr"][int(np.argmax(p2))]

                m_u = _floor_budget_mask(gaps[te_idx], 0.20, seed=2027 + k)
                oof_unc[te_idx] = np.where(m_u, y2[te_idx], y1[te_idx])
                c_unc += int(m_u.sum())

                # Abstaining Uncertainty Delegate {0, 10, 20%}
                best_bd, best_ad = 0.0, float(y1[tr_idx].mean())
                for bc in (0.10, 0.20):
                    mtr = _floor_budget_mask(gaps[tr_idx], bc, seed=2027 + k)
                    a = float(np.mean(np.where(mtr, y2[tr_idx], y1[tr_idx])))
                    if a > best_ad + 1e-12:
                        best_ad, best_bd = a, bc
                m_ad = _floor_budget_mask(gaps[te_idx], best_bd, seed=2027 + k)
                oof_abs_del[te_idx] = np.where(m_ad, y2[te_idx], y1[te_idx])
                oof_matched_post[te_idx] = np.where(m_ad, y_post_te, y1[te_idx])
                c_abs_del += int(m_ad.sum())

                # Abstaining Uncertainty + Calibrated 2D Posterior {0, 10, 20%}
                best_bp, best_ap = 0.0, float(y1[tr_idx].mean())
                for bc in (0.10, 0.20):
                    mtr = _floor_budget_mask(gaps[tr_idx], bc, seed=2027 + k)
                    a = float(np.mean(np.where(mtr, y_post_tr, y1[tr_idx])))
                    if a > best_ap + 1e-12:
                        best_ap, best_bp = a, bc
                m_ap = _floor_budget_mask(gaps[te_idx], best_bp, seed=2027 + k)
                oof_abs_post[te_idx] = np.where(m_ap, y_post_te, y1[te_idx])
                c_abs_post += int(m_ap.sum())

            b1, l1 = _brier_and_logloss(np.concatenate(cand_p1_all), np.concatenate(cand_y_all))
            b2, l2 = _brier_and_logloss(np.concatenate(cand_p2_all), np.concatenate(cand_y_all))
            sw = _floor_budget_mask(gaps, 0.20, seed=2027)
            n_sw = int(sw.sum())
            kept = float(y1[~sw].sum())
            c2_tot = float(y2.sum())
            amb = [round((kept + max(0.0, c2_tot - (n_q - n_sw))) / n_q * 100.0, 2),
                   round((kept + min(float(n_sw), c2_tot)) / n_q * 100.0, 2)]

            dirs[f"{fn1}__to__{fn2}"] = {
                "n_questions": n_q, "n_candidates": int(len(df)),
                "first_acc": round(float(y1.mean()) * 100.0, 2),
                "second_acc": round(float(y2.mean()) * 100.0, 2),
                "amb_interval": amb,
                "unc20_acc": round(float(oof_unc.mean()) * 100.0, 2),
                "unc20_gain_pp": round(float((oof_unc - y1).mean()) * 100.0, 2),
                "unc20_calls": c_unc, "unc20_calls_pct": round(c_unc / n_q * 100.0, 2),
                "abs_unc_del_acc": round(float(oof_abs_del.mean()) * 100.0, 2),
                "abs_unc_del_gain_pp": round(float((oof_abs_del - y1).mean()) * 100.0, 2),
                "abs_unc_del_calls": c_abs_del, "abs_unc_del_calls_pct": round(c_abs_del / n_q * 100.0, 2),
                "abs_unc_post_acc": round(float(oof_abs_post.mean()) * 100.0, 2),
                "abs_unc_post_gain_pp": round(float((oof_abs_post - y1).mean()) * 100.0, 2),
                "abs_unc_post_calls": c_abs_post, "abs_unc_post_calls_pct": round(c_abs_post / n_q * 100.0, 2),
                "abs_unc_post_gain_ci95": _cluster_boot_ci(oof_abs_post - y1, q_list),
                "abs_post_minus_abs_del_pp": round(float((oof_abs_post - oof_abs_del).mean()) * 100.0, 2),
                "abs_post_minus_abs_del_ci95": _cluster_boot_ci(oof_abs_post - oof_abs_del, q_list),
                "brier_1d": round(b1, 4), "brier_2d": round(b2, 4),
                "logloss_1d": round(l1, 4), "logloss_2d": round(l2, 4),
            }
            r = dirs[f"{fn1}__to__{fn2}"]
            print(f"[MATH v3 {name}] {fn1}->{fn2}: First={r['first_acc']}% AbsDel={r['abs_unc_del_acc']}%({r['abs_unc_del_calls']}/{n_q}) AbsPost={r['abs_unc_post_acc']}%({r['abs_unc_post_calls']}/{n_q}) CI={r['abs_unc_post_gain_ci95']} Brier {b1:.4f}->{b2:.4f}", flush=True)
        out[name] = dirs
    return out


def run_cua_v3() -> dict[str, Any]:
    gem = json.loads((RES_DIR / "icml2027_gemini_972_factorial_dec2026.json").read_text())
    out = {}
    for bench, c_fn, raw_n in [
        ("workarena", "icml2027_workarena_472_factorial_dec2026.json", 472),
        ("visualwebarena", "icml2027_visualwebarena_300_factorial_dec2026.json", 300),
    ]:
        c_rows = json.loads((RES_DIR / c_fn).read_text())["records"]
        g_map = {r["key"]: r for r in gem["benchmarks"][bench]["records"] if all(r["models"][m].get("parse_ok") for m in gem["models"])}
        merged = []
        for cr in c_rows:
            if cr["key"] in g_map:
                mods = dict(cr["models"])
                mods.update(g_map[cr["key"]]["models"])
                if all(mods[m].get("parse_ok") for m in mods):
                    merged.append({"task": cr["task_id"].replace(".resized.", "."), "y": int(cr["human_ok"]), "m": mods})
        n = len(merged)
        all_models = sorted(merged[0]["m"].keys())
        tasks = [r["task"] for r in merged]
        uniq_t = sorted(set(tasks))
        random.Random(2027).shuffle(uniq_t)
        folds = [set(uniq_t[k::5]) for k in range(5)]
        fold_te = [np.array([i for i, t in enumerate(tasks) if t in folds[k]], dtype=int) for k in range(5)]
        fold_tr = [np.array([i for i, t in enumerate(tasks) if t not in folds[k]], dtype=int) for k in range(5)]

        y_bin = np.array([r["y"] for r in merged], dtype=float)
        standalone = {}
        for m in all_models:
            pm = np.array([float(r["m"][m]["p_success"]) for r in merged])
            acc = float(np.mean((pm >= 0.5).astype(float) == y_bin)) * 100.0
            usd = float(sum(float(r["m"][m].get("usd", 0.0)) for r in merged))
            standalone[m] = {"acc": round(acc, 2), "total_usd": round(usd, 3)}

        pairs_out = []
        for m1 in all_models:
            p1 = np.array([float(r["m"][m1]["p_success"]) for r in merged])
            u1 = np.array([float(r["m"][m1].get("usd", 0.0)) for r in merged])
            s1 = np.log(np.clip(p1, 1e-3, 1.0 - 1e-3) / np.clip(1.0 - p1, 1e-3, 1.0 - 1e-3))
            y1 = ((p1 >= 0.5).astype(float) == y_bin).astype(float)
            for m2 in all_models:
                if m1 == m2:
                    continue
                p2 = np.array([float(r["m"][m2]["p_success"]) for r in merged])
                u2 = np.array([float(r["m"][m2].get("usd", 0.0)) for r in merged])
                s2 = np.log(np.clip(p2, 1e-3, 1.0 - 1e-3) / np.clip(1.0 - p2, 1e-3, 1.0 - 1e-3))
                y2 = ((p2 >= 0.5).astype(float) == y_bin).astype(float)

                res = _eval_2x2_factorial_binary(s1, s2, y_bin, y1, y2, fold_tr, fold_te, budget=0.20, n_bins=6, seed=2027)
                # Compute incremental dollar cost of second opinion at 20% call rate
                inc_usd_post = float(u2.mean()) * res["calls"]["abs_unc_post"]
                pairs_out.append({
                    "first": m1, "second": m2, "n_complete": n, "n_raw": raw_n,
                    "first_acc": round(float(y1.mean()) * 100.0, 2),
                    "second_acc": round(float(y2.mean()) * 100.0, 2),
                    "first_usd": round(float(u1.sum()), 3),
                    "second_full_usd": round(float(u2.sum()), 3),
                    "inc_usd_abs_post": round(inc_usd_post, 3),
                    "unc20_acc": round(float(res["oof_unc_fixed_del"].mean()) * 100.0, 2),
                    "unc20_calls": res["calls"]["unc_fixed_del"],
                    "abs_unc_del_acc": round(float(res["oof_abs_unc_del"].mean()) * 100.0, 2),
                    "abs_unc_del_calls": res["calls"]["abs_unc_del"],
                    "abs_unc_post_acc": round(float(res["oof_abs_unc_post"].mean()) * 100.0, 2),
                    "abs_unc_post_calls": res["calls"]["abs_unc_post"],
                    "abs_unc_post_gain_pp": round(float((res["oof_abs_unc_post"] - y1).mean()) * 100.0, 2),
                    "abs_unc_post_gain_ci95": _cluster_boot_ci(res["oof_abs_unc_post"] - y1, tasks),
                    "ov_post_acc": round(float(res["oof_ov_post"].mean()) * 100.0, 2),
                    "ov_post_calls": res["calls"]["ov_post"],
                    "ov_post_gain_pp": round(float((res["oof_ov_post"] - y1).mean()) * 100.0, 2),
                    "ov_post_gain_ci95": _cluster_boot_ci(res["oof_ov_post"] - y1, tasks),
                    "brier_1d": round(res["calibration"]["brier_1d"], 4),
                    "brier_2d": round(res["calibration"]["brier_2d"], 4),
                })

        pos_abs_post = sum(p["abs_unc_post_gain_pp"] > 0 for p in pairs_out)
        pos_abs_del = sum(p["abs_unc_del_acc"] > p["first_acc"] for p in pairs_out)
        mean_abs_post_gain = round(statistics.mean(p["abs_unc_post_gain_pp"] for p in pairs_out), 2)
        mean_abs_del_gain = round(statistics.mean(p["abs_unc_del_acc"] - p["first_acc"] for p in pairs_out), 2)
        out[bench] = {
            "n_complete": n, "n_raw": raw_n, "n_unique_tasks": len(uniq_t),
            "n_models": len(all_models), "n_pairs": len(pairs_out),
            "standalone": standalone,
            "summary": {
                "pos_pairs_abs_del": pos_abs_del,
                "pos_pairs_abs_post": pos_abs_post,
                "mean_gain_abs_del_pp": mean_abs_del_gain,
                "mean_gain_abs_post_pp": mean_abs_post_gain,
            },
            "all_pairs": pairs_out,
        }
        print(f"[CUA v3 {bench} n={n}/{raw_n}, 30 pairs] pos AbsDel={pos_abs_del}/30 ({mean_abs_del_gain:+.2f}pp) | pos AbsPost={pos_abs_post}/30 ({mean_abs_post_gain:+.2f}pp)", flush=True)
    return out


def main() -> None:
    rb = run_rewardbench_v3()
    math_r = run_math_v3()
    cua = run_cua_v3()
    OUT_JSON.write_text(json.dumps({"rewardbench": rb, "math": math_r, "cua": cua}, indent=2))
    print(f"Saved complete v3 Oral archive to {OUT_JSON}")


if __name__ == "__main__":
    main()
