#!/usr/bin/env python3
"""ICML 2027 v6 archival runner: SWE-bench Verified conditional pricing &
DecideBench v2 real-latency Theorem 2 breaking (with & without Claude Opus).

Zero paid API spend; offline replay on public evaluation logs.
Outputs: docs/eval_results/icml2027_second_opinion_v6_swebench_decidebench_dec2026.json
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v6_swebench_decidebench_dec2026.json"
)
SWE_DATA_PATH = Path("/Users/abrichr/oa/scratch/second_opinion_v51_pilot/swe_data.json")
TABLES_PY_PATH = Path("/Users/abrichr/oa/scratch/second_opinion_empirical_20261215/tables.py")
DECIDE_BOOT_PATH = (
    REPO_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v6_decidebench_dec2026.json"
)


def _run_swebench(seed: int = 2027, n_boot: int = 5000) -> dict[str, Any]:
    raw = json.loads(SWE_DATA_PATH.read_text())
    rows = raw["rows"]  # 500 x 3 x [resolved, api_calls, cost]
    names = ["DeepSeek V3.2", "GPT-5.2", "GPT-5 mini"]
    n = len(rows)
    assert n == 500
    # Shape: (3, 500, 3)
    arr = np.array(rows, dtype=float).transpose(1, 0, 2)
    rng = np.random.default_rng(seed)

    pairs_order = [(2, 1), (2, 0), (0, 1), (0, 2), (1, 0), (1, 2)]
    results = []
    for i, j in pairs_order:
        a = arr[i]  # (500, 3): resolved, calls, cost
        b = arr[j]
        # Deterministic lexical tie-break by original issue ID order
        order = sorted(range(n), key=lambda t: (-a[t, 1], t))
        top100 = order[:100]
        bot100 = order[-100:]

        def _stats(idxs: list[int]) -> dict[str, Any]:
            rescued = int(np.sum((b[idxs, 0] > a[idxs, 0])))
            regressed = int(np.sum((b[idxs, 0] < a[idxs, 0])))
            cost = float(np.sum(b[idxs, 2]))
            return {
                "cost": round(cost, 6),
                "rescued": rescued,
                "regressed": regressed,
                "net": rescued - regressed,
            }

        def _tie_avg(direction: int) -> dict[str, float]:
            z = order if direction == 1 else list(reversed(order))
            cutoff = a[z[99], 1]
            above = [t for t in z if direction * (a[t, 1] - cutoff) > 0]
            tied = [t for t in z if a[t, 1] == cutoff]
            frac = (100 - len(above)) / len(tied)
            v = _stats(above)
            w = _stats(tied)
            return {k: round(v[k] + frac * w[k], 6) for k in ("cost", "rescued", "regressed", "net")}

        all_s = _stats(order)
        hi = _stats(top100)
        lo = _stats(bot100)
        forecast = all_s["cost"] / 5.0
        overspend_pct = 100.0 * (hi["cost"] / forecast - 1.0)
        high_gain_pp = 100.0 * hi["net"] / n
        unif_eq_count_pp = 100.0 * (all_s["net"] / 5.0) / n
        unif_eq_cost_pp = 100.0 * (all_s["net"] * (hi["cost"] / all_s["cost"])) / n

        # 5,000-resample instance-level paired bootstrap for fixed top-100 mask
        # AND full re-ranking bootstrap (re-selecting top-100 inside each resample)
        boot_overspend = np.empty(n_boot, dtype=float)
        boot_high_gain = np.empty(n_boot, dtype=float)
        boot_eq_count_diff = np.empty(n_boot, dtype=float)
        boot_eq_cost_diff = np.empty(n_boot, dtype=float)

        a_res, a_calls, b_res, b_cost = a[:, 0], a[:, 1], b[:, 0], b[:, 2]
        net_vec = b_res - a_res
        for r in range(n_boot):
            idx = rng.integers(0, n, size=n)
            # Exact lexical tie-breaking matching the point-estimate rule
            c_r = a_calls[idx]
            top_pos = np.lexsort((idx, -c_r))[:100]
            top_idx = idx[top_pos]
            tot_cost = float(np.sum(b_cost[idx]))
            hi_cost = float(np.sum(b_cost[top_idx]))
            tot_net = float(np.sum(net_vec[idx]))
            hi_net = float(np.sum(net_vec[top_idx]))
            fc = tot_cost / 5.0
            boot_overspend[r] = 100.0 * (hi_cost / fc - 1.0) if fc > 0 else 0.0
            hg = 100.0 * hi_net / n
            uc = 100.0 * (tot_net / 5.0) / n
            us = 100.0 * (tot_net * (hi_cost / tot_cost)) / n if tot_cost > 0 else 0.0
            boot_high_gain[r] = hg
            boot_eq_count_diff[r] = hg - uc
            boot_eq_cost_diff[r] = hg - us

        def _ci(arr_b: np.ndarray) -> list[float]:
            lo_q, hi_q = np.percentile(arr_b, [2.5, 97.5])
            return [round(float(lo_q), 3), round(float(hi_q), 3)]

        results.append(
            {
                "first": names[i],
                "partner": names[j],
                "first_resolved": int(np.sum(a[:, 0])),
                "partner_resolved": int(np.sum(b[:, 0])),
                "first_total_cost_usd": round(float(np.sum(a[:, 2])), 4),
                "partner_total_cost_usd": round(float(np.sum(b[:, 2])), 4),
                "forecast_cost_usd": round(forecast, 4),
                "high_top100": hi,
                "low_bot100": lo,
                "cost_spread_ratio": round(hi["cost"] / lo["cost"], 3),
                "overspend_pct": round(overspend_pct, 2),
                "overspend_pct_ci95": _ci(boot_overspend),
                "high_gain_pp": round(high_gain_pp, 3),
                "high_gain_pp_ci95": _ci(boot_high_gain),
                "uniform_equal_count_pp": round(unif_eq_count_pp, 3),
                "uniform_equal_cost_pp": round(unif_eq_cost_pp, 3),
                "targeted_minus_unif_eq_count_pp": round(high_gain_pp - unif_eq_count_pp, 3),
                "targeted_minus_unif_eq_count_ci95": _ci(boot_eq_count_diff),
                "targeted_minus_unif_eq_cost_pp": round(high_gain_pp - unif_eq_cost_pp, 3),
                "targeted_minus_unif_eq_cost_ci95": _ci(boot_eq_cost_diff),
                "high_tie_average": _tie_avg(1),
                "low_tie_average": _tie_avg(-1),
            }
        )

    return {
        "n_issues": n,
        "runs": raw["runs"],
        "blob_sha1": raw["sha"],
        "n_boot": n_boot,
        "pairs": results,
    }


def _upper_concave_hull(pts: list[tuple[float, float, str]]) -> list[tuple[float, float, str]]:
    pts_s = sorted(pts, key=lambda p: (p[0], -p[1]))
    h: list[tuple[float, float, str]] = []
    for p in pts_s:
        if h and (abs(p[0] - h[-1][0]) < 1e-12 or p[1] <= h[-1][1] + 1e-10):
            continue
        while len(h) > 1:
            x, y, _ = h[-2]
            w, z, _ = h[-1]
            if (z - y) * (p[0] - w) > (p[1] - z) * (w - x) + 1e-10:
                break
            h.pop()
        h.append(p)
    return h


def _eval_hull(h: list[tuple[float, float, str]], budget: float) -> float:
    for i in range(1, len(h)):
        if h[i][0] >= budget:
            x, y, _ = h[i - 1]
            u, v, _ = h[i]
            return y + (budget - x) / (u - x) * (v - y)
    return h[-1][1]


def _run_decidebench_latency() -> dict[str, Any]:
    raw = json.loads(
        subprocess.check_output(
            [sys.executable, "-S", "-B", str(TABLES_PY_PATH), "decide"],
            text=True,
        )
    )
    gold: str = raw["gold"]
    n = len(gold)
    models = {k: v for k, v in raw.items() if k not in ("gold", "pair", "cat")}
    budgets = [100, 200, 500, 900]

    def _compute(omit_opus: bool) -> dict[str, Any]:
        ids = [k for k in sorted(models) if (not omit_opus) or ("opus" not in k)]
        out: dict[str, Any] = {}
        for mid in ids:
            keys, x_str, _ = models[mid]
            if "x" in x_str:
                continue
            y = [1 if keys[i] == gold[i] else 0 for i in range(n)]

            def _stats_bits(bits: list[int]) -> tuple[list[int], list[int]]:
                cnt = [0, 0]
                corr = [0, 0]
                for i, b in enumerate(bits):
                    cnt[b] += 1
                    corr[b] += y[i]
                err = [min(corr[s], cnt[s] - corr[s]) for s in (0, 1)]
                return cnt, err

            x_bits = [int(ch) for ch in x_str]
            counts, e = _stats_bits(x_bits)
            menu = []
            for k in ids:
                if k == mid:
                    continue
                k_keys, _, k_lat = models[k]
                k_bits = [1 if keys[i] == k_keys[i] else 0 for i in range(n)]
                _, r_vec = _stats_bits(k_bits)
                w = [0.0, 0.0]
                for i in range(n):
                    w[x_bits[i]] += k_lat[i] / n
                menu.append({"k": k, "R": r_vec[0] + r_vec[1], "w": w, "mean": w[0] + w[1]})

            def _solve(cond: bool) -> dict[str, Any]:
                all_pts: list[tuple[float, float, str]] = [(0.0, 0.0, "stop")]
                single_hulls = []
                for m in menu:
                    a_c, b_c = m["w"] if cond else [counts[0] / n * m["mean"], counts[1] / n * m["mean"]]
                    pts = [
                        (a_c, float(e[0] - m["R"]), f"{m['k']} 0"),
                        (b_c, float(e[1] - m["R"]), f"{m['k']} 1"),
                        (a_c + b_c, float(e[0] + e[1] - m["R"]), f"{m['k']} all"),
                    ]
                    single_hulls.append(_upper_concave_hull([(0.0, 0.0, "stop")] + pts))
                    all_pts.extend(pts)
                if cond:
                    for m1 in menu:
                        for m2 in menu:
                            if m1["k"] != m2["k"]:
                                all_pts.append(
                                    (
                                        m1["w"][0] + m2["w"][1],
                                        float(e[0] + e[1] - m1["R"] - m2["R"]),
                                        f"{m1['k']}+{m2['k']}",
                                    )
                                )
                h = _upper_concave_hull(all_pts)
                gaps = {}
                for b in budgets:
                    best_s = max(_eval_hull(sh, b) for sh in single_hulls)
                    gaps[str(b)] = round((_eval_hull(h, b) - best_s) * 100.0 / n, 4)
                return {"hull": [[round(p[0], 4), round(p[1], 4), p[2]] for p in h], "gaps_pp": gaps}

            out[mid] = {
                "counts": counts,
                "errors": e,
                "nominal_mean_price": _solve(False),
                "conditional_state_price": _solve(True),
            }
        return out

    all_res = _compute(omit_opus=False)
    no_opus_res = _compute(omit_opus=True)

    def _summarize(res: dict[str, Any]) -> dict[str, Any]:
        summ = {}
        for mode in ("nominal_mean_price", "conditional_state_price"):
            by_b = {}
            for b in budgets:
                vals = [v[mode]["gaps_pp"][str(b)] for v in res.values()]
                pos = [g for g in vals if g > 1e-6]
                by_b[str(b)] = {
                    "n_breaking": len(pos),
                    "n_total": len(vals),
                    "max_gap_pp": round(max(vals), 4) if vals else 0.0,
                    "mean_pos_gap_pp": round(float(np.mean(pos)), 4) if pos else 0.0,
                }
            summ[mode] = by_b
        return summ

    # REAX 1 nominal 100 ms mixture actual conditional latency check
    reax = all_res["reax-1"]
    op_lat = models["claude-opus-4-8"][2]
    reax_bits = models["reax-1"][1]
    op_low_cond = sum(op_lat[i] for i in range(n) if reax_bits[i] == "0") / n
    _, op_pt, drex_pt = reax["nominal_mean_price"]["hull"][:3]
    p_mix = (100.0 - op_pt[0]) / (drex_pt[0] - op_pt[0])
    reax_actual_ms = (1.0 - p_mix) * op_low_cond + p_mix * drex_pt[0]

    # True 225-pair-cluster bootstrap (2,000 draws, seed 2027) for Jev 1.14 @ 900 ms
    pair_ids = raw["pair"]
    uniq_pairs = sorted(set(pair_ids))
    pair_to_rows = {pid: [i for i, p in enumerate(pair_ids) if p == pid] for pid in uniq_pairs}
    n_pairs = len(uniq_pairs)
    rng_b = np.random.default_rng(2027)
    n_boot_db = 2000
    all_ids = sorted(models)
    jev_key = "jev"
    jev_keys, jev_x_str, _ = models[jev_key]
    jev_y = np.array([1 if jev_keys[i] == gold[i] else 0 for i in range(n)], dtype=int)
    jev_x = np.array([int(ch) for ch in jev_x_str], dtype=int)
    comp_ids = [k for k in all_ids if k != jev_key]
    comp_agree = np.array(
        [[1 if jev_keys[i] == models[k][0][i] else 0 for i in range(n)] for k in comp_ids],
        dtype=int,
    )
    comp_lat = np.array([models[k][2] for k in comp_ids], dtype=float)

    def _jev_gap_on_rows(row_idx: np.ndarray, cond: bool) -> float:
        m_n = len(row_idx)
        y_s = jev_y[row_idx]
        x_s = jev_x[row_idx]
        cnt = [int(np.sum(x_s == 0)), int(np.sum(x_s == 1))]
        c0 = int(np.sum(y_s[x_s == 0]))
        c1 = int(np.sum(y_s[x_s == 1]))
        e0, e1 = min(c0, cnt[0] - c0), min(c1, cnt[1] - c1)
        all_pts: list[tuple[float, float, str]] = [(0.0, 0.0, "stop")]
        single_hulls = []
        menu_b = []
        for idx_c in range(len(comp_ids)):
            ag = comp_agree[idx_c, row_idx]
            lt = comp_lat[idx_c, row_idx]
            # Partner binary error risk R_j for verifying incumbent correctness
            a0_m = ag == 0
            a1_m = ag == 1
            n0_a, n1_a = int(np.sum(a0_m)), int(np.sum(a1_m))
            k0_a = int(np.sum(y_s[a0_m])) if n0_a else 0
            k1_a = int(np.sum(y_s[a1_m])) if n1_a else 0
            R_j = min(k0_a, n0_a - k0_a) + min(k1_a, n1_a - k1_a)
            w0 = float(np.sum(lt[x_s == 0])) / m_n
            w1 = float(np.sum(lt[x_s == 1])) / m_n
            mean_c = w0 + w1
            menu_b.append((R_j, w0, w1, mean_c))
            a_c, b_c = (w0, w1) if cond else (cnt[0] / m_n * mean_c, cnt[1] / m_n * mean_c)
            pts = [
                (a_c, float(e0 - R_j), "0"),
                (b_c, float(e1 - R_j), "1"),
                (a_c + b_c, float(e0 + e1 - R_j), "all"),
            ]
            single_hulls.append(_upper_concave_hull([(0.0, 0.0, "stop")] + pts))
            all_pts.extend(pts)
        if cond:
            for i1, (R1, w01, _, _) in enumerate(menu_b):
                for i2, (R2, _, w12, _) in enumerate(menu_b):
                    if i1 != i2:
                        all_pts.append((w01 + w12, float(e0 + e1 - R1 - R2), "mix"))
        h = _upper_concave_hull(all_pts)
        best_s = max(_eval_hull(sh, 900.0) for sh in single_hulls)
        return (_eval_hull(h, 900.0) - best_s) * 100.0 / m_n

    boot_fixed = np.empty(n_boot_db, dtype=float)
    boot_cond = np.empty(n_boot_db, dtype=float)
    for b_i in range(n_boot_db):
        sampled_pairs = rng_b.integers(0, n_pairs, size=n_pairs)
        r_idx = np.array([row for pi in sampled_pairs for row in pair_to_rows[uniq_pairs[pi]]], dtype=int)
        boot_fixed[b_i] = _jev_gap_on_rows(r_idx, cond=False)
        boot_cond[b_i] = _jev_gap_on_rows(r_idx, cond=True)

    return {
        "n_items": n,
        "n_pairs": n_pairs,
        "n_models_total": len(models),
        "n_valid_incumbents": len(all_res),
        "budgets_ms": budgets,
        "with_opus_summary": _summarize(all_res),
        "without_opus_summary": _summarize(no_opus_res),
        "reax_1_nominal_100ms_actual_conditional_ms": round(reax_actual_ms, 3),
        "reax_1_low_conf_count": reax["counts"][0],
        "jev_1_14_900ms_pair_cluster_bootstrap": {
            "n_boot": n_boot_db,
            "n_pair_clusters": n_pairs,
            "point_gap_pp": all_res[jev_key]["conditional_state_price"]["gaps_pp"]["900"],
            "fixed_price_ci95_pp": [round(float(x), 3) for x in np.percentile(boot_fixed, [2.5, 97.5])],
            "fixed_price_n_positive": int(np.sum(boot_fixed > 1e-6)),
            "conditional_price_ci95_pp": [round(float(x), 3) for x in np.percentile(boot_cond, [2.5, 97.5])],
            "conditional_price_n_positive": int(np.sum(boot_cond > 1e-6)),
        },
    }


def main() -> None:
    payload = {
        "meta": {
            "script": Path(__file__).name,
            "description": "ICML 2027 v6 archived SWE-bench Verified conditional pricing & DecideBench v2 real-latency Theorem 2 breaking",
        },
        "swebench_verified": _run_swebench(seed=2027, n_boot=5000),
        "decidebench_v2": _run_decidebench_latency(),
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {OUT_PATH}")
    p0 = payload["swebench_verified"]["pairs"][0]
    print(
        f"SWE-bench hero ({p0['first']} -> {p0['partner']}): "
        f"forecast=${p0['forecast_cost_usd']:.2f}, actual=${p0['high_top100']['cost']:.2f} "
        f"(+{p0['overspend_pct']:.1f}% CI {p0['overspend_pct_ci95']}), "
        f"spread={p0['cost_spread_ratio']}x, "
        f"eq-count delta={p0['targeted_minus_unif_eq_count_pp']:+.3f}pp, "
        f"eq-cost delta={p0['targeted_minus_unif_eq_cost_pp']:+.3f}pp"
    )
    db = payload["decidebench_v2"]
    print("DecideBench with Opus (cond):", {k: v["n_breaking"] for k, v in db["with_opus_summary"]["conditional_state_price"].items()})
    print("DecideBench without Opus (cond):", {k: v["n_breaking"] for k, v in db["without_opus_summary"]["conditional_state_price"].items()})
    print("REAX 1 nominal 100ms actual conditional ms:", db["reax_1_nominal_100ms_actual_conditional_ms"])


if __name__ == "__main__":
    main()
