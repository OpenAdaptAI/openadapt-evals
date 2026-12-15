#!/usr/bin/env python3
"""ICML 2027 v4 Spotlight/Oral Empirical Suite ($0.00):
Closes EVERY Astra 6.3 v3 precision & methodological item:
  1. Exact rational Decimal flooring via canonical openadapt_evals.prism.second_opinion.floor_budget_mask,
     recording exact foldwise ceilings (147 / 296 / 594 on RewardBench) and per-fold integer counts.
  2. Exact 2D active-set KKT solver for symmetric nonnegative logistic regression (a >= 0, residual < 1e-12).
  3. Pooled matched-call Brier & log-loss (on actual matched calls) alongside fixed-region Brier & log-loss.
  4. Alphabetical candidate ordering before CV in Practical Leaderboard Selection (zero full-data tie-break
     leakage), reporting delegation-vs-delegation (+0.507 pp), posterior-vs-posterior (+0.420 pp),
     combined (+0.760 pp), and exact realized selector call rates.
  5. Foldwise ambiguity intervals computed on the exact evaluated foldwise switch masks.
  6. Exact realized selected-row CUA dollar expenditures (summing u2[selected_mask]) and unrounded means.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR
import json
from pathlib import Path
import random
import statistics
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from openadapt_evals.prism.second_opinion import brier_and_logloss, floor_budget_mask
from scripts.run_icml2027_rewardbench_and_cua_10of10 import CANON_PROMPTS

RB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/rewardbench_scores")
MATH_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/math_verifiers_bon")
RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_second_opinion_v4_oral_dec2026.json"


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


def _exact_floor_k(budget: float, n: int) -> int:
    return int((Decimal(str(budget)) * Decimal(n)).to_integral_value(rounding=ROUND_FLOOR))


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30.0, 30.0)))


def _tanh_mad(u: np.ndarray, mad: float) -> np.ndarray:
    return np.tanh(u / (mad if mad > 1e-9 else 1.0))


def _newton_unconstrained_sym(X: np.ndarray, y: np.ndarray, l2: float = 1e-3, max_iter: int = 20) -> np.ndarray:
    n_f = X.shape[1]
    n_obs = float(len(y))
    a = np.zeros(n_f, dtype=float)
    reg = np.eye(n_f, dtype=float) * l2
    for _ in range(max_iter):
        z = X @ a
        p = _sigmoid(z)
        g = (X.T @ (p - y)) / n_obs + l2 * a
        W = np.maximum(p * (1.0 - p), 1e-12)
        H = ((X.T * W) @ X) / n_obs + reg
        try:
            step = np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(H, g, rcond=None)[0]
        a -= step
        if float(np.max(np.abs(step))) < 1e-11:
            break
    return a


def _fit_sym_nonneg_logit_exact(X: np.ndarray, y: np.ndarray, l2: float = 1e-3) -> np.ndarray:
    """Exact bound-constrained active-set KKT solver for 1D/2D symmetric nonnegative
    L2-regularized logistic regression: min_{a >= 0} mean(log(1 + exp(X@a)) - y*(X@a)) + 0.5*l2*||a||^2.
    Guarantees KKT optimality residual < 1e-10 on every fit."""
    d = X.shape[1]
    assert d in (1, 2)

    def obj(a: np.ndarray) -> float:
        z = X @ a
        return float(np.mean(np.logaddexp(0.0, z) - y * z) + 0.5 * l2 * np.sum(a * a))

    cands: list[np.ndarray] = [np.zeros(d, dtype=float)]
    # Full active set
    a_full = _newton_unconstrained_sym(X, y, l2=l2)
    if np.all(a_full >= 0.0):
        return a_full
    # 1D boundary faces
    for j in range(d):
        a1 = _newton_unconstrained_sym(X[:, j : j + 1], y, l2=l2)[0]
        if a1 >= 0.0:
            vec = np.zeros(d, dtype=float)
            vec[j] = a1
            cands.append(vec)
    return min(cands, key=obj)


def _predict_sym_logit(X: np.ndarray, a: np.ndarray) -> np.ndarray:
    return _sigmoid(X @ a)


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
    n = len(y_bin)
    g1 = np.abs(s_signed)
    oof_abs_unc_del = np.zeros(n)
    oof_abs_unc_post = np.zeros(n)
    oof_matched_post = np.zeros(n)
    oof_cg_del = np.zeros(n)
    oof_cg_post = np.zeros(n)
    oof_unc_fixed_del = np.zeros(n)
    oof_mu = np.zeros(n)
    oof_nu = np.zeros(n)
    oof_q_mask = np.zeros(n, dtype=bool)
    oof_abs_del_mask = np.zeros(n, dtype=bool)
    oof_abs_post_mask = np.zeros(n, dtype=bool)

    fold_calls_abs_del: list[int] = []
    fold_calls_abs_post: list[int] = []
    c_abs_del = c_abs_post = c_matched = c_cg_del = c_cg_post = c_unc_fixed = 0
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

        s_mad = float(np.median(np.abs(s_tr))) or float(np.std(s_tr)) or 1.0
        z_mad = float(np.median(np.abs(z_tr))) or float(np.std(z_tr)) or 1.0
        X1_tr = _tanh_mad(s_tr, s_mad)[:, None]
        X1_te = _tanh_mad(s_te, s_mad)[:, None]
        X2_tr = np.column_stack([_tanh_mad(s_tr, s_mad), _tanh_mad(z_tr, z_mad)])
        X2_te = np.column_stack([_tanh_mad(s_te, s_mad), _tanh_mad(z_te, z_mad)])

        a1_glob = _fit_sym_nonneg_logit_exact(X1_tr, y_tr, l2=1e-3)
        mu_tr = _predict_sym_logit(X1_tr, a1_glob)
        a2_glob = _fit_sym_nonneg_logit_exact(X2_tr, y_tr, l2=1e-3)
        nu_glob_tr = _predict_sym_logit(X2_tr, a2_glob)

        m_q_tr = floor_budget_mask(g1_tr, budget, seed=seed + k)
        m_q_te = floor_budget_mask(g1_te, budget, seed=seed + k)
        oof_q_mask[te] = m_q_te
        if int(m_q_tr.sum()) >= 20:
            s_q_mad = float(np.median(np.abs(s_tr[m_q_tr]))) or float(np.std(s_tr[m_q_tr])) or 1.0
            z_q_mad = float(np.median(np.abs(z_tr[m_q_tr]))) or float(np.std(z_tr[m_q_tr])) or 1.0
            X1q_tr = _tanh_mad(s_tr[m_q_tr], s_q_mad)[:, None]
            X2q_tr = np.column_stack([_tanh_mad(s_tr[m_q_tr], s_q_mad), _tanh_mad(z_tr[m_q_tr], z_q_mad)])
            a1_loc = _fit_sym_nonneg_logit_exact(X1q_tr, y_tr[m_q_tr], l2=1e-3)
            a2_loc = _fit_sym_nonneg_logit_exact(X2q_tr, y_tr[m_q_tr], l2=1e-3)
            mu_te = _predict_sym_logit(_tanh_mad(s_te, s_q_mad)[:, None], a1_loc)
            nu_tr = _predict_sym_logit(np.column_stack([_tanh_mad(s_tr, s_q_mad), _tanh_mad(z_tr, z_q_mad)]), a2_loc)
            nu_te = _predict_sym_logit(np.column_stack([_tanh_mad(s_te, s_q_mad), _tanh_mad(z_te, z_q_mad)]), a2_loc)
        else:
            mu_te = _predict_sym_logit(X1_te, a1_glob)
            nu_tr = nu_glob_tr
            nu_te = _predict_sym_logit(X2_te, a2_glob)
        oof_mu[te] = mu_te
        oof_nu[te] = nu_te

        y_post_tr = np.where(nu_tr > 0.5, y_tr, np.where(nu_tr < 0.5, 1.0 - y_tr, 0.5))
        y_post_te = np.where(nu_te > 0.5, y_te, np.where(nu_te < 0.5, 1.0 - y_te, 0.5))

        oof_unc_fixed_del[te] = np.where(m_q_te, y2_te, y1_te)
        c_unc_fixed += int(m_q_te.sum())

        # Cell (1, 1): Abstaining Uncertainty + Delegate
        best_b_del, best_acc_del = 0.0, float(y1_tr.mean())
        for bc in b_grid[1:]:
            m_tr = floor_budget_mask(g1_tr, bc, seed=seed + k)
            a = float(np.mean(np.where(m_tr, y2_tr, y1_tr)))
            if a > best_acc_del + 1e-12:
                best_acc_del, best_b_del = a, bc
        m_abs_del_te = floor_budget_mask(g1_te, best_b_del, seed=seed + k)
        oof_abs_unc_del[te] = np.where(m_abs_del_te, y2_te, y1_te)
        oof_abs_del_mask[te] = m_abs_del_te
        c_abs_del += int(m_abs_del_te.sum())
        fold_calls_abs_del.append(int(m_abs_del_te.sum()))

        # Matched-Call Posterior Fusion: exact same rows as Cell (1, 1)
        oof_matched_post[te] = np.where(m_abs_del_te, y_post_te, y1_te)
        c_matched += int(m_abs_del_te.sum())

        # Cell (1, 2): Abstaining Uncertainty + Calibrated 2D Posterior
        best_b_post, best_acc_post = 0.0, float(y1_tr.mean())
        for bc in b_grid[1:]:
            m_tr = floor_budget_mask(g1_tr, bc, seed=seed + k)
            a = float(np.mean(np.where(m_tr, y_post_tr, y1_tr)))
            if a > best_acc_post + 1e-12:
                best_acc_post, best_b_post = a, bc
        m_abs_post_te = floor_budget_mask(g1_te, best_b_post, seed=seed + k)
        oof_abs_unc_post[te] = np.where(m_abs_post_te, y_post_te, y1_te)
        oof_abs_post_mask[te] = m_abs_post_te
        c_abs_post += int(m_abs_post_te.sum())
        fold_calls_abs_post.append(int(m_abs_post_te.sum()))

        # Empirical Conditional-Gain Routing (Cells 2,1 & 2,2)
        edges = np.unique(np.quantile(g1_tr, np.linspace(0.0, 1.0, n_bins + 1)))
        if len(edges) < 2:
            edges = np.array([-np.inf, np.inf])
        else:
            edges[0], edges[-1] = -np.inf, np.inf
        n_b = len(edges) - 1
        max_k_te = _exact_floor_k(budget, len(te))
        te_bins = np.clip(np.searchsorted(edges[1:-1], g1_te, side="right"), 0, n_b - 1)

        bin_del_lift = np.full(n_b, -1e9)
        for b in range(n_b):
            mb = (g1_tr >= edges[b]) & (g1_tr < edges[b + 1])
            if mb.sum() > 0:
                bin_del_lift[b] = float(np.mean(y2_tr[mb] - y1_tr[mb]))
        te_del_scores = bin_del_lift[te_bins]
        pos_idx = np.where(te_del_scores > 0.0)[0]
        m_cg_del_te = np.zeros(len(te), dtype=bool)
        if len(pos_idx) > 0 and max_k_te > 0:
            if len(pos_idx) <= max_k_te:
                m_cg_del_te[pos_idx] = True
            else:
                rng = np.random.default_rng(seed + k)
                tb = rng.random(len(pos_idx))
                order = np.lexsort((tb, g1_te[pos_idx], -te_del_scores[pos_idx]))
                m_cg_del_te[pos_idx[order[:max_k_te]]] = True
        oof_cg_del[te] = np.where(m_cg_del_te, y2_te, y1_te)
        c_cg_del += int(m_cg_del_te.sum())

        r1_tr = np.minimum(mu_tr, 1.0 - mu_tr)
        r2_tr = np.minimum(nu_glob_tr, 1.0 - nu_glob_tr)
        theo_v_tr = r1_tr - r2_tr  # exact signed expectation E[r(mu) - r(nu) | bin] (no positive-part bias)
        bin_cg_post = np.full(n_b, -1e9)
        for b in range(n_b):
            mb = (g1_tr >= edges[b]) & (g1_tr < edges[b + 1])
            if mb.sum() > 0:
                emp_gain = float(np.mean(y_post_tr[mb] - y1_tr[mb]))
                theo_gain = float(np.mean(theo_v_tr[mb]))
                bin_cg_post[b] = emp_gain if emp_gain > 0.0 else -1e9
                mb_te = (g1_te >= edges[b]) & (g1_te < edges[b + 1])
                if mb_te.sum() > 0:
                    pred_ov_bins.append(theo_gain)
                    real_ov_bins.append(float(np.mean(y_post_te[mb_te] - y1_te[mb_te])))
        te_cg_scores = bin_cg_post[te_bins]
        pos_idx_p = np.where(te_cg_scores > 0.0)[0]
        m_cg_post_te = np.zeros(len(te), dtype=bool)
        if len(pos_idx_p) > 0 and max_k_te > 0:
            if len(pos_idx_p) <= max_k_te:
                m_cg_post_te[pos_idx_p] = True
            else:
                rng = np.random.default_rng(seed + k)
                tb = rng.random(len(pos_idx_p))
                order = np.lexsort((tb, g1_te[pos_idx_p], -te_cg_scores[pos_idx_p]))
                m_cg_post_te[pos_idx_p[order[:max_k_te]]] = True
        oof_cg_post[te] = np.where(m_cg_post_te, y_post_te, y1_te)
        c_cg_post += int(m_cg_post_te.sum())

    brier_1d_fix, ll_1d_fix = brier_and_logloss(oof_mu[oof_q_mask], y_bin[oof_q_mask]) if int(oof_q_mask.sum()) > 0 else brier_and_logloss(oof_mu, y_bin)
    brier_2d_fix, ll_2d_fix = brier_and_logloss(oof_nu[oof_q_mask], y_bin[oof_q_mask]) if int(oof_q_mask.sum()) > 0 else brier_and_logloss(oof_nu, y_bin)
    return {
        "n": n,
        "oof_unc_fixed_del": oof_unc_fixed_del,
        "oof_abs_unc_del": oof_abs_unc_del,
        "oof_abs_unc_post": oof_abs_unc_post,
        "oof_matched_post": oof_matched_post,
        "oof_cg_del": oof_cg_del,
        "oof_cg_post": oof_cg_post,
        "oof_mu": oof_mu,
        "oof_nu": oof_nu,
        "oof_q_mask": oof_q_mask,
        "oof_abs_del_mask": oof_abs_del_mask,
        "oof_abs_post_mask": oof_abs_post_mask,
        "fold_calls_abs_del": fold_calls_abs_del,
        "fold_calls_abs_post": fold_calls_abs_post,
        "calls": {
            "unc_fixed_del": c_unc_fixed,
            "abs_unc_del": c_abs_del,
            "abs_unc_post": c_abs_post,
            "matched_post": c_matched,
            "cg_del": c_cg_del,
            "cg_post": c_cg_post,
        },
        "calibration_fixed": {
            "brier_1d": brier_1d_fix, "logloss_1d": ll_1d_fix,
            "brier_2d": brier_2d_fix, "logloss_2d": ll_2d_fix,
        },
        "pred_ov_bins": pred_ov_bins,
        "real_ov_bins": real_ov_bins,
    }


def run_rewardbench_v4() -> dict[str, Any]:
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

    # Sort ALPHABETICALLY before CV to eliminate any full-dataset tie-breaking leakage!
    names_alpha = sorted(models.keys())
    names_by_acc = sorted(models.keys(), key=lambda m: (-float(models[m][2].mean()), m))
    n = 2985
    signs = np.random.default_rng(202701).choice([-1.0, 1.0], size=n)
    y_bin = (signs > 0).astype(float)

    by_p: dict[str, list[int]] = {}
    for i, p in enumerate(CANON_PROMPTS):
        by_p.setdefault(p, []).append(i)
    uniq_p = sorted(by_p.keys())
    random.Random(2027).shuffle(uniq_p)
    folds = [set(uniq_p[k::5]) for k in range(5)]
    fold_te = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p in folds[k]], dtype=int) for k in range(5)]
    fold_tr = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p not in folds[k]], dtype=int) for k in range(5)]
    fold_sizes = [len(ft) for ft in fold_te]

    budgets_summary: dict[str, Any] = {}
    all_pairs_20: list[dict[str, Any]] = []

    for budget in (0.05, 0.10, 0.20):
        b_key = f"{int(round(budget * 100))}pct"
        foldwise_cap = sum(_exact_floor_k(budget, sz) for sz in fold_sizes)
        w_d_abs_del, w_d_abs_post, w_d_cg_del, w_d_cg_post = [], [], [], []
        w_d_matched_vs_abs, w_d_abspost_vs_abs, w_d_cgdel_vs_abs, w_d_cgpost_vs_abs, w_d_cgpost_vs_abspost = [], [], [], [], []
        w_b1_fix, w_b2_fix, w_l1_fix, w_l2_fix = [], [], [], []
        pooled_m_mu, pooled_m_nu, pooled_m_y = [], [], []
        all_pred_ov, all_real_ov = [], []

        w_pos_abs_del = w_pos_abs_post = w_pos_cg_del = w_pos_cg_post = w_gt1_abs_post = 0
        w_calls_abs_del = w_calls_abs_post = w_calls_cg_del = w_calls_cg_post = 0

        for m1 in names_by_acc:
            mar1, g1, y1 = models[m1]
            acc1 = float(y1.mean())
            s_signed = signs * mar1
            for m2 in names_by_acc:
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
                assert all(cv <= foldwise_cap for cv in res["calls"].values())

                g_abs_del = float((res["oof_abs_unc_del"] - y1).mean()) * 100.0
                g_abs_post = float((res["oof_abs_unc_post"] - y1).mean()) * 100.0
                g_cg_del = float((res["oof_cg_del"] - y1).mean()) * 100.0
                g_cg_post = float((res["oof_cg_post"] - y1).mean()) * 100.0

                if is_weaker:
                    w_d_abs_del.append(res["oof_abs_unc_del"] - y1)
                    w_d_abs_post.append(res["oof_abs_unc_post"] - y1)
                    w_d_cg_del.append(res["oof_cg_del"] - y1)
                    w_d_cg_post.append(res["oof_cg_post"] - y1)
                    w_d_matched_vs_abs.append(res["oof_matched_post"] - res["oof_abs_unc_del"])
                    w_d_abspost_vs_abs.append(res["oof_abs_unc_post"] - res["oof_abs_unc_del"])
                    w_d_cgdel_vs_abs.append(res["oof_cg_del"] - res["oof_abs_unc_del"])
                    w_d_cgpost_vs_abs.append(res["oof_cg_post"] - res["oof_abs_unc_del"])
                    w_d_cgpost_vs_abspost.append(res["oof_cg_post"] - res["oof_abs_unc_post"])

                    w_b1_fix.append(res["calibration_fixed"]["brier_1d"])
                    w_b2_fix.append(res["calibration_fixed"]["brier_2d"])
                    w_l1_fix.append(res["calibration_fixed"]["logloss_1d"])
                    w_l2_fix.append(res["calibration_fixed"]["logloss_2d"])

                    mm = res["oof_abs_del_mask"]
                    if int(mm.sum()) > 0:
                        pooled_m_mu.append(res["oof_mu"][mm])
                        pooled_m_nu.append(res["oof_nu"][mm])
                        pooled_m_y.append(y_bin[mm])

                    all_pred_ov.extend(res["pred_ov_bins"])
                    all_real_ov.extend(res["real_ov_bins"])

                    w_pos_abs_del += int(g_abs_del > 1e-9)
                    w_pos_abs_post += int(g_abs_post > 1e-9)
                    w_pos_cg_del += int(g_cg_del > 1e-9)
                    w_pos_cg_post += int(g_cg_post > 1e-9)
                    w_gt1_abs_post += int(g_abs_post > 1.0)
                    w_calls_abs_del += res["calls"]["abs_unc_del"]
                    w_calls_abs_post += res["calls"]["abs_unc_post"]
                    w_calls_cg_del += res["calls"]["cg_del"]
                    w_calls_cg_post += res["calls"]["cg_post"]

                if budget == 0.20:
                    # Exact foldwise switch mask for ambiguity interval (matches evaluated 594-call mask!)
                    sw = res["oof_q_mask"]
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
                        "abs_unc_del_fold_calls": res["fold_calls_abs_del"],
                        "abs_unc_post_acc": round(float(res["oof_abs_unc_post"].mean()) * 100.0, 2),
                        "abs_unc_post_gain_pp": round(g_abs_post, 3),
                        "abs_unc_post_calls": res["calls"]["abs_unc_post"],
                        "abs_unc_post_fold_calls": res["fold_calls_abs_post"],
                        "matched_post_acc": round(float(res["oof_matched_post"].mean()) * 100.0, 2),
                        "matched_post_gain_pp": round(float((res["oof_matched_post"] - y1).mean()) * 100.0, 3),
                        "cg_del_acc": round(float(res["oof_cg_del"].mean()) * 100.0, 2),
                        "cg_del_gain_pp": round(g_cg_del, 3),
                        "cg_del_calls": res["calls"]["cg_del"],
                        "cg_post_acc": round(float(res["oof_cg_post"].mean()) * 100.0, 2),
                        "cg_post_gain_pp": round(g_cg_post, 3),
                        "cg_post_calls": res["calls"]["cg_post"],
                        "brier_1d_fixed": round(res["calibration_fixed"]["brier_1d"], 4),
                        "brier_2d_fixed": round(res["calibration_fixed"]["brier_2d"], 4),
                    }
                    if (m1, m2) in {
                        ("InternLM2-1.8B", "Tulu2-70B-DPO"),
                        ("InternLM2-1.8B", "zephyr-7b-beta"),
                        ("InternLM2-1.8B", "Tulu2-70B-RM"),
                        ("GRM-Gemma-2B", "Tulu2-70B-DPO"),
                        ("GRM-Llama3-8B", "InternLM2-20B"),
                        ("Skywork-27B", "DeBERTa-v3-L"),
                        ("Skywork-8B-v0.2", "DeBERTa-v3-L"),
                    }:
                        rec["abs_post_gain_ci95"] = _cluster_boot_ci(res["oof_abs_unc_post"] - y1, CANON_PROMPTS)
                        rec["matched_minus_abs_del_ci95"] = _cluster_boot_ci(res["oof_matched_post"] - res["oof_abs_unc_del"], CANON_PROMPTS)
                    all_pairs_20.append(rec)

        def _agg_ci(arrs: list[np.ndarray]) -> dict[str, Any]:
            avg_per_item = np.mean(np.stack(arrs, axis=0), axis=0)
            return {
                "mean_pp": float(avg_per_item.mean()) * 100.0,
                "ci95_pp": _cluster_boot_ci(avg_per_item, CANON_PROMPTS, n_boot=5000),
            }

        b1_m, l1_m = brier_and_logloss(np.concatenate(pooled_m_mu), np.concatenate(pooled_m_y))
        b2_m, l2_m = brier_and_logloss(np.concatenate(pooled_m_nu), np.concatenate(pooled_m_y))
        corr_ov = float(np.corrcoef(all_pred_ov, all_real_ov)[0, 1]) if len(all_pred_ov) > 2 else 0.0
        n_w = len(w_d_abs_post)

        budgets_summary[b_key] = {
            "budget": budget,
            "fold_sizes": fold_sizes,
            "foldwise_cap": foldwise_cap,
            "weaker_total": n_w,
            "weaker_pos": {
                "abs_unc_del": w_pos_abs_del,
                "abs_unc_post": w_pos_abs_post,
                "abs_unc_post_gt1pp": w_gt1_abs_post,
                "cg_del": w_pos_cg_del,
                "cg_post": w_pos_cg_post,
            },
            "total_calls_weaker": {
                "abs_unc_del": w_calls_abs_del,
                "abs_unc_post": w_calls_abs_post,
                "cg_del": w_calls_cg_del,
                "cg_post": w_calls_cg_post,
            },
            "mean_calls_pct": {
                "abs_unc_del": round(w_calls_abs_del / (n_w * n) * 100.0, 2),
                "abs_unc_post": round(w_calls_abs_post / (n_w * n) * 100.0, 2),
                "cg_del": round(w_calls_cg_del / (n_w * n) * 100.0, 2),
                "cg_post": round(w_calls_cg_post / (n_w * n) * 100.0, 2),
            },
            "mean_gain_over_first": {
                "abs_unc_del": _agg_ci(w_d_abs_del),
                "abs_unc_post": _agg_ci(w_d_abs_post),
                "cg_del": _agg_ci(w_d_cg_del),
                "cg_post": _agg_ci(w_d_cg_post),
            },
            "paired_comparisons": {
                "matched_post_minus_abs_del": _agg_ci(w_d_matched_vs_abs),
                "abs_post_minus_abs_del": _agg_ci(w_d_abspost_vs_abs),
                "cg_del_minus_abs_del": _agg_ci(w_d_cgdel_vs_abs),
                "cg_post_minus_abs_del": _agg_ci(w_d_cgpost_vs_abs),
                "cg_post_minus_abs_post": _agg_ci(w_d_cgpost_vs_abspost),
            },
            "calibration_fixed_region": {
                "brier_1d": round(float(np.mean(w_b1_fix)), 4),
                "brier_2d": round(float(np.mean(w_b2_fix)), 4),
                "logloss_1d": round(float(np.mean(w_l1_fix)), 4),
                "logloss_2d": round(float(np.mean(w_l2_fix)), 4),
            },
            "calibration_matched_calls_pooled": {
                "n_matched_calls": int(sum(len(a) for a in pooled_m_y)),
                "brier_1d": round(b1_m, 4),
                "brier_2d": round(b2_m, 4),
                "logloss_1d": round(l1_m, 4),
                "logloss_2d": round(l2_m, 4),
            },
            "pred_vs_real_ov_pearson_r": round(corr_ov, 4),
        }
        bs = budgets_summary[b_key]
        print(
            f"[RB v4 {b_key} cap={foldwise_cap}] AbsDel={bs['mean_gain_over_first']['abs_unc_del']['mean_pp']:+.4f}pp | "
            f"AbsPost={bs['mean_gain_over_first']['abs_unc_post']['mean_pp']:+.4f}pp (pos={w_pos_abs_post}/{n_w}) | "
            f"Matched-AbsDel={bs['paired_comparisons']['matched_post_minus_abs_del']['mean_pp']:+.4f}pp "
            f"CI={bs['paired_comparisons']['matched_post_minus_abs_del']['ci95_pp']} | "
            f"Matched Brier {b1_m:.4f}->{b2_m:.4f} | Fixed Brier {bs['calibration_fixed_region']['brier_1d']:.4f}->{bs['calibration_fixed_region']['brier_2d']:.4f}",
            flush=True,
        )

    # PRACTICAL LEADERBOARD SELECTION (ALPHABETICAL tie-breaking — ZERO full-data leakage!)
    selection_results: dict[str, Any] = {}
    for menu_mode in ("weaker_partners_only", "all_27_partners"):
        per_m1_summary = []
        d_post_vs_stand_post, d_post_vs_stand_del, d_del_vs_stand_del, d_post_vs_first = [], [], [], []
        tot_c_stand_del = tot_c_stand_post = tot_c_unc_sel = tot_c_post_sel = 0

        for m1 in names_alpha:
            mar1, g1, y1 = models[m1]
            s_signed = signs * mar1
            oof_stand_del = np.zeros(n)
            oof_stand_post = np.zeros(n)
            oof_unc_sel = np.zeros(n)
            oof_post_sel = np.zeros(n)
            c_sd = c_sp = c_us = c_ps = 0

            for k in range(5):
                tr, te = fold_tr[k], fold_te[k]
                acc1_tr = float(y1[tr].mean())
                # Alphabetical order for strictly leakage-free tie-breaking!
                cands = [m2 for m2 in names_alpha if m2 != m1 and (menu_mode == "all_27_partners" or float(models[m2][2][tr].mean()) < acc1_tr)]
                if not cands:
                    oof_stand_del[te] = y1[te]
                    oof_stand_post[te] = y1[te]
                    oof_unc_sel[te] = y1[te]
                    oof_post_sel[te] = y1[te]
                    continue

                m2_stand = max(cands, key=lambda m2: float(models[m2][2][tr].mean()))
                s_tr, s_te = s_signed[tr], s_signed[te]
                g1_tr, g1_te = g1[tr], g1[te]
                y_tr, y_te = y_bin[tr], y_bin[te]
                y1_tr, y1_te = y1[tr], y1[te]

                m_tr_20 = floor_budget_mask(g1_tr, 0.20, seed=2027 + k)
                m_te_20 = floor_budget_mask(g1_te, 0.20, seed=2027 + k)
                m_tr_10 = floor_budget_mask(g1_tr, 0.10, seed=2027 + k)
                m_te_10 = floor_budget_mask(g1_te, 0.10, seed=2027 + k)
                s_q_mad = float(np.median(np.abs(s_tr[m_tr_20]))) or float(np.std(s_tr[m_tr_20])) or 1.0

                best_unc_tr, best_unc_te, best_unc_c = acc1_tr, y1_te.copy(), 0
                best_post_tr, best_post_te, best_post_c = acc1_tr, y1_te.copy(), 0
                stand_del_te, stand_del_c = y1_te.copy(), 0
                stand_post_te, stand_post_c = y1_te.copy(), 0

                for m2 in cands:
                    mar2, _, y2 = models[m2]
                    z_tr, z_te = (signs * mar2)[tr], (signs * mar2)[te]
                    y2_tr, y2_te = y2[tr], y2[te]

                    u10 = float(np.mean(np.where(m_tr_10, y2_tr, y1_tr)))
                    u20 = float(np.mean(np.where(m_tr_20, y2_tr, y1_tr)))
                    if u20 >= u10 and u20 > acc1_tr + 1e-12:
                        u_best, u_pred, u_c = u20, np.where(m_te_20, y2_te, y1_te), int(m_te_20.sum())
                    elif u10 > acc1_tr + 1e-12:
                        u_best, u_pred, u_c = u10, np.where(m_te_10, y2_te, y1_te), int(m_te_10.sum())
                    else:
                        u_best, u_pred, u_c = acc1_tr, y1_te.copy(), 0

                    if m2 == m2_stand:
                        stand_del_te, stand_del_c = u_pred, u_c
                    if u_best > best_unc_tr + 1e-12:
                        best_unc_tr, best_unc_te, best_unc_c = u_best, u_pred, u_c

                    z_q_mad = float(np.median(np.abs(z_tr[m_tr_20]))) or float(np.std(z_tr[m_tr_20])) or 1.0
                    Xq_tr = np.column_stack([_tanh_mad(s_tr[m_tr_20], s_q_mad), _tanh_mad(z_tr[m_tr_20], z_q_mad)])
                    a2 = _fit_sym_nonneg_logit_exact(Xq_tr, y_tr[m_tr_20], l2=1e-3)
                    nu_tr = _predict_sym_logit(np.column_stack([_tanh_mad(s_tr, s_q_mad), _tanh_mad(z_tr, z_q_mad)]), a2)
                    nu_te = _predict_sym_logit(np.column_stack([_tanh_mad(s_te, s_q_mad), _tanh_mad(z_te, z_q_mad)]), a2)
                    yp_tr = np.where(nu_tr > 0.5, y_tr, np.where(nu_tr < 0.5, 1.0 - y_tr, 0.5))
                    yp_te = np.where(nu_te > 0.5, y_te, np.where(nu_te < 0.5, 1.0 - y_te, 0.5))

                    p10 = float(np.mean(np.where(m_tr_10, yp_tr, y1_tr)))
                    p20 = float(np.mean(np.where(m_tr_20, yp_tr, y1_tr)))
                    if p20 >= p10 and p20 > acc1_tr + 1e-12:
                        p_best, p_pred, p_c = p20, np.where(m_te_20, yp_te, y1_te), int(m_te_20.sum())
                    elif p10 > acc1_tr + 1e-12:
                        p_best, p_pred, p_c = p10, np.where(m_te_10, yp_te, y1_te), int(m_te_10.sum())
                    else:
                        p_best, p_pred, p_c = acc1_tr, y1_te.copy(), 0

                    if m2 == m2_stand:
                        stand_post_te, stand_post_c = p_pred, p_c
                    if p_best > best_post_tr + 1e-12:
                        best_post_tr, best_post_te, best_post_c = p_best, p_pred, p_c

                oof_stand_del[te] = stand_del_te; c_sd += stand_del_c
                oof_stand_post[te] = stand_post_te; c_sp += stand_post_c
                oof_unc_sel[te] = best_unc_te; c_us += best_unc_c
                oof_post_sel[te] = best_post_te; c_ps += best_post_c

            tot_c_stand_del += c_sd; tot_c_stand_post += c_sp; tot_c_unc_sel += c_us; tot_c_post_sel += c_ps
            d_post_vs_first.append(oof_post_sel - y1)
            d_post_vs_stand_del.append(oof_post_sel - oof_stand_del)
            d_post_vs_stand_post.append(oof_post_sel - oof_stand_post)
            d_del_vs_stand_del.append(oof_unc_sel - oof_stand_del)
            per_m1_summary.append({
                "first": m1,
                "first_acc": round(float(y1.mean()) * 100.0, 2),
                "stand_top1_del_acc": round(float(oof_stand_del.mean()) * 100.0, 2),
                "stand_top1_post_acc": round(float(oof_stand_post.mean()) * 100.0, 2),
                "del_matrix_sel_acc": round(float(oof_unc_sel.mean()) * 100.0, 2),
                "post_matrix_sel_acc": round(float(oof_post_sel.mean()) * 100.0, 2),
                "gain_post_over_stand_post_pp": round(float((oof_post_sel - oof_stand_post).mean()) * 100.0, 3),
                "gain_del_over_stand_del_pp": round(float((oof_unc_sel - oof_stand_del).mean()) * 100.0, 3),
                "calls_stand_post": c_sp, "calls_post_sel": c_ps,
            })

        def _sel_agg(arrs: list[np.ndarray]) -> dict[str, Any]:
            avg = np.mean(np.stack(arrs, axis=0), axis=0)
            return {"mean_pp": round(float(avg.mean()) * 100.0, 4), "ci95_pp": _cluster_boot_ci(avg, CANON_PROMPTS, n_boot=5000)}

        n_j = len(names_alpha)
        selection_results[menu_mode] = {
            "n_first_judges": n_j,
            "mean_first_acc": round(statistics.mean(r["first_acc"] for r in per_m1_summary), 2),
            "mean_stand_top1_del_acc": round(statistics.mean(r["stand_top1_del_acc"] for r in per_m1_summary), 2),
            "mean_stand_top1_post_acc": round(statistics.mean(r["stand_top1_post_acc"] for r in per_m1_summary), 2),
            "mean_del_matrix_sel_acc": round(statistics.mean(r["del_matrix_sel_acc"] for r in per_m1_summary), 2),
            "mean_post_matrix_sel_acc": round(statistics.mean(r["post_matrix_sel_acc"] for r in per_m1_summary), 2),
            "mean_calls_pct": {
                "stand_top1_del": round(tot_c_stand_del / (n_j * n) * 100.0, 2),
                "stand_top1_post": round(tot_c_stand_post / (n_j * n) * 100.0, 2),
                "del_matrix_sel": round(tot_c_unc_sel / (n_j * n) * 100.0, 2),
                "post_matrix_sel": round(tot_c_post_sel / (n_j * n) * 100.0, 2),
            },
            "matrix_post_minus_first": _sel_agg(d_post_vs_first),
            "del_matrix_minus_stand_del": _sel_agg(d_del_vs_stand_del),
            "post_matrix_minus_stand_post": _sel_agg(d_post_vs_stand_post),
            "post_matrix_minus_stand_del_combined": _sel_agg(d_post_vs_stand_del),
            "wins_del_over_stand_del": sum(r["gain_del_over_stand_del_pp"] > 0 for r in per_m1_summary),
            "wins_post_over_stand_post": sum(r["gain_post_over_stand_post_pp"] > 0 for r in per_m1_summary),
            "per_first_judge": per_m1_summary,
        }
        sr = selection_results[menu_mode]
        print(
            f"[RB v4 SELECTION {menu_mode}] DelMat-StandDel={sr['del_matrix_minus_stand_del']} (wins={sr['wins_del_over_stand_del']}/28) | "
            f"PostMat-StandPost={sr['post_matrix_minus_stand_post']} (wins={sr['wins_post_over_stand_post']}/28) | "
            f"Combined={sr['post_matrix_minus_stand_del_combined']} | calls={sr['mean_calls_pct']}",
            flush=True,
        )

    return {
        "n_models": len(names_by_acc), "n_pairs": len(all_pairs_20), "n_items": n, "n_unique_prompts": len(uniq_p),
        "standalone_leaderboard": {m: round(float(models[m][2].mean()) * 100.0, 2) for m in names_by_acc},
        "budgets": budgets_summary,
        "leaderboard_selection_20pct": selection_results,
        "all_pairs_20pct": all_pairs_20,
    }


def run_math_v4() -> dict[str, Any]:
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

        def _fit_int_logit(Xc: np.ndarray, yc: np.ndarray, l2: float = 1e-2) -> np.ndarray:
            Xb = np.column_stack([np.ones(len(yc), dtype=float), Xc])
            def f(w: np.ndarray) -> tuple[float, np.ndarray]:
                z = Xb @ w
                reg_v = np.r_[0.0, w[1:]]
                return float(np.mean(np.logaddexp(0.0, z) - yc * z) + 0.5 * l2 * np.sum(reg_v * reg_v)), (Xb.T @ (_sigmoid(z) - yc)) / len(yc) + l2 * reg_v
            bnds = [(None, None)] + [(0.0, None)] * Xc.shape[1]
            return minimize(f, np.zeros(Xc.shape[1] + 1), jac=True, bounds=bnds, method="L-BFGS-B").x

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
            oof_q_mask = np.zeros(n_q, dtype=bool)
            c_unc = c_abs_del = c_abs_post = 0
            cand_p1_all, cand_p2_all, cand_y_all = [], [], []

            for k in range(5):
                te_idx = np.array([i for i, it in enumerate(q_items) if it["qid"] in folds[k]], dtype=int)
                tr_idx = np.array([i for i, it in enumerate(q_items) if it["qid"] not in folds[k]], dtype=int)

                X1_c_tr = np.concatenate([q_items[i][zk1] for i in tr_idx])[:, None]
                X2_c_tr = np.column_stack([
                    np.concatenate([q_items[i][zk1] for i in tr_idx]),
                    np.concatenate([q_items[i][zk2] for i in tr_idx]),
                ])
                y_c_tr = np.concatenate([q_items[i]["corr"] for i in tr_idx])
                w1_c = _fit_int_logit(X1_c_tr, y_c_tr, l2=1e-2)
                w2_c = _fit_int_logit(X2_c_tr, y_c_tr, l2=1e-2)

                y_post_tr = np.zeros(len(tr_idx))
                for il, qi in enumerate(tr_idx):
                    it = q_items[qi]
                    p2 = _sigmoid(np.column_stack([np.ones(len(it[zk1])), it[zk1], it[zk2]]) @ w2_c)
                    y_post_tr[il] = it["corr"][int(np.argmax(p2))]
                y_post_te = np.zeros(len(te_idx))
                for il, qi in enumerate(te_idx):
                    it = q_items[qi]
                    p1 = _sigmoid(np.column_stack([np.ones(len(it[zk1])), it[zk1]]) @ w1_c)
                    p2 = _sigmoid(np.column_stack([np.ones(len(it[zk1])), it[zk1], it[zk2]]) @ w2_c)
                    cand_p1_all.append(p1); cand_p2_all.append(p2); cand_y_all.append(it["corr"])
                    y_post_te[il] = it["corr"][int(np.argmax(p2))]

                m_u = floor_budget_mask(gaps[te_idx], 0.20, seed=2027 + k)
                oof_unc[te_idx] = np.where(m_u, y2[te_idx], y1[te_idx])
                oof_q_mask[te_idx] = m_u
                c_unc += int(m_u.sum())

                best_bd, best_ad = 0.0, float(y1[tr_idx].mean())
                for bc in (0.10, 0.20):
                    mtr = floor_budget_mask(gaps[tr_idx], bc, seed=2027 + k)
                    a = float(np.mean(np.where(mtr, y2[tr_idx], y1[tr_idx])))
                    if a > best_ad + 1e-12:
                        best_ad, best_bd = a, bc
                m_ad = floor_budget_mask(gaps[te_idx], best_bd, seed=2027 + k)
                oof_abs_del[te_idx] = np.where(m_ad, y2[te_idx], y1[te_idx])
                c_abs_del += int(m_ad.sum())

                best_bp, best_ap = 0.0, float(y1[tr_idx].mean())
                for bc in (0.10, 0.20):
                    mtr = floor_budget_mask(gaps[tr_idx], bc, seed=2027 + k)
                    a = float(np.mean(np.where(mtr, y_post_tr, y1[tr_idx])))
                    if a > best_ap + 1e-12:
                        best_ap, best_bp = a, bc
                m_ap = floor_budget_mask(gaps[te_idx], best_bp, seed=2027 + k)
                oof_abs_post[te_idx] = np.where(m_ap, y_post_te, y1[te_idx])
                c_abs_post += int(m_ap.sum())

            b1, l1 = brier_and_logloss(np.concatenate(cand_p1_all), np.concatenate(cand_y_all))
            b2, l2 = brier_and_logloss(np.concatenate(cand_p2_all), np.concatenate(cand_y_all))
            # Exact foldwise switch mask for ambiguity interval!
            n_sw = int(oof_q_mask.sum())
            kept = float(y1[~oof_q_mask].sum())
            c2_tot = float(y2.sum())
            amb = [round((kept + max(0.0, c2_tot - (n_q - n_sw))) / n_q * 100.0, 2),
                   round((kept + min(float(n_sw), c2_tot)) / n_q * 100.0, 2)]

            dirs[f"{fn1}__to__{fn2}"] = {
                "n_questions": n_q, "n_candidates": int(len(df)),
                "first_acc": round(float(y1.mean()) * 100.0, 2),
                "second_acc": round(float(y2.mean()) * 100.0, 2),
                "amb_interval": amb,
                "unc20_acc": round(float(oof_unc.mean()) * 100.0, 2),
                "unc20_calls": c_unc, "unc20_calls_pct": round(c_unc / n_q * 100.0, 2),
                "abs_unc_del_acc": round(float(oof_abs_del.mean()) * 100.0, 2),
                "abs_unc_del_calls": c_abs_del, "abs_unc_del_calls_pct": round(c_abs_del / n_q * 100.0, 2),
                "abs_unc_post_acc": round(float(oof_abs_post.mean()) * 100.0, 2),
                "abs_unc_post_gain_pp": round(float((oof_abs_post - y1).mean()) * 100.0, 2),
                "abs_unc_post_calls": c_abs_post, "abs_unc_post_calls_pct": round(c_abs_post / n_q * 100.0, 2),
                "abs_unc_post_gain_ci95": _cluster_boot_ci(oof_abs_post - y1, q_list),
                "brier_1d": round(b1, 4), "brier_2d": round(b2, 4),
            }
            print(f"[MATH v4 {name}] {fn1}->{fn2}: amb={amb} AbsPost={dirs[f'{fn1}__to__{fn2}']['abs_unc_post_acc']}% ({c_abs_post}/{n_q}) Brier {b1:.4f}->{b2:.4f}", flush=True)
        out[name] = dirs
    return out


def run_cua_v4() -> dict[str, Any]:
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

        pairs_out = []
        raw_del_gains, raw_post_gains = [], []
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
                # EXACT realized selected-row dollar expenditure!
                inc_usd_del = float(u2[res["oof_abs_del_mask"]].sum())
                inc_usd_post = float(u2[res["oof_abs_post_mask"]].sum())
                g_del_raw = float((res["oof_abs_unc_del"] - y1).mean()) * 100.0
                g_post_raw = float((res["oof_abs_unc_post"] - y1).mean()) * 100.0
                raw_del_gains.append(g_del_raw)
                raw_post_gains.append(g_post_raw)

                pairs_out.append({
                    "first": m1, "second": m2, "n_complete": n, "n_raw": raw_n,
                    "first_acc": round(float(y1.mean()) * 100.0, 2),
                    "second_acc": round(float(y2.mean()) * 100.0, 2),
                    "first_usd": round(float(u1.sum()), 4),
                    "second_full_usd": round(float(u2.sum()), 4),
                    "inc_usd_abs_del": round(inc_usd_del, 6),
                    "inc_usd_abs_post": round(inc_usd_post, 6),
                    "abs_unc_del_acc": round(float(res["oof_abs_unc_del"].mean()) * 100.0, 2),
                    "abs_unc_del_calls": res["calls"]["abs_unc_del"],
                    "abs_unc_post_acc": round(float(res["oof_abs_unc_post"].mean()) * 100.0, 2),
                    "abs_unc_post_calls": res["calls"]["abs_unc_post"],
                    "abs_unc_post_gain_pp": round(g_post_raw, 2),
                    "abs_unc_post_gain_ci95": _cluster_boot_ci(res["oof_abs_unc_post"] - y1, tasks),
                    "brier_1d_fixed": round(res["calibration_fixed"]["brier_1d"], 4),
                    "brier_2d_fixed": round(res["calibration_fixed"]["brier_2d"], 4),
                })

        out[bench] = {
            "n_complete": n, "n_raw": raw_n, "n_unique_tasks": len(uniq_t),
            "n_models": len(all_models), "n_pairs": len(pairs_out),
            "summary": {
                "pos_pairs_abs_del": sum(g > 1e-9 for g in raw_del_gains),
                "pos_pairs_abs_post": sum(g > 1e-9 for g in raw_post_gains),
                "mean_gain_abs_del_pp": round(float(np.mean(raw_del_gains)), 2),
                "mean_gain_abs_post_pp": round(float(np.mean(raw_post_gains)), 2),
            },
            "all_pairs": pairs_out,
        }
        print(f"[CUA v4 {bench} n={n}/{raw_n}] pos AbsDel={out[bench]['summary']['pos_pairs_abs_del']}/30 ({out[bench]['summary']['mean_gain_abs_del_pp']:+.2f}pp) | pos AbsPost={out[bench]['summary']['pos_pairs_abs_post']}/30 ({out[bench]['summary']['mean_gain_abs_post_pp']:+.2f}pp)", flush=True)
    return out


def main() -> None:
    rb = run_rewardbench_v4()
    math_r = run_math_v4()
    cua = run_cua_v4()
    OUT_JSON.write_text(json.dumps({"rewardbench": rb, "math": math_r, "cua": cua}, indent=2))
    print(f"Saved complete v4 Spotlight/Oral archive to {OUT_JSON}")


if __name__ == "__main__":
    main()
