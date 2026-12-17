#!/usr/bin/env python3
"""leaderboard-audit: Executable audit & compact optimal-reporting CLI for AI leaderboards.

Implements:
1. Canonical two-group optimal contrast-permutation codec (ceil(log2(M!)) bits via Lehmer
   encoding of the rank-to-model permutation, matching verify_v13_lcb_codec.py bit-for-bit),
   using exact Fraction arithmetic on CSV inputs (preserving exact ties) and packed big-endian
   byte serialization (pack_lehmer_bytes / unpack_lehmer_bytes).
2. Exact assignment-ambiguity minimax regret (exact Fraction arithmetic, supporting both
   integer and fractional quotas such as 88.5 on 177 rows) when a report exposes unlinked
   outcome vectors without group assignments.
3. Fixed-support LP reweighting audit (via openadapt_evals.prism.second_opinion) emitting
   three-outcome maintenance verdicts (Supported / Insufficient / Unresolved).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from fractions import Fraction
from pathlib import Path
from typing import Sequence


def _to_fraction(val: int | float | str | Fraction) -> Fraction:
    if isinstance(val, Fraction):
        return val
    if isinstance(val, int):
        return Fraction(val)
    return Fraction(str(val).strip())


def encode_contrast_permutation(contrasts: Sequence[int | float | Fraction]) -> tuple[int, int, list[int]]:
    """Encode M model contrasts c_j = s_{j,A} - s_{j,B} into a worst-case optimal
    ceil(log2(M!))-bit canonical Lehmer code (rank-to-model permutation).
    Higher decoded rank => higher c_j (prioritize group A).
    Returns (code_int, n_bits, sorted_model_order)."""
    M = len(contrasts)
    if M <= 1:
        return 0, 0, list(range(M))
    order = sorted(range(M), key=lambda j: (contrasts[j], j))
    pool = list(range(M))
    code = 0
    for m in order:
        idx = pool.index(m)
        code = code * len(pool) + idx
        pool.pop(idx)
    n_bits = (math.factorial(M) - 1).bit_length()
    return code, n_bits, order


def decode_contrast_permutation(code: int, M: int) -> list[int]:
    """Decode a canonical ceil(log2(M!))-bit Lehmer code back into model ranks
    (ranks[m] in 0..M-1; higher rank => higher c_m). Matches verify_v13_lcb_codec.decode()."""
    if M <= 1:
        return list(range(M))
    if code < 0 or code >= math.factorial(M):
        raise ValueError(f"Code {code} out of range [0, {M}! - 1]")
    pool = list(range(M))
    ranks = [0] * M
    rem = code
    for t in range(M):
        idx, rem = divmod(rem, math.factorial(len(pool) - 1))
        ranks[pool.pop(idx)] = t
    return ranks


def pack_lehmer_bytes(code: int, M: int) -> bytes:
    """Pack a canonical Lehmer code into the minimum fixed-width byte length ceil(ceil(log2(M!))/8)."""
    if M <= 1:
        return b""
    if code < 0 or code >= math.factorial(M):
        raise ValueError(f"Code {code} out of range [0, {M}! - 1]")
    n_bits = (math.factorial(M) - 1).bit_length()
    n_bytes = (n_bits + 7) // 8
    return code.to_bytes(n_bytes, byteorder="big")


def unpack_lehmer_bytes(blob: bytes, M: int) -> list[int]:
    """Unpack a fixed-width big-endian byte message into decoded contrast ranks."""
    if M <= 1:
        return list(range(M))
    n_bits = (math.factorial(M) - 1).bit_length()
    n_bytes = (n_bits + 7) // 8
    if len(blob) != n_bytes:
        raise ValueError(f"Expected {n_bytes} bytes for M={M}, got {len(blob)}")
    code = int.from_bytes(blob, byteorder="big")
    return decode_contrast_permutation(code, M)


def decode_two_group_allocation(
    ranks: Sequence[int], inc: int, spec: int, n_a: int, n_b: int, quota: int | float | Fraction
) -> tuple[float | Fraction, float | Fraction]:
    """Given decoded contrast ranks, return exact optimal expected calls (x_A, x_B) for
    ordered pair (inc -> spec) at exact quota in [0, n_a + n_b]. Preserves Fraction if passed."""
    if isinstance(quota, Fraction):
        if not (n_a > 0 and n_b > 0 and Fraction(0) <= quota <= Fraction(n_a + n_b)):
            raise ValueError("Invalid group sizes or quota")
        if ranks[spec] > ranks[inc]:
            x_a = min(Fraction(n_a), quota)
        else:
            x_a = max(Fraction(0), quota - n_b)
        return x_a, quota - x_a
    q = float(quota)
    if not (n_a > 0 and n_b > 0 and 0.0 <= q <= float(n_a + n_b)):
        raise ValueError("Invalid group sizes or quota")
    if ranks[spec] > ranks[inc]:
        x_a_f = min(float(n_a), q)
    else:
        x_a_f = max(0.0, q - float(n_b))
    return x_a_f, q - x_a_f


def exact_assignment_minimax_regret(
    gains: Sequence[int | float | str | Fraction],
    n_a: int,
    n_b: int,
    quota: int | float | str | Fraction,
    tol: float = 0.0,
) -> dict[str, str]:
    """Exact Fraction minimax regret under unknown assignment of gain outcomes
    into groups of sizes (n_a, n_b) at exact quota (integer or fractional)."""
    q = _to_fraction(quota)
    if not (n_a > 0 and n_b > 0 and Fraction(0) <= q <= Fraction(n_a + n_b)):
        raise ValueError("Invalid group sizes or quota")
    vals = sorted(_to_fraction(g) for g in gains)
    if len(vals) != n_a + n_b:
        raise ValueError(f"Expected {n_a + n_b} gains, got {len(vals)}")
    s_min = sum(vals[:n_a], Fraction(0))
    s_max = sum(vals[-n_a:], Fraction(0))
    total = sum(vals, Fraction(0))
    delta_min = s_min / n_a - (total - s_min) / n_b
    delta_max = s_max / n_a - (total - s_max) / n_b
    x_lo = max(Fraction(0), q - n_b)
    x_hi = min(Fraction(n_a), q)
    if x_lo == x_hi:
        return {
            "status": "Supported",
            "delta_min_pp": f"{float(delta_min) * 100:.4f}",
            "delta_max_pp": f"{float(delta_max) * 100:.4f}",
            "regret_fraction": "0",
            "regret_pp": "0.0000",
            "x_star": f"{x_lo.numerator}/{x_lo.denominator}" if x_lo.denominator != 1 else str(x_lo.numerator),
        }
    if delta_min >= 0:
        return {
            "status": "Supported",
            "delta_min_pp": f"{float(delta_min) * 100:.4f}",
            "delta_max_pp": f"{float(delta_max) * 100:.4f}",
            "regret_fraction": "0",
            "regret_pp": "0.0000",
            "x_star": f"{x_hi.numerator}/{x_hi.denominator}" if x_hi.denominator != 1 else str(x_hi.numerator),
        }
    if delta_max <= 0:
        return {
            "status": "Supported",
            "delta_min_pp": f"{float(delta_min) * 100:.4f}",
            "delta_max_pp": f"{float(delta_max) * 100:.4f}",
            "regret_fraction": "0",
            "regret_pp": "0.0000",
            "x_star": f"{x_lo.numerator}/{x_lo.denominator}" if x_lo.denominator != 1 else str(x_lo.numerator),
        }
    L = -delta_min
    U = delta_max
    regret = (x_hi - x_lo) / (n_a + n_b) * (L * U) / (L + U)
    x_star = (x_lo * L + x_hi * U) / (L + U)
    status = "Supported" if float(regret) <= tol else "Insufficient"
    regret_pct = float(regret) * 100.0
    regret_pp_str = f"{regret_pct:.6g}" if 0.0 < regret_pct < 1e-3 else f"{regret_pct:.4f}"
    return {
        "status": status,
        "delta_min_pp": f"{float(delta_min) * 100:.4f}",
        "delta_max_pp": f"{float(delta_max) * 100:.4f}",
        "regret_fraction": f"{regret.numerator}/{regret.denominator}",
        "regret_pp": regret_pp_str,
        "x_star": f"{x_star.numerator}/{x_star.denominator}",
    }


def _normalize_csv_scores(
    rows: list[dict[str, str]], model_cols: list[str], score_scale: str = "auto"
) -> tuple[dict[str, list[Fraction]], str]:
    """Parse CSV model columns as exact Fractions and normalize to [0, 1] scale."""
    raw: dict[str, list[Fraction]] = {m: [_to_fraction(r[m]) for r in rows] for m in model_cols}
    all_vals = [v for vs in raw.values() for v in vs]
    max_v = max(all_vals)
    min_v = min(all_vals)
    if min_v < 0:
        raise ValueError(f"Negative score {min_v} not allowed")
    if score_scale == "unit":
        if max_v > 1:
            raise ValueError(f"Score {max_v} exceeds 1.0 under --score-scale=unit")
        return raw, "unit"
    if score_scale == "percent":
        if max_v > 100:
            raise ValueError(f"Score {max_v} exceeds 100 under --score-scale=percent")
        return {m: [v / 100 for v in vs] for m, vs in raw.items()}, "percent"
    # auto
    if max_v <= 1:
        return raw, "unit"
    if max_v <= 100:
        return {m: [v / 100 for v in vs] for m, vs in raw.items()}, "percent"
    raise ValueError(f"Score {max_v} exceeds 100; pass valid unit [0,1] or percent [0,100] scores")


def run_reweighting_audit(
    rows: list[dict[str, str]],
    group_col: str,
    incumbent: str,
    specialist: str,
    budget_frac: float,
    delta: float,
    tol: float,
    score_scale: str = "auto",
) -> dict[str, object]:
    """Run fixed-support LP reweighting audit preserving overall model means and group masses."""
    try:
        import numpy as np
        repo_root = Path(__file__).resolve().parent.parent
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from openadapt_evals.prism.second_opinion import identifiability_certificate_interval
    except Exception as exc:
        return {"status": "Unresolved", "reason": f"LP solver unavailable: {exc}"}

    n = len(rows)
    groups = sorted({r[group_col] for r in rows})
    if len(groups) != 2:
        return {"status": "Unresolved", "reason": f"Expected 2 groups, found {len(groups)}"}
    g_a, g_b = groups
    norm, detected_scale = _normalize_csv_scores(rows, [incumbent, specialist], score_scale=score_scale)
    inc_v = np.array([float(v) for v in norm[incumbent]], dtype=float)
    spec_v = np.array([float(v) for v in norm[specialist]], dtype=float)
    is_a = np.array([1.0 if r[group_col] == g_a else 0.0 for r in rows], dtype=float)
    is_b = 1.0 - is_a
    n_a, n_b = float(is_a.sum()), float(is_b.sum())
    if n_a <= 0 or n_b <= 0:
        return {"status": "Unresolved", "reason": "Empty group"}

    budget_frac_exact = _to_fraction(budget_frac) if not isinstance(budget_frac, Fraction) else budget_frac
    if not (Fraction(0) <= budget_frac_exact <= Fraction(1)):
        raise ValueError(f"budget_frac must lie in [0, 1], got {budget_frac}")
    if not (0.0 <= delta <= 1.0):
        raise ValueError(f"delta must lie in [0, 1], got {delta}")
    gains = spec_v - inc_v
    q_exact = budget_frac_exact * n
    x_hi_exact = min(Fraction(int(n_a)), q_exact)
    x_lo_exact = max(Fraction(0), q_exact - int(n_b))
    if x_hi_exact == x_lo_exact:
        return {"status": "Supported", "score_scale": detected_scale, "regret_lb_pp": 0.0, "center_margin_pp": 0.0}

    # Scale-invariant contrast vector (multiplying by positive width x_hi - x_lo preserves common-optimum question)
    width = float(x_hi_exact - x_lo_exact)
    v_unit = gains * is_a / n_a - gains * is_b / n_b
    if float(v_unit.mean()) < 0.0:
        v_unit = -v_unit
    A = np.column_stack([np.ones(n), is_a, inc_v, spec_v])
    margin_u, min_u, _max_u, _z_star = identifiability_certificate_interval(A, v_unit, delta=delta)
    margin = float(margin_u) * width
    min_val = float(min_u) * width
    d_e = (margin - min_val) / delta if delta > 0.0 else 0.0
    regret_lb = max(0.0, -min_val / 2.0)
    crit_delta = None if d_e <= 0.0 else margin / d_e
    scale_ref = max(abs(margin), delta * abs(d_e), 1e-300)
    if min_val >= 1e-11 * scale_ref or (d_e == 0.0 and min_val >= 0.0):
        status = "Supported"
    elif min_val < -1e-11 * scale_ref:
        status = "Insufficient" if regret_lb > tol else "Unresolved"
    else:
        # Within numerical uncertainty band around 0: never certify Supported without an exact proof
        status = "Unresolved"
    return {
        "status": status,
        "score_scale": detected_scale,
        "groups": [g_a, g_b],
        "delta": delta,
        "tol": tol,
        "center_margin_pp": margin * 100.0,
        "min_value_pp": min_val * 100.0,
        "regret_lb_pp": regret_lb * 100.0,
        "critical_delta_star": None if crit_delta is None else float(crit_delta),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Leaderboard routing audit & optimal permutation codec.")
    parser.add_argument("--demo-lcb", action="store_true", help="Run exact August Hard LiveCodeBench witness.")
    parser.add_argument("--scores", type=Path, help="CSV with group column and model accuracy/outcome columns.")
    parser.add_argument("--group-col", type=str, default="group")
    parser.add_argument("--budget", type=str, default="0.50", help="Exact escalation quota fraction in [0, 1].")
    parser.add_argument("--score-scale", choices=["auto", "unit", "percent"], default="auto")
    parser.add_argument("--mode", choices=["codec", "assignment", "reweight"], default="codec")
    parser.add_argument("--incumbent", type=str, default=None, help="Incumbent model column name.")
    parser.add_argument("--specialist", type=str, default=None, help="Specialist model column name.")
    parser.add_argument("--delta", type=float, default=0.50, help="Reweighting radius delta in [0, 1].")
    parser.add_argument("--tol", type=float, default=0.0, help="Regret tolerance tau (in accuracy units, e.g. 0.001).")
    args = parser.parse_args()

    budget_frac = _to_fraction(args.budget)
    if not (Fraction(0) <= budget_frac <= Fraction(1)):
        raise SystemExit(f"--budget must lie in [0, 1], got {args.budget}")

    if args.demo_lcb:
        res = exact_assignment_minimax_regret([1] * 14 + [0] * 12, n_a=13, n_b=13, quota=budget_frac * 26, tol=args.tol)
        print(json.dumps({"demo": f"LiveCodeBench August Hard (13+13, B={budget_frac})", **res}, indent=2))
        return

    if not args.scores:
        parser.error("Provide --demo-lcb or --scores <path.csv>")

    with args.scores.open() as fh:
        rows = list(csv.DictReader(fh))
    groups = sorted({r[args.group_col] for r in rows})
    if len(groups) != 2:
        raise SystemExit(f"Two-group audit requires exactly 2 groups, found {groups}")
    model_cols = [c for c in rows[0].keys() if c != args.group_col]
    g_a, g_b = groups
    idx_a = [k for k, r in enumerate(rows) if r[args.group_col] == g_a]
    idx_b = [k for k, r in enumerate(rows) if r[args.group_col] == g_b]

    if args.mode == "reweight":
        inc = args.incumbent or model_cols[0]
        spec = args.specialist or model_cols[1]
        out = run_reweighting_audit(
            rows, args.group_col, inc, spec, budget_frac, args.delta, args.tol, score_scale=args.score_scale
        )
        print(json.dumps(out, indent=2))
        return

    norm, detected_scale = _normalize_csv_scores(rows, model_cols, score_scale=args.score_scale)
    contrasts = [
        sum((norm[m][k] for k in idx_a), Fraction(0)) / len(idx_a)
        - sum((norm[m][k] for k in idx_b), Fraction(0)) / len(idx_b)
        for m in model_cols
    ]
    code, n_bits, order = encode_contrast_permutation(contrasts)
    packed = pack_lehmer_bytes(code, len(model_cols))
    ranks = unpack_lehmer_bytes(packed, len(model_cols))
    payload: dict[str, object] = {
        "score_scale": detected_scale,
        "groups": [g_a, g_b],
        "group_sizes": [len(idx_a), len(idx_b)],
        "budget_fraction": str(budget_frac),
        "n_models": len(model_cols),
        "optimal_report_bits": n_bits,
        "packed_bytes": len(packed),
        "packed_hex": packed.hex(),
        "lehmer_code": str(code),
        "models_ascending_contrast": [model_cols[j] for j in order],
    }
    if args.mode == "assignment" or (args.incumbent and args.specialist):
        inc_name = args.incumbent or model_cols[0]
        spec_name = args.specialist or model_cols[1]
        inc_idx = model_cols.index(inc_name)
        spec_idx = model_cols.index(spec_name)
        quota_exact = budget_frac * len(rows)
        gains = [norm[spec_name][k] - norm[inc_name][k] for k in range(len(rows))]
        payload["assignment_audit"] = exact_assignment_minimax_regret(
            gains, n_a=len(idx_a), n_b=len(idx_b), quota=quota_exact, tol=args.tol
        )
        x_a, x_b = decode_two_group_allocation(ranks, inc_idx, spec_idx, len(idx_a), len(idx_b), quota_exact)
        payload["decoded_allocation"] = {
            "incumbent": inc_name,
            "specialist": spec_name,
            "calls_A": str(x_a) if isinstance(x_a, Fraction) else x_a,
            "calls_B": str(x_b) if isinstance(x_b, Fraction) else x_b,
        }
    print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
