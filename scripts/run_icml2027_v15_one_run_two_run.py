#!/usr/bin/env python3
"""v15.1 Track A: One-Run Partial Identification, Two-Run Finite-Sample Betting IUT Test
(Waudby-Smith & Ramdas 2024), Asymptotic Normal & Empirical Bernstein IUT LCBs,
disjoint-28-run agreement check, and paired Breadth-vs-Depth Allocation check.

Uses Chen (2026) displayed scorer keys (gpqa_diamond: b_v2, gsm8k: b_v2, math500: b_mathverify).
Set V15_NPZ_DIR to override the default data directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("V15_NPZ_DIR", str(REPO_ROOT / "data" / "npz")))
OUT_JSON = REPO_ROOT / "docs" / "eval_results" / "icml2027_v15_one_run_two_run_dec2026.json"

DISPLAYED_SCORERS = {
    "gpqa_diamond": "b_v2",
    "gsm8k": "b_v2",
    "math500": "b_mathverify",
}


def one_run_interval(y: np.ndarray, z: np.ndarray) -> tuple[float, float, bool]:
    """Exact sharp one-run interval [max(0, p01 - sqrt(p11*p00)), p01] for a >= b."""
    a = float(np.mean(y))
    b = float(np.mean(z))
    if b > a:
        y, z = z, y
    p11 = float(np.mean((y == 1) & (z == 1)))
    p01 = float(np.mean((y == 0) & (z == 1)))
    p00 = float(np.mean((y == 0) & (z == 0)))
    root = math.sqrt(max(0.0, p11 * p00))
    lb = max(0.0, p01 - root)
    ub = p01
    zero_feasible = p01 <= root + 1e-12
    return lb, ub, zero_feasible


def betting_martingale_max_wealth(w: np.ndarray, order: np.ndarray) -> float:
    """One-sided Waudby-Smith & Ramdas (2024) predictable betting test martingale for H0: E[W] <= 0,
    where W_t in [-0.5, 1.0]. Any predictable lambda_t in [0, 1.99] guarantees 1 + lambda_t * W_t > 0
    and E[1 + lambda_t * W_t | F_{t-1}] <= 1 under H0, so P(max_t M_t >= 1/alpha) <= alpha by Ville."""
    seq = w[order]
    log_m = 0.0
    max_log_m = 0.0
    # Predictable plug-in Kelly bet (regularized prior mean=0.05, var=0.25)
    s_w = 0.05
    s_w2 = 0.25
    cnt = 1.0
    for val in seq:
        mu_hat = s_w / cnt
        var_hat = max(0.02, s_w2 / cnt)
        lam = max(0.0, min(1.5, mu_hat / var_hat))
        step = 1.0 + lam * float(val)
        if step <= 1e-12:
            log_m = -1e9
        else:
            log_m += math.log(step)
        if log_m > max_log_m:
            max_log_m = log_m
        s_w += float(val)
        s_w2 += float(val) * float(val)
        cnt += 1.0
    return float(math.exp(min(max_log_m, 700.0)))


def two_run_tests(
    y1: np.ndarray, y2: np.ndarray, z1: np.ndarray, z2: np.ndarray, order: np.ndarray, alpha: float = 0.05
) -> dict[str, Any]:
    """Compute finite-sample Betting IUT, Asymptotic Normal IUT, and Empirical Bernstein IUT."""
    d1 = y1.astype(float) - z1.astype(float)
    d2 = y2.astype(float) - z2.astype(float)
    w_plus = 0.5 * (d1 * d2 - 0.5 * (d1 + d2))
    w_minus = 0.5 * (d1 * d2 + 0.5 * (d1 + d2))
    n = len(d1)
    R = 1.5

    def eb_lcb(w: np.ndarray) -> float:
        mean = float(np.mean(w))
        var = float(np.var(w, ddof=1)) if n > 1 else 0.0
        rad = math.sqrt(2.0 * var * math.log(2.0 / alpha) / n) + (7.0 * R * math.log(2.0 / alpha)) / (3.0 * max(1, n - 1))
        return mean - rad

    def norm_lcb(w: np.ndarray) -> float:
        mean = float(np.mean(w))
        se = float(np.std(w, ddof=1) / math.sqrt(n)) if n > 1 else 0.0
        return mean - 1.6448536269514722 * se

    est = min(float(np.mean(w_plus)), float(np.mean(w_minus)))
    lcb_eb = min(eb_lcb(w_plus), eb_lcb(w_minus))
    lcb_norm = min(norm_lcb(w_plus), norm_lcb(w_minus))
    # Bonferroni-free IUT betting martingale: reject H0: min(E[W+], E[W-]) <= 0 iff BOTH wealths >= 1/alpha
    m_plus = betting_martingale_max_wealth(w_plus, order)
    m_minus = betting_martingale_max_wealth(w_minus, order)
    bet_min_wealth = min(m_plus, m_minus)
    return {
        "est": est,
        "lcb_norm": lcb_norm,
        "lcb_eb": lcb_eb,
        "bet_min_wealth": bet_min_wealth,
        "bet_rejects_zero": bool(bet_min_wealth >= 1.0 / alpha),
    }


def analyze_30run_npz(npz_path: Path, name: str, scorer_key: str) -> dict[str, Any]:
    d = np.load(npz_path, allow_pickle=True)
    assert scorer_key in d, f"Scorer key {scorer_key} missing in {npz_path}"
    arr = d[scorer_key]  # (M, N, 30)
    qids = [str(q) for q in d["query_ids"]]
    M, N, K = arr.shape
    assert K == 30

    # Deterministic SHA-256 question order (fixed independently of outcomes!)
    order = np.array(sorted(range(N), key=lambda idx: hashlib.sha256(f"{name}:{qids[idx]}".encode()).hexdigest()), dtype=int)
    P_all = arr.mean(axis=2)
    rng = np.random.default_rng(20261217)

    # 1. One-run zero-feasible range across all 30 runs
    zero_counts_by_run = []
    for r in range(K):
        zc = 0
        for i in range(M):
            for j in range(i + 1, M):
                _, _, zf = one_run_interval(arr[i, :, r], arr[j, :, r])
                if zf:
                    zc += 1
        zero_counts_by_run.append(zc)

    # 2. Runs 0 & 1 tests + 50-draw disjoint-28-run violation check
    n_pairs = M * (M - 1) // 2
    one_run_ubs = []
    true_headrooms = []
    two_run_targets = []
    pos_bet = 0
    pos_norm = 0
    pos_eb = 0
    viol_bet = 0
    viol_norm = 0
    viol_eb = 0
    draws_total = 0

    for i in range(M):
        for j in range(i + 1, M):
            p, q = P_all[i], P_all[j]
            h_true = float(np.mean(np.maximum(p, q)) - max(np.mean(p), np.mean(q)))
            true_headrooms.append(h_true)
            two_run_targets.append(0.5 * (float(np.mean((p - q) ** 2)) - abs(float(np.mean(p) - np.mean(q)))))

            _, ub, _ = one_run_interval(arr[i, :, 0], arr[j, :, 0])
            one_run_ubs.append(ub)

            res01 = two_run_tests(arr[i, :, 0], arr[i, :, 1], arr[j, :, 0], arr[j, :, 1], order)
            if res01["bet_rejects_zero"]:
                pos_bet += 1
            if res01["lcb_norm"] > 0.0:
                pos_norm += 1
            if res01["lcb_eb"] > 0.0:
                pos_eb += 1

            # 50 random draws checked against DISJOINT remaining 28 runs (zero overlap!)
            for _ in range(50):
                k1, k2 = rng.choice(K, size=2, replace=False)
                rem = [r for r in range(K) if r != k1 and r != k2]
                p_disj = arr[i][:, rem].mean(axis=1)
                q_disj = arr[j][:, rem].mean(axis=1)
                h_disj = float(np.mean(np.maximum(p_disj, q_disj)) - max(np.mean(p_disj), np.mean(q_disj)))
                rt = two_run_tests(arr[i, :, k1], arr[i, :, k2], arr[j, :, k1], arr[j, :, k2], order)
                if rt["bet_rejects_zero"] and h_disj <= 1e-12:
                    viol_bet += 1
                if rt["lcb_norm"] > h_disj + 1e-12:
                    viol_norm += 1
                if rt["lcb_eb"] > h_disj + 1e-12:
                    viol_eb += 1
                draws_total += 1

    return {
        "dataset": name,
        "scorer_key": scorer_key,
        "shape": [int(M), int(N), int(K)],
        "n_pairs": int(n_pairs),
        "one_run_zero_feasible_run0": int(zero_counts_by_run[0]),
        "one_run_zero_feasible_30run_min": int(min(zero_counts_by_run)),
        "one_run_zero_feasible_30run_max": int(max(zero_counts_by_run)),
        "mean_one_run_oracle_gap_pp": 100.0 * float(np.mean(one_run_ubs)),
        "mean_true_30run_headroom_pp": 100.0 * float(np.mean(true_headrooms)),
        "mean_two_run_population_target_pp": 100.0 * float(np.mean(two_run_targets)),
        "two_run_betting_iut_pos_pairs": int(pos_bet),
        "two_run_normal_iut_pos_pairs": int(pos_norm),
        "two_run_eb_iut_pos_pairs": int(pos_eb),
        "disjoint_28run_draws": int(draws_total),
        "disjoint_28run_betting_violations": int(viol_bet),
        "disjoint_28run_normal_violations": int(viol_norm),
        "disjoint_28run_eb_violations": int(viol_eb),
        "arr": arr,
    }


def eval_budget_law_paired(gsm: dict[str, Any], math500: dict[str, Any]) -> dict[str, Any]:
    """Paired Breadth-vs-Depth check (120 gens/group/model) with exact integer-sum midpoint tie handling."""
    arr_a, arr_b = gsm["arr"], math500["arr"]
    M, Na, K = arr_a.shape
    _, Nb, _ = arr_b.shape
    assert Na == 500 and Nb == 500 and K == 30

    rng_split = np.random.default_rng(20261217)
    perm_a = rng_split.permutation(Na)
    perm_b = rng_split.permutation(Nb)
    fit_a, eval_a = perm_a[100:300], perm_a[300:500]
    fit_b, eval_b = perm_b[100:300], perm_b[300:500]

    Pa_ev = arr_a[:, eval_a, :].mean(axis=(1, 2))
    Pb_ev = arr_b[:, eval_b, :].mean(axis=(1, 2))
    c_ev = Pa_ev - Pb_ev

    designs = [(120, 1), (40, 3), (20, 6), (10, 12)]
    n_draws = 300
    rng = np.random.default_rng(20261218)

    # Paired draws: one nested question permutation + per-model response permutation per draw
    regrets_by = {f"{nq}x{kr}": [] for nq, kr in designs}
    wrongs_by = {f"{nq}x{kr}": [] for nq, kr in designs}
    for _ in range(n_draws):
        qa_perm = rng.permutation(fit_a)
        qb_perm = rng.permutation(fit_b)
        ra_perms = [rng.permutation(K) for _ in range(M)]
        rb_perms = [rng.permutation(K) for _ in range(M)]
        for n_q, k_r in designs:
            qa = qa_perm[:n_q]
            qb = qb_perm[:n_q]
            # Exact integer sum over n_q * k_r = 120 binary outcomes!
            c_int = np.zeros(M, dtype=np.int64)
            for m in range(M):
                sa = int(arr_a[m][np.ix_(qa, ra_perms[m][:k_r])].sum())
                sb = int(arr_b[m][np.ix_(qb, rb_perms[m][:k_r])].sum())
                c_int[m] = sa - sb
            pair_reg = []
            wr = 0.0
            for i in range(M):
                for j in range(i + 1, M):
                    d_hat = int(c_int[j] - c_int[i])
                    d_true = float(c_ev[j] - c_ev[i])
                    if d_hat == 0:
                        # Exact midpoint hedge on ties: incurs 0.5 * (0.5 * |d_true|) = 0.25 * |d_true|
                        pair_reg.append(0.25 * abs(d_true))
                        wr += 0.5
                    elif d_hat * d_true < 0:
                        pair_reg.append(0.5 * abs(d_true))
                        wr += 1.0
                    else:
                        pair_reg.append(0.0)
            regrets_by[f"{n_q}x{k_r}"].append(100.0 * float(np.mean(pair_reg)))
            wrongs_by[f"{n_q}x{k_r}"].append(wr / 55.0)

    out: dict[str, Any] = {}
    for n_q, k_r in designs:
        key = f"{n_q}x{k_r}"
        arr_r = np.array(regrets_by[key])
        out[key] = {
            "n_questions": n_q,
            "k_runs": k_r,
            "mean_regret_pp": float(np.mean(arr_r)),
            "se_regret_pp": float(np.std(arr_r, ddof=1) / math.sqrt(n_draws)),
            "mean_wrong_order_frac": float(np.mean(wrongs_by[key])),
        }
    diff_arr = np.array(regrets_by["10x12"]) - np.array(regrets_by["120x1"])
    out["paired_10x12_minus_120x1_pp"] = {
        "mean": float(np.mean(diff_arr)),
        "se": float(np.std(diff_arr, ddof=1) / math.sqrt(n_draws)),
        "ratio": float(out["10x12"]["mean_regret_pp"] / out["120x1"]["mean_regret_pp"]),
    }
    return out


def main() -> None:
    summaries = {}
    loaded = {}
    for name, scorer_key in DISPLAYED_SCORERS.items():
        p = DATA_DIR / f"{name}.npz"
        res = analyze_30run_npz(p, name, scorer_key)
        loaded[name] = res
        summaries[name] = {k: v for k, v in res.items() if k != "arr"}
        print(
            f"{name} ({scorer_key}): 1-run-zero={res['one_run_zero_feasible_run0']}/{res['n_pairs']} "
            f"(30-run range {res['one_run_zero_feasible_30run_min']}..{res['one_run_zero_feasible_30run_max']}) "
            f"ub={res['mean_one_run_oracle_gap_pp']:.2f}pp true={res['mean_true_30run_headroom_pp']:.2f}pp | "
            f"2-run Betting-IUT={res['two_run_betting_iut_pos_pairs']}/{res['n_pairs']} (viol={res['disjoint_28run_betting_violations']}) "
            f"Normal-IUT={res['two_run_normal_iut_pos_pairs']}/{res['n_pairs']} (viol={res['disjoint_28run_normal_violations']}) "
            f"EB-IUT={res['two_run_eb_iut_pos_pairs']}/{res['n_pairs']} (viol={res['disjoint_28run_eb_violations']})"
        )

    budget_law = eval_budget_law_paired(loaded["gsm8k"], loaded["math500"])
    print("\n=== PAIRED BREADTH-VS-DEPTH (GSM8K b_v2 vs MATH-500 b_mathverify, 120 gens/group/model) ===")
    for k in ["120x1", "40x3", "20x6", "10x12"]:
        v = budget_law[k]
        print(f"  {k}: {v['mean_regret_pp']:.4f} ± {v['se_regret_pp']:.4f} pp (wrong={100*v['mean_wrong_order_frac']:.2f}%)")
    pr = budget_law["paired_10x12_minus_120x1_pp"]
    print(f"  Paired diff (10x12 - 120x1): +{pr['mean']:.4f} ± {pr['se']:.4f} pp (ratio={pr['ratio']:.2f}x)")

    out = {"thirty_run_archives": summaries, "evaluation_budget_law": budget_law}
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print("\nWrote", OUT_JSON)


if __name__ == "__main__":
    main()
