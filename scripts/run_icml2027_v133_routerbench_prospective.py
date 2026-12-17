#!/usr/bin/env python3
"""Prospective preregistered confirmation of Theorem 2 (H=2 exact contrast permutation)
on official RouterBench 0-shot (withmartian/routerbench, routerbench_0shot.pkl).

Protocol preregistered in docs/eval_results/icml2027_v133_prospective_routerbench_protocol.md
(committed and pushed at 44a2a62 PRIOR to downloading routerbench_0shot.pkl):
  - M=11 LLMs sorted alphabetically.
  - Group A (Math & Code): GSM8K (eval_name == 'grade-school-math') + MBPP (eval_name == 'mbpp').
  - Group B (Commonsense): HellaSwag (eval_name == 'hellaswag') + WinoGrande (eval_name == 'winogrande').
  - Deterministic 50/50 within-eval_name split by sha256(str(sample_id)) ascending.
  - Exact Fraction contrasts encoded into canonical ceil(log2(11!)) = 26-bit (4-byte) packed
    Lehmer message via pack_lehmer_bytes / unpack_lehmer_bytes (zero training scores at decode).
  - Exact 50% quota, quota-preserving group-stratified 2,000-draw paired question bootstrap.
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

DEFAULT_PKL = Path("/Users/abrichr/oa/scratch/routerbench_confirm/routerbench_0shot.pkl")
DEFAULT_OUT = SCRIPT_DIR.parent / "docs/eval_results/icml2027_v133_routerbench_prospective_dec2026.json"

GROUP_A_EVALS = {"grade-school-math", "mbpp"}
GROUP_B_EVALS = {"hellaswag", "winogrande"}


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


def main() -> None:
    parser = argparse.ArgumentParser(description="Prospective RouterBench 0-shot 26-bit (4-byte) codec confirmation.")
    parser.add_argument("--pkl", type=Path, default=DEFAULT_PKL)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    pkl_sha256 = hashlib.sha256(args.pkl.read_bytes()).hexdigest()
    df = pd.read_pickle(args.pkl)

    # Identify the 11 model score columns (exclude metadata, responses, costs, oracle)
    skip = {"sample_id", "prompt", "eval_name", "oracle_model_to_route_to"}
    models = sorted(
        c for c in df.columns if c not in skip and "|model_response" not in c and "|total_cost" not in c
    )
    assert len(models) == 11, f"Expected 11 models, found {len(models)}: {models}"

    sub = df[df["eval_name"].isin(GROUP_A_EVALS | GROUP_B_EVALS)].copy()
    sub = sub.dropna(subset=models).copy()
    assert not sub[models].isna().any().any()
    sub["hash"] = sub["sample_id"].map(lambda s: hashlib.sha256(str(s).encode()).hexdigest())

    train_idx = []
    test_idx = []
    eval_counts = {}
    for ev, grp in sub.groupby("eval_name"):
        ordered = grp.sort_values("hash").index.tolist()
        mid = len(ordered) // 2
        train_idx.extend(ordered[:mid])
        test_idx.extend(ordered[mid:])
        eval_counts[str(ev)] = {"train": mid, "test": len(ordered) - mid}

    df_tr = sub.loc[train_idx]
    df_te = sub.loc[test_idx]
    train_is_a = df_tr["eval_name"].isin(GROUP_A_EVALS).to_numpy(dtype=bool)
    test_is_a = df_te["eval_name"].isin(GROUP_A_EVALS).to_numpy(dtype=bool)
    Y_tr = df_tr[models].to_numpy(dtype=float)
    Y_te = df_te[models].to_numpy(dtype=float)
    N_tr, M = Y_tr.shape
    N_te = Y_te.shape[0]
    n_te_a = int(test_is_a.sum())
    n_te_b = int((~test_is_a).sum())
    Q_te = N_te / 2.0

    # Exact Fraction contrasts -> 26-bit (4-byte) packed binary Lehmer message
    tr_a = Y_tr[train_is_a].mean(axis=0)
    tr_b = Y_tr[~train_is_a].mean(axis=0)
    tr_all = Y_tr.mean(axis=0)
    contrasts_exact = [
        sum((Fraction(str(float(x))) for x in Y_tr[train_is_a, j]), Fraction(0)) / int(train_is_a.sum())
        - sum((Fraction(str(float(x))) for x in Y_tr[~train_is_a, j]), Fraction(0)) / int((~train_is_a).sum())
        for j in range(M)
    ]
    code_int, n_bits, _order = encode_contrast_permutation(contrasts_exact)
    packed = pack_lehmer_bytes(code_int, M)
    decoded_ranks = unpack_lehmer_bytes(packed, M)
    assert len(packed) == 4 and n_bits == 26

    group_mean_prior_a = bool(tr_a.mean() < tr_b.mean())
    te_a = Y_te[test_is_a].mean(axis=0)
    te_b = Y_te[~test_is_a].mean(axis=0)

    stronger_pairs = [(i, j) for i in range(M) for j in range(M) if i != j and tr_all[j] > tr_all[i]]
    all_pairs = [(i, j) for i in range(M) for j in range(M) if i != j]

    idx_te_a = np.where(test_is_a)[0]
    idx_te_b = np.where(~test_is_a)[0]

    def evaluate_pairs(pairs: list[tuple[int, int]]) -> dict[str, object]:
        n_p = len(pairs)
        q_diffs = {k: np.zeros(N_te, dtype=float) for k in ("uniform", "incumbent_risk", "group_mean_order", "oracle_gap")}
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

            ca_gmean = min(float(n_te_a), Q_te) if group_mean_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_gmean = eval_allocation_per_question(inc, spec, test_is_a, ca_gmean, Q_te - ca_gmean)

            # Hindsight oracle on held-out test set
            oracle_prior_a = (te_a[j] - te_a[i]) > (te_b[j] - te_b[i])
            ca_ora = min(float(n_te_a), Q_te) if oracle_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_ora = eval_allocation_per_question(inc, spec, test_is_a, ca_ora, Q_te - ca_ora)

            for name, base in [
                ("uniform", acc_unif),
                ("incumbent_risk", acc_risk),
                ("group_mean_order", acc_gmean),
                ("oracle_gap", acc_ora),
            ]:
                d = acc_bit - base
                q_diffs[name] += d / n_p
                p_diffs[name].append(float(d.mean()) * 100.0)

        rng = np.random.default_rng(20261219)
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
            "vs_group_mean_order": summarize("group_mean_order"),
            "vs_hindsight_oracle": summarize("oracle_gap"),
        }

    out = {
        "meta": {
            "dataset": "withmartian/routerbench (routerbench_0shot.pkl)",
            "protocol_commit": "44a2a62698ab8b1def6b11176c2026043a767c00",
            "protocol_doc": "docs/eval_results/icml2027_v133_prospective_routerbench_protocol.md",
            "pkl_sha256": pkl_sha256,
            "note": "GSM8K is named 'grade-school-math' in routerbench_0shot.pkl.",
            "n_models": M,
            "models": models,
            "groups": {"A": sorted(GROUP_A_EVALS), "B": sorted(GROUP_B_EVALS)},
            "eval_counts": eval_counts,
            "n_train_questions": N_tr,
            "n_test_questions": N_te,
            "test_group_sizes": {"A_math_code": n_te_a, "B_commonsense": n_te_b},
            "quota_calls": Q_te,
            "optimal_report_bits": n_bits,
            "packed_bytes": len(packed),
            "packed_hex": packed.hex(),
            "lehmer_code": str(code_int),
            "train_group_means_pct": {"A_math_code": round(float(tr_a.mean() * 100), 2), "B_commonsense": round(float(tr_b.mean() * 100), 2)},
            "group_mean_order_prioritizes": "A_math_code" if group_mean_prior_a else "B_commonsense",
            "train_ids_sha256": hashlib.sha256("\n".join(sorted(str(x) for x in df_tr["sample_id"])).encode()).hexdigest(),
            "test_ids_sha256": hashlib.sha256("\n".join(sorted(str(x) for x in df_te["sample_id"])).encode()).hexdigest(),
        },
        "primary_stronger_specialist_panel": evaluate_pairs(stronger_pairs),
        "secondary_all_ordered_pairs": evaluate_pairs(all_pairs),
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
