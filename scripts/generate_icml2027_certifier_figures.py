#!/usr/bin/env python3
"""Generate 3 publication-grade ICML 2027 vector PDF figures for Verifier Certification paper."""

from __future__ import annotations

from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")
plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 9.2,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig1() -> None:
    """Recalibration Mirage: Naive F1 Gain vs Exact Matched-Volume Incremental Value & Reversal Radii."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.1))

    pairs = [
        "WebArena-200\nCascade vs\nHaiku 4.5",
        "WorkArena-472\nSonnet 5.5 vs\nHaiku 4.5",
        "WorkArena-472\nSonnet 5.5 vs\nHaiku 5.5",
        "VisualWA-300\nSonnet 5.5 vs\nHaiku 5.5",
        "VisualWA-300\nHaiku 5.5 vs\nHaiku 4.5",
    ]
    naive_f1_pp = [6.7, 5.0, 11.3, 11.8, -15.2]
    cert_per_100 = [1.36, 0.57, 0.85, 0.81, -0.07]

    x = np.arange(len(pairs))
    w = 0.36
    b1 = ax1.bar(x - w / 2, naive_f1_pp, w, label="Naive F1 Gain (pp)", color="#7570b3", edgecolor="#222")
    b2 = ax1.bar(x + w / 2, cert_per_100, w, label="Certified Matched-Vol. Gain D(y) / 100 runs", color="#1b9e77", edgecolor="#222")
    ax1.axhline(0, color="#222", lw=0.9)
    for b, val in zip(b1, naive_f1_pp):
        va = "bottom" if val >= 0 else "top"
        off = 0.45 if val >= 0 else -0.55
        ax1.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.1f}", ha="center", va=va, fontsize=7.6, fontweight="bold")
    for b, val in zip(b2, cert_per_100):
        va = "bottom" if val >= 0 else "top"
        off = 0.45 if val >= 0 else -0.55
        ax1.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.2f}", ha="center", va=va, fontsize=7.6, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(pairs, fontsize=7.6)
    ax1.set_ylabel("Apparent Gain (pp) vs. Certified Gain / 100")
    ax1.set_ylim(-18.5, 16.0)
    ax1.legend(frameon=False, loc="lower left", fontsize=8.0)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Naive F1 Gains vs. Exact Matched-Volume Incremental Value", fontsize=9.2, fontweight="bold", pad=8)

    # Panel (b): Reversal Radii (Row vs Task-Clustered flips needed to erase the upgrade!)
    upgrades = [
        "WebArena-200\nCascade vs H4.5",
        "WorkArena-472\nS5.5 vs H4.5",
        "WorkArena-472\nS5.5 vs H5.5",
        "VisualWA-300\nS5.5 vs H4.5",
        "VisualWA-300\nS5.5 vs H5.5",
    ]
    row_rad = [3, 3, 4, 3, 3]
    task_rad = [3, 1, 2, 2, 2]
    x2 = np.arange(len(upgrades))
    c1 = ax2.bar(x2 - w / 2, row_rad, w, label="Row Reversal Radius (flips)", color="#d95f02", edgecolor="#222")
    c2 = ax2.bar(x2 + w / 2, task_rad, w, label="Task-Clustered Reversal Radius (tasks)", color="#e7298a", edgecolor="#222")
    for b in list(c1) + list(c2):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 0.12, f"{int(h)}", ha="center", va="bottom", fontsize=8.2, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(upgrades, fontsize=7.6)
    ax2.set_ylabel("Adverse Label Flips to Erase Upgrade ↓")
    ax2.set_ylim(0, 5.4)
    ax2.legend(frameon=False, loc="upper right", fontsize=8.0)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) Fragility: 1–2 Task Flips Erase Apparent +5–12 pp Upgrades", fontsize=9.2, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2() -> None:
    """Minimum Human Audit: Alternating Two-Queue vs Random / Disagreement / Uncertainty-First."""
    fig, ax = plt.subplots(figsize=(10.4, 3.9))

    groups = [
        "WorkArena-472\nSonnet 5.5 vs Haiku 4.5\n(n=472)",
        "WorkArena-472\nSonnet 5.5 vs Haiku 5.5\n(n=472)",
        "VisualWebArena-300\nSonnet 5.5 vs Haiku 4.5\n(n=300)",
        "VisualWebArena-300\nSonnet 5.5 vs Haiku 5.5\n(n=300)",
        "WebArena-200\nCascade vs Haiku 4.5\n(n=200)",
    ]
    # Fraction of dataset labels needed (%) for direct apples-to-apples comparison
    rand_pct = [394.0 / 472 * 100, 357.5 / 472 * 100, 270.0 / 300 * 100, 266.0 / 300 * 100, 151.5 / 200 * 100]
    dis_pct = [299.5 / 472 * 100, 295.5 / 472 * 100, 228.5 / 300 * 100, 237.5 / 300 * 100, 134.5 / 200 * 100]
    unc_pct = [290.0 / 472 * 100, 184.0 / 472 * 100, 185.0 / 300 * 100, 174.0 / 300 * 100, 125.0 / 200 * 100]
    tq_pct = [128.0 / 472 * 100, 112.0 / 472 * 100, 175.0 / 300 * 100, 174.0 / 300 * 100, 121.0 / 200 * 100]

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
    ax.set_title("Human Audit Label Complexity Across 3 Benchmarks (100 Random Tie-Break Seeds)", fontsize=9.5, fontweight="bold", pad=10)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_two_queue_audit.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3() -> None:
    """Wasted Same-Task Preferences & Sharp DP RL Policy-Improvement Bounds (n=966)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.4, 3.9))

    benches = ["WebArena\n(n=198, Acc 80.3%)", "WorkArena\n(n=469, Acc 89.6%)", "VisualWebArena\n(n=299, Acc 79.6%)", "Pooled\n(n=966, Acc 84.6%)"]
    wasted = [50.0, 62.8, 40.9, 53.6]
    correct = [15 / 32 * 100, 16 / 43 * 100, 12 / 22 * 100, 43 / 97 * 100]
    rev = [1 / 32 * 100, 0.0, 1 / 22 * 100, 2 / 97 * 100]

    x = np.arange(len(benches))
    w = 0.52
    ax1.bar(x, correct, w, label="Correct Preference (y1 ≠ y2)", color="#1b9e77", edgecolor="#222")
    ax1.bar(x, wasted, w, bottom=correct, label="Wasted Preference (y1 = y2!)", color="#f59e0b", edgecolor="#222")
    ax1.bar(x, rev, w, bottom=np.array(correct) + np.array(wasted), label="Reversed Preference", color="#d95f02", edgecolor="#222")
    for xi, c, wst in zip(x, correct, wasted):
        ax1.text(xi, c + wst / 2, f"{wst:.1f}%", ha="center", va="center", fontsize=8.3, fontweight="bold", color="#111")
    ax1.set_xticks(x)
    ax1.set_xticklabels(benches, fontsize=8.0)
    ax1.set_ylabel("Share of Expressed Pairwise Preferences (%)")
    ax1.set_ylim(0, 122)
    ax1.legend(frameon=False, loc="upper center", ncol=3, fontsize=7.4)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) 53.6% of Frontier Judge Preferences Compare Equal Outcomes", fontsize=9.0, fontweight="bold", pad=8)

    # Panel (b): Sharp DP RL Policy-Gain Interval [min, max] (eta = 1.0)
    labels_b = [
        "WebArena\nC3.7 (80.3%)",
        "WorkArena\nC3.7 (89.6%)",
        "VisualWA\nC3.7 (79.6%)",
        "WorkArena\nS5.5 (87.9%)",
        "VisualWA\nS5.5 (81.0%)",
    ]
    lo = [-2.33, -2.37, -3.10, -0.20, -2.31]
    hi = [17.97, 8.10, 11.01, 5.19, 7.55]
    x2 = np.arange(len(labels_b))
    ax2.axhline(0, color="#222", lw=1.0, ls="--")
    for xi, l, h in zip(x2, lo, hi):
        ax2.plot([xi, xi], [l, h], color="#386cb0", lw=5.5, solid_capstyle="round")
        ax2.plot(xi, l, "v", color="#d95f02", ms=7)
        ax2.plot(xi, h, "^", color="#1b9e77", ms=7)
        ax2.text(xi, h + 0.7, f"+{h:.1f}%", ha="center", va="bottom", fontsize=7.7, fontweight="bold", color="#1b9e77")
        ax2.text(xi, l - 0.8, f"{l:.1f}%", ha="center", va="top", fontsize=7.7, fontweight="bold", color="#d95f02")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(labels_b, fontsize=7.8)
    ax2.set_ylabel("Sharp RL Policy Gain Bounds E_q[y] - E_p[y] (%)")
    ax2.set_ylim(-6.0, 21.5)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) Fixed Confusion Matrix Allows Negative RL Gain (η = 1.0)", fontsize=9.0, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig3_preferences_and_rl_bounds.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig1()
    make_fig2()
    make_fig3()
    print("Generated all 3 ICML 2027 certification vector PDF & PNG figures cleanly!")
