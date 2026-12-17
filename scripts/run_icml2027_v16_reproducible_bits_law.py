#!/usr/bin/env python3
"""v16 Empirical Centerpiece: The Reproducible-Bits SNR Scaling Law across 8 real public benchmarks.

Tests the zero-parameter analytical prediction (ANOVA variance decomposition + Sheppard/Greiner identity):
    tau_theory(SNR) = (2 / pi) * arcsin(SNR^2 / (SNR^2 + 1))
where SNR = sigma_c / SE_half is the de-biased half-split Contrast Signal-to-Noise Ratio:
    sigma_c^2 = max(0, Var_m(c_m) - mean_m(SE_full_m^2)),
    SE_half^2 = mean_m(s_{m,A}^2 / (n_A/2) + s_{m,B}^2 / (n_B/2)).

Also compares overall-ranking split-half Kendall tau vs contrast-ordering Kendall tau,
and computes the fraction of pairs settled at >=95% split-half sign stability.
"""

from __future__ import annotations

import json
import math
import os
import pickle
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import kendalltau

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRATCH_DIR = Path(os.environ.get("V16_SCRATCH_DIR", str(REPO_ROOT.parent / "scratch")))
OUT_JSON = REPO_ROOT / "docs" / "eval_results" / "icml2027_v16_reproducible_bits_law_dec2026.json"


def analyze_two_group_panel(
    name: str,
    domain: str,
    S_A: np.ndarray,
    S_B: np.ndarray,
    n_splits: int = 200,
    seed: int = 20261217,
) -> dict[str, Any]:
    """S_A: (M, n_A), S_B: (M, n_B) score matrices in [0, 1].
    Computes de-biased half-split Contrast SNR, zero-parameter tau_theory(SNR),
    observed split-half Kendall tau (overall vs contrast), and 95%-stable pair fraction."""
    M, n_A = S_A.shape
    _, n_B = S_B.shape
    assert S_B.shape[0] == M and n_A >= 4 and n_B >= 4

    # Full-sample contrasts and within-group item variances
    mu_A = S_A.mean(axis=1)
    mu_B = S_B.mean(axis=1)
    c_full = mu_A - mu_B
    var_A = S_A.var(axis=1, ddof=1)
    var_B = S_B.var(axis=1, ddof=1)

    # Note: for correlated paired items across models, the pairwise contrast difference
    # d_{ij} = (S_j - S_i)_A - (S_j - S_i)_B has variance determined by paired diffs!
    # Using exact paired-difference variance across all M*(M-1)/2 pairs:
    # Var_true(d_ij) = Var_obs(d_ij) - SE_full(d_ij)^2
    # SE_half(d_ij)^2 = var_A(S_j - S_i) / (n_A/2) + var_B(S_j - S_i) / (n_B/2)
    # Using the average over all pairs gives the exact paired-item Contrast SNR!
    h_A = n_A // 2
    h_B = n_B // 2
    d_full_sq = []
    se_full_sq = []
    se_half_sq = []
    for i in range(M):
        for j in range(i + 1, M):
            da = S_A[j] - S_A[i]
            db = S_B[j] - S_B[i]
            d_ij = float(da.mean() - db.mean())
            va = float(da.var(ddof=1))
            vb = float(db.var(ddof=1))
            d_full_sq.append(d_ij * d_ij)
            se_full_sq.append(va / n_A + vb / n_B)
            se_half_sq.append(va / h_A + vb / h_B)

    mean_d_sq = float(np.mean(d_full_sq))
    mean_se_full_sq = float(np.mean(se_full_sq))
    mean_se_half_sq = float(np.mean(se_half_sq))
    # De-biased true signal variance (E[d_true^2] = E[d_hat^2] - E[SE_full^2])
    sig_sq = max(0.0, mean_d_sq - mean_se_full_sq)
    snr_half = math.sqrt(sig_sq / max(mean_se_half_sq, 1e-15))
    # Exact zero-parameter analytical Kendall tau for Gaussian contrasts with half-split SNR:
    r_theory = (snr_half**2) / (snr_half**2 + 1.0) if snr_half > 0 else 0.0
    tau_theory = (2.0 / math.pi) * math.asin(min(1.0, max(-1.0, r_theory)))

    # 200 stratified split-half draws
    rng = np.random.default_rng(seed)
    taus_contrast = []
    taus_overall = []
    n_pairs = M * (M - 1) // 2
    # Track symmetric strict split-half sign agreement (completely invariant to model order!)
    pair_strict_agree = np.zeros(n_pairs, dtype=int)
    pair_total_votes = np.zeros(n_pairs, dtype=int)

    p_A = n_A / (n_A + n_B)

    for _ in range(n_splits):
        pa = rng.permutation(n_A)
        pb = rng.permutation(n_B)
        a1, a2 = pa[:h_A], pa[h_A : 2 * h_A]
        b1, b2 = pb[:h_B], pb[h_B : 2 * h_B]

        c1 = S_A[:, a1].mean(axis=1) - S_B[:, b1].mean(axis=1)
        c2 = S_A[:, a2].mean(axis=1) - S_B[:, b2].mean(axis=1)
        o1 = p_A * S_A[:, a1].mean(axis=1) + (1.0 - p_A) * S_B[:, b1].mean(axis=1)
        o2 = p_A * S_A[:, a2].mean(axis=1) + (1.0 - p_A) * S_B[:, b2].mean(axis=1)

        tc = float(kendalltau(c1, c2).statistic)
        to = float(kendalltau(o1, o2).statistic)
        if not math.isnan(tc):
            taus_contrast.append(tc)
        if not math.isnan(to):
            taus_overall.append(to)

        # Symmetric strict agreement between the two halves
        idx = 0
        for i in range(M):
            for j in range(i + 1, M):
                d1 = c1[j] - c1[i]
                d2 = c2[j] - c2[i]
                if (d1 > 0.0 and d2 > 0.0) or (d1 < 0.0 and d2 < 0.0):
                    pair_strict_agree[idx] += 1
                pair_total_votes[idx] += 1
                idx += 1

    # Fraction of pairs whose two halves strictly agree in >=95% of splits (model-order invariant)
    agree_frac = pair_strict_agree / np.maximum(pair_total_votes, 1)
    stable95_frac = float(np.mean(agree_frac >= 0.95))
    tau_c_mean = float(np.mean(taus_contrast))
    tau_c_se = float(np.std(taus_contrast, ddof=1) / math.sqrt(len(taus_contrast)))
    tau_o_mean = float(np.mean(taus_overall))
    max_bits = math.ceil(math.lgamma(M + 1) / math.log(2.0))

    return {
        "panel": name,
        "domain": domain,
        "M": int(M),
        "n_A": int(n_A),
        "n_B": int(n_B),
        "max_bits_log2_Mfact": int(max_bits),
        "snr_half_debiased": float(snr_half),
        "tau_theory_zero_param": float(tau_theory),
        "tau_contrast_obs": tau_c_mean,
        "tau_contrast_se": tau_c_se,
        "tau_overall_obs": tau_o_mean,
        "tau_abs_error": abs(tau_c_mean - tau_theory),
        "stable95_pair_frac": stable95_frac,
    }


