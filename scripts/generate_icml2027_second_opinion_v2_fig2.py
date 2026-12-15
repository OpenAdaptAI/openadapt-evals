#!/usr/bin/env python3
"""Generate Figure 2 for v2 Oral Paper:
  (a) Theorem 1B Budgeted Minimax Frontier & Exact Breaking of Menu Collapse:
      Single-specialist frontiers G_1(B), G_2(B) vs. Upper Concave Envelope G_bud(B) = conc(max_j G_j)(B),
      highlighting the linear bridge (B_1=1, B_2=3) where mixing 2 specialists gains +7.5pp over either alone!
  (b) Empirical Comparison across ALL 378 Weaker-Second RewardBench Pairs + Exact-Budget Math & CUA:
      Abstaining Uncertainty (+0.490pp, 142/378) vs. Option-Value (+0.501pp, 147/378) vs. 2D Posterior Fusion (+0.705pp, 269/378)!
"""

from __future__ import annotations

import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openadapt_evals.prism.second_opinion import minimax_budgeted_frontier_lp

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.7,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig2_budgeted_and_fusion() -> None:
    d = json.loads((RES_DIR / "icml2027_second_opinion_v2_oral_dec2026.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

    # Panel (a): Exact Theorem 1B Budgeted Minimax Frontier (r=0.50; J1: d1=1, R1=0.20; J2: d2=3, R2=0.05)
    Bs = np.linspace(0.0, 3.4, 120)
    g1 = [minimax_budgeted_frontier_lp([0.5], [1.0], [0.20], [1.0], float(b))[0] * 100.0 for b in Bs]
    g2 = [minimax_budgeted_frontier_lp([0.5], [1.0], [0.05], [3.0], float(b))[0] * 100.0 for b in Bs]
    gb = [minimax_budgeted_frontier_lp([0.5], [1.0], [0.20, 0.05], [1.0, 3.0], float(b))[0] * 100.0 for b in Bs]
    max_single = [max(a, b) for a, b in zip(g1, g2)]

    ax1.fill_between(Bs, max_single, gb, color="#1b9e77", alpha=0.18, label="Menu-Collapse Breaking Bridge (2 Specialists Required)")
    ax1.plot(Bs, g1, color="#7570b3", linestyle="--", linewidth=1.8, label=r"Cheap Specialist $G_1(B)$ ($d_1=1, R_1=0.20$)")
    ax1.plot(Bs, g2, color="#d95f02", linestyle=":", linewidth=2.0, label=r"Frontier Specialist $G_2(B)$ ($d_2=3, R_2=0.05$)")
    ax1.plot(Bs, gb, color="#1b9e77", linewidth=2.3, label=r"Budgeted Envelope $G_{\mathrm{bud}}(B) = \mathrm{conc}(\max_j G_j)$")
    ax1.scatter([1.0, 3.0], [30.0, 45.0], color="#222", s=40, zorder=5)
    ax1.annotate("Bridge peak at B=2:\n37.5 vs. 30.0 (+7.5 pp)", xy=(2.0, 37.5), xytext=(1.55, 20.5),
                 arrowprops=dict(arrowstyle="->", color="#111", lw=1.1), fontsize=7.6, fontweight="bold",
                 bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#1b9e77", alpha=0.9))
    ax1.set_xlabel("Expected Spend Budget $B$")
    ax1.set_ylabel("Guaranteed Risk Reduction $G_{\\mathrm{bud}}(B)$ (pp) ↑")
    ax1.set_xlim(0, 3.4)
    ax1.set_ylim(0, 50)
    ax1.legend(frameon=True, facecolor="white", framealpha=0.9, edgecolor="#ddd", loc="lower right", fontsize=7.0)
    ax1.grid(alpha=0.25, linestyle="--")
    ax1.set_title("(a) Theorem 1B: Exact Breaking of Menu Collapse Under Budget B", fontsize=8.8, fontweight="bold", pad=8)

    # Panel (b): RewardBench 378 Weaker-Second Pairs (Exact <=20% Budget, 5-Fold Canonical-Prompt CV)
    rb = d["rewardbench"]
    methods = ["Abstaining\nUncertainty\n({0,10,20%})", "Option-Value\nSuperlevel\n(≤20%)", "2D Posterior\nFusion\n(≤20%)"]
    mean_gains = [rb["mean_weaker_gain_abs_unc"], rb["mean_weaker_gain_ov"], rb["mean_weaker_gain_fuse"]]
    win_pcts = [rb["weaker_pos_abs_unc"] / rb["weaker_total"] * 100.0,
                rb["weaker_pos_ov"] / rb["weaker_total"] * 100.0,
                rb["weaker_pos_fuse"] / rb["weaker_total"] * 100.0]

    x = np.arange(len(methods))
    w = 0.34
    ax2_r = ax2.twinx()
    ax2_r.spines["top"].set_visible(False)
    b1 = ax2.bar(x - w / 2, mean_gains, w, label="Mean Weaker-Pair Gain (pp)", color="#1b9e77", edgecolor="#222", linewidth=0.7)
    b2 = ax2_r.bar(x + w / 2, win_pcts, w, label="% of 378 Weaker Pairs Improved", color="#7570b3", edgecolor="#222", linewidth=0.7)
    for bar, v in zip(b1, mean_gains):
        ax2.text(bar.get_x() + bar.get_width() / 2, v + 0.02, f"+{v:.3f}pp", ha="center", va="bottom", fontsize=7.6, fontweight="bold")
    for bar, v in zip(b2, win_pcts):
        ax2_r.text(bar.get_x() + bar.get_width() / 2, v + 1.5, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.6, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(methods, fontsize=8.0)
    ax2.set_ylabel("Mean Held-Out CV Gain (pp) ↑", color="#1b9e77", fontweight="bold")
    ax2_r.set_ylabel("% of 378 Weaker Pairs Improved ↑", color="#7570b3", fontweight="bold")
    ax2.set_ylim(0, 0.90)
    ax2_r.set_ylim(0, 90)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    lines1, labels1 = ax2.get_legend_handles_labels()
    lines2, labels2 = ax2_r.get_legend_handles_labels()
    ax2.legend(lines1 + lines2, labels1 + labels2, frameon=False, loc="upper left", fontsize=7.4)
    ax2.set_title("(b) All 378 Weaker-Second Pairs: Fusion Lifts Mean Gain +44%", fontsize=8.8, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_second_opinion_theory.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig2_budgeted_and_fusion()
    print("Regenerated v2 Oral Figure 2 cleanly!")
