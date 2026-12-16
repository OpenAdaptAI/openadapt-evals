#!/usr/bin/env python3
"""ICML 2027 v7 Release-Only Prospective Evaluation via `solve_aligned_table_policy`.

Directly tests whether the published Leaderboard 2.0 cell-by-partner release ALONE
(no raw test features, no continuous within-cell tie-breaking, frozen training-only fit)
delivers real decision value under matched realized spend budgets on TWO public domains:

1. SWE-bench Verified (500 issues, 5-fold CV, mini-SWE-agent 2.0.0):
   - Observable cells: 5 first-run API-call quintiles (boundaries fit strictly on train).
   - Compare Mean-Cost Forecast Planning (assumes constant partner cost c_bar_j) vs.
     Leaderboard 2.0 Conditional-Cost Table Planning (`solve_aligned_table_policy` with
     cell-specific c_{hj} and D_{hj} fit on train) at target budgets B in {$20, $35, $50, $70}.
   - Measure: realized spend overshoot (%), budget adherence, and held-out resolve rate.

2. DecideBench v2 (450 items / 225 contrastive pairs, 5-fold pair-cluster CV, 35 incumbents):
   - Observable cells: binary incumbent confidence state (0/1).
   - Action: delegate to partner j (or stop), evaluated on actual task accuracy (not minimax plug-in!).
   - Compare strictly release-only `solve_aligned_table_policy` (multi-partner conditional-cost
     aligned table) vs. (a) Incumbent alone, (b) Best single fixed partner at the SAME target
     latency budget B in {100, 200, 500, 900} ms, and (c) Mean-cost-planned policy (which
     uses global mean latency instead of conditional cell latency), with 2,000-draw 225-pair-cluster
     bootstrap 95% CIs!

Outputs: docs/eval_results/icml2027_second_opinion_v7_release_only_cv_dec2026.json
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

from openadapt_evals.prism.second_opinion import solve_aligned_table_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v7_release_only_cv_dec2026.json"
)
SWE_DATA_PATH = Path("/Users/abrichr/oa/scratch/second_opinion_v51_pilot/swe_data.json")
TABLES_PY_PATH = Path("/Users/abrichr/oa/scratch/second_opinion_empirical_20261215/tables.py")


def _run_swebench_release_only_cv(n_folds: int = 5, seed: int = 2027, n_boot: int = 5000) -> dict[str, Any]:
    raw = json.loads(SWE_DATA_PATH.read_text())
    rows = raw["rows"]  # 500 x 3 x [resolved, api_calls, cost]
    names = ["DeepSeek V3.2", "GPT-5.2", "GPT-5 mini"]
    n = len(rows)
    arr = np.array(rows, dtype=float).transpose(1, 0, 2)  # (3, 500, 3)

    # Deterministic 5-fold CV split over the 500 issues
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n)
    fold_ids = np.empty(n, dtype=int)
    for k in range(n_folds):
        fold_ids[perm[k::n_folds]] = k

    # Focus on the realistic incumbent GPT-5 mini (index 2) escalating to {DeepSeek V3.2 (0), GPT-5.2 (1)}
    inc_idx = 2
    partners = [0, 1]
    # Per-issue budgets (USD per issue) corresponding to $20, $35, $50, $70 total across 500 issues
    total_budgets = [20.0, 35.0, 50.0, 70.0]
    n_cells = 5

    inc_res = arr[inc_idx, :, 0]
    inc_calls = arr[inc_idx, :, 1]
    p_res = np.stack([arr[j, :, 0] for j in partners], axis=1)  # (500, 2)
    p_cost = np.stack([arr[j, :, 2] for j in partners], axis=1)  # (500, 2)

    budget_results = []
    for tot_B in total_budgets:
        B_per_issue = tot_B / n
        # Out-of-fold expected (exact cell-randomized) accuracy & realized spend per issue
        # Policy A: Mean-Cost Forecast LP (uses global train mean cost c_bar_j instead of c_{hj})
        # Policy B: Leaderboard 2.0 Conditional-Cost LP (uses train cell-specific c_{hj} and D_{hj})
        # Policy C: Single Best Partner (GPT-5.2 only, conditional-cost LP)
        # Policy D: Uniform Random Replacement at target spend B (using GPT-5.2 global mean cost)
        acc_mean_plan = np.empty(n, dtype=float)
        cost_mean_plan = np.empty(n, dtype=float)
        acc_cond_plan = np.empty(n, dtype=float)
        cost_cond_plan = np.empty(n, dtype=float)
        acc_single_cond = np.empty(n, dtype=float)
        cost_single_cond = np.empty(n, dtype=float)
        acc_unif = np.empty(n, dtype=float)
        cost_unif = np.empty(n, dtype=float)

        for f in range(n_folds):
            tr = fold_ids != f
            te = fold_ids == f
            # Fit 5 quintile boundaries strictly on train
            edges = np.quantile(inc_calls[tr], np.linspace(0.0, 1.0, n_cells + 1))
            edges[0], edges[-1] = -np.inf, np.inf
            c_tr = np.clip(np.searchsorted(edges[1:-1], inc_calls[tr], side="right"), 0, n_cells - 1)
            c_te = np.clip(np.searchsorted(edges[1:-1], inc_calls[te], side="right"), 0, n_cells - 1)

            w_h = np.array([np.mean(c_tr == h) for h in range(n_cells)], dtype=float)
            D_hj = np.zeros((n_cells, len(partners)), dtype=float)
            C_cond = np.zeros((n_cells, len(partners)), dtype=float)
            C_mean = np.zeros((n_cells, len(partners)), dtype=float)
            global_c = p_cost[tr].mean(axis=0)  # (2,)
            global_d = (p_res[tr] - inc_res[tr, None]).mean(axis=0)

            for h in range(n_cells):
                m_h = c_tr == h
                if m_h.sum() > 0:
                    D_hj[h] = (p_res[tr][m_h] - inc_res[tr][m_h, None]).mean(axis=0)
                    C_cond[h] = p_cost[tr][m_h].mean(axis=0)
                else:
                    D_hj[h] = global_d
                    C_cond[h] = global_c
                C_mean[h] = global_c

            # Solve release-only LPs
            _, _, q_mean = solve_aligned_table_policy(w_h, D_hj, budget=B_per_issue, c_hj=C_mean)
            _, _, q_cond = solve_aligned_table_policy(w_h, D_hj, budget=B_per_issue, c_hj=C_cond)
            # Single-partner conditional-cost LP (pick best single partner on train)
            best_j, best_v, q_single = 0, -1e9, None
            for j_idx in range(len(partners)):
                v_j, _, q_j = solve_aligned_table_policy(
                    w_h, D_hj, budget=B_per_issue, c_hj=C_cond, submenu=[j_idx]
                )
                if v_j > best_v:
                    best_v, best_j, q_single = v_j, j_idx, q_j

            # Uniform random replacement with best train partner by gain/cost
            best_unif_j = int(np.argmax(global_d / global_c))
            p_unif = min(1.0, B_per_issue / float(global_c[best_unif_j]))

            # Evaluate exact expected outcomes on untouched test fold
            for idx_te in np.where(te)[0]:
                h = int(c_te[np.where(te)[0] == idx_te][0])
                # helper
                def _eval_q(q_row: np.ndarray) -> tuple[float, float]:
                    q_stop = max(0.0, 1.0 - float(q_row.sum()))
                    exp_acc = q_stop * inc_res[idx_te] + float(np.dot(q_row, p_res[idx_te]))
                    exp_cost = float(np.dot(q_row, p_cost[idx_te]))
                    return exp_acc, exp_cost

                acc_mean_plan[idx_te], cost_mean_plan[idx_te] = _eval_q(q_mean[h])
                acc_cond_plan[idx_te], cost_cond_plan[idx_te] = _eval_q(q_cond[h])
                acc_single_cond[idx_te], cost_single_cond[idx_te] = _eval_q(q_single[h])
                acc_unif[idx_te] = (1.0 - p_unif) * inc_res[idx_te] + p_unif * p_res[idx_te, best_unif_j]
                cost_unif[idx_te] = p_unif * p_cost[idx_te, best_unif_j]

        # Paired bootstrap over 500 issues
        boot_idx = rng.integers(0, n, size=(n_boot, n))
        def _summ(acc_v: np.ndarray, cost_v: np.ndarray) -> dict[str, Any]:
            tot_c = float(cost_v.sum())
            overshoot = 100.0 * (tot_c / tot_B - 1.0)
            b_over = 100.0 * (cost_v[boot_idx].sum(axis=1) / tot_B - 1.0)
            lo_o, hi_o = np.percentile(b_over, [2.5, 97.5])
            return {
                "acc_pct": round(float(acc_v.mean() * 100.0), 3),
                "gain_over_inc_pp": round(float((acc_v.mean() - inc_res.mean()) * 100.0), 3),
                "realized_spend_usd": round(tot_c, 2),
                "budget_overshoot_pct": round(overshoot, 2),
                "budget_overshoot_ci95": [round(float(lo_o), 2), round(float(hi_o), 2)],
            }

        # Overshoot reduction: mean_plan_overshoot - cond_plan_overshoot
        b_red = 100.0 * (cost_mean_plan[boot_idx].sum(axis=1) - cost_cond_plan[boot_idx].sum(axis=1)) / tot_B
        lo_r, hi_r = np.percentile(b_red, [2.5, 97.5])
        # Acc diff at budget: cond_plan - unif
        b_acc_diff = (acc_cond_plan[boot_idx].mean(axis=1) - acc_unif[boot_idx].mean(axis=1)) * 100.0
        lo_a, hi_a = np.percentile(b_acc_diff, [2.5, 97.5])

        budget_results.append(
            {
                "target_budget_usd": tot_B,
                "mean_cost_plan": _summ(acc_mean_plan, cost_mean_plan),
                "cond_cost_table_plan": _summ(acc_cond_plan, cost_cond_plan),
                "single_partner_cond_plan": _summ(acc_single_cond, cost_single_cond),
                "uniform_plan": _summ(acc_unif, cost_unif),
                "overshoot_reduction_pp": round(
                    100.0 * float(cost_mean_plan.sum() - cost_cond_plan.sum()) / tot_B, 2
                ),
                "overshoot_reduction_ci95": [round(float(lo_r), 2), round(float(hi_r), 2)],
                "cond_minus_unif_acc_pp": round(float((acc_cond_plan.mean() - acc_unif.mean()) * 100.0), 3),
                "cond_minus_unif_acc_ci95": [round(float(lo_a), 3), round(float(hi_a), 3)],
            }
        )

    return {
        "incumbent": names[inc_idx],
        "incumbent_acc_pct": round(float(inc_res.mean() * 100.0), 3),
        "partners": [names[j] for j in partners],
        "n_folds": n_folds,
        "n_cells": n_cells,
        "budgets": budget_results,
    }


def _run_decidebench_release_only_cv(
    n_folds: int = 5, seed: int = 2027, n_boot: int = 2000, omit_opus: bool = False
) -> dict[str, Any]:
    raw = json.loads(
        subprocess.check_output(
            [sys.executable, "-S", "-B", str(TABLES_PY_PATH), "decide"],
            text=True,
        )
    )
    gold: str = raw["gold"]
    pair_ids = raw["pair"]
    n = len(gold)
    models = {
        k: v
        for k, v in raw.items()
        if k not in ("gold", "pair", "cat") and ((not omit_opus) or ("opus" not in k))
    }
    all_ids = sorted(models)
    valid_incs = [k for k in all_ids if "x" not in models[k][1]]

    # 5-fold CV over the 225 contrastive pairs (cluster-disjoint!)
    uniq_pairs = sorted(set(pair_ids))
    n_pairs = len(uniq_pairs)
    rng = np.random.default_rng(seed)
    pair_perm = rng.permutation(n_pairs)
    pair_to_fold = {uniq_pairs[pair_perm[i]]: i % n_folds for i in range(n_pairs)}
    row_folds = np.array([pair_to_fold[p] for p in pair_ids], dtype=int)
    pair_to_rows = {pid: [i for i, p in enumerate(pair_ids) if p == pid] for pid in uniq_pairs}

    # Precompute accuracy & latency matrices: (M, 450)
    M = len(all_ids)
    acc_mat = np.array(
        [[1.0 if models[k][0][i] == gold[i] else 0.0 for i in range(n)] for k in all_ids],
        dtype=float,
    )
    lat_mat = np.array([models[k][2] for k in all_ids], dtype=float)
    id_to_idx = {k: i for i, k in enumerate(all_ids)}

    budgets_ms = [100.0, 200.0, 500.0, 900.0]
    budget_summaries = []

    # Pre-draw 2,000 pair-cluster bootstrap index arrays
    boot_rows = []
    for _ in range(n_boot):
        sp = rng.integers(0, n_pairs, size=n_pairs)
        boot_rows.append(np.array([r for pi in sp for r in pair_to_rows[uniq_pairs[pi]]], dtype=int))
    boot_rows_arr = np.stack(boot_rows, axis=0)  # (2000, 450)

    for B in budgets_ms:
        # Store per-incumbent per-item held-out expected task accuracy & realized latency
        n_inc = len(valid_incs)
        inc_only_acc = np.zeros((n_inc, n), dtype=float)
        # 1. Multi-partner Aligned Table LP (conditional cell latency)
        al_acc = np.zeros((n_inc, n), dtype=float)
        al_lat = np.zeros((n_inc, n), dtype=float)
        # 2. Best Single Partner LP (conditional cell latency, same budget B!)
        sp_acc = np.zeros((n_inc, n), dtype=float)
        sp_lat = np.zeros((n_inc, n), dtype=float)
        # 3. Standalone Top-1 Partner LP (pick highest train accuracy partner, conditional latency, same budget B!)
        st_acc = np.zeros((n_inc, n), dtype=float)
        st_lat = np.zeros((n_inc, n), dtype=float)
        # 4. Mean-Latency Aligned Table LP (uses global mean latency instead of conditional latency)
        ml_acc = np.zeros((n_inc, n), dtype=float)
        ml_lat = np.zeros((n_inc, n), dtype=float)
        # 5. Context-Blind Multi-Partner Mixture LP (1 cell: no confidence state X!)
        cb_acc = np.zeros((n_inc, n), dtype=float)
        cb_lat = np.zeros((n_inc, n), dtype=float)

        for idx_inc, inc_name in enumerate(valid_incs):
            i_m = id_to_idx[inc_name]
            x_bits = np.array([int(ch) for ch in models[inc_name][1]], dtype=int)
            p_idxs = [j for j in range(M) if j != i_m]
            inc_only_acc[idx_inc] = acc_mat[i_m]

            for f in range(n_folds):
                tr = row_folds != f
                te = row_folds == f
                x_tr = x_bits[tr]
                w_h = np.array([np.mean(x_tr == 0), np.mean(x_tr == 1)], dtype=float)
                D_hj = np.zeros((2, len(p_idxs)), dtype=float)
                C_cond = np.zeros((2, len(p_idxs)), dtype=float)
                C_mean = np.zeros((2, len(p_idxs)), dtype=float)
                glob_acc = acc_mat[p_idxs][:, tr].mean(axis=1)
                glob_lat = lat_mat[p_idxs][:, tr].mean(axis=1)

                for h in (0, 1):
                    mh = x_tr == h
                    if mh.sum() > 0:
                        D_hj[h] = (acc_mat[p_idxs][:, tr][:, mh] - acc_mat[i_m, tr][None, mh]).mean(axis=1)
                        C_cond[h] = lat_mat[p_idxs][:, tr][:, mh].mean(axis=1)
                    else:
                        D_hj[h] = glob_acc - acc_mat[i_m, tr].mean()
                        C_cond[h] = glob_lat
                    C_mean[h] = glob_lat

                # 1. Multi-partner Aligned Table LP
                _, _, q_al = solve_aligned_table_policy(w_h, D_hj, budget=B, c_hj=C_cond)
                # 2. Best Single Partner LP (train-selected)
                best_v, q_sp = -1e9, np.zeros((2, len(p_idxs)), dtype=float)
                for j_loc in range(len(p_idxs)):
                    v_j, _, q_j = solve_aligned_table_policy(w_h, D_hj, budget=B, c_hj=C_cond, submenu=[j_loc])
                    if v_j > best_v:
                        best_v, q_sp = v_j, q_j
                # 3. Standalone Top-1 Partner LP
                top1_loc = int(np.argmax(glob_acc))
                _, _, q_st = solve_aligned_table_policy(w_h, D_hj, budget=B, c_hj=C_cond, submenu=[top1_loc])
                # 4. Mean-Latency Aligned Table LP
                _, _, q_ml = solve_aligned_table_policy(w_h, D_hj, budget=B, c_hj=C_mean)
                # 5. Context-Blind Multi-Partner Mixture LP (1 cell: global gains & global latencies)
                D_1 = (glob_acc - acc_mat[i_m, tr].mean())[None, :]
                C_1 = glob_lat[None, :]
                _, _, q_cb1 = solve_aligned_table_policy([1.0], D_1, budget=B, c_hj=C_1)
                q_cb = np.vstack([q_cb1[0], q_cb1[0]])

                te_idx = np.where(te)[0]
                for r_i in te_idx:
                    h = int(x_bits[r_i])
                    a_inc = acc_mat[i_m, r_i]
                    a_p = acc_mat[p_idxs, r_i]
                    l_p = lat_mat[p_idxs, r_i]

                    def _score(q_row: np.ndarray) -> tuple[float, float]:
                        q_s = max(0.0, 1.0 - float(q_row.sum()))
                        return q_s * a_inc + float(np.dot(q_row, a_p)), float(np.dot(q_row, l_p))

                    al_acc[idx_inc, r_i], al_lat[idx_inc, r_i] = _score(q_al[h])
                    sp_acc[idx_inc, r_i], sp_lat[idx_inc, r_i] = _score(q_sp[h])
                    st_acc[idx_inc, r_i], st_lat[idx_inc, r_i] = _score(q_st[h])
                    ml_acc[idx_inc, r_i], ml_lat[idx_inc, r_i] = _score(q_ml[h])
                    cb_acc[idx_inc, r_i], cb_lat[idx_inc, r_i] = _score(q_cb[h])

        # Average across all valid incumbents per item -> shape (450,)
        m_inc = inc_only_acc.mean(axis=0)
        m_al, l_al = al_acc.mean(axis=0), al_lat.mean(axis=0)
        m_sp, l_sp = sp_acc.mean(axis=0), sp_lat.mean(axis=0)
        m_st, l_st = st_acc.mean(axis=0), st_lat.mean(axis=0)
        m_ml, l_ml = ml_acc.mean(axis=0), ml_lat.mean(axis=0)
        m_cb, l_cb = cb_acc.mean(axis=0), cb_lat.mean(axis=0)

        def _boot_diff(a: np.ndarray, b: np.ndarray) -> dict[str, Any]:
            diff_vec = (a - b) * 100.0
            b_vals = diff_vec[boot_rows_arr].mean(axis=1)
            lo, hi = np.percentile(b_vals, [2.5, 97.5])
            return {
                "mean_pp": round(float(diff_vec.mean()), 3),
                "ci95_pp": [round(float(lo), 3), round(float(hi), 3)],
                "n_boot_positive": int(np.sum(b_vals > 0.0)),
            }

        wins_vs_sp = int(np.sum(al_acc.mean(axis=1) > sp_acc.mean(axis=1) + 1e-9))
        wins_vs_st = int(np.sum(al_acc.mean(axis=1) > st_acc.mean(axis=1) + 1e-9))

        budget_summaries.append(
            {
                "budget_ms": B,
                "incumbent_acc_pct": round(float(m_inc.mean() * 100.0), 3),
                "standalone_top1_acc_pct": round(float(m_st.mean() * 100.0), 3),
                "standalone_top1_lat_ms": round(float(l_st.mean()), 2),
                "best_single_partner_acc_pct": round(float(m_sp.mean() * 100.0), 3),
                "best_single_partner_lat_ms": round(float(l_sp.mean()), 2),
                "aligned_table_acc_pct": round(float(m_al.mean() * 100.0), 3),
                "aligned_table_lat_ms": round(float(l_al.mean()), 2),
                "mean_lat_plan_acc_pct": round(float(m_ml.mean() * 100.0), 3),
                "mean_lat_plan_lat_ms": round(float(l_ml.mean()), 2),
                "context_blind_mix_acc_pct": round(float(m_cb.mean() * 100.0), 3),
                "context_blind_mix_lat_ms": round(float(l_cb.mean()), 2),
                "aligned_minus_standalone_top1": _boot_diff(m_al, m_st),
                "aligned_minus_best_single_partner": _boot_diff(m_al, m_sp),
                "aligned_minus_context_blind_mix": _boot_diff(m_al, m_cb),
                "wins_vs_standalone_top1": wins_vs_st,
                "wins_vs_best_single_partner": wins_vs_sp,
                "n_incumbents": n_inc,
            }
        )

    return {
        "n_items": n,
        "n_pairs": n_pairs,
        "n_incumbents": len(valid_incs),
        "n_folds": n_folds,
        "budgets": budget_summaries,
    }


def main() -> None:
    payload = {
        "meta": {
            "script": Path(__file__).name,
            "description": "ICML 2027 v7 strictly release-only 5-fold CV evaluation via solve_aligned_table_policy on SWE-bench Verified and DecideBench v2 (with & without Opus)",
        },
        "swebench_release_only_cv": _run_swebench_release_only_cv(),
        "decidebench_release_only_cv": _run_decidebench_release_only_cv(omit_opus=False),
        "decidebench_release_only_cv_no_opus": _run_decidebench_release_only_cv(omit_opus=True),
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {OUT_PATH}\n")
    print("=== SWE-bench Verified Release-Only 5-Fold CV (GPT-5 mini) ===")
    for r in payload["swebench_release_only_cv"]["budgets"]:
        mc = r["mean_cost_plan"]
        cc = r["cond_cost_table_plan"]
        un = r["uniform_plan"]
        print(
            f"  B=${r['target_budget_usd']:.0f}: Mean-Cost Plan=${mc['realized_spend_usd']:.2f} ({mc['budget_overshoot_pct']:+.1f}%) acc={mc['acc_pct']:.2f}% | "
            f"Cond-Cost Table=${cc['realized_spend_usd']:.2f} ({cc['budget_overshoot_pct']:+.1f}%) acc={cc['acc_pct']:.2f}% | "
            f"Uniform=${un['realized_spend_usd']:.2f} acc={un['acc_pct']:.2f}% | overshoot_red={r['overshoot_reduction_pp']:+.1f}% {r['overshoot_reduction_ci95']}"
        )
    for label, key in [
        ("DecideBench v2 Release-Only 5-Fold Pair-Cluster CV (with Opus)", "decidebench_release_only_cv"),
        ("DecideBench v2 Release-Only 5-Fold Pair-Cluster CV (WITHOUT Opus)", "decidebench_release_only_cv_no_opus"),
    ]:
        print(f"\n=== {label} ===")
        for r in payload[key]["budgets"]:
            d_st = r["aligned_minus_standalone_top1"]
            d_sp = r["aligned_minus_best_single_partner"]
            d_cb = r["aligned_minus_context_blind_mix"]
            print(
                f"  B={r['budget_ms']:.0f}ms: Top1={r['standalone_top1_acc_pct']:.2f}% | "
                f"BestSingle={r['best_single_partner_acc_pct']:.2f}% | "
                f"CtxBlindMix={r['context_blind_mix_acc_pct']:.2f}% ({r['context_blind_mix_lat_ms']:.1f}ms) | "
                f"Aligned={r['aligned_table_acc_pct']:.2f}% ({r['aligned_table_lat_ms']:.1f}ms) | "
                f"Al-BestSingle={d_sp['mean_pp']:+.3f}pp {d_sp['ci95_pp']} | "
                f"Al-CtxBlind={d_cb['mean_pp']:+.3f}pp {d_cb['ci95_pp']}"
            )


if __name__ == "__main__":
    main()
