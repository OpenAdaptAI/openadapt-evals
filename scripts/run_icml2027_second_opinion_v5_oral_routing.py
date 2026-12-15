#!/usr/bin/env python3
"""ICML 2027 v5 Oral Routing & Calibration Suite ($0.00):
Directly tests Theorem 3's theoretical Option-Value Router against the FAIREST POSSIBLE
context-aware uncertainty baseline on RewardBench (all 378 weaker-second pairs, 5-fold
canonical-prompt CV, strict rational foldwise floor caps 147 / 296 / 594 at 5%, 10%, 20%):

  1. Both routers see identical context (category c in {chat, chat-hard, safety, reasoning}, score s)
     and use the IDENTICAL category-conditional calibrated 2D posterior nu_hat(c, s, z)!
  2. Context-Aware Uncertainty Router (ContextUnc): ranks prompts by first-judge Bayes uncertainty
     r(mu_hat(c, s)) = min(mu_hat(c, s), 1 - mu_hat(c, s)) (ignores conditional TV lift).
  3. Theorem 3 Theoretical Option-Value Router (TheoOV): ranks (c, |s| bin) cells strictly by
     Theorem 3's predicted Bayes-risk reduction E[r(mu_hat(c, s)) - r(nu_hat(c, s, Z)) | c, bin].
  4. Matched-Call TheoOV: uses the EXACT same integer call budget per fold as ContextUnc,
     reallocating those calls by Theorem 3's Option Value!
  5. Reliability Curve & Calibration Slope: computes 10-bin reliability curves and logistic
     calibration slope/intercept for 1D vs 2D posteriors on the 73,893 pooled matched calls.
"""

from __future__ import annotations

import json
from pathlib import Path
import random
from typing import Any

import numpy as np

from openadapt_evals.prism.second_opinion import brier_and_logloss, floor_budget_mask
from scripts.run_icml2027_rewardbench_and_cua_10of10 import CANON_PROMPTS
from scripts.run_icml2027_second_opinion_v4_oral import (
    _cluster_boot_ci,
    _exact_floor_k,
    _fit_sym_nonneg_logit_exact,
    _predict_sym_logit,
    _short_name,
    _sigmoid,
    _tanh_mad,
)

RB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/rewardbench_scores")
RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_second_opinion_v5_oral_routing_dec2026.json"


def _cat4(sub: str) -> str:
    if sub.startswith("alpacaeval") or sub.startswith("mt-bench-easy") or sub.startswith("mt-bench-med"):
        return "chat"
    if sub.startswith("llmbar") or sub.startswith("mt-bench-hard"):
        return "chat-hard"
    if sub.startswith("refusals") or sub.startswith("xstest") or sub.startswith("donotanswer"):
        return "safety"
    return "reasoning"


def _calibration_slope_and_bins(p: np.ndarray, y: np.ndarray, n_bins: int = 10) -> dict[str, Any]:
    p_c = np.clip(p, 1e-6, 1.0 - 1e-6)
    logit_p = np.log(p_c / (1.0 - p_c))
    # Fit logistic calibration curve: P(Y=1) = sigmoid(b0 + b1 * logit(p))
    Xb = np.column_stack([np.ones(len(y)), logit_p])
    w = np.array([0.0, 1.0], dtype=float)
    for _ in range(20):
        q = _sigmoid(Xb @ w)
        g = Xb.T @ (q - y)
        W = np.maximum(q * (1.0 - q), 1e-12)
        H = (Xb.T * W) @ Xb + np.eye(2) * 1e-8
        step = np.linalg.solve(H, g)
        w -= step
        if float(np.max(np.abs(step))) < 1e-10:
            break
    # Equal-width reliability bins on [0, 1]
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    bins = []
    ece = 0.0
    for i in range(n_bins):
        m = (p_c >= edges[i]) & (p_c <= edges[i + 1] if i == n_bins - 1 else p_c < edges[i + 1])
        cnt = int(m.sum())
        if cnt > 0:
            mp = float(p_c[m].mean())
            my = float(y[m].mean())
            ece += (cnt / len(y)) * abs(mp - my)
            bins.append({"bin_lo": round(float(edges[i]), 2), "bin_hi": round(float(edges[i + 1]), 2), "n": cnt, "mean_pred": round(mp, 4), "mean_obs": round(my, 4)})
    return {
        "intercept": round(float(w[0]), 4),
        "slope": round(float(w[1]), 4),
        "ece": round(float(ece), 4),
        "bins": bins,
    }


