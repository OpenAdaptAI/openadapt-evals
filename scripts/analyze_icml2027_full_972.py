#!/usr/bin/env python3
"""Unified, Ironclad ICML 2027 Analysis across ALL 972 Unique Trajectories (2,916 Complete 3-Model Calls):
  - WorkArena-472 (118 tasks x 4 actors)
  - VisualWebArena-300
  - WebArena-200

Computes:
  1. Symmetric Tuned-vs-Tuned Pooled Out-of-Fold 5-Fold Task CV (across 50 CV seeds) for ALL 3 models
  2. Whole-Hull ROC Dominance Check (all volumes K in [1, n] -> global dominance vs exact crossing volume!)
  3. 20,000-Resample Task-Clustered Bootstrap 95% CIs for exact matched-volume D(y)
  4. Audit Label Complexity across 5 label-blind inspection policies (100 random tie-break seeds):
       Random, Disagreement-First, Uncertainty-First, Contrast-Weight Greedy, Alternating Two-Queue (Ours)
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import statistics
from typing import Any

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    extreme_contrasts,
    minimum_audit_proof,
    threshold_library,
)
from scripts.finalize_100pct_and_heldout_hull import _heldout_learned_hull_eval

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_unified_972_analysis_dec2026.json"
MODELS = ["claude-haiku-4-5-20251001", "claude-haiku-5-5", "claude-sonnet-5-5"]


def _upper_hull_tp_at_volume(scores: list[float], y: list[int]) -> list[tuple[int, int]]:
    """Exact upper concave hull vertices (vol, tp) of all monotone threshold policies."""
    uniq = sorted(set(scores), reverse=True)
    pts: list[tuple[int, int]] = [(0, 0)]
    for t in uniq:
        vol = sum(1 for s in scores if s >= t)
        tp = sum(yi for s, yi in zip(scores, y) if s >= t)
        pts.append((vol, tp))
    pts.sort(key=lambda x: (x[0], -x[1]))
    dedup: list[tuple[int, int]] = []
    for vol, tp in pts:
        if not dedup or dedup[-1][0] != vol:
            dedup.append((vol, tp))
    hull: list[tuple[int, int]] = []
    for p in dedup:
        while len(hull) >= 2:
            x1, y1 = hull[-2]
            x2, y2 = hull[-1]
            x3, y3 = p
            if (y2 - y1) * (x3 - x2) <= (y3 - y2) * (x2 - x1):
                hull.pop()
            else:
                break
        hull.append(p)
    return hull


def _eval_hull(hull: list[tuple[int, int]], k: int) -> float:
    for i in range(len(hull) - 1):
        x1, y1 = hull[i]
        x2, y2 = hull[i + 1]
        if x1 <= k <= x2:
            if x2 == x1:
                return float(y1)
            return y1 + (y2 - y1) * (k - x1) / (x2 - x1)
    return float(hull[-1][1])


def _whole_hull_comparison(s_a: list[float], s_b: list[float], y: list[int]) -> dict[str, Any]:
    """Compare complete upper concave ROC hulls of A and B across ALL volumes k=1..n-1."""
    ha = _upper_hull_tp_at_volume(s_a, y)
    hb = _upper_hull_tp_at_volume(s_b, y)
    n = len(y)
    max_a_over_b = (-1e9, 0)
    max_b_over_a = (-1e9, 0)
    for k in range(1, n):
        diff = _eval_hull(ha, k) - _eval_hull(hb, k)
        if diff > max_a_over_b[0]:
            max_a_over_b = (diff, k)
        if -diff > max_b_over_a[0]:
            max_b_over_a = (-diff, k)
    if max_a_over_b[0] > 1e-9 and max_b_over_a[0] <= 1e-9:
        regime = "global_dominance_A"
    elif max_b_over_a[0] > 1e-9 and max_a_over_b[0] <= 1e-9:
        regime = "global_dominance_B"
    elif max_a_over_b[0] > 1e-9 and max_b_over_a[0] > 1e-9:
        regime = "crossing_hulls"
    else:
        regime = "identical_hulls"
    return {
        "regime": regime,
        "max_A_minus_B_tp": round(max_a_over_b[0], 3),
        "at_vol_A_best": max_a_over_b[1],
        "max_B_minus_A_tp": round(max_b_over_a[0], 3),
        "at_vol_B_best": max_b_over_a[1],
    }


def _canonical_task_id(task_id: str) -> str:
    """Normalize AgentRewardBench task IDs (e.g. visualwebarena.resized.102 -> visualwebarena.102)."""
    return task_id.replace(".resized.", ".")


def _symmetric_tuned_cv(rows: list[dict[str, Any]], n_seeds: int = 50) -> dict[str, Any]:
    """Symmetric Tuned-vs-Tuned Pooled Out-of-Fold 5-Fold Task CV across 50 seeds for ALL 3 models."""
    y = [int(r["human_ok"]) for r in rows]
    tasks = [_canonical_task_id(r["task_id"]) for r in rows]
    by_task: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_task.setdefault(t, []).append(i)
    t_keys = sorted(by_task.keys())

    raw_f1 = {}
    tuned_oof_f1s: dict[str, list[float]] = {m: [] for m in MODELS}
    learned_thresholds: dict[str, list[float]] = {m: [] for m in MODELS}

    for m in MODELS:
        a = [1 if r["models"][m]["verdict"] == "successful" else 0 for r in rows]
        tp = sum(ai * yi for ai, yi in zip(a, y))
        raw_f1[m] = round(2.0 * tp / max(sum(a) + sum(y), 1) * 100.0, 2)

    for seed in range(n_seeds):
        shuf = list(t_keys)
        random.Random(seed).shuffle(shuf)
        folds = [shuf[k::5] for k in range(5)]
        for m in MODELS:
            scores = [float(r["models"][m]["p_success"]) for r in rows]
            oof_pred = [0] * len(rows)
            for k in range(5):
                te_idx = [i for t in folds[k] for i in by_task[t]]
                tr_idx = [i for j in range(5) if j != k for t in folds[j] for i in by_task[t]]
                # Pick best-F1 threshold on train tasks
                best_t, best_f1 = 0.5, -1.0
                sum_y_tr = sum(y[i] for i in tr_idx)
                for t_val in sorted(set(scores[i] for i in tr_idx)):
                    tp_t = sum(y[i] for i in tr_idx if scores[i] >= t_val)
                    k_t = sum(1 for i in tr_idx if scores[i] >= t_val)
                    f1_t = 2.0 * tp_t / max(k_t + sum_y_tr, 1)
                    if f1_t > best_f1:
                        best_f1, best_t = f1_t, t_val
                learned_thresholds[m].append(best_t)
                for i in te_idx:
                    oof_pred[i] = 1 if scores[i] >= best_t else 0
            tp_oof = sum(p * yi for p, yi in zip(oof_pred, y))
            tuned_oof_f1s[m].append(2.0 * tp_oof / max(sum(oof_pred) + sum(y), 1) * 100.0)

    out = {}
    for m in MODELS:
        vals = sorted(tuned_oof_f1s[m])
        out[m] = {
            "raw_f1_pct": raw_f1[m],
            "tuned_oof_f1_median_pct": round(statistics.median(vals), 2),
            "tuned_oof_f1_range_50seeds": [round(vals[0], 2), round(vals[-1], 2)],
            "median_learned_threshold": round(statistics.median(learned_thresholds[m]), 3),
        }
    # Pairwise tuned-vs-tuned gap (Sonnet 5.5 tuned - Haiku 4.5 tuned) across 50 seeds
    diffs = sorted(s - h for s, h in zip(tuned_oof_f1s["claude-sonnet-5-5"], tuned_oof_f1s["claude-haiku-4-5-20251001"]))
    out["tuned_S55_minus_H45_pp"] = {
        "median": round(statistics.median(diffs), 2),
        "range_50seeds": [round(diffs[0], 2), round(diffs[-1], 2)],
    }
    return out


def _fast_20k_task_bootstrap(a: list[int], y: list[int], s: list[float], tasks: list[str], n_boot: int = 20000) -> list[float]:
    """Fast 20,000-resample task-clustered bootstrap 95% CI for exact matched-volume D(y)."""
    by_task: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_task.setdefault(t, []).append(i)
    t_keys = sorted(by_task.keys())
    n_t = len(t_keys)
    # Pre-bucket each task's (vol_a, tp_a) and per-unique-score (vol_s, tp_s) counts!
    uniq_s = sorted(set(s), reverse=True)
    m_s = len(uniq_s)
    s_to_idx = {v: idx for idx, v in enumerate(uniq_s)}

    # For each task: (ka, tpa, list of (v_ge, tp_ge) for each unique score)
    task_stats = []
    for t in t_keys:
        idxs = by_task[t]
        ka = sum(a[i] for i in idxs)
        tpa = sum(a[i] * y[i] for i in idxs)
        cnt_v = [0] * m_s
        cnt_tp = [0] * m_s
        for i in idxs:
            si = s_to_idx[s[i]]
            cnt_v[si] += 1
            cnt_tp[si] += y[i]
        # Prefix sums (thresholds >= uniq_s[j])
        pv, ptp = [], []
        cv = ctp = 0
        for j in range(m_s):
            cv += cnt_v[j]
            ctp += cnt_tp[j]
            pv.append(cv)
            ptp.append(ctp)
        task_stats.append((ka, tpa, pv, ptp))

    rng = random.Random(123)
    vals = []
    for _ in range(n_boot):
        ka_tot = tpa_tot = 0
        pv_tot = [0] * m_s
        ptp_tot = [0] * m_s
        for _ in range(n_t):
            ka, tpa, pv, ptp = task_stats[rng.randrange(n_t)]
            ka_tot += ka
            tpa_tot += tpa
            for j in range(m_s):
                pv_tot[j] += pv[j]
                ptp_tot[j] += ptp[j]
        if ka_tot == 0 or ka_tot == pv_tot[-1]:
            continue
        # Upper concave hull over (0,0) + (pv_tot[j], ptp_tot[j])
        hull = [(0, 0)]
        for j in range(m_s):
            x3, y3 = pv_tot[j], ptp_tot[j]
            if x3 == hull[-1][0]:
                if y3 > hull[-1][1]:
                    hull[-1] = (x3, y3)
                continue
            while len(hull) >= 2:
                x1, y1 = hull[-2]
                x2, y2 = hull[-1]
                if (y2 - y1) * (x3 - x2) <= (y3 - y2) * (x2 - x1):
                    hull.pop()
                else:
                    break
            hull.append((x3, y3))
        vals.append(tpa_tot - _eval_hull(hull, ka_tot))

    vals.sort()
    return [round(vals[int(0.025 * len(vals))], 3), round(vals[int(0.975 * len(vals))], 3)]


def _audit_curves_5policies(a: list[int], y: list[int], s: list[float], n_seeds: int = 100) -> dict[str, Any]:
    """Compare 5 label-blind inspection orders including a stronger Contrast-Weight Greedy baseline!"""
    cons = extreme_contrasts(a, threshold_library(s))
    start = [sum(min(0, w) for w in dv) for _, _, dv in cons]
    n = len(a)
    # Precompute average normalized contrast weight per index (label-blind!)
    avg_w = [sum(abs(dv[i]) / den for _, den, dv in cons) for i in range(n)]

    def reveal_cost(order: list[int]) -> int:
        bounds = start[:]
        for cnt, i in enumerate(order, 1):
            if a[i] == y[i]:
                for j, (_, _, dv) in enumerate(cons):
                    bounds[j] += abs(dv[i])
                if min(bounds) > 0:
                    return cnt
        return n

    def two_queue(seq: list[int]) -> list[int]:
        left = sorted((i for i in seq if a[i]), key=s.__getitem__)
        right = sorted((i for i in seq if not a[i]), key=lambda i: -s[i])
        return [g[i] for i in range(max(len(left), len(right))) for g in (left, right) if i < len(g)]

    methods = {
        "random": lambda seq: seq,
        "disagreement_first": lambda seq: sorted(seq, key=lambda i: a[i] == (s[i] >= 0.5)),
        "uncertainty_first": lambda seq: sorted(seq, key=lambda i: abs(s[i] - 0.5)),
        "contrast_weight_greedy": lambda seq: sorted(seq, key=lambda i: -avg_w[i]),
        "two_queue_ours": two_queue,
    }
    res = {}
    for name, fn in methods.items():
        costs = []
        for seed in range(n_seeds):
            seq = list(range(n))
            random.Random(seed).shuffle(seq)
            costs.append(reveal_cost(fn(seq)))
        res[name] = {"median": statistics.median(costs), "min": min(costs), "max": max(costs)}
    return res


def analyze_one(name: str, path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text())
    rows = d["records"]
    y = [int(r["human_ok"]) for r in rows]
    tasks = [_canonical_task_id(r["task_id"]) for r in rows]
    n = len(rows)
    sum_y = sum(y)

    tuned = _symmetric_tuned_cv(rows, n_seeds=50)
    pairs = {}
    for up_m, ch_m in [
        ("claude-sonnet-5-5", "claude-haiku-5-5"),
        ("claude-sonnet-5-5", "claude-haiku-4-5-20251001"),
        ("claude-haiku-5-5", "claude-haiku-4-5-20251001"),
    ]:
        a_up = [1 if r["models"][up_m]["verdict"] == "successful" else 0 for r in rows]
        s_up = [float(r["models"][up_m]["p_success"]) for r in rows]
        a_ch = [1 if r["models"][ch_m]["verdict"] == "successful" else 0 for r in rows]
        s_ch = [float(r["models"][ch_m]["p_success"]) for r in rows]

        rep_f = certify_incremental_value(a_up, y, threshold_library(s_ch), tasks=tasks, max_flips=20)
        rep_r = certify_incremental_value(a_ch, y, threshold_library(s_up), tasks=tasks, max_flips=20)
        D = float(rep_f.margin)
        k_up = sum(a_up)
        ci20k = _fast_20k_task_bootstrap(a_up, y, s_ch, tasks, n_boot=20000)
        wh = _whole_hull_comparison(s_up, s_ch, y)
        ho = _heldout_learned_hull_eval(a_up, y, s_ch, tasks, n_splits=200)
        aud = _audit_curves_5policies(a_up, y, s_ch, n_seeds=100) if rep_f.margin > 0 else {}
        proof = minimum_audit_proof(a_up, y, s_ch, threshold_library(s_ch)) if rep_f.margin > 0 else {}
        raw_up = 2.0 * sum(ai * yi for ai, yi in zip(a_up, y)) / max(sum(a_up) + sum_y, 1) * 100.0
        raw_ch = 2.0 * sum(ai * yi for ai, yi in zip(a_ch, y)) / max(sum(a_ch) + sum_y, 1) * 100.0
        pairs[f"{up_m}__vs__{ch_m}"] = {
            "raw_f1_pp": round(raw_up - raw_ch, 2),
            "fwd_D": str(rep_f.margin),
            "fwd_D_float": round(D, 3),
            "rev_D": str(rep_r.margin),
            "rev_D_float": round(float(rep_r.margin), 3),
            "matched_f1_pp": round(2.0 * D / max(k_up + sum_y, 1) * 100.0, 2),
            "ci_20k_task_boot": ci20k,
            "row_rad": rep_f.row_reversal_radius,
            "task_rad": rep_f.task_reversal_radius,
            "whole_hull": wh,
            "heldout_learned_hull": ho,
            "min_audit": proof,
            "audit_5policies": aud,
        }
    return {
        "n": n, "n_pos": sum_y, "n_tasks": len(set(tasks)),
        "models": d["summary"]["models"],
        "symmetric_tuned_cv_50seeds": tuned,
        "pairs": pairs,
    }


def main() -> None:
    out = {}
    for name, fn in [
        ("WorkArena-472", "icml2027_workarena_472_factorial_dec2026.json"),
        ("VisualWebArena-300", "icml2027_visualwebarena_300_factorial_dec2026.json"),
        ("WebArena-200", "icml2027_webarena_200_factorial_dec2026.json"),
    ]:
        p = RES_DIR / fn
        if p.exists():
            print(f"Analyzing {name}...", flush=True)
            out[name] = analyze_one(name, p)
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print("\n=== UNIFIED 972-TRAJECTORY SUMMARY ===")
    for b, v in out.items():
        print(f"\n[{b}] n={v['n']} tasks={v['n_tasks']}")
        print("  Tuned-vs-Tuned 50-seed OOF F1:", json.dumps(v["symmetric_tuned_cv_50seeds"]))
        for pk, pv in v["pairs"].items():
            print(f"  {pk}: D={pv['fwd_D']}({pv['fwd_D_float']:+.2f}) rev={pv['rev_D']} | CI20k={pv['ci_20k_task_boot']} | hull={pv['whole_hull']['regime']} | rad={pv['row_rad']}/{pv['task_rad']}")
            if pv["audit_5policies"]:
                a5 = pv["audit_5policies"]
                print(f"    AUDIT: rand={a5['random']['median']} dis={a5['disagreement_first']['median']} unc={a5['uncertainty_first']['median']} greedy={a5['contrast_weight_greedy']['median']} two_q={a5['two_queue_ours']['median']}")


if __name__ == "__main__":
    main()