def load_all_panels() -> list[tuple[str, str, np.ndarray, np.ndarray]]:
    panels = []

    # 1. RouterBench (11 LLMs, math+code vs reasoning)
    rb_pkl = SCRATCH_DIR / "routerbench_confirm" / "routerbench_0shot.pkl"
    if rb_pkl.exists():
        df = pickle.loads(rb_pkl.read_bytes())
        model_cols = [c for c in df.columns if c not in ("sample_id", "prompt", "eval_name", "oracle_model_to_route_to") and not c.endswith("|total_cost") and not c.endswith("|model_response")]
        ev = df["eval_name"].astype(str).str.lower()
        mA = ev.str.contains("grade-school-math|mbpp")
        mB = ev.str.contains("hellaswag|winogrande")
        S_A = df.loc[mA, model_cols].to_numpy(dtype=float).T
        S_B = df.loc[mB, model_cols].to_numpy(dtype=float).T
        panels.append(("RouterBench (Math+Code vs Reason.)", "Multi-task", S_A, S_B))

    # 2 & 3. LiveBench (57 models, IF vs Lang & Coding vs Lang)
    lb_pq = SCRATCH_DIR / "livebench_confirm" / "leaderboard.parquet"
    if lb_pq.exists():
        df = pd.read_parquet(lb_pq)
        # Keep latest timestamp per (model, question_id)
        if "tstamp" in df.columns:
            df = df.sort_values("tstamp").drop_duplicates(["model", "question_id"], keep="last")
        piv = df.pivot(index="question_id", columns="model", values="score")
        q_cat = df.drop_duplicates("question_id").set_index("question_id")["category"]
        # Models with complete coverage on IF, Coding, Language
        for cat_a, label in [("instruction_following", "LiveBench (IF vs Lang)"), ("coding", "LiveBench (Coding vs Lang)")]:
            sub_q = q_cat[q_cat.isin([cat_a, "language"])].index
            sub = piv.loc[sub_q].dropna(axis=1)
            qA = q_cat.loc[sub.index] == cat_a
            qB = q_cat.loc[sub.index] == "language"
            panels.append((label, "LiveBench", sub.loc[qA].to_numpy(dtype=float).T, sub.loc[qB].to_numpy(dtype=float).T))

    # 4 & 5. Chen 30-run (11 models, Run 0 displayed scorers: GSM8K vs MATH, GPQA vs MATH)
    npz_dir = SCRATCH_DIR / "v143_fable_pilot" / "data" / "npz"
    if (npz_dir / "gsm8k.npz").exists() and (npz_dir / "math500.npz").exists() and (npz_dir / "gpqa_diamond.npz").exists():
        gsm = np.load(npz_dir / "gsm8k.npz")["b_v2"][:, :, 0].astype(float)
        m500 = np.load(npz_dir / "math500.npz")["b_mathverify"][:, :, 0].astype(float)
        gpqa = np.load(npz_dir / "gpqa_diamond.npz")["b_v2"][:, :, 0].astype(float)
        panels.append(("GSM8K vs MATH-500 (1-run)", "Math", gsm, m500))
        panels.append(("GPQA vs MATH-500 (1-run)", "Sci/Math", gpqa, m500))

    # 6. SWE-bench Verified (submissions, django vs rest)
    swe_dir = SCRATCH_DIR / "v143_fable_pilot" / "data" / "swe"
    if swe_dir.exists():
        files = sorted(swe_dir.glob("*.json"))
        # Build binary matrix over the 500 Verified instances
        all_ids = set()
        resolved_sets = []
        for f in files:
            d = json.loads(f.read_text())
            res = set(d.get("resolved", d.get("resolved_ids", [])))
            if len(res) > 0:
                resolved_sets.append(res)
                all_ids.update(res)
        # Keep submissions that have a valid resolved set
        ids = sorted(all_ids)
        if len(ids) >= 200 and len(resolved_sets) >= 20:
            mat = np.array([[1.0 if iid in rs else 0.0 for iid in ids] for rs in resolved_sets], dtype=float)
            is_dj = np.array(["django" in iid.lower() for iid in ids], dtype=bool)
            panels.append(("SWE-bench Ver. (Django vs Rest)", "Agentic SWE", mat[:, is_dj], mat[:, ~is_dj]))

    # 7 & 8. LLMRouterBench (13 flagship models: SimpleQA short vs long, HLE short vs long, MMLU-Pro vs ArenaHard-Coding)
    lrb_root = SCRATCH_DIR / "v15_data" / "llmrouterbench" / "bench-release"
    if lrb_root.exists():
        models_13 = [
            "gemini-2.5-flash", "gemini-2.5-pro", "claude-sonnet-4", "gpt-5-chat", "gpt-5",
            "qwen3-235b-a22b-2507", "qwen3-235b-a22b-thinking-2507", "deepseek-v3-0324",
            "deepseek-v3.1-terminus", "deepseek-r1-0528", "glm-4.6", "kimi-k2-0905", "intern-s1",
        ]
        def load_task(rel: str) -> tuple[np.ndarray, np.ndarray]:
            recs_by_m = {}
            for m in models_13:
                cands = sorted((lrb_root / rel / m).glob("*.json"))
                raw = json.loads(cands[-1].read_text())
                recs_by_m[m] = {r["index"]: r for r in raw["records"]}
            common = sorted(set.intersection(*(set(recs_by_m[m].keys()) for m in models_13)), key=str)
            S = np.array([[float(recs_by_m[m][cid]["score"]) for cid in common] for m in models_13], dtype=float)
            if S.max() > 1.5:
                S /= 100.0
            lens = np.array([float(recs_by_m["gemini-2.5-flash"][cid].get("completion_tokens", 0.0)) for cid in common])
            return S, lens

        for rel, label in [("simpleqa/test", "LLMRouterBench SimpleQA (Len)"), ("hle/test", "LLMRouterBench HLE (Len)")]:
            S, lens = load_task(rel)
            med = float(np.median(lens))
            panels.append((label, "Frontier QA", S[:, lens <= med], S[:, lens > med]))

        S_mmlu, _ = load_task("mmlupro/test_3000")
        S_ahc, _ = load_task("arenahard_coding")
        panels.append(("LLMRouterBench (MMLU vs Code)", "Frontier Multi", S_mmlu, S_ahc))

    return panels


