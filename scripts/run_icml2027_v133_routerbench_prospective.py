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
DEFAULT_XROUTE_DIR = Path("/Users/abrichr/oa/scratch/second_opinion_empirical_20261215/data")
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
    parser.add_argument("--xroute-dir", type=Path, default=DEFAULT_XROUTE_DIR)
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

    # Compute literal registered substring filter sensitivity (mbpp, hellaswag, winogrande; drops grade-school-math)
    lit_a = {"mbpp"}
    lit_sub = df[df["eval_name"].isin(lit_a | GROUP_B_EVALS)].dropna(subset=models).copy()
    lit_sub["hash"] = lit_sub["sample_id"].map(lambda s: hashlib.sha256(str(s).encode()).hexdigest())
    l_tr_idx, l_te_idx = [], []
    for _ev, grp in lit_sub.groupby("eval_name"):
        ordered = grp.sort_values("hash").index.tolist()
        mid = len(ordered) // 2
        l_tr_idx.extend(ordered[:mid])
        l_te_idx.extend(ordered[mid:])
    ldf_tr, ldf_te = lit_sub.loc[l_tr_idx], lit_sub.loc[l_te_idx]
    l_tr_a = ldf_tr["eval_name"].isin(lit_a).to_numpy(dtype=bool)
    l_te_a = ldf_te["eval_name"].isin(lit_a).to_numpy(dtype=bool)
    lY_tr, lY_te = ldf_tr[models].to_numpy(dtype=float), ldf_te[models].to_numpy(dtype=float)
    lc_exact = [
        sum((Fraction(str(float(x))) for x in lY_tr[l_tr_a, j]), Fraction(0)) / int(l_tr_a.sum())
        - sum((Fraction(str(float(x))) for x in lY_tr[~l_tr_a, j]), Fraction(0)) / int((~l_tr_a).sum())
        for j in range(M)
    ]
    l_code, _lb, _lo = encode_contrast_permutation(lc_exact)
    l_packed = pack_lehmer_bytes(l_code, M)
    l_ranks = unpack_lehmer_bytes(l_packed, M)
    l_tr_m_a, l_tr_m_b, l_tr_all = lY_tr[l_tr_a].mean(axis=0), lY_tr[~l_tr_a].mean(axis=0), lY_tr.mean(axis=0)
    l_te_m_a, l_te_m_b = lY_te[l_te_a].mean(axis=0), lY_te[~l_te_a].mean(axis=0)
    l_n_te_a, l_n_te_b, l_Q = int(l_te_a.sum()), int((~l_te_a).sum()), len(lY_te) / 2.0
    l_gmean_a = bool(l_tr_m_a.mean() < l_tr_m_b.mean())
    l_du, l_dr, l_dg, l_ora_match, l_ora_reg = [], [], [], 0, []
    for i in range(M):
        for j in range(M):
            if i == j:
                continue
            ca, cb = decode_two_group_allocation(l_ranks, i, j, l_n_te_a, l_n_te_b, l_Q)
            ab = eval_allocation_per_question(lY_te[:, i], lY_te[:, j], l_te_a, ca, cb).mean() * 100.0
            ora_a = (l_te_m_a[j] - l_te_m_a[i]) > (l_te_m_b[j] - l_te_m_b[i])
            cao = min(float(l_n_te_a), l_Q) if ora_a else max(0.0, l_Q - float(l_n_te_b))
            ao = eval_allocation_per_question(lY_te[:, i], lY_te[:, j], l_te_a, cao, l_Q - cao).mean() * 100.0
            if abs(ca - cao) < 1e-9:
                l_ora_match += 1
            l_ora_reg.append(float(ao - ab))
            if l_tr_all[j] > l_tr_all[i]:
                au = eval_allocation_per_question(lY_te[:, i], lY_te[:, j], l_te_a, 0.5 * l_n_te_a, 0.5 * l_n_te_b).mean() * 100.0
                car = min(float(l_n_te_a), l_Q) if (l_tr_m_a[i] < l_tr_m_b[i]) else max(0.0, l_Q - float(l_n_te_b))
                ar = eval_allocation_per_question(lY_te[:, i], lY_te[:, j], l_te_a, car, l_Q - car).mean() * 100.0
                cag = min(float(l_n_te_a), l_Q) if l_gmean_a else max(0.0, l_Q - float(l_n_te_b))
                ag = eval_allocation_per_question(lY_te[:, i], lY_te[:, j], l_te_a, cag, l_Q - cag).mean() * 100.0
                l_du.append(float(ab - au))
                l_dr.append(float(ab - ar))
                l_dg.append(float(ab - ag))

    # Dynamically compute xRouteBench stem overlap & post-removal sensitivity from data
    import re
    import unicodedata

    def _norm_text(s: str) -> str:
        return " ".join(unicodedata.normalize("NFKC", str(s)).casefold().split())

    def _rb_stem(ev: str, prompt_val: object) -> str:
        # RouterBench stores prompt as a stringified Python list (e.g. "['5-shot...', 'actual question']").
        import ast

        val = prompt_val
        if isinstance(val, str) and val.startswith("[") and val.endswith("]"):
            try:
                val = ast.literal_eval(val)
            except Exception:
                pass
        if isinstance(val, (list, tuple)) and len(val) > 0:
            text = str(val[-1])
        else:
            text = str(val)
        return _norm_text(text)

    def _xr_stem(task: str, query: str) -> str:
        body = query.split("[User Query]")[-1]
        if task == "gsm8k":
            stem = body.split("Question:")[-1] if "Question:" in body else body
            return _norm_text(stem)
        if task == "mbpp":
            stem = body.split("Task:")[-1] if "Task:" in body else body
            stem = stem.split("Your code should pass")[0]
            return _norm_text(stem)
        return _norm_text(body)

    xr_overlap_block: dict[str, object]
    if args.xroute_dir.exists() and (args.xroute_dir / "train.parquet").exists():
        import pyarrow.parquet as pq

        xr_stems: dict[str, set[str]] = {"gsm8k": set(), "mbpp": set(), "hellaswag": set()}
        for split_name in ("train.parquet", "test.parquet"):
            tbl = pq.read_table(args.xroute_dir / split_name, columns=["task_name", "query"]).to_pylist()
            for r in tbl:
                t = r["task_name"]
                if t in xr_stems:
                    xr_stems[t].add(_xr_stem(t, r["query"]))

        is_overlap = []
        ov_counts = {"gsm8k": 0, "mbpp": 0, "hellaswag": 0, "winogrande": 0}
        for _idx, row in sub.iterrows():
            ev = row["eval_name"]
            st = _rb_stem(ev, row["prompt"])
            hit = False
            if ev == "grade-school-math" and st in xr_stems["gsm8k"]:
                hit = True
                ov_counts["gsm8k"] += 1
            elif ev == "mbpp" and st in xr_stems["mbpp"]:
                hit = True
                ov_counts["mbpp"] += 1
            elif ev == "hellaswag" and st in xr_stems["hellaswag"]:
                hit = True
                ov_counts["hellaswag"] += 1
            is_overlap.append(hit)
        sub_ov_mask = np.array(is_overlap, dtype=bool)
        ov_ids = set(sub.loc[sub_ov_mask, "sample_id"])
        df_tr_clean = df_tr[~df_tr["sample_id"].isin(ov_ids)]
        df_te_clean = df_te[~df_te["sample_id"].isin(ov_ids)]
        c_tr_a = df_tr_clean["eval_name"].isin(GROUP_A_EVALS).to_numpy(dtype=bool)
        c_te_a = df_te_clean["eval_name"].isin(GROUP_A_EVALS).to_numpy(dtype=bool)
        cY_tr, cY_te = df_tr_clean[models].to_numpy(dtype=float), df_te_clean[models].to_numpy(dtype=float)
        cc_exact = [
            sum((Fraction(str(float(x))) for x in cY_tr[c_tr_a, j]), Fraction(0)) / int(c_tr_a.sum())
            - sum((Fraction(str(float(x))) for x in cY_tr[~c_tr_a, j]), Fraction(0)) / int((~c_tr_a).sum())
            for j in range(M)
        ]
        c_code, _cb, _co = encode_contrast_permutation(cc_exact)
        c_packed = pack_lehmer_bytes(c_code, M)
        c_ranks = unpack_lehmer_bytes(c_packed, M)
        c_te_m_a, c_te_m_b = cY_te[c_te_a].mean(axis=0), cY_te[~c_te_a].mean(axis=0)
        c_n_te_a, c_n_te_b, c_Q = int(c_te_a.sum()), int((~c_te_a).sum()), len(cY_te) / 2.0
        c_ora_match, c_ora_reg = 0, []
        for i in range(M):
            for j in range(M):
                if i == j:
                    continue
                ca, cb = decode_two_group_allocation(c_ranks, i, j, c_n_te_a, c_n_te_b, c_Q)
                ab = eval_allocation_per_question(cY_te[:, i], cY_te[:, j], c_te_a, ca, cb).mean() * 100.0
                ora_a = (c_te_m_a[j] - c_te_m_a[i]) > (c_te_m_b[j] - c_te_m_b[i])
                cao = min(float(c_n_te_a), c_Q) if ora_a else max(0.0, c_Q - float(c_n_te_b))
                ao = eval_allocation_per_question(cY_te[:, i], cY_te[:, j], c_te_a, cao, c_Q - cao).mean() * 100.0
                if abs(ca - cao) < 1e-9:
                    c_ora_match += 1
                c_ora_reg.append(float(ao - ab))
        xr_overlap_block = {
            "shared_stems_total": int(sub_ov_mask.sum()),
            "breakdown": {
                "gsm8k": ov_counts["gsm8k"],
                "mbpp": ov_counts["mbpp"],
                "routerbench_train": int(df_tr["sample_id"].isin(ov_ids).sum()),
                "routerbench_test": int(df_te["sample_id"].isin(ov_ids).sum()),
            },
            "after_removing_overlaps": {
                "n_train": int(len(df_tr_clean)),
                "n_test": int(len(df_te_clean)),
                "packed_hex": c_packed.hex(),
                "ordered_pair_oracle_matches": f"{c_ora_match}/110",
                "mean_oracle_regret_pp": round(float(np.mean(c_ora_reg)), 4),
            },
        }
    else:
        xr_overlap_block = {"status": "xroute_dir_not_provided"}

    out["sensitivity_analyses"] = {
        "literal_substring_filter_without_gsm8k_alias": {
            "eval_names_matched": ["mbpp", "hellaswag", "winogrande"],
            "n_questions": int(len(lit_sub)),
            "packed_hex": l_packed.hex(),
            "primary_55_stronger_pairs": {
                "vs_uniform_pp": round(float(np.mean(l_du)), 4),
                "vs_uniform_wtl": [int(sum(x > 1e-12 for x in l_du)), int(sum(abs(x) <= 1e-12 for x in l_du)), int(sum(x < -1e-12 for x in l_du))],
                "vs_incumbent_risk_pp": round(float(np.mean(l_dr)), 4),
                "vs_group_mean_order_pp": round(float(np.mean(l_dg)), 4),
                "ordered_pair_oracle_matches": f"{l_ora_match}/110",
                "mean_oracle_regret_pp": round(float(np.mean(l_ora_reg)), 4),
            },
        },
        "xroutebench_stem_overlap": xr_overlap_block,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
