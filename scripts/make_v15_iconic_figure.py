#!/usr/bin/env python3
"""Generate v15.1 Figure 2 (print-readable fonts, zero hardcoded paths):
(a) Paired Breadth-vs-Depth Allocation Check (GSM8K b_v2 vs MATH-500 b_mathverify, 120 gens/grp/model, ±1.96 SE)
(b) Three-Regime Gram Phase Transition (explicitly labeling Means-Only LB vs Gram UB at eps=5 pp)
(c) 11-Task Disjoint Double-Centered Interaction Rank (LLMRouterBench, 13 flagship models x 11 disjoint tasks)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
V15_ONE_TWO_JSON = REPO_ROOT / "docs" / "eval_results" / "icml2027_v15_one_run_two_run_dec2026.json"
V15_LRB_JSON = REPO_ROOT / "docs" / "eval_results" / "icml2027_v15_llmrouterbench_dec2026.json"
OUT_DIR = Path(
    os.environ.get(
        "V15_FIG_OUT_DIR",
        str(REPO_ROOT.parent / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026" / "figures"),
    )
)

TEAL = "#0f6e7a"
ORANGE = "#c84b1a"
SLATE = "#526575"
INK = "#16202a"
SOFT = "#4a5a68"
GRID = "#e2e8ee"


def log2_comb(n: int, k: int) -> float:
    return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)) / math.log(2.0)


def log2_fact(n: int) -> float:
    return math.lgamma(n + 1) / math.log(2.0)


def balanced_hist_lb_bits(M: int, eps: float) -> float:
    B = max(1, math.ceil(1.0 / (2.0 * eps)))
    q, r = divmod(M, B)
    denom = (B - r) * log2_fact(q) + r * log2_fact(q + 1)
    return max(0.0, log2_fact(M) - denom)


def gram_ub_bits(M: int, eps: float) -> float:
    K = max(0, math.ceil(1.0 / (4.0 * eps * eps)) - 1)
    return min(log2_fact(M), log2_comb(2 * M + K, K))


def main() -> None:
    d_runs = json.loads(V15_ONE_TWO_JSON.read_text())
    d_lrb = json.loads(V15_LRB_JSON.read_text())

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10.2,
            "axes.edgecolor": "#b8c4ce",
            "axes.linewidth": 0.9,
            "axes.labelcolor": INK,
            "xtick.color": SOFT,
            "ytick.color": SOFT,
            "pdf.fonttype": 42,
        }
    )

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(12.2, 3.8))
    fig.subplots_adjust(left=0.055, right=0.985, top=0.84, bottom=0.22, wspace=0.33)

    # --- Panel (a): Paired Breadth-vs-Depth (GSM8K b_v2 vs MATH-500 b_mathverify) ---
    bl = d_runs["evaluation_budget_law"]
    order = ["120x1", "40x3", "20x6", "10x12"]
    labels = ["120×1\n(breadth)", "40×3", "20×6", "10×12\n(depth)"]
    vals = [bl[k]["mean_regret_pp"] for k in order]
    ses = [1.96 * bl[k]["se_regret_pp"] for k in order]
    colors = [TEAL, "#4a8c96", "#8c9ba8", ORANGE]

    xs = np.arange(len(order))
    ax0.bar(xs, vals, yerr=ses, capsize=4.0, width=0.58, color=colors, edgecolor="none", zorder=3)
    for x, v, s in zip(xs, vals, ses):
        ax0.text(x, v + s + 0.025, f"{v:.2f}", ha="center", va="bottom", fontsize=9.4, fontweight="bold", color=INK)
    ratio = bl["paired_10x12_minus_120x1_pp"]["ratio"]
    ax0.annotate(
        f"{ratio:.1f}× lower regret\n(±1.96 SE, 300 draws)",
        xy=(0, vals[0] + ses[0] + 0.12),
        xytext=(0.18, 0.78),
        fontsize=8.8,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.3),
    )
    ax0.set_xticks(xs)
    ax0.set_xticklabels(labels, fontsize=8.8)
    ax0.set_ylim(0, 1.08)
    ax0.set_ylabel("Mean routing regret (pp)")
    ax0.grid(axis="y", color=GRID, lw=0.8, zorder=0)
    ax0.spines["top"].set_visible(False)
    ax0.spines["right"].set_visible(False)
    ax0.set_title("(a) Breadth vs. depth (120 gens)", fontsize=10.4, fontweight="bold", loc="left", pad=8)

    # --- Panel (b): Three-Regime Gram Phase Transition (explicit LB vs UB) ---
    Ms = np.unique(np.round(np.geomspace(10, 5000, 90)).astype(int))
    eps_fixed = 0.05
    exact_bits = [log2_fact(int(m)) for m in Ms]
    means_lb = [balanced_hist_lb_bits(int(m), eps_fixed) for m in Ms]
    gram_ub = [gram_ub_bits(int(m), eps_fixed) for m in Ms]

    ax1.plot(Ms, exact_bits, color=SLATE, lw=1.7, ls=":", label=r"Exact ($\varepsilon{=}0$): $\log_2 M!$")
    ax1.plot(Ms, means_lb, color=ORANGE, lw=2.2, ls="--", label=r"Means-only LB ($\varepsilon{=}5$ pp)")
    ax1.plot(Ms, gram_ub, color=TEAL, lw=2.3, label=r"With Gram $G$ UB ($\varepsilon{=}5$ pp)")
    ax1.fill_between(Ms, gram_ub, means_lb, where=(np.array(means_lb) > np.array(gram_ub)), color=TEAL, alpha=0.14)
    ax1.set_xscale("log")
    ax1.set_yscale("log")
    ax1.set_xlabel("Models $M$ (log scale)")
    ax1.set_ylabel("Report length bounds (bits)")
    ax1.grid(True, which="major", color=GRID, lw=0.8)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(frameon=True, facecolor="white", edgecolor="#d8e0e8", fontsize=8.3, loc="upper left")
    ax1.annotate(
        "Crossover ~M=90\nM → log M extra bits",
        xy=(1600, gram_ub_bits(1600, eps_fixed)),
        xytext=(120, 72),
        fontsize=8.4,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.2),
    )
    ax1.set_title("(b) Gram transition (Thm 4)", fontsize=10.4, fontweight="bold", loc="left", pad=8)

    # --- Panel (c): 11-Task Disjoint Double-Centered Interaction Rank (single y-axis, var in ticks!) ---
    rd = d_lrb["effective_routing_rank_11task_double_centered"]
    rc = rd["rank_curve"][:6]
    rs = [r["interaction_rank_r"] for r in rc]
    reg_cross = [r["mean_regret_cross_pp"] for r in rc]
    reg_within = [r["mean_regret_within_pp"] for r in rc]
    var_pcts = [100.0 * r["interaction_var_explained"] for r in rc]
    risk_line = rd["incumbent_risk_regret_all_pp"]

    ax2.plot(rs, reg_cross, "o-", color=ORANGE, lw=2.2, ms=5.5, label="Cross-family regret")
    ax2.plot(rs, reg_within, "s--", color=TEAL, lw=2.0, ms=5.0, label="Within-family regret")
    ax2.axhline(risk_line, color=SLATE, lw=1.5, ls=":", label=f"Incumbent risk ({risk_line:.2f} pp)")
    ax2.set_xticks(rs)
    ax2.set_xticklabels([f"r={r}\n({vp:.0f}%)" for r, vp in zip(rs, var_pcts)], fontsize=8.3)
    ax2.set_xlabel("Interaction rank $r$ (% int. var.)")
    ax2.set_ylabel("Held-out cascade regret (pp)")
    ax2.set_ylim(0, 3.25)
    ax2.grid(True, color=GRID, lw=0.8)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(frameon=True, facecolor="white", edgecolor="#d8e0e8", fontsize=8.4, loc="upper right", bbox_to_anchor=(0.99, 0.87))
    ax2.set_title("(c) 11-task rank (LLMRouterBench)", fontsize=10.4, fontweight="bold", loc="left", pad=8)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_DIR / "fig2_v15_runs_gram_rankd.pdf", bbox_inches="tight")
    fig.savefig(OUT_DIR / "fig2_v15_runs_gram_rankd.png", dpi=240, bbox_inches="tight")
    print("Wrote v15.1 fig2_v15_runs_gram_rankd.pdf/png")


if __name__ == "__main__":
    main()
