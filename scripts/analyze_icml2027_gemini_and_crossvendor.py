#!/usr/bin/env python3
"""Unified Cross-Vendor ICML 2027 Analysis:
- 3 Google Gemini tiers (gemini-2.5-flash, gemini-3.8-flash, gemini-3.1-pro-preview) across ALL 972 CUA trajectories
- Cross-vendor pairs (Gemini-3.1-Pro vs Claude-Haiku-4.5, Claude-Sonnet-5.5 vs Gemini-2.5-Flash)
Computes:
  1. Symmetric 50-seed pooled OOF 5-fold canonical-task CV F1
  2. Exact matched-volume D(y), whole-hull crossing check, 20k task-clustered bootstrap 95% CI, reversal radii
  3. Anytime-valid Composite-Hull Betting E-Process (task-clustered, alpha=0.05)
  4. Held-out Cost-Sensitive Interval Routing DP (5-fold canonical-task CV)
  5. 5-policy human audit curves on all positive-margin pairs
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import statistics
from typing import Any

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    minimum_audit_proof,
    threshold_library,
)
from openadapt_evals.prism.verifier_eprocess_and_routing import (
    evaluate_interval_router,
    fit_interval_router,
    split_sample_composite_hull_eprocess,
)
from scripts.analyze_icml2027_full_972 import (
    _audit_curves_5policies,
    _fast_20k_task_bootstrap,
    _whole_hull_comparison,
)

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
GEM_JSON = RES_DIR / "icml2027_gemini_972_factorial_dec2026.json"
OUT_JSON = RES_DIR / "icml2027_gemini_crossvendor_972_analysis_dec2026.json"
GEM_MODELS = ["gemini-2.5-flash", "gemini-3.8-flash", "gemini-3.1-pro-preview"]


def _symmetric_cv_for_models(rows: list[dict[str, Any]], models: list[str], n_seeds: int = 50) -> dict[str, Any]:
    y = [int(r["human_ok"]) for r in rows]
    tasks = [r["task_id"].replace(".resized.", ".") for r in rows]
    by_t: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_t.setdefault(t, []).append(i)
    t_keys = sorted(by_t.keys())

    raw_f1 = {}
    tuned_oof: dict[str, list[float]] = {m: [] for m in models}
    learned_t: dict[str, list[float]] = {m: [] for m in models}
    for m in models:
        a = [1 if r["models"][m]["verdict"] == "successful" else 0 for r in rows]
        tp = sum(ai * yi for ai, yi in zip(a, y))
        raw_f1[m] = round(2.0 * tp / max(sum(a) + sum(y), 1) * 100.0, 2)

    for seed in range(n_seeds):
        shuf = list(t_keys)
        random.Random(seed).shuffle(shuf)
        folds = [shuf[k::5] for k in range(5)]
        for m in models:
            scores = [float(r["models"][m]["p_success"]) for r in rows]
            oof = [0] * len(rows)
            for k in range(5):
                te = [i for t in folds[k] for i in by_t[t]]
                tr = [i for j in range(5) if j != k for t in folds[j] for i in by_t[t]]
                sum_y_tr = sum(y[i] for i in tr)
                best_t, best_f1 = 0.5, -1.0
                for tv in sorted(set(scores[i] for i in tr)):
                    tp_t = sum(y[i] for i in tr if scores[i] >= tv)
                    k_t = sum(1 for i in tr if scores[i] >= tv)
                    f1_t = 2.0 * tp_t / max(k_t + sum_y_tr, 1)
                    if f1_t > best_f1:
                        best_f1, best_t = f1_t, tv
                learned_t[m].append(best_t)
                for i in te:
                    oof[i] = 1 if scores[i] >= best_t else 0
            tp_oof = sum(p * yi for p, yi in zip(oof, y))
            tuned_oof[m].append(2.0 * tp_oof / max(sum(oof) + sum(y), 1) * 100.0)

    out = {}
    for m in models:
        vals = sorted(tuned_oof[m])
        out[m] = {
            "raw_f1_pct": raw_f1[m],
            "tuned_oof_f1_median_pct": round(statistics.median(vals), 2),
            "tuned_oof_f1_range_50seeds": [round(vals[0], 2), round(vals[-1], 2)],
            "median_learned_threshold": round(statistics.median(learned_t[m]), 3),
        }
    return out


def main() -> None:
    gem_data = json.loads(GEM_JSON.read_text())
    claude_files = {
        "workarena": "icml2027_workarena_472_factorial_dec2026.json",
        "visualwebarena": "icml2027_visualwebarena_300_factorial_dec2026.json",
        "webarena": "icml2027_webarena_200_factorial_dec2026.json",
    }

    out: dict[str, Any] = {}
    for bench in ("workarena", "visualwebarena"):
        g_rows = {r["key"]: r for r in gem_data["benchmarks"][bench]["records"] if all(r["models"][m].get("parse_ok") for m in GEM_MODELS)}
        c_rows = json.loads((RES_DIR / claude_files[bench]).read_text())["records"]
        merged = []
        for cr in c_rows:
            if cr["key"] not in g_rows:
                continue
            gr = g_rows[cr["key"]]
            mods = dict(cr["models"])
            mods.update(gr["models"])
            merged.append({
                "key": cr["key"],
                "task_id": cr["task_id"].replace(".resized.", "."),
                "human_ok": int(cr["human_ok"]),
                "models": mods,
            })

        y = [r["human_ok"] for r in merged]
        tasks = [r["task_id"] for r in merged]
        n = len(merged)
        sum_y = sum(y)
        uniq_t = sorted(set(tasks))
        random.Random(2027).shuffle(uniq_t)
        t_rank = {t: idx for idx, t in enumerate(uniq_t)}
        ep_order = sorted(range(n), key=lambda i: t_rank[tasks[i]])
        folds = [uniq_t[k::5] for k in range(5)]

        parse_errs = {m: sum(1 for r in merged if not r["models"][m].get("parse_ok")) for m in GEM_MODELS}
        usd_tot = {m: round(sum(r["models"][m].get("usd", 0.0) for r in merged), 4) for m in GEM_MODELS}
        cv = _symmetric_cv_for_models(merged, GEM_MODELS, n_seeds=50)

        pair_specs = [
            ("gemini-3.1-pro-preview", "gemini-2.5-flash"),
            ("gemini-3.1-pro-preview", "gemini-3.8-flash"),
            ("gemini-3.8-flash", "gemini-2.5-flash"),
            # Cross-vendor!
            ("gemini-3.1-pro-preview", "claude-haiku-4-5-20251001"),
            ("claude-sonnet-5-5", "gemini-2.5-flash"),
        ]
        pairs_out = {}
        for up_m, ch_m in pair_specs:
            a_up = [1 if r["models"][up_m]["verdict"] == "successful" else 0 for r in merged]
            z = [float(r["models"][up_m]["p_success"]) for r in merged]
            a_ch = [1 if r["models"][ch_m]["verdict"] == "successful" else 0 for r in merged]
            s = [float(r["models"][ch_m]["p_success"]) for r in merged]

            raw_up = 2.0 * sum(ai * yi for ai, yi in zip(a_up, y)) / max(sum(a_up) + sum_y, 1) * 100.0
            raw_ch = 2.0 * sum(ai * yi for ai, yi in zip(a_ch, y)) / max(sum(a_ch) + sum_y, 1) * 100.0
            rep_f = certify_incremental_value(a_up, y, threshold_library(s), tasks=tasks, max_flips=20)
            rep_r = certify_incremental_value(a_ch, y, threshold_library(z), tasks=tasks, max_flips=20)
            D = float(rep_f.margin)
            ci20k = _fast_20k_task_bootstrap(a_up, y, s, tasks, n_boot=20000)
            wh = _whole_hull_comparison(z, s, y)
            cal_t = set(uniq_t[: len(uniq_t) // 4])
            c_idx = [i for i, t in enumerate(tasks) if t in cal_t]
            t_idx = [i for i in ep_order if tasks[i] not in cal_t]
            ep = split_sample_composite_hull_eprocess(
                [a_up[i] for i in c_idx], [s[i] for i in c_idx],
                [a_up[i] for i in t_idx], [y[i] for i in t_idx], [s[i] for i in t_idx],
                tasks_test=[tasks[i] for i in t_idx], alpha=0.05, max_bet=0.4, n_thresholds=20,
            )
            aud = _audit_curves_5policies(a_up, y, s, n_seeds=100) if rep_f.margin > 0 else {}
            proof = minimum_audit_proof(a_up, y, s, threshold_library(s)) if rep_f.margin > 0 else {}

            cv_r, cv_f, cv_c = [], [], []
            for k in range(5):
                te_t = set(folds[k])
                tr_idx = [i for i, t in enumerate(tasks) if t not in te_t]
                te_idx = [i for i, t in enumerate(tasks) if t in te_t]
                router = fit_interval_router([s[i] for i in tr_idx], [z[i] for i in tr_idx], [y[i] for i in tr_idx], price=0.005, max_levels=25)
                ev = evaluate_interval_router(router, [s[i] for i in te_idx], [z[i] for i in te_idx], [y[i] for i in te_idx])
                cv_r.append(ev["extra_tp_per_1000_routed"])
                cv_f.append(ev["extra_tp_per_1000_full"])
                cv_c.append(ev["avg_call_rate_pct"])

            pairs_out[f"{up_m}__vs__{ch_m}"] = {
                "raw_f1_pp": round(raw_up - raw_ch, 2),
                "matched_f1_pp": round(2.0 * D / max(sum(a_up) + sum_y, 1) * 100.0, 2),
                "fwd_D": str(rep_f.margin),
                "fwd_D_float": round(D, 3),
                "rev_D": str(rep_r.margin),
                "ci_20k_task_boot": ci20k,
                "row_rad": rep_f.row_reversal_radius,
                "task_rad": rep_f.task_reversal_radius,
                "whole_hull": wh,
                "eprocess_alpha005": {"rejected": ep.rejected, "max_evalue": round(ep.max_evalue, 3)},
                "cv5_interval_routing": {
                    "routed": round(statistics.mean(cv_r), 3),
                    "full": round(statistics.mean(cv_f), 3),
                    "call_pct": round(statistics.mean(cv_c), 2),
                },
                "min_audit": proof,
                "audit_5policies": aud,
            }

        out[bench] = {
            "n": n, "n_pos": sum_y, "n_tasks": len(uniq_t),
            "parse_errors": parse_errs, "usd": usd_tot,
            "symmetric_tuned_cv_50seeds": cv,
            "pairs": pairs_out,
        }
        print(f"\n=== [{bench}] parse_errs={parse_errs} usd={usd_tot} ===")
        print("  CV:", json.dumps(cv))
        for pk, pv in pairs_out.items():
            print(f"  {pk}: raw={pv['raw_f1_pp']:+.2f} match={pv['matched_f1_pp']:+.2f} D={pv['fwd_D_float']:+.2f} CI20k={pv['ci_20k_task_boot']} rad={pv['row_rad']}/{pv['task_rad']} Emax={pv['eprocess_alpha005']['max_evalue']} route={pv['cv5_interval_routing']}")

    OUT_JSON.write_text(json.dumps(out, indent=2))
    print(f"\nSaved cross-vendor Gemini + Claude 972-trajectory analysis to {OUT_JSON}")


if __name__ == "__main__":
    main()
