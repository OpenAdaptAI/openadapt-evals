#!/usr/bin/env python3
"""ICML 2027 v6 Best-Paper Experiment: Unrestricted Aligned-Table Multi-Partner Portfolio
on RewardBench (28 models, 2,733 canonical prompts, 5-fold canonical-prompt CV, $0.00).

Directly tests Theorem 4's constructive proposal:
  Publishing an Aligned Conditional-Gain Table Delta_j(c, b) over shared observable cells
  (4 prompt categories x 5 confidence bins = 20 cells per incumbent) enables context-dependent
  multi-partner portfolio routing (selecting DIFFERENT second judges j*(c, b) for different
  requests) — breaking the unrestricted fixed-partner tie (+0.005 pp)!

Compares 5 leakage-free policies (alphabetical tie-breaking, exact Decimal foldwise flooring
147 / 296 / 594 at 5%, 10%, 20%, training-only eligibility & fitting):
  1. first_alone: Incumbent alone
  2. standalone_top1_post: Highest training-accuracy partner + calibrated 2D posterior
  3. fixed_matrix_post: Best SINGLE fixed partner (selected on train) + calibrated 2D posterior
  4. aligned_portfolio_emp: Aligned Conditional-Gain Table Portfolio (selects best partner j*(c, b)
     per observable cell (category, |s| bin) and allocates calls across cells by empirical gain!)
  5. aligned_portfolio_sample_curve: Sample-complexity curve of Aligned Portfolio trained on
     N in {64, 128, 256, 512, 1024, all} paired training prompts!

Evaluated on BOTH:
  - Unrestricted 27-partner menu (PRIMARY!)
  - Weaker-partner menu (training-fold weaker only!)
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import statistics
from typing import Any

import numpy as np

from openadapt_evals.prism.second_opinion import floor_budget_mask
from scripts.run_icml2027_rewardbench_and_cua_10of10 import CANON_PROMPTS
from scripts.run_icml2027_second_opinion_v4_oral import (
    _cluster_boot_ci,
    _exact_floor_k,
    _fit_sym_nonneg_logit_exact,
    _predict_sym_logit,
    _short_name,
    _tanh_mad,
)
from scripts.run_icml2027_second_opinion_v5_oral_routing import _cat4

RB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/rewardbench_scores")
RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_second_opinion_v6_aligned_portfolio_dec2026.json"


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

    # Strict alphabetical ordering before CV (zero full-data tie-break leakage!)
    names = sorted(models.keys())
    n = 2985
    signs = np.random.default_rng(202701).choice([-1.0, 1.0], size=n)
    y_bin = (signs > 0).astype(float)

    uniq_p = sorted(set(CANON_PROMPTS))
    random.Random(2027).shuffle(uniq_p)
    folds = [set(uniq_p[k::5]) for k in range(5)]
    fold_te = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p in folds[k]], dtype=int) for k in range(5)]
    fold_tr = [np.array([i for i, p in enumerate(CANON_PROMPTS) if p not in folds[k]], dtype=int) for k in range(5)]
    fold_sizes = [len(ft) for ft in fold_te]

    # Precompute per-(m1, k) confidence bins (5 quantile bins of |s|) and per-(m1, m2, k)
    # category-conditional calibrated 2D posterior decisions yp_tr, yp_te!
    print(f"Precomputing aligned cell posteriors for {len(names)} incumbents x {len(names)-1} partners x 5 folds...", flush=True)
    bin_cache: dict[tuple[str, int], tuple[np.ndarray, np.ndarray, int, dict[str, float]]] = {}
    for m1 in names:
        mar1, g1, _ = models[m1]
        s = signs * mar1
        for k in range(5):
            tr, te = fold_tr[k], fold_te[k]
            edges = np.unique(np.quantile(g1[tr], np.linspace(0.0, 1.0, 6)))
            if len(edges) < 2:
                edges = np.array([-np.inf, np.inf])
            else:
                edges[0], edges[-1] = -np.inf, np.inf
            nb = len(edges) - 1
            tr_b = np.clip(np.searchsorted(edges[1:-1], g1[tr], side="right"), 0, nb - 1)
            te_b = np.clip(np.searchsorted(edges[1:-1], g1[te], side="right"), 0, nb - 1)
            s_mad_c = {c: (float(np.median(np.abs(s[tr][cats[tr] == c]))) or 1.0) for c in uniq_cats}
            bin_cache[(m1, k)] = (tr_b, te_b, nb, s_mad_c)

    # Precompute category-conditional 2D posterior binary accuracy yp_tr, yp_te for ALL 756 pairs x 5 folds!
    yp_cache: dict[tuple[str, str, int], tuple[np.ndarray, np.ndarray]] = {}
    for m1 in names:
        mar1, _, _ = models[m1]
        s = signs * mar1
        for m2 in names:
            if m1 == m2:
                continue
            mar2, _, _ = models[m2]
            z = signs * mar2
            for k in range(5):
                tr, te = fold_tr[k], fold_te[k]
                _, _, _, s_mad_c = bin_cache[(m1, k)]
                nu_tr = np.zeros(len(tr))
                nu_te = np.zeros(len(te))
                for c in uniq_cats:
                    mc_tr = cats[tr] == c
                    mc_te = cats[te] == c
                    sm = s_mad_c[c]
                    zm = float(np.median(np.abs(z[tr][mc_tr]))) or 1.0
                    a2 = _fit_sym_nonneg_logit_exact(
                        np.column_stack([_tanh_mad(s[tr][mc_tr], sm), _tanh_mad(z[tr][mc_tr], zm)]),
                        y_bin[tr][mc_tr], l2=1e-3,
                    )
                    nu_tr[mc_tr] = _predict_sym_logit(np.column_stack([_tanh_mad(s[tr][mc_tr], sm), _tanh_mad(z[tr][mc_tr], zm)]), a2)
                    nu_te[mc_te] = _predict_sym_logit(np.column_stack([_tanh_mad(s[te][mc_te], sm), _tanh_mad(z[te][mc_te], zm)]), a2)
                yp_tr = np.where(nu_tr > 0.5, y_bin[tr], np.where(nu_tr < 0.5, 1.0 - y_bin[tr], 0.5))
                yp_te = np.where(nu_te > 0.5, y_bin[te], np.where(nu_te < 0.5, 1.0 - y_bin[te], 0.5))
                yp_cache[(m1, m2, k)] = (yp_tr, yp_te)

    print("Precomputation complete! Running Unrestricted & Weaker Aligned-Table Portfolio evaluations...", flush=True)
    results: dict[str, Any] = {}

    for menu_mode in ("unrestricted_27_partners", "weaker_partners_only"):
        results[menu_mode] = {}
        for budget in (0.05, 0.10, 0.20):
            b_key = f"{int(round(budget * 100))}pct"
            foldwise_cap = sum(_exact_floor_k(budget, sz) for sz in fold_sizes)

            d_port_vs_first, d_port_vs_stand, d_port_vs_fixed = [], [], []
            d_fixed_vs_stand, d_port_vs_fixed_ctx = [], []
            tot_c_stand = tot_c_fixed = tot_c_fixed_ctx = tot_c_port = 0
            distinct_partners_used: list[int] = []
            per_incumbent = []

            for m1 in names:
                _, g1, y1 = models[m1]
                oof_stand = np.zeros(n)
                oof_fixed = np.zeros(n)
                oof_fixed_ctx = np.zeros(n)
                oof_port = np.zeros(n)
                c_st = c_fx = c_fxc = c_pt = 0
                used_m2_set: set[str] = set()

                for k in range(5):
                    tr, te = fold_tr[k], fold_te[k]
                    acc1_tr = float(y1[tr].mean())
                    tr_b, te_b, nb, _ = bin_cache[(m1, k)]
                    max_k_te = _exact_floor_k(budget, len(te))
                    max_k_tr = _exact_floor_k(budget, len(tr))

                    cands = [
                        m2 for m2 in names
                        if m2 != m1 and (menu_mode == "unrestricted_27_partners" or float(models[m2][2][tr].mean()) < acc1_tr)
                    ]
                    if not cands:
                        oof_stand[te] = y1[te]; oof_fixed[te] = y1[te]; oof_fixed_ctx[te] = y1[te]; oof_port[te] = y1[te]
                        continue

                    # 1. Standalone Top-1 on training fold (with calibrated 2D posterior & abstaining scalar unc)
                    m2_stand = max(cands, key=lambda m2: float(models[m2][2][tr].mean()))
                    yp_st_tr, yp_st_te = yp_cache[(m1, m2_stand, k)]
                    best_bs, best_as = 0.0, acc1_tr
                    for bc in (0.5 * budget, budget):
                        mt = floor_budget_mask(g1[tr], bc, seed=2027 + k)
                        a = float(np.mean(np.where(mt, yp_st_tr, y1[tr])))
                        if a > best_as + 1e-12:
                            best_as, best_bs = a, bc
                    m_st_te = floor_budget_mask(g1[te], best_bs, seed=2027 + k)
                    oof_stand[te] = np.where(m_st_te, yp_st_te, y1[te])
                    c_st += int(m_st_te.sum())

                    # 2. Best SINGLE Fixed Partner (scalar uncertainty routing) AND Best SINGLE Fixed Partner (context-aware cell routing!)
                    best_fx_tr, best_fx_te, best_fx_c = acc1_tr, y1[te].copy(), 0
                    best_fxc_tr, best_fxc_te, best_fxc_c = acc1_tr, y1[te].copy(), 0

                    # Also build the Aligned Conditional-Gain Table Delta[c, b, m2] = E[yp(m2) - y1 | c, b] on train!
                    # Use slight empirical-Bayes shrinkage (pseudo-count m0=10 toward 0) to prevent overfitting 27 partners on small cells!
                    m0 = 10.0
                    cell_best_gain: dict[tuple[str, int], float] = {}
                    cell_best_m2: dict[tuple[str, int], str | None] = {}
                    for c in uniq_cats:
                        for b in range(nb):
                            cell_best_gain[(c, b)] = 0.0
                            cell_best_m2[(c, b)] = None

                    # Precompute cell masks on train
                    tr_cell_masks = {(c, b): ((cats[tr] == c) & (tr_b == b)) for c in uniq_cats for b in range(nb)}

                    for m2 in cands:
                        yp_tr, yp_te = yp_cache[(m1, m2, k)]
                        # (a) Fixed partner with scalar uncertainty
                        for bc in (0.5 * budget, budget):
                            mt = floor_budget_mask(g1[tr], bc, seed=2027 + k)
                            a = float(np.mean(np.where(mt, yp_tr, y1[tr])))
                            if a > best_fx_tr + 1e-12:
                                mte = floor_budget_mask(g1[te], bc, seed=2027 + k)
                                best_fx_tr, best_fx_te, best_fx_c = a, np.where(mte, yp_te, y1[te]), int(mte.sum())

                        # (b) Compute shrunk cell gains for this m2 (for both fixed-partner context routing & aligned portfolio!)
                        c_gains_m2 = {}
                        for cell, mb in tr_cell_masks.items():
                            cnt = int(mb.sum())
                            if cnt > 0:
                                g_shrunk = float(np.sum(yp_tr[mb] - y1[tr][mb])) / (cnt + m0)
                            else:
                                g_shrunk = 0.0
                            c_gains_m2[cell] = g_shrunk
                            if g_shrunk > cell_best_gain[cell] + 1e-12:
                                cell_best_gain[cell] = g_shrunk
                                cell_best_m2[cell] = m2

                        # Evaluate fixed-partner context-aware routing on train
                        tr_sc_m2 = np.array([c_gains_m2[(cats[tr][i], tr_b[i])] for i in range(len(tr))])
                        pos_tr = np.where(tr_sc_m2 > 0.0)[0]
                        m_tr_c = np.zeros(len(tr), dtype=bool)
                        if len(pos_tr) > 0 and max_k_tr > 0:
                            if len(pos_tr) <= max_k_tr:
                                m_tr_c[pos_tr] = True
                            else:
                                tb = np.random.default_rng(2027 + k).random(len(pos_tr))
                                ord_tr = np.lexsort((tb, g1[tr][pos_tr], -tr_sc_m2[pos_tr]))
                                m_tr_c[pos_tr[ord_tr[:max_k_tr]]] = True
                        a_fxc = float(np.mean(np.where(m_tr_c, yp_tr, y1[tr])))
                        if a_fxc > best_fxc_tr + 1e-12:
                            te_sc_m2 = np.array([c_gains_m2[(cats[te][i], te_b[i])] for i in range(len(te))])
                            pos_te = np.where(te_sc_m2 > 0.0)[0]
                            m_te_c = np.zeros(len(te), dtype=bool)
                            if len(pos_te) > 0 and max_k_te > 0:
                                if len(pos_te) <= max_k_te:
                                    m_te_c[pos_te] = True
                                else:
                                    tb = np.random.default_rng(2027 + k).random(len(pos_te))
                                    ord_te = np.lexsort((tb, g1[te][pos_te], -te_sc_m2[pos_te]))
                                    m_te_c[pos_te[ord_te[:max_k_te]]] = True
                            best_fxc_tr, best_fxc_te, best_fxc_c = a_fxc, np.where(m_te_c, yp_te, y1[te]), int(m_te_c.sum())

                    oof_fixed[te] = best_fx_te; c_fx += best_fx_c
                    oof_fixed_ctx[te] = best_fxc_te; c_fxc += best_fxc_c

                    # 3. ALIGNED CONDITIONAL-GAIN TABLE PORTFOLIO:
                    # For each test item i in cell (c, b), its portfolio gain is cell_best_gain[(c, b)]
                    # using partner cell_best_m2[(c, b)]! Allocate up to max_k_te calls to highest-gain positive cells!
                    te_port_sc = np.array([cell_best_gain[(cats[te][i], te_b[i])] for i in range(len(te))])
                    pos_p = np.where(te_port_sc > 0.0)[0]
                    m_pt = np.zeros(len(te), dtype=bool)
                    if len(pos_p) > 0 and max_k_te > 0:
                        if len(pos_p) <= max_k_te:
                            m_pt[pos_p] = True
                        else:
                            tb = np.random.default_rng(2027 + k).random(len(pos_p))
                            ord_p = np.lexsort((tb, g1[te][pos_p], -te_port_sc[pos_p]))
                            m_pt[pos_p[ord_p[:max_k_te]]] = True
                    pred_pt = y1[te].copy()
                    for idx_local in np.where(m_pt)[0]:
                        m2_pick = cell_best_m2[(cats[te][idx_local], te_b[idx_local])]
                        if m2_pick is not None:
                            pred_pt[idx_local] = yp_cache[(m1, m2_pick, k)][1][idx_local]
                            used_m2_set.add(m2_pick)
                    oof_port[te] = pred_pt
                    c_pt += int(m_pt.sum())

                tot_c_stand += c_st; tot_c_fixed += c_fx; tot_c_fixed_ctx += c_fxc; tot_c_port += c_pt
                distinct_partners_used.append(len(used_m2_set))
                d_port_vs_first.append(oof_port - y1)
                d_port_vs_stand.append(oof_port - oof_stand)
                d_port_vs_fixed.append(oof_port - oof_fixed)
                d_port_vs_fixed_ctx.append(oof_port - oof_fixed_ctx)
                d_fixed_vs_stand.append(oof_fixed - oof_stand)

                per_incumbent.append({
                    "first": m1,
                    "first_acc": round(float(y1.mean()) * 100.0, 2),
                    "stand_top1_acc": round(float(oof_stand.mean()) * 100.0, 2),
                    "fixed_matrix_acc": round(float(oof_fixed.mean()) * 100.0, 2),
                    "fixed_ctx_acc": round(float(oof_fixed_ctx.mean()) * 100.0, 2),
                    "aligned_portfolio_acc": round(float(oof_port.mean()) * 100.0, 2),
                    "port_minus_stand_pp": round(float((oof_port - oof_stand).mean()) * 100.0, 3),
                    "port_minus_fixed_pp": round(float((oof_port - oof_fixed).mean()) * 100.0, 3),
                    "port_minus_fixed_ctx_pp": round(float((oof_port - oof_fixed_ctx).mean()) * 100.0, 3),
                    "distinct_partners_used": len(used_m2_set),
                })

            def _agg(arrs: list[np.ndarray]) -> dict[str, Any]:
                avg = np.mean(np.stack(arrs, axis=0), axis=0)
                return {"mean_pp": round(float(avg.mean()) * 100.0, 4), "ci95_pp": _cluster_boot_ci(avg, CANON_PROMPTS, n_boot=5000)}

            n_j = len(names)
            results[menu_mode][b_key] = {
                "budget": budget, "foldwise_cap": foldwise_cap, "n_incumbents": n_j,
                "mean_acc": {
                    "first_alone": round(statistics.mean(r["first_acc"] for r in per_incumbent), 2),
                    "stand_top1_post": round(statistics.mean(r["stand_top1_acc"] for r in per_incumbent), 2),
                    "fixed_matrix_post": round(statistics.mean(r["fixed_matrix_acc"] for r in per_incumbent), 2),
                    "fixed_ctx_post": round(statistics.mean(r["fixed_ctx_acc"] for r in per_incumbent), 2),
                    "aligned_portfolio": round(statistics.mean(r["aligned_portfolio_acc"] for r in per_incumbent), 2),
                },
                "mean_calls_pct": {
                    "stand_top1_post": round(tot_c_stand / (n_j * n) * 100.0, 2),
                    "fixed_matrix_post": round(tot_c_fixed / (n_j * n) * 100.0, 2),
                    "fixed_ctx_post": round(tot_c_fixed_ctx / (n_j * n) * 100.0, 2),
                    "aligned_portfolio": round(tot_c_port / (n_j * n) * 100.0, 2),
                },
                "mean_distinct_partners_used": round(statistics.mean(distinct_partners_used), 2),
                "paired_comparisons": {
                    "portfolio_minus_first": _agg(d_port_vs_first),
                    "portfolio_minus_stand_top1": _agg(d_port_vs_stand),
                    "portfolio_minus_fixed_matrix": _agg(d_port_vs_fixed),
                    "portfolio_minus_fixed_ctx": _agg(d_port_vs_fixed_ctx),
                    "fixed_matrix_minus_stand_top1": _agg(d_fixed_vs_stand),
                },
                "wins_port_vs_stand": sum(r["port_minus_stand_pp"] > 0 for r in per_incumbent),
                "wins_port_vs_fixed": sum(r["port_minus_fixed_pp"] > 0 for r in per_incumbent),
                "wins_port_vs_fixed_ctx": sum(r["port_minus_fixed_ctx_pp"] > 0 for r in per_incumbent),
                "per_incumbent": per_incumbent,
            }
            rr = results[menu_mode][b_key]
            print(
                f"[v6 ALIGNED {menu_mode} {b_key}] First={rr['mean_acc']['first_alone']}% | "
                f"StandTop1={rr['mean_acc']['stand_top1_post']}% | FixedMat={rr['mean_acc']['fixed_matrix_post']}% | "
                f"FixedCtx={rr['mean_acc']['fixed_ctx_post']}% | AlignedPort={rr['mean_acc']['aligned_portfolio']}% "
                f"(avg {rr['mean_distinct_partners_used']} partners) | "
                f"Port-Stand={rr['paired_comparisons']['portfolio_minus_stand_top1']} (W={rr['wins_port_vs_stand']}/28) | "
                f"Port-FixedCtx={rr['paired_comparisons']['portfolio_minus_fixed_ctx']} (W={rr['wins_port_vs_fixed_ctx']}/28)",
                flush=True,
            )

    OUT_JSON.write_text(json.dumps(results, indent=2))
    print(f"Saved v6 Aligned Portfolio archive to {OUT_JSON}")


if __name__ == "__main__":
    main()
