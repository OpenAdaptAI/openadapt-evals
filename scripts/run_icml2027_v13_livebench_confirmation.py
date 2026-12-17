#!/usr/bin/env python3
"""Prespecified independent confirmation of Theorem 2 (H=2 exact contrast permutation)
on official LiveBench per-question scores (livebench/model_judgment, coding vs language).

PRESPECIFIED PROTOCOL (fixed BEFORE inspecting any model scores):
  - Dataset: livebench/model_judgment (data/leaderboard-00000-of-00001.parquet).
  - Panel: All models with complete coverage on the shared 418-question panel (>=418 unique
    question_ids; M=57 models), restricted to the two clean non-overlapping categories
    A = coding (128 questions) and B = language (240 questions), total 368 paired questions.
    Duplicate (model, question_id) rows (if any) are resolved by keeping the latest tstamp.
  - Split: Deterministic 50/50 stratified-by-task split using sha256(question_id) ascending:
    first half per task = train (184 questions: 64 coding, 120 language),
    second half per task = held-out test (184 questions: 64 coding, 120 language).
  - Report & Codec: Encode the M=57 training contrast vector c_j = s_{j,coding} - s_{j,language}
    into the canonical ceil(log2(57!)) = 255-bit Lehmer integer via leaderboard_audit.py,
    serialize it to an integer, and decode it back with ZERO training scores at decode time.
  - Exact quota: 50% (Q = 92 calls on 184 held-out questions).
  - Primary prespecified evaluation: Across all training-defined stronger-specialist ordered
    pairs (i -> j where train_overall(j) > train_overall(i)), compare the decoded 255-bit
    permutation policy against:
      (1) Uniform 50% allocation,
      (2) Incumbent-risk (escalate the group where incumbent i has lower training accuracy),
      (3) Mean-score ordering (escalate the group with lower 57-model training mean accuracy).
    Uncertainty: 2,000-draw paired question-level bootstrap 95% CIs (holding the 57-model
    panel and decoded 255-bit permutation fixed).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from leaderboard_audit import (
    decode_contrast_permutation,
    decode_two_group_allocation,
    encode_contrast_permutation,
)

PARQUET_PATH = Path("/Users/abrichr/oa/scratch/livebench_confirm/leaderboard.parquet")
OUT_JSON = SCRIPT_DIR.parent / "docs/eval_results/icml2027_v13_livebench_confirmation_dec2026.json"


def eval_allocation_per_question(
    inc_scores: np.ndarray,
    spec_scores: np.ndarray,
    is_a: np.ndarray,
    calls_a: float,
    calls_b: float,
) -> np.ndarray:
    """Expected accuracy contribution per question under exact allocation (calls_a, calls_b)."""
    n_a = float(is_a.sum())
    n_b = float((~is_a).sum())
    p_a = calls_a / n_a
    p_b = calls_b / n_b
    p = np.where(is_a, p_a, p_b)
    return inc_scores + p * (spec_scores - inc_scores)


def main() -> None:
    df = pd.read_parquet(PARQUET_PATH)
    # 1. Select the 57 models with >= 418 unique questions and their 418 shared questions
    m_counts = df.groupby("model")["question_id"].nunique()
    models = sorted(m_counts[m_counts >= 418].index.tolist())
    sub = df[df["model"].isin(models)].copy()
    sub = sub.sort_values("tstamp").drop_duplicates(["model", "question_id"], keep="last")
    q_cov = sub.groupby("question_id")["model"].nunique()
    shared_q = set(q_cov[q_cov == len(models)].index)
    sub = sub[sub["question_id"].isin(shared_q) & sub["category"].isin(["coding", "language"])].copy()

    # Verify zero nulls and exact balance
    assert sub["score"].isna().sum() == 0
    q_meta = sub[["question_id", "category", "task"]].drop_duplicates().copy()
    q_meta["hash"] = q_meta["question_id"].map(lambda q: hashlib.sha256(str(q).encode()).hexdigest())

    # 2. Deterministic 50/50 stratified-by-task split
    train_qids: set[str] = set()
    test_qids: set[str] = set()
    for task, grp in q_meta.groupby("task"):
        ordered = grp.sort_values("hash")["question_id"].tolist()
        mid = len(ordered) // 2
        train_qids.update(ordered[:mid])
        test_qids.update(ordered[mid:])
    assert len(train_qids & test_qids) == 0

    piv = sub.pivot(index="question_id", columns="model", values="score")[models]
    train_list = sorted(train_qids)
    test_list = sorted(test_qids)
    cat_map = dict(zip(q_meta["question_id"], q_meta["category"]))

    train_is_a = np.array([cat_map[q] == "coding" for q in train_list], dtype=bool)
    test_is_a = np.array([cat_map[q] == "coding" for q in test_list], dtype=bool)
    Y_tr = piv.loc[train_list].to_numpy(dtype=float)  # (N_tr, M)
    Y_te = piv.loc[test_list].to_numpy(dtype=float)   # (N_te, M)
    N_tr, M = Y_tr.shape
    N_te = Y_te.shape[0]
    n_te_a = int(test_is_a.sum())
    n_te_b = int((~test_is_a).sum())
    Q_te = N_te / 2.0  # 50% exact quota

    # 3. Training statistics & canonical 255-bit Lehmer codec (end-to-end encode -> int -> decode)
    tr_a = Y_tr[train_is_a].mean(axis=0)
    tr_b = Y_tr[~train_is_a].mean(axis=0)
    tr_all = Y_tr.mean(axis=0)
    contrasts = (tr_a - tr_b).tolist()
    code_int, n_bits, order = encode_contrast_permutation(contrasts)
    # Serialize to string and parse back to prove zero-score decode
    code_str = str(code_int)
    decoded_ranks = decode_contrast_permutation(int(code_str), M)
    # Mean-score baseline: prioritize the group with lower 57-model training mean accuracy
    mean_order_prioritizes_a = bool(tr_a.mean() < tr_b.mean())

    # 4. Evaluate all ordered pairs and stronger-specialist pairs on held-out questions
    stronger_pairs = [(i, j) for i in range(M) for j in range(M) if i != j and tr_all[j] > tr_all[i]]
    all_pairs = [(i, j) for i in range(M) for j in range(M) if i != j]

    def evaluate_pairs(pairs: list[tuple[int, int]]) -> dict[str, object]:
        # Accumulate per-question mean deltas across pairs for paired question-level bootstrap
        n_p = len(pairs)
        q_diff_unif = np.zeros(N_te, dtype=float)
        q_diff_risk = np.zeros(N_te, dtype=float)
        q_diff_mean = np.zeros(N_te, dtype=float)

        pair_unif = []
        pair_risk = []
        pair_mean = []
        for i, j in pairs:
            inc = Y_te[:, i]
            spec = Y_te[:, j]
            # 255-bit decoded policy
            ca_bit, cb_bit = decode_two_group_allocation(decoded_ranks, i, j, n_te_a, n_te_b, Q_te)
            acc_bit = eval_allocation_per_question(inc, spec, test_is_a, ca_bit, cb_bit)
            # Uniform 50%
            acc_unif = eval_allocation_per_question(inc, spec, test_is_a, 0.5 * n_te_a, 0.5 * n_te_b)
            # Incumbent-risk: prioritize group where incumbent has lower training score
            inc_prior_a = tr_a[i] < tr_b[i]
            ca_risk = min(float(n_te_a), Q_te) if inc_prior_a else max(0.0, Q_te - float(n_te_b))
            acc_risk = eval_allocation_per_question(inc, spec, test_is_a, ca_risk, Q_te - ca_risk)
            # Mean-score ordering
            ca_mean = min(float(n_te_a), Q_te) if mean_order_prioritizes_a else max(0.0, Q_te - float(n_te_b))
            acc_mean = eval_allocation_per_question(inc, spec, test_is_a, ca_mean, Q_te - ca_mean)

            du = acc_bit - acc_unif
            dr = acc_bit - acc_risk
            dm = acc_bit - acc_mean
            q_diff_unif += du / n_p
            q_diff_risk += dr / n_p
            q_diff_mean += dm / n_p
            pair_unif.append(float(du.mean()) * 100.0)
            pair_risk.append(float(dr.mean()) * 100.0)
            pair_mean.append(float(dm.mean()) * 100.0)

        rng = np.random.default_rng(20261217)
        idx = rng.integers(0, N_te, size=(2000, N_te))
        ci_unif = np.percentile(q_diff_unif[idx].mean(axis=1) * 100.0, [2.5, 97.5]).tolist()
        ci_risk = np.percentile(q_diff_risk[idx].mean(axis=1) * 100.0, [2.5, 97.5]).tolist()
        ci_mean = np.percentile(q_diff_mean[idx].mean(axis=1) * 100.0, [2.5, 97.5]).tolist()

        def stats(arr: list[float], ci: list[float]) -> dict[str, object]:
            a = np.array(arr)
            return {
                "mean_pp": round(float(a.mean()), 4),
                "median_pp": round(float(np.median(a)), 4),
                "ci95_question_bootstrap_pp": [round(ci[0], 4), round(ci[1], 4)],
                "wins": int((a > 1e-12).sum()),
                "ties": int((np.abs(a) <= 1e-12).sum()),
                "losses": int((a < -1e-12).sum()),
                "max_gain_pp": round(float(a.max()), 4),
            }

        return {
            "n_pairs": n_p,
            "vs_uniform": stats(pair_unif, ci_unif),
            "vs_incumbent_risk": stats(pair_risk, ci_risk),
            "vs_mean_order": stats(pair_mean, ci_mean),
        }

    out = {
        "meta": {
            "dataset": "livebench/model_judgment (data/leaderboard-00000-of-00001.parquet)",
            "protocol": "Prespecified before inspecting scores: M=57 complete-panel models, coding (128q) vs language (240q), deterministic 50/50 SHA-256 task-stratified split, canonical 255-bit Lehmer codec, 50% exact quota, 2,000-draw paired question bootstrap.",
            "n_models": M,
            "n_train_questions": N_tr,
            "n_test_questions": N_te,
            "test_group_sizes": {"coding": n_te_a, "language": n_te_b},
            "quota_calls": Q_te,
            "optimal_report_bits": n_bits,
            "lehmer_code": code_str,
            "mean_order_prioritizes": "coding" if mean_order_prioritizes_a else "language",
            "train_group_means_pct": {"coding": round(float(tr_a.mean() * 100), 2), "language": round(float(tr_b.mean() * 100), 2)},
        },
        "primary_stronger_specialist_panel": evaluate_pairs(stronger_pairs),
        "secondary_all_ordered_pairs": evaluate_pairs(all_pairs),
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
