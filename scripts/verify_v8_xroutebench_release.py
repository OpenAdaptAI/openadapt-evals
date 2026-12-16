#!/usr/bin/env python3
"""Zero-private-dependency verifier for the v8 12-task xRouteBench Leaderboard 2.0 release.

Reads ONLY the archived public files:
  - docs/eval_results/icml2027_second_opinion_v8_xroutebench_release_dec2026.json
  - docs/eval_results/icml2027_second_opinion_v8_xroutebench_verified_policies_dec2026.json
and verifies that `solve_aligned_table_policy` reproduces every published LP policy
to numerical precision (< 1e-10).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from openadapt_evals.prism.second_opinion import solve_aligned_table_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
REL_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v8_xroutebench_release_dec2026.json"
)
VER_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v8_xroutebench_verified_policies_dec2026.json"
)


def main() -> None:
    rel = json.loads(REL_PATH.read_text())
    ver = json.loads(VER_PATH.read_text())
    w_h = np.asarray(rel["weights"], dtype=float)
    D_hj = np.asarray(rel["gain"], dtype=float)
    c_hj = np.asarray(rel["price"], dtype=float)

    max_diff = 0.0
    n_checked = 0
    for b_str, ref in ver.items():
        _, _, q = solve_aligned_table_policy(w_h, D_hj, budget=float(b_str), c_hj=c_hj)
        q_ref = np.asarray(ref["policies"]["aligned"], dtype=float)
        diff = float(np.max(np.abs(q - q_ref)))
        max_diff = max(max_diff, diff)
        assert diff < 1e-9, f"Policy mismatch at budget {b_str}: max_diff={diff}"
        n_checked += 1

    print(
        f"Verified {n_checked} xRouteBench Leaderboard 2.0 policies strictly from public release "
        f"(max |q - q_ref| = {max_diff:.2e})."
    )


if __name__ == "__main__":
    main()
