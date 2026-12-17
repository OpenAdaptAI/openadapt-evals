#!/usr/bin/env python3
"""LiveBench confirmation of Theorem 2 (H=2 exact contrast permutation) on official
livebench/model_judgment (data/leaderboard-00000-of-00001.parquet).

Evaluates TWO two-group panels on the exact same M=57 complete-panel models:
  1. 100% LiveCodeBench-DISJOINT panel: instruction_following (paraphrase, 50q) vs
     language (connections 50q, plot_unscrambling 90q, typos 100q) -> 290 paired questions,
     ZERO LCB_generation / LiveCodeBench overlap!
  2. Coding vs Language panel: coding (128q, which includes 78 LCB_generation questions
     sharing problem provenance with LiveCodeBench) vs language (240q) -> 368 paired questions.

For BOTH panels:
  - Deterministic 50/50 stratified-by-task split by sha256(question_id) ascending.
  - Exact packed 32-byte (255-bit worst-case) binary Lehmer message via pack_lehmer_bytes /
    unpack_lehmer_bytes (zero training scores at decode time).
  - Exact 50% quota, comparing the decoded 255-bit permutation against FOUR baselines:
      (1) Uniform 50% allocation,
      (2) Incumbent-risk (escalate the group where incumbent i has lower training accuracy),
      (3) Model mean-score ordering (LiveCodeBench convention: order models by training overall mean),
      (4) Group mean-score ordering (escalate the group with lower 57-model training mean).
  - Quota-preserving group-stratified paired question-level bootstrap (2,000 draws, resampling
    within group A and group B independently so exact quota Q is preserved on every draw).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from leaderboard_audit import (
    decode_two_group_allocation,
    encode_contrast_permutation,
    pack_lehmer_bytes,
    unpack_lehmer_bytes,
)

DEFAULT_PARQUET_PATH = Path("/Users/abrichr/oa/scratch/livebench_confirm/leaderboard.parquet")
DEFAULT_OUT_JSON = SCRIPT_DIR.parent / "docs/eval_results/icml2027_v13_livebench_confirmation_dec2026.json"


def eval_allocation_per_question(
    inc_scores: np.ndarray,
    spec_scores: np.ndarray,
    is_a: np.ndarray,
    calls_a: float,
    calls_b: float,
) -> np.ndarray:
    n_a = float(is_a.sum())
    n_b = float((~is_a).sum())
    p = np.where(is_a, calls_a / n_a, calls_b / n_b)
    return inc_scores + p * (spec_scores - inc_scores)


def run_panel(df_shared: pd.DataFrame, models: list[str], cat_a: str, cat_b: str, seed: int) -> dict[str, object]:
    sub = df_shared[df_shared["category"].isin([cat_a, cat_b])].copy()
    assert sub["score"].isna().sum() == 0
    q_meta = sub[["question_id", "category", "task"]].drop_duplicates().copy()
    q_meta["hash"] = q_meta["question_id"].map(lambda q: hashlib.sha256(str(q).encode()).hexdigest())

    train_qids: set[str] = set()
    test_qids: set[str] = set()
    for _task, grp in q_meta.groupby("task"):
        ordered = grp.sort_values("hash")["question_id"].tolist()
        mid = len(ordered) // 2
        train_qids.update(ordered[:mid])
        test_qids.update(ordered[mid:])
    assert len(train_qids & test_qids) == 0

    piv = sub.pivot(index="question_id", columns="model", values="score")[models]
    train_list = sorted(train_qids)
    test_list = sorted(test_qids)
    cat_map = dict(zip(q_meta["question_id"], q_meta["category"]))

    train_is_a = np.array([cat_map[q] == cat_a for q in train_list], dtype=bool)
    test_is_a = np.array([cat_map[q] == cat_a for q in test_list], dtype=bool)
    Y_tr = piv.loc[train_list].to_numpy(dtype=float)
    Y_te = piv.loc[test_list].to_numpy(dtype=float)
    N_tr, M = Y_tr.shape
    N_te = Y_te.shape[0]
    n_te_a = int(test_is_a.sum())
    n_te_b = int((~test_is_a).sum())
    Q_te = N_te / 2.0

    # Exact Fraction contrasts for canonical tie-preserving Lehmer encoding
    tr_a = Y_tr[train_is_a].mean(axis=0)
    tr_b = Y_tr[~train_is_a].mean(axis=0)
    tr_all = Y_tr.mean(axis=0)
    contrasts_exact = [
        sum((Fraction(str(float(x))) for x in Y_tr[train_is_a, j]), Fraction(0)) / int(train_is_a.sum())
        - sum((Fraction(str(float(x))) for x in Y_tr[~train_is_a, j]), Fraction(0)) / int((~train_is_a).sum())
        for j in range(M)
    ]
    code_int, n_bits, _order = encode_contrast_permutation(contrasts_exact)
    packed_bytes = pack_lehmer_bytes(code_int, M)
    decoded_ranks = unpack_lehmer_bytes(packed_bytes, M)

    # Model mean-score ordering (LiveCodeBench convention): prioritize A iff overall_mean(spec) > overall_mean(inc)
    # Group mean-score ordering: prioritize the group with lower 57-model training mean accuracy
    group_mean_prior_a = bool(tr_a.mean() < tr_b.mean())

    stronger_pairs = [(i, j) for i in range(M) for j in range(M) if i != j and tr_all[j] > tr_all[i]]
    all_pairs = [(i, j) for i in range(M) for j in range(M) if i != j]

    idx_te_a = np.where(test_is_a)[0]
    idx_te_b = np.where(~test_is_a)[0]

    def evaluate_pairs(pairs: list[tuple[int, int]]) -> dict[str, object]:
        n_p = len(pairs)
        q_diffs = {k: np.zeros(N_te, dtype=float) for k in ("uniform", "incumbent_risk", "model_mean_order", "group_mean_order")}
        p_diffs: dict[str, list[float]] = {k: [] for k in q_diffs}

        for i, j in pairs:
            inc = Y_te[:, i]
            spec = Y_te[:, j]
            ca_bit, cb_bit = decode_two_group_allocation(decoded_ranks, i, j, n_te_a, n_te_b, Q_te)
            acc_bit = eval_allocation_per_question(inc, spec, test_is_a, ca_bit, cb_bit)

            acc_unif = eval_allocation_per_question(inc, spec, test_is_a, 0.5 * n_te_a, 0.5 * n_te_b)

            inc_prior_a = tr_a[i] < tr_b[i]
            ca_risk = min(float(n_te_a), Q_te) if inc_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_risk = eval_allocation_per_question(inc, spec, test_is_a, ca_risk, Q_te - ca_risk)

            # Model mean-score ordering (same convention as LiveCodeBench)
            model_mean_prior_a = tr_all[j] > tr_all[i]
            ca_mmean = min(float(n_te_a), Q_te) if model_mean_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_mmean = eval_allocation_per_question(inc, spec, test_is_a, ca_mmean, Q_te - ca_mmean)

            ca_gmean = min(float(n_te_a), Q_te) if group_mean_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_gmean = eval_allocation_per_question(inc, spec, test_is_a, ca_gmean, Q_te - ca_gmean)

            for name, base in [
                ("uniform", acc_unif),
                ("incumbent_risk", acc_risk),
                ("model_mean_order", acc_mmean),
                ("group_mean_order", acc_gmean),
            ]:
                d = acc_bit - base
                q_diffs[name] += d / n_p
                p_diffs[name].append(float(d.mean()) * 100.0)

        # Quota-preserving group-stratified paired question-level bootstrap (2,000 draws)
        rng = np.random.default_rng(seed)
        boot_a = rng.choice(idx_te_a, size=(2000, n_te_a), replace=True)
        boot_b = rng.choice(idx_te_b, size=(2000, n_te_b), replace=True)

        def summarize(name: str) -> dict[str, object]:
            a = np.array(p_diffs[name])
            qd = q_diffs[name]
            boot_means = (qd[boot_a].sum(axis=1) + qd[boot_b].sum(axis=1)) / N_te * 100.0
            ci = np.percentile(boot_means, [2.5, 97.5]).tolist()
            return {
                "mean_pp": round(float(a.mean()), 4),
                "median_pp": round(float(np.median(a)), 4),
                "ci95_stratified_question_bootstrap_pp": [round(ci[0], 4), round(ci[1], 4)],
                "wins": int((a > 1e-12).sum()),
                "ties": int((np.abs(a) <= 1e-12).sum()),
                "losses": int((a < -1e-12).sum()),
                "max_gain_pp": round(float(a.max()), 4),
            }

        return {
            "n_pairs": n_p,
            "vs_uniform": summarize("uniform"),
            "vs_incumbent_risk": summarize("incumbent_risk"),
            "vs_model_mean_order": summarize("model_mean_order"),
            "vs_group_mean_order": summarize("group_mean_order"),
        }

    return {
        "groups": [cat_a, cat_b],
        "tasks": sorted(q_meta["task"].unique().tolist()),
        "n_train_questions": N_tr,
        "n_test_questions": N_te,
        "train_question_ids": train_list,
        "test_question_ids": test_list,
        "test_group_sizes": {cat_a: n_te_a, cat_b: n_te_b},
        "quota_calls": Q_te,
        "optimal_report_bits": n_bits,
        "packed_bytes": len(packed_bytes),
        "packed_hex": packed_bytes.hex(),
        "lehmer_code": str(code_int),
        "train_group_means_pct": {cat_a: round(float(tr_a.mean() * 100), 2), cat_b: round(float(tr_b.mean() * 100), 2)},
        "group_mean_order_prioritizes": cat_a if group_mean_prior_a else cat_b,
        "primary_stronger_specialist_panel": evaluate_pairs(stronger_pairs),
        "secondary_all_ordered_pairs": evaluate_pairs(all_pairs),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="LiveBench 57-model 32-byte Lehmer codec validation.")
    parser.add_argument("--parquet", type=Path, default=DEFAULT_PARQUET_PATH, help="Path to LiveBench leaderboard parquet.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_JSON, help="Output JSON path.")
    args = parser.parse_args()

    parquet_sha256 = hashlib.sha256(args.parquet.read_bytes()).hexdigest()
    df = pd.read_parquet(args.parquet)
    m_counts = df.groupby("model")["question_id"].nunique()
    models = sorted(m_counts[m_counts >= 418].index.tolist())
    sub = df[df["model"].isin(models)].copy()
    sub = sub.sort_values("tstamp").drop_duplicates(["model", "question_id"], keep="last")
    q_cov = sub.groupby("question_id")["model"].nunique()
    shared_q = set(q_cov[q_cov == len(models)].index)
    df_shared = sub[sub["question_id"].isin(shared_q)].copy()

    out = {
        "meta": {
            "dataset": "livebench/model_judgment (data/leaderboard-00000-of-00001.parquet)",
            "parquet_sha256": parquet_sha256,
            "n_models": len(models),
            "models": models,
            "notes": "Zero missing or nonfinite scores; 256 duplicate coding rows resolved by latest tstamp. Raw extraction logs are not included in the judgment parquet.",
        },
        "disjoint_if_vs_language": run_panel(df_shared, models, "instruction_following", "language", seed=20261218),
        "coding_vs_language_with_lcb_overlap": run_panel(df_shared, models, "coding", "language", seed=20261217),
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    # Print concise summary
    for key in ("disjoint_if_vs_language", "coding_vs_language_with_lcb_overlap"):
        p = out[key]
        print(f"\n=== {key} ({p['groups']}, N_tr={p['n_train_questions']}, N_te={p['n_test_questions']}, {p['packed_bytes']}B) ===")
        for split_k in ("primary_stronger_specialist_panel", "secondary_all_ordered_pairs"):
            print(f"  [{split_k}] (n={p[split_k]['n_pairs']})")
            for comp in ("vs_uniform", "vs_incumbent_risk", "vs_model_mean_order", "vs_group_mean_order"):
                c = p[split_k][comp]
                print(f"    {comp:20s}: {c['mean_pp']:+7.4f} pp  CI={c['ci95_stratified_question_bootstrap_pp']}  W/T/L={c['wins']}/{c['ties']}/{c['losses']}  max={c['max_gain_pp']:+.2f}")


if __name__ == "__main__":
    main()
