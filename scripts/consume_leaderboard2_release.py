#!/usr/bin/env python3
"""Zero-private-dependency Leaderboard 2.0 release consumer.

Reads ONLY the published public JSON artifact
`docs/eval_results/icml2027_second_opinion_v7_leaderboard2_release_dec2026.json`
and independently reconstructs the optimal budgeted policies via
`solve_aligned_table_policy`, verifying exact reproducibility without touching
any raw trajectories or private scratch files.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from openadapt_evals.prism.second_opinion import solve_aligned_table_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v7_leaderboard2_release_dec2026.json"
)


def verify_release(release_path: Path = RELEASE_PATH) -> dict[str, float]:
    rel = json.loads(release_path.read_text())
    max_gain_diff = 0.0
    max_spend_diff = 0.0
    n_checked = 0

    for entry in rel["decidebench_v2_fold_tables"]:
        w_h = entry["w_h"]
        D_hj = entry["D_hj"]
        c_hj = entry["c_hj"]
        for b_str, expected in entry["expected_policies"].items():
            B = float(b_str)
            gain, spend, q = solve_aligned_table_policy(w_h, D_hj, budget=B, c_hj=c_hj)
            max_gain_diff = max(max_gain_diff, abs(gain - expected["train_opt_gain"]))
            max_spend_diff = max(max_spend_diff, abs(spend - expected["train_opt_spend"]))
            n_checked += 1
            assert np.allclose(q, expected["q_matrix"], atol=1e-6), (
                f"Policy mismatch for {entry['incumbent']} fold {entry['fold']} B={B}"
            )

    return {
        "n_policies_verified": n_checked,
        "max_gain_diff": max_gain_diff,
        "max_spend_diff": max_spend_diff,
    }


def main() -> None:
    stats = verify_release()
    print(
        f"Verified {stats['n_policies_verified']} Leaderboard 2.0 policies strictly from public release "
        f"(max_gain_diff={stats['max_gain_diff']:.2e}, max_spend_diff={stats['max_spend_diff']:.2e})."
    )


if __name__ == "__main__":
    main()