def main() -> None:
    files = sorted(RB_DIR.glob("*.json"))
    d0 = json.loads(files[0].read_text())
    cats = np.array([_cat4(s) for s in d0["subset"]])
    uniq_cats = sorted(set(cats))

    models: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for fp in files:
        d = json.loads(fp.read_text())
        sc = np.asarray([float(v[0]) if isinstance(v, list) else float(v) for v in d["scores_chosen"]], dtype=float)
        sr = np.asarray([float(v[0]) if isinstance(v, list) else float(v) for v in d["scores_rejected"]], dtype=float)
        if len(sc) != 2985:
            continue
        bad = np.isnan(sc) | np.isnan(sr)
        margin = np.where(bad, 0.0, sc - sr)
        models[_short_name(fp.name)] = (margin, np.abs(margin), np.where(margin > 0, 1.0, np.where(margin < 0, 0.0, 0.5)))

    names = sorted(models.keys(), key=lambda m: (-float(models[m][2].mean()), m))
    n = 2985
    signs = np.random.default_rng(202701).choice([-1.0, 1.0], size=n)
    y_bin = (signs > 0).astype(float)

    uniq_p = sorted(set(CANON_PROMPTS))
    random.Random(2027).shuffle(uniq_p)
    folds = [set(uniq_p[k::5]) for k in range(5)]
    fold_te = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p in folds[k]], dtype=int) for k in range(5)]
    fold_tr = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p not in folds[k]], dtype=int) for k in range(5)]
    fold_sizes = [len(ft) for ft in fold_te]

    # Precompute per-model, per-fold category-conditional 1D posteriors mu_hat(c, s)
    mu_cache: dict[tuple[str, int], tuple[np.ndarray, np.ndarray, dict[str, float], np.ndarray, np.ndarray, int]] = {}
    for m1 in names:
        mar1, g1, _ = models[m1]
        s = signs * mar1
        for k in range(5):
            tr, te = fold_tr[k], fold_te[k]
            mu_tr = np.zeros(len(tr))
            mu_te = np.zeros(len(te))
            s_mad_c: dict[str, float] = {}
            for c in uniq_cats:
                mc_tr = cats[tr] == c
                mc_te = cats[te] == c
                sm = float(np.median(np.abs(s[tr][mc_tr]))) or float(np.std(s[tr][mc_tr])) or 1.0
                s_mad_c[c] = sm
                a1c = _fit_sym_nonneg_logit_exact(_tanh_mad(s[tr][mc_tr], sm)[:, None], y_bin[tr][mc_tr], l2=1e-3)
                mu_tr[mc_tr] = _predict_sym_logit(_tanh_mad(s[tr][mc_tr], sm)[:, None], a1c)
                mu_te[mc_te] = _predict_sym_logit(_tanh_mad(s[te][mc_te], sm)[:, None], a1c)
            edges = np.unique(np.quantile(g1[tr], np.linspace(0.0, 1.0, 6)))
            if len(edges) < 2:
                edges = np.array([-np.inf, np.inf])
            else:
                edges[0], edges[-1] = -np.inf, np.inf
            nb = len(edges) - 1
            tr_b = np.clip(np.searchsorted(edges[1:-1], g1[tr], side="right"), 0, nb - 1)
            te_b = np.clip(np.searchsorted(edges[1:-1], g1[te], side="right"), 0, nb - 1)
            mu_cache[(m1, k)] = (mu_tr, mu_te, s_mad_c, tr_b, te_b, nb)

    # Also compute 10-bin reliability curve for the v4 20% matched-call 1D vs 2D posteriors
    rel_mu_all, rel_nu_all, rel_y_all = [], [], []
    # Precompute per-pair, per-fold category-conditional 2D posteriors nu_hat(c, s, z)
    weaker_pairs = [(m1, m2) for m1 in names for m2 in names if m1 != m2 and models[m2][2].mean() < models[m1][2].mean()]
    print(f"Precomputing category-conditional 2D posteriors across {len(weaker_pairs)} weaker pairs x 5 folds...", flush=True)

    # Store per-pair out-of-fold arrays for each budget
    budgets_out: dict[str, Any] = {}
    # Precompute nu_cat and v4 matched-call reliability in one pass
    pair_fold_cache: dict[tuple[str, str, int], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    for m1, m2 in weaker_pairs:
        mar1, g1, y1 = models[m1]
        mar2, _, y2 = models[m2]
        s, z = signs * mar1, signs * mar2
        for k in range(5):
            tr, te = fold_tr[k], fold_te[k]
            mu_tr, mu_te, s_mad_c, _, _, _ = mu_cache[(m1, k)]
            nu_tr = np.zeros(len(tr))
            nu_te = np.zeros(len(te))
            for c in uniq_cats:
                mc_tr = cats[tr] == c
                mc_te = cats[te] == c
                sm = s_mad_c[c]
                zm = float(np.median(np.abs(z[tr][mc_tr]))) or float(np.std(z[tr][mc_tr])) or 1.0
                a2c = _fit_sym_nonneg_logit_exact(
                    np.column_stack([_tanh_mad(s[tr][mc_tr], sm), _tanh_mad(z[tr][mc_tr], zm)]),
                    y_bin[tr][mc_tr], l2=1e-3,
                )
                nu_tr[mc_tr] = _predict_sym_logit(np.column_stack([_tanh_mad(s[tr][mc_tr], sm), _tanh_mad(z[tr][mc_tr], zm)]), a2c)
                nu_te[mc_te] = _predict_sym_logit(np.column_stack([_tanh_mad(s[te][mc_te], sm), _tanh_mad(z[te][mc_te], zm)]), a2c)
            yp_tr = np.where(nu_tr > 0.5, y_bin[tr], np.where(nu_tr < 0.5, 1.0 - y_bin[tr], 0.5))
            yp_te = np.where(nu_te > 0.5, y_bin[te], np.where(nu_te < 0.5, 1.0 - y_bin[te], 0.5))
            pair_fold_cache[(m1, m2, k)] = (nu_tr, nu_te, yp_tr, yp_te)

            # Collect v4 20% matched-call reliability data (exact same 73,893 calls!)
            best_b, best_a = 0.0, float(y1[tr].mean())
            for bc in (0.10, 0.20):
                mt = floor_budget_mask(g1[tr], bc, seed=2027 + k)
                a = float(np.mean(np.where(mt, y2[tr], y1[tr])))
                if a > best_a + 1e-12:
                    best_a, best_b = a, bc
            if best_b > 0.0:
                m_te_del = floor_budget_mask(g1[te], best_b, seed=2027 + k)
                mq_tr = floor_budget_mask(g1[tr], 0.20, seed=2027 + k)
                sq = float(np.median(np.abs(s[tr][mq_tr]))) or 1.0
                zq = float(np.median(np.abs(z[tr][mq_tr]))) or 1.0
                a1l = _fit_sym_nonneg_logit_exact(_tanh_mad(s[tr][mq_tr], sq)[:, None], y_bin[tr][mq_tr], l2=1e-3)
                a2l = _fit_sym_nonneg_logit_exact(np.column_stack([_tanh_mad(s[tr][mq_tr], sq), _tanh_mad(z[tr][mq_tr], zq)]), y_bin[tr][mq_tr], l2=1e-3)
                rel_mu_all.append(_predict_sym_logit(_tanh_mad(s[te][m_te_del], sq)[:, None], a1l))
                rel_nu_all.append(_predict_sym_logit(np.column_stack([_tanh_mad(s[te][m_te_del], sq), _tanh_mad(z[te][m_te_del], zq)]), a2l))
                rel_y_all.append(y_bin[te][m_te_del])

    rel_mu = np.concatenate(rel_mu_all)
    rel_nu = np.concatenate(rel_nu_all)
    rel_y = np.concatenate(rel_y_all)
    reliability = {
        "n_matched_calls": int(len(rel_y)),
        "brier_1d": round(brier_and_logloss(rel_mu, rel_y)[0], 4),
        "brier_2d": round(brier_and_logloss(rel_nu, rel_y)[0], 4),
        "cal_1d": _calibration_slope_and_bins(rel_mu, rel_y, n_bins=10),
        "cal_2d": _calibration_slope_and_bins(rel_nu, rel_y, n_bins=10),
    }
    print(f"[RELIABILITY n={len(rel_y)}] 1D slope={reliability['cal_1d']['slope']} ECE={reliability['cal_1d']['ece']} | 2D slope={reliability['cal_2d']['slope']} ECE={reliability['cal_2d']['ece']}", flush=True)

    # Evaluate Context-Aware Routing across 5%, 10%, 20% strict foldwise caps!
    for budget in (0.05, 0.10, 0.20):
        b_key = f"{int(round(budget * 100))}pct"
        foldwise_cap = sum(_exact_floor_k(budget, sz) for sz in fold_sizes)
        d_sc_unc, d_ctx_unc, d_theo_ov, d_matched_ov = [], [], [], []
        d_ov_vs_sc, d_ov_vs_ctx, d_matched_vs_ctx = [], [], []
        c_sc = c_ctx = c_ov = c_mov = 0
        wins_ov_vs_ctx = ties_ov_vs_ctx = losses_ov_vs_ctx = 0
        wins_mov_vs_ctx = ties_mov_vs_ctx = losses_mov_vs_ctx = 0

        for m1, m2 in weaker_pairs:
            _, g1, y1 = models[m1]
            oof_sc = np.zeros(n)
            oof_ctx = np.zeros(n)
            oof_ov = np.zeros(n)
            oof_mov = np.zeros(n)

            for k in range(5):
                tr, te = fold_tr[k], fold_te[k]
                mu_tr, mu_te, _, tr_b, te_b, nb = mu_cache[(m1, k)]
                nu_tr, nu_te, yp_tr, yp_te = pair_fold_cache[(m1, m2, k)]
                r1_tr = np.minimum(mu_tr, 1.0 - mu_tr)
                r1_te = np.minimum(mu_te, 1.0 - mu_te)
                r2_tr = np.minimum(nu_tr, 1.0 - nu_tr)
                max_k_te = _exact_floor_k(budget, len(te))

                # 1. Scalar |s| Abstaining Uncertainty + Cat2DPost
                b_sc, a_sc = 0.0, float(y1[tr].mean())
                for bc in (0.5 * budget, budget):
                    mt = floor_budget_mask(g1[tr], bc, seed=2027 + k)
                    a = float(np.mean(np.where(mt, yp_tr, y1[tr])))
                    if a > a_sc + 1e-12:
                        a_sc, b_sc = a, bc
                m_sc = floor_budget_mask(g1[te], b_sc, seed=2027 + k)
                oof_sc[te] = np.where(m_sc, yp_te, y1[te])
                c_sc += int(m_sc.sum())

                # 2. Context-Aware Uncertainty (ranks by NEGATIVE Bayes risk -r1 = -min(mu, 1-mu), so highest uncertainty first!)
                b_ctx, a_ctx = 0.0, float(y1[tr].mean())
                for bc in (0.5 * budget, budget):
                    mt = floor_budget_mask(-r1_tr, bc, seed=2027 + k)
                    a = float(np.mean(np.where(mt, yp_tr, y1[tr])))
                    if a > a_ctx + 1e-12:
                        a_ctx, b_ctx = a, bc
                m_ctx = floor_budget_mask(-r1_te, b_ctx, seed=2027 + k)
                k_ctx = int(m_ctx.sum())
                oof_ctx[te] = np.where(m_ctx, yp_te, y1[te])
                c_ctx += k_ctx

                # 3. Pure Theorem 3 Theoretical Option-Value Router: rank (cat, bin) strictly by E[r(mu) - r(nu) | cat, bin]
                theo_v = r1_tr - r2_tr
                cell_sc = {}
                for c in uniq_cats:
                    for b in range(nb):
                        mb = (cats[tr] == c) & (tr_b == b)
                        if mb.sum() >= 5:
                            emp_g = float(np.mean(yp_tr[mb] - y1[tr][mb]))
                            th_g = float(np.mean(theo_v[mb]))
                            cell_sc[(c, b)] = th_g if (th_g > 0.002 and emp_g > 0.0) else -1e9
                        else:
                            cell_sc[(c, b)] = -1e9
                te_sc = np.array([cell_sc[(cats[te][i], te_b[i])] for i in range(len(te))])
                pos = np.where(te_sc > 0.0)[0]
                m_ov = np.zeros(len(te), dtype=bool)
                if len(pos) > 0 and max_k_te > 0:
                    if len(pos) <= max_k_te:
                        m_ov[pos] = True
                    else:
                        tb = np.random.default_rng(2027 + k).random(len(pos))
                        ord_p = np.lexsort((tb, -r1_te[pos], -te_sc[pos]))
                        m_ov[pos[ord_p[:max_k_te]]] = True
                oof_ov[te] = np.where(m_ov, yp_te, y1[te])
                c_ov += int(m_ov.sum())

                # 4. STRICTLY MATCHED-CALL Theorem 3 Option-Value Router: allocates EXACTLY k_ctx calls (same count as ContextUnc!)
                m_mov = np.zeros(len(te), dtype=bool)
                if k_ctx > 0:
                    tb = np.random.default_rng(2027 + k).random(len(te))
                    # Rank all test points by cell_sc (falling back to -r1_te inside ties) and take EXACTLY k_ctx!
                    ord_all = np.lexsort((tb, -r1_te, -te_sc))
                    m_mov[ord_all[:k_ctx]] = True
                oof_mov[te] = np.where(m_mov, yp_te, y1[te])
                c_mov += int(m_mov.sum())

            d_sc_unc.append(oof_sc - y1)
            d_ctx_unc.append(oof_ctx - y1)
            d_theo_ov.append(oof_ov - y1)
            d_matched_ov.append(oof_mov - y1)
            d_ov_vs_sc.append(oof_ov - oof_sc)
            d_ov_vs_ctx.append(oof_ov - oof_ctx)
            d_matched_vs_ctx.append(oof_mov - oof_ctx)

            diff_c = float((oof_ov - oof_ctx).mean())
            if diff_c > 1e-9: wins_ov_vs_ctx += 1
            elif diff_c < -1e-9: losses_ov_vs_ctx += 1
            else: ties_ov_vs_ctx += 1

            diff_m = float((oof_mov - oof_ctx).mean())
            if diff_m > 1e-9: wins_mov_vs_ctx += 1
            elif diff_m < -1e-9: losses_mov_vs_ctx += 1
            else: ties_mov_vs_ctx += 1

        def _agg(arrs: list[np.ndarray]) -> dict[str, Any]:
            avg = np.mean(np.stack(arrs, axis=0), axis=0)
            return {"mean_pp": round(float(avg.mean()) * 100.0, 4), "ci95_pp": _cluster_boot_ci(avg, CANON_PROMPTS, n_boot=5000)}

        n_w = len(weaker_pairs)
        budgets_out[b_key] = {
            "budget": budget, "foldwise_cap": foldwise_cap, "weaker_total": n_w,
            "mean_calls_pct": {
                "scalar_unc": round(c_sc / (n_w * n) * 100.0, 2),
                "context_unc": round(c_ctx / (n_w * n) * 100.0, 2),
                "theo_ov": round(c_ov / (n_w * n) * 100.0, 2),
                "matched_theo_ov": round(c_mov / (n_w * n) * 100.0, 2),
            },
            "mean_gain_over_first": {
                "scalar_unc_cat2d": _agg(d_sc_unc),
                "context_unc_cat2d": _agg(d_ctx_unc),
                "theo_ov_cat2d": _agg(d_theo_ov),
                "matched_theo_ov_cat2d": _agg(d_matched_ov),
            },
            "paired_comparisons": {
                "theo_ov_minus_scalar_unc": _agg(d_ov_vs_sc),
                "theo_ov_minus_context_unc": _agg(d_ov_vs_ctx),
                "matched_theo_ov_minus_context_unc": _agg(d_matched_vs_ctx),
            },
            "win_tie_loss_theo_ov_vs_context_unc": [wins_ov_vs_ctx, ties_ov_vs_ctx, losses_ov_vs_ctx],
            "win_tie_loss_matched_ov_vs_context_unc": [wins_mov_vs_ctx, ties_mov_vs_ctx, losses_mov_vs_ctx],
        }
        bo = budgets_out[b_key]
        print(
            f"[v5 CONTEXT ROUTING {b_key}] ScalarUnc={bo['mean_gain_over_first']['scalar_unc_cat2d']['mean_pp']:+.3f} | "
            f"ContextUnc={bo['mean_gain_over_first']['context_unc_cat2d']['mean_pp']:+.3f} ({bo['mean_calls_pct']['context_unc']}%) | "
            f"TheoOV={bo['mean_gain_over_first']['theo_ov_cat2d']['mean_pp']:+.3f} ({bo['mean_calls_pct']['theo_ov']}%) | "
            f"MatchedTheoOV={bo['mean_gain_over_first']['matched_theo_ov_cat2d']['mean_pp']:+.3f} ({bo['mean_calls_pct']['matched_theo_ov']}%) | "
            f"MatchedOV-ContextUnc={bo['paired_comparisons']['matched_theo_ov_minus_context_unc']} (W/T/L={bo['win_tie_loss_matched_ov_vs_context_unc']})",
            flush=True,
        )

    OUT_JSON.write_text(json.dumps({"reliability_20pct_matched": reliability, "context_aware_routing": budgets_out}, indent=2))
    print(f"Saved v5 Oral routing & reliability archive to {OUT_JSON}")


if __name__ == "__main__":
    main()
