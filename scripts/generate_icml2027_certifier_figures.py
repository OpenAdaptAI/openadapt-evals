#!/usr/bin/env python3
"""Generate 3 publication-grade ICML 2027 vector PDF figures (like-for-like F1 units, repaired 99.8%-complete factorials)."""

from __future__ import annotations

from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")
plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 9.1,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig1() -> None:
    """Apples-to-apples Raw F1 Gain vs Matched-Volume F1 Gain (2D/(K+sum y)) & Task/Row Reversal Radii."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.8, 4.2))

    pairs = [
        "WorkArena\nS5.5 vs H5.5",
        "WorkArena\nS5.5 vs H4.5",
        "VisualWA\nS5.5 vs H5.5",
        "WebArena-50\nS5.5 vs H5.5",
        "VisualWA\nS5.5 vs H4.5",
        "VisualWA\nH5.5 vs H4.5",
    ]
    raw_f1 = [12.57, 6.60, 8.86, 9.32, -1.29, -10.15]
    matched_f1 = [5.86, 4.05, 3.43, -1.60, 4.87, 3.77]

    x = np.arange(len(pairs))
    w = 0.36
    b1 = ax1.bar(x - w / 2, raw_f1, w, label="Raw F1 Gain (pp)", color="#7570b3", edgecolor="#222")
    b2 = ax1.bar(x + w / 2, matched_f1, w, label="Matched-Volume F1 Gain 2D/(K+Σy) (pp)", color="#1b9e77", edgecolor="#222")
    ax1.axhline(0, color="#222", lw=0.9)
    for b, val in zip(b1, raw_f1):
        va = "bottom" if val >= 0 else "top"
        off = 0.45 if val >= 0 else -0.55
        ax1.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.1f}", ha="center", va=va, fontsize=7.4, fontweight="bold")
    for b, val in zip(b2, matched_f1):
        va = "bottom" if val >= 0 else "top"
        off = 0.45 if val >= 0 else -0.55
        ax1.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.1f}", ha="center", va=va, fontsize=7.4, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(pairs, fontsize=7.5)
    ax1.set_ylabel("F1 Difference (percentage points)")
    ax1.set_ylim(-13.5, 16.5)
    ax1.legend(frameon=False, loc="lower left", fontsize=7.9)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Like-for-Like F1: Recalibration Both Exaggerates and Conceals", fontsize=9.1, fontweight="bold", pad=8)

    # Panel (b): Exact Row vs Task-Clustered Reversal Radii on Repaired 99.8%-Complete Factorials
    upgrades = [
        "WorkArena\nS5.5 vs H4.5",
        "WorkArena\nS5.5 vs H5.5",
        "VisualWA\nS5.5 vs H4.5",
        "VisualWA\nS5.5 vs H5.5",
        "VisualWA\nH5.5 vs H4.5",
        "WebArena-200\nCasc. vs H4.5",
    ]
    row_rad = [4, 5, 4, 3, 3, 3]
    task_rad = [1, 2, 3, 2, 3, 3]
    x2 = np.arange(len(upgrades))
    c1 = ax2.bar(x2 - w / 2, row_rad, w, label="Row Reversal Radius (flips)", color="#d95f02", edgecolor="#222")
    c2 = ax2.bar(x2 + w / 2, task_rad, w, label="Task-Clustered Reversal Radius (tasks)", color="#e7298a", edgecolor="#222")
    for b in list(c1) + list(c2):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 0.12, f"{int(h)}", ha="center", va="bottom", fontsize=8.0, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(upgrades, fontsize=7.5)
    ax2.set_ylabel("Adverse Label Flips to Erase Upgrade")
    ax2.set_ylim(0, 6.4)
    ax2.legend(frameon=False, loc="upper right", fontsize=7.9)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) Exact Fragility: 1–3 Task Flips Overturn Every Certified Upgrade", fontsize=9.1, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2() -> None:
    """Minimum Human Audit (Repaired 99.8%-complete factorials, 100 random tie-break seeds)."""
    fig, ax = plt.subplots(figsize=(10.8, 3.9))

    groups = [
        "WorkArena-472\nS5.5 vs H4.5\n(n=472)",
        "WorkArena-472\nS5.5 vs H5.5\n(n=472)",
        "VisualWA-300\nS5.5 vs H4.5\n(n=300)",
        "VisualWA-300\nH5.5 vs H4.5\n(n=300)",
        "VisualWA-300\nS5.5 vs H5.5\n(n=300)",
    ]
    rand_pct = [368.5 / 472 * 100, 351.0 / 472 * 100, 253.0 / 300 * 100, 250.5 / 300 * 100, 261.0 / 300 * 100]
    dis_pct = [286.0 / 472 * 100, 280.0 / 472 * 100, 218.0 / 300 * 100, 231.0 / 300 * 100, 225.0 / 300 * 100]
    unc_pct = [275.0 / 472 * 100, 167.0 / 472 * 100, 182.0 / 300 * 100, 182.5 / 300 * 100, 179.0 / 300 * 100]
    tq_pct = [122.0 / 472 * 100, 111.0 / 472 * 100, 159.0 / 300 * 100, 142.5 / 300 * 100, 179.0 / 300 * 100]

    x = np.arange(len(groups))
    w = 0.19
    b1 = ax.bar(x - 1.5 * w, rand_pct, w, label="Random Reveal", color="#bdbdbd", edgecolor="#222")
    b2 = ax.bar(x - 0.5 * w, dis_pct, w, label="Disagreement-First", color="#d95f02", edgecolor="#222")
    b3 = ax.bar(x + 0.5 * w, unc_pct, w, label="Uncertainty-First", color="#7570b3", edgecolor="#222")
    b4 = ax.bar(x + 1.5 * w, tq_pct, w, label="Alternating Two-Queue (Ours, 2-Approx.)", color="#1b9e77", edgecolor="#222")

    for b in list(b1) + list(b4):
        h = b.get_height()
        ax.text(b.get_x() + b.get_width() / 2, h + 1.5, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.6, fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels(groups, fontsize=8.0)
    ax.set_ylabel("Median Human Labels Required to Certify (%) ↓")
    ax.set_ylim(0, 112)
    ax.legend(frameon=False, loc="upper center", ncol=4, fontsize=8.0)
    ax.grid(axis="y", alpha=0.25, linestyle="--")
    ax.set_title("Human Audit Label Complexity Across Repaired Factorials (100 Random Tie-Break Seeds)", fontsize=9.4, fontweight="bold", pad=10)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_two_queue_audit.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig1()
    make_fig2()
    print("Regenerated repaired like-for-like Figure 1 and Figure 2 cleanly!")
