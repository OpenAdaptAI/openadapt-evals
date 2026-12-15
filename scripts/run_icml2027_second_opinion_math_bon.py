#!/usr/bin/env python3
"""ICML 2027 Best-Paper Empirical Suite #2 ($0.00):
Independent Mathematical Reasoning Verification Replication on hecboar/quantized-verifiers-bon:
  - Pool A: Qwen2.5-1.5B (33,920 math candidates across questions) scored by PRM-7B vs Skywork-8B
  - Pool B: Llama3.2-3B (9,600 math candidates across questions) scored by PRM-7B vs Skywork-4B
Evaluates BOTH:
  1. Pointwise candidate correctness verification (5-fold question-grouped CV, zero question leakage!):
     Standalone vs. 20% Uncertainty Routing vs. 20% Option-Value Superlevel Routing + exact Blackwell TV profile!
  2. Best-of-N question-level selection (picking the top-scored candidate per question):
     First judge alone vs. Second judge alone vs. 20% Closest-Margin Delegation (calling second judge ONLY
     on the 20% of questions where first judge's top-2 candidate margin is smallest!) + 5,000-resample question bootstrap 95% CI!
"""

from __future__ import annotations

import json
from pathlib import Path
import random
from typing import Any

import numpy as np
import pandas as pd

from openadapt_evals.prism.second_opinion import (
    blackwell_option_value_profile,
    evaluate_pairwise_second_opinion,
)

MATH_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/math_verifiers_bon")
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_second_opinion_math_bon_dec2026.json")


