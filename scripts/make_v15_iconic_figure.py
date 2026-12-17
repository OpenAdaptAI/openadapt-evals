#!/usr/bin/env python3
"""Generate v15-iconic Figure 2:
(a) Breadth-vs-Depth Allocation Law (GSM8K vs MATH-500, 120 gens/group/model) + One-Run -> Two-Run Callout
(b) Three-Regime Gram Phase Transition: Overall Means Only O(M) vs Pairwise Gram O(log M) at eps=2 pp
(c) Effective Routing Dimension (LLMRouterBench, 13 flagship models x 12 benchmarks)
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

V15_ONE_TWO_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_v15_one_run_two_run_dec2026.json"
)
V15_LRB_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_v15_llmrouterbench_dec2026.json"
)
OUT_DIR = Path(
    "/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures"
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
            "font.size": 9.0,
            "axes.edgecolor": "#b8c4ce",
            "axes.linewidth": 0.9,
            "axes.labelcolor": INK,
            "xtick.color": SOFT,
            "ytick.color": SOFT,
            "pdf.fonttype": 42,
        }
    )

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(13.2, 3.85))
    fig.subplots_adjust(left=0.055, right=0.955, top=0.84, bottom=0.19, wspace=0.36)

    # --- Panel (a): Breadth-vs-Depth Allocation Law (120 gens/group/model) ---
    bl = d_runs["evaluation_budget_law"]
    order = ["120x1", "40x3", "20x6", "10x12"]
    labels = ["120×1\n(breadth)", "40×3", "20×6", "10×12\n(depth)"]
    vals = [bl[k]["mean_regret_pp"] for k in order]
    ses = [1.96 * bl[k]["se_regret_pp"] for k in order]
    colors = [TEAL, "#4a8c96", "#8c9ba8", ORANGE]

    xs = np.arange(len(order))
    bars = ax0.bar(xs, vals, yerr=ses, capsize=3.5, width=0.58, color=colors, edgecolor="none", zorder=3)
    for x, v, s in zip(xs, vals, ses):
        ax0.text(x, v + s + 0.03, f"{v:.2f} pp", ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=INK)
    ax0.annotate(
        "3.6× lower regret\n(breadth wins group routing)",
        xy=(0, vals[0] + ses[0] + 0.14),
        xytext=(0.25, 0.88),
        fontsize=8.0,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.2),
    )
    ax0.text(
        0.03,
        0.96,
        "Yet 1 run fits 0 headroom on 164/165 pairs;\n2 runs certify 49/55 GPQA pairs (100% cov.)",
        transform=ax0.transAxes,
        va="top",
        ha="left",
        fontsize=7.6,
        color=INK,
        bbox=dict(boxstyle="round,pad=0.28", facecolor="#f4f7f9", edgecolor="#ccd6de", lw=0.8),
    )
    ax0.set_xticks(xs)
    ax0.set_xticklabels(labels, fontsize=8.2)
    ax0.set_ylim(0, 1.38)
    ax0.set_ylabel("Mean routing regret (pp)")
    ax0.grid(axis="y", color=GRID, lw=0.8, zorder=0)
    ax0.spines["top"].set_visible(False)
    ax0.spines["right"].set_visible(False)
    ax0.set_title("(a) Breadth vs. depth (120 gens/grp)", fontsize=10.0, fontweight="bold", loc="left", pad=8)

    # --- Panel (b): Three-Regime Gram Phase Transition (eps = 2 pp vs M) ---
    Ms = np.unique(np.round(np.geomspace(10, 5000, 90)).astype(int))
    eps_fixed = 0.05  # 5 pp fixed tolerance (K = 99 -> clear log M vs M crossover!)
    exact_bits = [log2_fact(int(m)) for m in Ms]
    means_lb = [balanced_hist_lb_bits(int(m), eps_fixed) for m in Ms]
    gram_ub = [gram_ub_bits(int(m), eps_fixed) for m in Ms]

    ax1.plot(Ms, exact_bits, color=SLATE, lw=1.6, ls=":", label=r"Exact ($\varepsilon{=}0$): $\log_2 M!$")
    ax1.plot(Ms, means_lb, color=ORANGE, lw=2.1, ls="--", label=r"Means only ($\varepsilon{=}5$ pp): $\Theta(M)$")
    ax1.plot(Ms, gram_ub, color=TEAL, lw=2.2, label=r"With Gram $G$ ($\varepsilon{=}5$ pp): $O(\log M)$")
    ax1.fill_between(Ms, gram_ub, means_lb, where=(np.array(means_lb) > np.array(gram_ub)), color=TEAL, alpha=0.14)
    ax1.set_xscale("log")
    ax1.set_yscale("log")
    ax1.set_xlabel("Number of models $M$ (log scale)")
    ax1.set_ylabel("Required report length (bits, log)")
    ax1.grid(True, which="major", color=GRID, lw=0.8)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(frameon=True, facecolor="white", edgecolor="#d8e0e8", fontsize=7.6, loc="upper left")
    ax1.annotate(
        "Gram side-info\ncollapses M → log M",
        xy=(2000, gram_ub_bits(2000, eps_fixed)),
        xytext=(110, 120),
        fontsize=8.0,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.2),
    )
    ax1.set_title("(b) Gram phase transition (Thm 4)", fontsize=10.0, fontweight="bold", loc="left", pad=8)

    # --- Panel (c): Effective Routing Dimension (LLMRouterBench, M=13, H=12) ---
    rd = d_lrb["effective_routing_dimension"]
    rc = rd["rank_curve"][:6]
    ds = [r["rank_d"] for r in rc]
    reg_cross = [r["mean_regret_cross_pp"] for r in rc]
    reg_within = [r["mean_regret_within_pp"] for r in rc]
    var_exp = [100.0 * r["variance_explained"] for r in rc]
    risk_line = rd["incumbent_risk_regret_all_pp"]

    l1, = ax2.plot(ds, reg_cross, "o-", color=ORANGE, lw=2.1, ms=5, label="Cross-family regret")
    l2, = ax2.plot(ds, reg_within, "s--", color=TEAL, lw=1.9, ms=4.5, label="Within-family regret")
    l3 = ax2.axhline(risk_line, color=SLATE, lw=1.3, ls=":", label=f"Incumbent risk ({risk_line:.2f} pp)")
    ax2.set_xlabel("SVD rank $d$ (13 flagship × 12 tasks)")
    ax2.set_ylabel("Held-out cascade regret (pp)")
    ax2.set_xticks(ds)
    ax2.set_ylim(0, 3.25)
    ax2.grid(True, color=GRID, lw=0.8)
    ax2.spines["top"].set_visible(False)

    ax2r = ax2.twinx()
    l4, = ax2r.plot(ds, var_exp, "^-", color="#6c7b8b", lw=1.5, ms=4.5, alpha=0.85, label="% score var. explained")
    ax2r.set_ylabel("Variance explained (%)", color="#526575")
    ax2r.set_ylim(45, 105)
    ax2r.spines["top"].set_visible(False)

    lines = [l1, l2, l3, l4]
    ax2.legend(
        lines,
        [l.get_label() for l in lines],
        frameon=True,
        facecolor="white",
        edgecolor="#d8e0e8",
        fontsize=7.2,
        loc="center right",
        bbox_to_anchor=(0.99, 0.56),
    )
    ax2.set_title("(c) Routing rank (LLMRouterBench)", fontsize=10.0, fontweight="bold", loc="left", pad=8)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_DIR / "fig2_v15_runs_gram_rankd.pdf", bbox_inches="tight")
    fig.savefig(OUT_DIR / "fig2_v15_runs_gram_rankd.png", dpi=240, bbox_inches="tight")
    print("Wrote v15 fig2_v15_runs_gram_rankd.pdf/png")


if __name__ == "__main__":
    main()
