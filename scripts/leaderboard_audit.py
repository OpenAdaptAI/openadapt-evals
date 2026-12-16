#!/usr/bin/env python3
"""leaderboard-audit: Executable audit & compact optimal-reporting CLI for AI leaderboards.

Implements:
1. Two-group optimal contrast-permutation codec (ceil(log2(M!)) bits via Lehmer code):
   encodes one permutation of M models by c_j = s_{j,A} - s_{j,B}, decoding the exact
   optimal two-group allocation for every ordered model pair (i, j) and every exact quota.
2. Exact assignment-ambiguity minimax regret (exact Fraction arithmetic) when a report
   exposes unlinked outcome vectors without group assignments.
3. Three-outcome maintenance verdict (Supported / Insufficient / Unresolved).

Example:
  python3 scripts/leaderboard_audit.py --demo-lcb
  python3 scripts/leaderboard_audit.py --scores scores.csv --group-col group --budget 0.50
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from fractions import Fraction
from pathlib import Path
from typing import Sequence


def encode_contrast_permutation(contrasts: Sequence[float]) -> tuple[int, int, list[int]]:
    """Encode M model contrasts c_j = s_{j,A} - s_{j,B} into a worst-case optimal
    ceil(log2(M!))-bit Lehmer code. Returns (code_int, n_bits, sorted_model_order)."""
    M = len(contrasts)
    if M <= 1:
        return 0, 0, list(range(M))
    # Stable sort ascending by contrast so higher rank => higher c_j (prioritize group A)
    order = sorted(range(M), key=lambda j: (contrasts[j], j))
    rank = [0] * M
    for pos, j in enumerate(order):
        rank[j] = pos
    # Lehmer code of rank permutation
    code = 0
    pool = list(range(M))
    for r in rank:
        idx = pool.index(r)
        code = code * len(pool) + idx
        pool.pop(idx)
    n_bits = math.ceil(math.log2(math.factorial(M)))
    return code, n_bits, order


def decode_contrast_permutation(code: int, M: int) -> list[int]:
    """Decode a ceil(log2(M!))-bit Lehmer code back into model ranks (higher rank => higher c_j)."""
    if M <= 1:
        return list(range(M))
    if code < 0 or code >= math.factorial(M):
        raise ValueError(f"Code {code} out of range [0, {M}! - 1]")
    digits = [0] * M
    rem = code
    for k in range(1, M + 1):
        digits[M - k] = rem % k
        rem //= k
    pool = list(range(M))
    ranks = []
    for d in digits:
        ranks.append(pool.pop(d))
    return ranks


def decode_two_group_allocation(
    ranks: Sequence[int], inc: int, spec: int, n_a: int, n_b: int, quota: float
) -> tuple[float, float]:
    """Given decoded contrast ranks, return exact optimal expected calls (x_A, x_B) for
    ordered pair (inc -> spec) at exact quota in [0, n_a + n_b]."""
    q = max(0.0, min(float(n_a + n_b), float(quota)))
    if ranks[spec] > ranks[inc]:
        x_a = min(float(n_a), q)
    else:
        x_a = max(0.0, q - float(n_b))
    return x_a, q - x_a


def exact_assignment_minimax_regret(
    gains: Sequence[int], n_a: int, n_b: int, quota: int
) -> dict[str, str]:
    """Exact Fraction minimax regret under unknown assignment of binary gain outcomes
    (e.g., c_spec - c_inc in {-1, 0, +1}) into groups of sizes (n_a, n_b) at exact quota."""
    vals = sorted(int(g) for g in gains)
    assert len(vals) == n_a + n_b
    s_min = sum(vals[:n_a])
    s_max = sum(vals[-n_a:])
    total = sum(vals)
    # Mean gain diff Delta = mean(A) - mean(B)
    delta_min = Fraction(s_min, n_a) - Fraction(total - s_min, n_b)
    delta_max = Fraction(s_max, n_a) - Fraction(total - s_max, n_b)
    x_lo = max(0, quota - n_b)
    x_hi = min(n_a, quota)
    if delta_min >= 0:
        return {"status": "Supported", "regret_fraction": "0", "regret_pp": "0.0000", "x_star": str(x_hi)}
    if delta_max <= 0:
        return {"status": "Supported", "regret_fraction": "0", "regret_pp": "0.0000", "x_star": str(x_lo)}
    L = -delta_min
    U = delta_max
    regret = Fraction(x_hi - x_lo, n_a + n_b) * (L * U) / (L + U)
    x_star = Fraction(x_lo * L + x_hi * U, L + U)
    return {
        "status": "Insufficient",
        "delta_min_pp": f"{float(delta_min) * 100:.4f}",
        "delta_max_pp": f"{float(delta_max) * 100:.4f}",
        "regret_fraction": f"{regret.numerator}/{regret.denominator}",
        "regret_pp": f"{float(regret) * 100:.4f}",
        "x_star": f"{x_star.numerator}/{x_star.denominator}",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Leaderboard routing audit & optimal permutation codec.")
    parser.add_argument("--demo-lcb", action="store_true", help="Run exact August Hard LiveCodeBench witness.")
    parser.add_argument("--scores", type=Path, help="CSV with group column and model accuracy/outcome columns.")
    parser.add_argument("--group-col", type=str, default="group")
    parser.add_argument("--budget", type=float, default=0.50)
    args = parser.parse_args()

    if args.demo_lcb:
        # 26 August Hard problems: GPT-4o mini 0/26, O4-Mini High 14/26 -> gains = [1]*14 + [0]*12
        res = exact_assignment_minimax_regret([1] * 14 + [0] * 12, n_a=13, n_b=13, quota=13)
        print(json.dumps({"demo": "LiveCodeBench August Hard (13+13, Q=13)", **res}, indent=2))
        return

    if not args.scores:
        parser.error("Provide --demo-lcb or --scores <path.csv>")

    with args.scores.open() as fh:
        rows = list(csv.DictReader(fh))
    groups = sorted({r[args.group_col] for r in rows})
    if len(groups) != 2:
        raise SystemExit(f"Two-group codec requires exactly 2 groups, found {groups}")
    model_cols = [c for c in rows[0].keys() if c != args.group_col]
    g_a, g_b = groups
    rows_a = [r for r in rows if r[args.group_col] == g_a]
    rows_b = [r for r in rows if r[args.group_col] == g_b]
    contrasts = [
        sum(float(r[m]) for r in rows_a) / len(rows_a) - sum(float(r[m]) for r in rows_b) / len(rows_b)
        for m in model_cols
    ]
    code, n_bits, order = encode_contrast_permutation(contrasts)
    print(
        json.dumps(
            {
                "groups": [g_a, g_b],
                "n_models": len(model_cols),
                "optimal_report_bits": n_bits,
                "lehmer_code": str(code),
                "models_ascending_contrast": [model_cols[j] for j in order],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
