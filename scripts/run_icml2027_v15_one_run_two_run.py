#!/usr/bin/env python3
"""v15 Track A: One-Run Partial Identification, Two-Run Bonferroni-Free IUT LCB & Coverage,
and Evaluation-Budget Allocation Law (120x1 vs 40x3 vs 20x6 vs 10x12).

Uses cached public multi-run archives in /Users/abrichr/oa/scratch/v143_fable_pilot/data/.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np

DATA_ROOT = Path("/Users/abrichr/oa/scratch/v143_fable_pilot/data")
OUT_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_v15_one_run_two_run_dec2026.json"
)


def one_run_interval(y: np.ndarray, z: np.ndarray) -> tuple[float, float, bool]:
    """Exact upgraded Theorem 1 interval [max(0, p01 - sqrt(p11*p00)), p01] for a >= b."""
    a = float(np.mean(y))
    b = float(np.mean(z))
    if b > a:
        y, z = z, y
        a, b = b, a
    p11 = float(np.mean((y == 1) & (z == 1)))
    p01 = float(np.mean((y == 0) & (z == 1)))
    p00 = float(np.mean((y == 0) & (z == 0)))
    lb = max(0.0, p01 - math.sqrt(max(0.0, p11 * p00)))
    ub = p01
    zero_feasible = (p01 <= math.sqrt(max(0.0, p11 * p00)) + 1e-12)
    return lb, ub, zero_feasible


def two_run_iut_lcb(y1: np.ndarray, y2: np.ndarray, z1: np.ndarray, z2: np.ndarray, alpha: float = 0.05) -> dict[str, float]:
    """Bonferroni-free IUT finite-sample 1-alpha LCB for L = (D - |a-b|)/2."""
    d1 = y1.astype(float) - z1.astype(float)
    d2 = y2.astype(float) - z2.astype(float)
    w_plus = 0.5 * (d1 * d2 - 0.5 * (d1 + d2))
    w_minus = 0.5 * (d1 * d2 + 0.5 * (d1 + d2))
    n = len(d1)
    R = 1.5  # exact range [-0.5, 1.0]

    def emp_bernstein_lcb(w: np.ndarray) -> float:
        mean = float(np.mean(w))
        var = float(np.var(w, ddof=1)) if n > 1 else 0.0
        rad = math.sqrt(2.0 * var * math.log(2.0 / alpha) / n) + (7.0 * R * math.log(2.0 / alpha)) / (3.0 * max(1, n - 1))
        return mean - rad

    def normal_lcb(w: np.ndarray) -> float:
        mean = float(np.mean(w))
        se = float(np.std(w, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
        # 1-sided 95% z = 1.6448536
        return mean - 1.6448536269514722 * se

    est = min(float(np.mean(w_plus)), float(np.mean(w_minus)))
    lcb_eb = min(emp_bernstein_lcb(w_plus), emp_bernstein_lcb(w_minus))
    lcb_norm = min(normal_lcb(w_plus), normal_lcb(w_minus))
    return {"est": est, "lcb_eb": lcb_eb, "lcb_norm": lcb_norm}


def analyze_30run_npz(npz_path: Path, name: str) -> dict[str, Any]:
    d = np.load(npz_path, allow_pickle=True)
    # Inspect keys flexibly
    keys = list(d.keys())
    if "correct" in d:
        arr = d["correct"]
    elif "scores" in d:
        arr = d["scores"]
    else:
        arr = d[keys[0]]
    # Ensure shape (M, N, K) where K=30
    if arr.ndim == 3:
        # Identify which axis is 30 and which is 11
        M, N, K = arr.shape
        if K != 30 and M == 30:
            arr = np.transpose(arr, (1, 2, 0))
            M, N, K = arr.shape
        elif K != 30 and N == 30:
            arr = np.transpose(arr, (0, 2, 1))
            M, N, K = arr.shape
    else:
        raise ValueError(f"Unexpected shape {arr.shape} in {npz_path}")

    # True 30-run per-question pass rates
    P = arr.mean(axis=2)  # (M, N)
    rng = np.random.default_rng(20261217)

    # 1. Exact 1-run theorem + 2-run IUT LCB coverage across 100 random 2-run draws per pair
    n_pairs = M * (M - 1) // 2
    one_run_zero_count = 0
    one_run_ubs = []
    true_headrooms = []
    two_run_pos_norm = 0
    two_run_pos_eb = 0
    cov_norm_hits = 0
    cov_eb_hits = 0
    cov_total = 0

    for i in range(M):
        for j in range(i + 1, M):
            p, q = P[i], P[j]
            h_true = float(np.mean(np.maximum(p, q)) - max(np.mean(p), np.mean(q)))
            true_headrooms.append(h_true)

            # Single run (run 0)
            lb, ub, zf = one_run_interval(arr[i, :, 0], arr[j, :, 0])
            if zf:
                one_run_zero_count += 1
            one_run_ubs.append(ub)

            # First 2 runs (runs 0, 1)
            r01 = two_run_iut_lcb(arr[i, :, 0], arr[i, :, 1], arr[j, :, 0], arr[j, :, 1])
            if r01["lcb_norm"] > 0:
                two_run_pos_norm += 1
            if r01["lcb_eb"] > 0:
                two_run_pos_eb += 1

            # Coverage across 50 random distinct-run pairs (validating LCB <= true_headroom)
            for _ in range(50):
                k1, k2 = rng.choice(K, size=2, replace=False)
                r = two_run_iut_lcb(arr[i, :, k1], arr[i, :, k2], arr[j, :, k1], arr[j, :, k2])
                if r["lcb_norm"] <= h_true + 1e-12:
                    cov_norm_hits += 1
                if r["lcb_eb"] <= h_true + 1e-12:
                    cov_eb_hits += 1
                cov_total += 1

    return {
        "dataset": name,
        "shape": [int(M), int(N), int(K)],
        "n_pairs": int(n_pairs),
        "one_run_zero_feasible_pairs": int(one_run_zero_count),
        "mean_one_run_oracle_gap_pp": 100.0 * float(np.mean(one_run_ubs)),
        "mean_true_30run_headroom_pp": 100.0 * float(np.mean(true_headrooms)),
        "two_run_iut_norm_pos_pairs": int(two_run_pos_norm),
        "two_run_iut_eb_pos_pairs": int(two_run_pos_eb),
        "two_run_iut_norm_coverage": float(cov_norm_hits / cov_total),
        "two_run_iut_eb_coverage": float(cov_eb_hits / cov_total),
        "P": P,
        "arr": arr,
    }


def eval_budget_law(gsm: dict[str, Any], math500: dict[str, Any]) -> dict[str, Any]:
    """Astra Exp 2: At fixed 120 generations/group/model, compare (120,1), (40,3), (20,6), (10,12)
    on GSM8K vs MATH-500 (500 items each -> 100 pilot, 200 fit, 200 eval)."""
    arr_a, arr_b = gsm["arr"], math500["arr"]
    M, Na, K = arr_a.shape
    _, Nb, _ = arr_b.shape
    assert Na == 500 and Nb == 500 and K == 30

    # Deterministic partition: 100 pilot, 200 fit, 200 eval
    rng_split = np.random.default_rng(20261217)
    perm_a = rng_split.permutation(Na)
    perm_b = rng_split.permutation(Nb)
    fit_a, eval_a = perm_a[100:300], perm_a[300:500]
    fit_b, eval_b = perm_b[100:300], perm_b[300:500]

    # True eval contrasts (using all 30 draws on eval items)
    Pa_ev = arr_a[:, eval_a, :].mean(axis=(1, 2))
    Pb_ev = arr_b[:, eval_b, :].mean(axis=(1, 2))
    c_ev = Pa_ev - Pb_ev

    designs = [(120, 1), (40, 3), (20, 6), (10, 12)]
    n_draws = 300
    rng = np.random.default_rng(20261218)

    results = {}
    for n_q, k_r in designs:
        regrets = []
        wrong_orders = []
        for _ in range(n_draws):
            qa = rng.choice(fit_a, size=n_q, replace=False)
            qb = rng.choice(fit_b, size=n_q, replace=False)
            # Independent within-cell response indices per model
            ca_hat = np.zeros(M)
            cb_hat = np.zeros(M)
            for m in range(M):
                ra = rng.choice(K, size=k_r, replace=False)
                rb = rng.choice(K, size=k_r, replace=False)
                ca_hat[m] = float(arr_a[m][np.ix_(qa, ra)].mean())
                cb_hat[m] = float(arr_b[m][np.ix_(qb, rb)].mean())
            c_hat = ca_hat - cb_hat
            # All 55 unordered pairs at 50% quota (equal group sizes -> w = 0.5)
            pair_reg = []
            wr = 0
            for i in range(M):
                for j in range(i + 1, M):
                    d_hat = c_hat[j] - c_hat[i]
                    d_true = c_ev[j] - c_ev[i]
                    if d_hat * d_true < 0:
                        pair_reg.append(0.5 * abs(d_true))
                        wr += 1
                    else:
                        pair_reg.append(0.0)
            regrets.append(100.0 * float(np.mean(pair_reg)))
            wrong_orders.append(wr / 55.0)
        results[f"{n_q}x{k_r}"] = {
            "n_questions": n_q,
            "k_runs": k_r,
            "mean_regret_pp": float(np.mean(regrets)),
            "se_regret_pp": float(np.std(regrets, ddof=1) / math.sqrt(n_draws)),
            "mean_wrong_order_frac": float(np.mean(wrong_orders)),
        }
    return results


def main() -> None:
    npz_dir = DATA_ROOT / "npz"
    npz_files = sorted(npz_dir.glob("*.npz"))
    print("Found npz files:", [p.name for p in npz_files])

    summaries = {}
    loaded = {}
    for p in npz_files:
        name = p.stem
        res = analyze_30run_npz(p, name)
        loaded[name] = res
        summaries[name] = {k: v for k, v in res.items() if k not in ("P", "arr")}
        print(
            f"{name}: shape={res['shape']} 1-run-zero={res['one_run_zero_feasible_pairs']}/{res['n_pairs']} "
            f"1-run-ub={res['mean_one_run_oracle_gap_pp']:.2f}pp true-30run={res['mean_true_30run_headroom_pp']:.2f}pp "
            f"2-run-IUT-norm>0={res['two_run_iut_norm_pos_pairs']}/{res['n_pairs']} (cov={100*res['two_run_iut_norm_coverage']:.1f}%) "
            f"2-run-IUT-EB>0={res['two_run_iut_eb_pos_pairs']}/{res['n_pairs']} (cov={100*res['two_run_iut_eb_coverage']:.1f}%)"
        )

    budget_law = None
    gsm_key = next((k for k in loaded if "gsm" in k.lower()), None)
    math_key = next((k for k in loaded if "math" in k.lower()), None)
    if gsm_key and math_key:
        budget_law = eval_budget_law(loaded[gsm_key], loaded[math_key])
        print("\n=== EVALUATION-BUDGET ALLOCATION LAW (GSM8K vs MATH-500, 120 gens/group/model) ===")
        for k, v in budget_law.items():
            print(
                f"  {k}: mean_regret={v['mean_regret_pp']:.4f} ± {v['se_regret_pp']:.4f} pp "
                f"(wrong_order={100*v['mean_wrong_order_frac']:.2f}%)"
            )

    out = {"thirty_run_archives": summaries, "evaluation_budget_law": budget_law}
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print("\nWrote", OUT_JSON)


if __name__ == "__main__":
    main()
