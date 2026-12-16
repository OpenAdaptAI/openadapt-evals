#!/usr/bin/env python3
"""Independent Python replication of real-cost Theorem 2 Menu-Collapse breaking and
Conditional Pricing Reversal on DecideBench v2 (37 real model runs, 450 decisions,
real measured latencies), using canonical openadapt_evals.prism.second_opinion solvers."""

from __future__ import annotations

import json
from pathlib import Path
import statistics
from typing import Any

import numpy as np

from openadapt_evals.prism.second_opinion import (
    active_contact_breaks_menu_collapse,
    minimax_budgeted_frontier_dual,
)

DATA_DIR = Path("/Users/abrichr/oa/scratch/second_opinion_empirical_20261215/data")
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_second_opinion_v6_decidebench_dec2026.json")


def _state_risks(y: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    states = np.unique(x)
    p_x, r_x = [], []
    n = float(len(y))
    for s in states:
        m = x == s
        cnt = int(m.sum())
        c1 = int(y[m].sum())
        c0 = cnt - c1
        p_x.append(cnt / n)
        r_x.append(min(c0, c1) / cnt)
    p_arr = np.asarray(p_x, dtype=float)
    r_arr = np.asarray(r_x, dtype=float)
    return r_arr, p_arr, float(np.sum(p_arr * r_arr))


def _standalone_risk(y: np.ndarray, z: np.ndarray) -> float:
    _, _, r0 = _state_risks(y, z)
    return r0


def _fast_budgeted_gap_hull(r_x: np.ndarray, p_x: np.ndarray, R_list: list[float], d_list: list[float], B: float) -> tuple[float, float]:
    """O(J M log(JM)) exact evaluation of (G_bud(B), max_j G_j(B)) via Theorem 2 Part 2's
    upper concave envelope of single-specialist frontier vertices."""
    order = np.argsort(-r_x)
    r_d = r_x[order]
    p_d = p_x[order]
    cum_p = np.cumsum(p_d)
    cum_pr = np.cumsum(p_d * r_d)

    def upper_hull(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        h: list[tuple[float, float]] = []
        for pt in sorted(pts, key=lambda z: (z[0], -z[1])):
            if h and (abs(pt[0] - h[-1][0]) < 1e-12 or pt[1] <= h[-1][1] + 1e-12):
                continue
            while len(h) > 1:
                a, b = h[-2], h[-1]
                if (b[1] - a[1]) * (pt[0] - b[0]) > (pt[1] - b[1]) * (b[0] - a[0]) + 1e-12:
                    break
                h.pop()
            h.append(pt)
        return h

    def eval_hull(h: list[tuple[float, float]], b_val: float) -> float:
        for a, b in zip(h, h[1:]):
            if b_val <= b[0] + 1e-12:
                return a[1] + (b[1] - a[1]) * (b_val - a[0]) / max(b[0] - a[0], 1e-15)
        return h[-1][1]

    all_pts: list[tuple[float, float]] = [(0.0, 0.0)]
    best_single = 0.0
    for Rj, dj in zip(R_list, d_list):
        pts_j = [(0.0, 0.0)]
        for cp, cpr in zip(cum_p, cum_pr):
            g_val = float(cpr - Rj)
            if g_val > 0.0:
                pts_j.append((float(cp * dj), g_val))
        hj = upper_hull(pts_j)
        best_single = max(best_single, eval_hull(hj, B))
        all_pts.extend(hj)
    h_all = upper_hull(all_pts)
    return eval_hull(h_all, B), best_single


def main() -> None:
    gold_rows = [json.loads(line) for line in (DATA_DIR / "test.jsonl").read_text().splitlines() if line.strip()]
    gold = {r["id"]: r for r in gold_rows}
    ids = list(gold.keys())
    runs: dict[str, list[dict[str, Any]]] = {}
    for fp in sorted(DATA_DIR.glob("*.jsonl")):
        if fp.stem == "test":
            continue
        by_id = {r["item_id"]: r for r in (json.loads(l) for l in fp.read_text().splitlines() if l.strip())}
        if set(by_id) == set(gold):
            runs[fp.stem] = [by_id[i] for i in ids]

    n = len(ids)
    incumbent_results = []
    n_breaking_900 = 0
    jev_detail: dict[str, Any] = {}
    reax_reversal: dict[str, Any] = {}

    for m1, r1 in sorted(runs.items()):
        if not all(t.get("probs") for t in r1):
            continue
        y = np.array([int(t["key"] == gold[ids[i]]["gold"]) for i, t in enumerate(r1)], dtype=int)
        x = np.array([int(t["probs"].get(t["key"], 0.0) >= 0.5) for t in r1], dtype=int)
        r_x, p_x, R0 = _state_risks(y, x)

        partners = [m2 for m2 in sorted(runs.keys()) if m2 != m1]
        R_list, d_list = [], []
        z_map: dict[str, np.ndarray] = {}
        c_map: dict[str, np.ndarray] = {}
        for m2 in partners:
            r2 = runs[m2]
            z = np.array([int(t1["key"] == t2["key"]) for t1, t2 in zip(r1, r2)], dtype=int)
            c = np.array([float(t2["latency_ms"]) for t2 in r2], dtype=float)
            z_map[m2] = z
            c_map[m2] = c
            R_list.append(_standalone_risk(y, z))
            d_list.append(float(c.mean()))

        B = 900.0
        g_bud, best_single = _fast_budgeted_gap_hull(r_x, p_x, R_list, d_list, B)
        # Cross-check exact hull against canonical finite-breakpoint dual on jev!
        if m1 == "jev":
            g_dual_check = minimax_budgeted_frontier_dual(r_x, p_x, R_list, d_list, B)
            assert abs(g_bud - g_dual_check) < 1e-9, f"Hull/dual mismatch: {g_bud} vs {g_dual_check}"
        singles = [_fast_budgeted_gap_hull(r_x, p_x, [Rj], [dj], B)[0] for Rj, dj in zip(R_list, d_list)]
        best_single_idx = int(np.argmax(singles))
        gap_pp = (g_bud - best_single) * 100.0
        breaks, lam, pair = active_contact_breaks_menu_collapse(r_x, p_x, R_list, d_list, B)
        if breaks and gap_pp > 1e-6:
            n_breaking_900 += 1

        rec = {
            "incumbent": m1,
            "incumbent_acc": round((1.0 - R0) * 100.0, 2),
            "budget_ms": B,
            "best_single_partner": partners[best_single_idx],
            "best_single_guaranteed_acc": round((1.0 - R0 + best_single) * 100.0, 2),
            "two_specialist_guaranteed_acc": round((1.0 - R0 + g_bud) * 100.0, 2),
            "gap_pp": round(gap_pp, 3),
            "breaks_active_contact": breaks,
            "bracketing_partners": [partners[pair[0]], partners[pair[1]]] if pair else None,
        }
        incumbent_results.append(rec)

        if m1 == "jev":
            # 2,000 paired bootstrap resamples for Jev 1.14 at 900 ms (fast exact hull!)
            rng = np.random.default_rng(2027)
            boot_gaps = []
            for _ in range(2000):
                idx_b = rng.integers(0, n, size=n)
                rb, pb, _ = _state_risks(y[idx_b], x[idx_b])
                Rb = [_standalone_risk(y[idx_b], z_map[m2][idx_b]) for m2 in partners]
                db = [float(c_map[m2][idx_b].mean()) for m2 in partners]
                gb, sb = _fast_budgeted_gap_hull(rb, pb, Rb, db, B)
                boot_gaps.append((gb - sb) * 100.0)
            jev_detail = dict(rec)
            jev_detail["boot_pos_frac"] = round(float(np.mean(np.array(boot_gaps) > 1e-6)), 4)
            jev_detail["boot_ci95_pp"] = [round(float(np.percentile(boot_gaps, 2.5)), 2), round(float(np.percentile(boot_gaps, 97.5)), 2)]
            if pair:
                for p_idx in pair:
                    pm = partners[p_idx]
                    jev_detail[f"partner_{pm}"] = {"mean_ms": round(d_list[p_idx], 1), "verif_acc": round((1.0 - R_list[p_idx]) * 100.0, 2)}

        if m1 == "reax-1":
            B_rev = 100.0
            g_b100, s_b100 = _fast_budgeted_gap_hull(r_x, p_x, R_list, d_list, B_rev)
            low_m = x == 0
            p_low = float(low_m.mean())
            esc_ratios = {}
            for m2, dj in zip(partners, d_list):
                esc_ms = float(c_map[m2][low_m].mean()) if low_m.sum() > 0 else dj
                esc_ratios[m2] = {"mean_ms": round(dj, 1), "escalated_ms": round(esc_ms, 1), "ratio": round(esc_ms / dj, 3)}
            reax_reversal = {
                "incumbent": m1, "p_low_conf": round(p_low, 4),
                "nominal_100ms_gap_pp": round((g_b100 - s_b100) * 100.0, 3),
                "top_cost_inflations": sorted(esc_ratios.items(), key=lambda kv: -kv[1]["ratio"])[:5],
            }

    out = {
        "n_runs": len(runs), "n_items": n, "n_incumbents_with_probs": len(incumbent_results),
        "n_breaking_at_900ms": n_breaking_900,
        "jev_900ms": jev_detail,
        "reax_reversal": reax_reversal,
        "incumbents": incumbent_results,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print(f"[DECIDEBENCH v2] {n_breaking_900}/{len(incumbent_results)} incumbents strictly break Menu Collapse at 900 ms!")
    print("[JEV 1.14 @ 900ms]", json.dumps(jev_detail, indent=2))
    print("[REAX 1 REVERSAL]", json.dumps(reax_reversal, indent=2))


if __name__ == "__main__":
    main()