def main() -> None:
    panels = load_all_panels()
    results = []
    for name, dom, S_A, S_B in panels:
        res = analyze_two_group_panel(name, dom, S_A, S_B, n_splits=200)
        results.append(res)
        print(
            f"{name:36s} | M={res['M']:3d} n=({res['n_A']:4d},{res['n_B']:4d}) | "
            f"SNR={res['snr_half_debiased']:5.2f} | "
            f"tau_overall={res['tau_overall_obs']:.3f} | "
            f"tau_contrast={res['tau_contrast_obs']:.3f}±{res['tau_contrast_se']:.3f} vs "
            f"tau_theory={res['tau_theory_zero_param']:.3f} (err={res['tau_abs_error']:.3f}) | "
            f"95%-stable={100*res['stable95_pair_frac']:4.1f}%"
        )

    errs = [r["tau_abs_error"] for r in results]
    obs = np.array([r["tau_contrast_obs"] for r in results])
    pred = np.array([r["tau_theory_zero_param"] for r in results])
    r2 = float(1.0 - np.sum((obs - pred) ** 2) / np.sum((obs - obs.mean()) ** 2)) if len(obs) > 1 else 0.0
    summary = {
        "n_panels": len(results),
        "zero_param_mae": float(np.mean(errs)),
        "zero_param_r2": r2,
        "panels": results,
    }
    print(f"\n=== ZERO-PARAMETER COLLAPSE ACROSS {len(results)} REAL BENCHMARKS: R^2 = {r2:.4f}, MAE = {np.mean(errs):.4f} ===")
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(summary, indent=2))
    print("Wrote", OUT_JSON)


if __name__ == "__main__":
    main()