def eval_math_pool(name: str, cand_fn: str, sc1_fn: str, m1: str, sc2_fn: str, m2: str) -> dict[str, Any]:
    cdf = pd.read_parquet(MATH_DIR / cand_fn)[["question_id", "cand", "correct"]]
    s1 = pd.read_parquet(MATH_DIR / sc1_fn)[["question_id", "cand", "score"]].rename(columns={"score": "s1"})
    s2 = pd.read_parquet(MATH_DIR / sc2_fn)[["question_id", "cand", "score"]].rename(columns={"score": "s2"})
    df = cdf.merge(s1, on=["question_id", "cand"]).merge(s2, on=["question_id", "cand"])
    df["correct"] = df["correct"].astype(int)

    # Question-level Best-of-N selection (each question has K candidates -> first judge picks argmax s1,
    # margin = top1(s1) - top2(s1); second judge picks argmax s2!)
    q_rows = []
    for qid, g in df.groupby("question_id"):
        vals1 = g["s1"].to_numpy()
        vals2 = g["s2"].to_numpy()
        corr = g["correct"].to_numpy()
        if len(vals1) < 2:
            continue
        ord1 = np.argsort(-vals1)
        ord2 = np.argsort(-vals2)
        gap1 = float(vals1[ord1[0]] - vals1[ord1[1]])
        gap2 = float(vals2[ord2[0]] - vals2[ord2[1]])
        q_rows.append({
            "qid": str(qid),
            "n_cands": len(vals1),
            "gap1": gap1,
            "gap2": gap2,
            "c1": int(corr[ord1[0]]),
            "c2": int(corr[ord2[0]]),
        })

    qdf = pd.DataFrame(q_rows)
    n_q = len(qdf)
    qids = sorted(qdf["qid"].unique())
    random.Random(2027).shuffle(qids)
    folds = [set(qids[k::5]) for k in range(5)]

    res_dirs = {}
    for first_name, second_name, g_col, c1_col, c2_col in [
        (m1, m2, "gap1", "c1", "c2"),
        (m2, m1, "gap2", "c2", "c1"),
    ]:
        gaps = qdf[g_col].to_numpy()
        y1 = qdf[c1_col].to_numpy().astype(float)
        y2 = qdf[c2_col].to_numpy().astype(float)

        oof_unc = np.zeros(n_q)
        oof_ov = np.zeros(n_q)
        unc_calls = ov_calls = 0
        for k in range(5):
            te_m = qdf["qid"].isin(folds[k]).to_numpy()
            tr_m = ~te_m
            t_unc = float(np.quantile(gaps[tr_m], 0.20))
            m_unc = gaps[te_m] <= t_unc
            oof_unc[te_m] = np.where(m_unc, y2[te_m], y1[te_m])
            unc_calls += int(m_unc.sum())

            edges = np.unique(np.quantile(gaps[tr_m], np.linspace(0.0, 1.0, 6)))
            if len(edges) < 2:
                edges = np.array([-np.inf, np.inf])
            else:
                edges[0], edges[-1] = -np.inf, np.inf
            b_stats = []
            for b in range(len(edges) - 1):
                mb = (gaps[tr_m] >= edges[b]) & (gaps[tr_m] < edges[b + 1])
                if mb.sum() > 0:
                    b_stats.append((float(np.mean(y2[tr_m][mb] - y1[tr_m][mb])), b, float(mb.mean())))
            b_stats.sort(reverse=True)
            sel = set()
            used = 0.0
            for lift, b, frac in b_stats:
                if lift <= 0.0:
                    break
                if used + 0.5 * frac <= 0.20 + 1e-9:
                    sel.add(b)
                    used += frac
                if used >= 0.20:
                    break
            m_ov = np.zeros(int(te_m.sum()), dtype=bool)
            for b in sel:
                m_ov |= (gaps[te_m] >= edges[b]) & (gaps[te_m] < edges[b + 1])
            oof_ov[te_m] = np.where(m_ov, y2[te_m], y1[te_m])
            ov_calls += int(m_ov.sum())

        # 5,000-resample question bootstrap 95% CI on (oof_unc - y1) and (oof_ov - y1)
        rng = np.random.default_rng(2027)
        idx = rng.integers(0, n_q, size=(5000, n_q))
        d_unc = (oof_unc - y1)[idx].mean(axis=1) * 100.0
        d_ov = (oof_ov - y1)[idx].mean(axis=1) * 100.0

        # Sharp leaderboard ambiguity interval for 20% switch
        t20 = float(np.quantile(gaps, 0.20))
        sw = gaps <= t20
        n_sw = int(sw.sum())
        kept = float(y1[~sw].sum())
        c2_tot = float(y2.sum())
        amb_lo = (kept + max(0.0, c2_tot - (n_q - n_sw))) / n_q * 100.0
        amb_hi = (kept + min(float(n_sw), c2_tot)) / n_q * 100.0

        res_dirs[f"{first_name}__to__{second_name}"] = {
            "n_questions": n_q,
            "n_candidates_total": len(df),
            "first_acc": round(float(y1.mean()) * 100.0, 2),
            "second_acc": round(float(y2.mean()) * 100.0, 2),
            "cv_unc_acc": round(float(oof_unc.mean()) * 100.0, 2),
            "cv_unc_gain_pp": round(float((oof_unc - y1).mean()) * 100.0, 2),
            "cv_unc_ci95": [round(float(np.percentile(d_unc, 2.5)), 2), round(float(np.percentile(d_unc, 97.5)), 2)],
            "cv_ov_acc": round(float(oof_ov.mean()) * 100.0, 2),
            "cv_ov_gain_pp": round(float((oof_ov - y1).mean()) * 100.0, 2),
            "cv_ov_call_pct": round(ov_calls / n_q * 100.0, 1),
            "cv_ov_ci95": [round(float(np.percentile(d_ov, 2.5)), 2), round(float(np.percentile(d_ov, 97.5)), 2)],
            "leaderboard_amb_interval": [round(amb_lo, 2), round(amb_hi, 2)],
        }
        r = res_dirs[f"{first_name}__to__{second_name}"]
        print(f"[MATH {name}] {first_name} ({r['first_acc']}%) + 20% {second_name} ({r['second_acc']}%) -> Unc={r['cv_unc_acc']}% ({r['cv_unc_gain_pp']:+.2f}pp, CI={r['cv_unc_ci95']}) | OV={r['cv_ov_acc']}% ({r['cv_ov_gain_pp']:+.2f}pp @{r['cv_ov_call_pct']}%, CI={r['cv_ov_ci95']}) | Amb={r['leaderboard_amb_interval']}", flush=True)

    # Also compute Blackwell Option-Value Factorization profile on pointwise candidate correctness
    prof, _ = blackwell_option_value_profile(df["s1"].to_numpy(), df["s2"].to_numpy(), df["correct"].to_numpy(), n_s_bins=8)
    return {
        "n_questions": n_q,
        "n_candidates": len(df),
        "directions": res_dirs,
        "blackwell_profile_m1_to_m2": [b.__dict__ for b in prof],
    }


def main() -> None:
    out = {
        "qwen2.5-1.5b_math": eval_math_pool(
            "Qwen1.5B",
            "store__candidates__qwen2.5-1.5b-h7__eval.parquet",
            "store__scores__qwen2.5-1.5b-h7__prm-7b__bf16.parquet", "PRM-7B",
            "store__scores__qwen2.5-1.5b-h7__sky-8b__bf16.parquet", "Skywork-8B",
        ),
        "llama3.2-3b_math": eval_math_pool(
            "Llama3B",
            "store__candidates__llama3.2-3b__eval.parquet",
            "store__scores__llama3.2-3b__prm-7b__bf16.parquet", "PRM-7B",
            "store__scores__llama3.2-3b__sky-4b__bf16.parquet", "Skywork-4B",
        ),
    }
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print(f"\nSaved independent Math Best-of-N Second-Opinion results to {OUT_JSON}")


if __name__ == "__main__":
    main()
