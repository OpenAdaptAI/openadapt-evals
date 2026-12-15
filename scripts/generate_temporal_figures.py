#!/usr/bin/env python3
"""Generate clean vector PDF & 300-DPI PNG figures for ICML 2027 (zero legend/bar overlap)."""

from __future__ import annotations

from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")
plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 9.3,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig2() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.4, 4.1))
    labels = ["Whole-Page\n($0)", "Naive Active\n(K=1..2)", "History-Excl.\n(K=2)", "Prompted Judge\n(K=2)"]
    erp_vals = [100.0, 100.0, 0.0, 0.0]
    git_vals = [100.0, 66.7, 0.0, 0.0]
    x = np.arange(len(labels))
    w = 0.34
    b1 = ax1.bar(x - w / 2, erp_vals, w, label="ERPNext v15 (n=20 on-screen stale neg)", color="#d95f02", edgecolor="#222")
    b2 = ax1.bar(x + w / 2, git_vals, w, label="Gitea 1.23.6 (n=15 on-screen stale neg)", color="#7570b3", edgecolor="#222")
    for b in list(b1) + list(b2):
        h = b.get_height()
        ax1.text(b.get_x() + b.get_width() / 2, h + 2.2, f"{h:.0f}%", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.3)
    ax1.set_ylabel("Stale-Evidence False-Accept Rate (%) ↓")
    ax1.set_ylim(0, 128)
    ax1.legend(frameon=False, loc="upper right", fontsize=8.0)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Controlled Discovery Pilot (n=35 on-screen; n=40 total)", fontsize=9.5, fontweight="bold", pad=8)

    ks = [0, 1, 2]
    ax2.plot(ks, [28.6, 85.7, 85.7], "o-", color="#d95f02", lw=2.3, ms=7, label="Naive Active (on-screen n=35: 10→30/35)")
    ax2.plot(ks, [25.0, 75.0, 75.0], "s--", color="#e7298a", lw=1.9, ms=6, label="Naive Active (all stale n=40: 10→30/40)")
    ax2.plot(ks, [0.0, 0.0, 0.0], "D-", color="#1b9e77", lw=2.4, ms=7, label="History-Excl. / Prompted Judge (0/40)")
    ax2.set_xticks(ks)
    ax2.set_xticklabels(["K=0\n(Single-Shot)", "K=1\n(+1 Scroll)", "K=2\n(+2 Scrolls)"])
    ax2.set_ylabel("Stale-Evidence FAR (%) ↓")
    ax2.set_ylim(-6, 118)
    ax2.legend(frameon=False, loc="upper left", fontsize=7.8)
    ax2.grid(alpha=0.25, linestyle="--")
    ax2.set_title("(b) Exploration Budget vs. Stale-Evidence FAR", fontsize=9.5, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_stale_evidence_2x2_and_doseresponse.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3() -> None:
    """Real-world 45-issue public GitHub 6-baseline + active-escalation bakeoff."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.2))

    # Panel (a): 3-seed Claude Haiku 4.5 ($0.32/seed) vs Frontier Claude Sonnet 5.5 ($1.07)
    methods = [
        "Substring\n($0)",
        "Ext-No-Alg\n(Haiku)",
        "Latest Edit\n(Haiku)",
        "Judge+Esc\n(Haiku 3-seed)",
        "TBV+Esc\n(Haiku 3-seed)",
        "Judge/TBV+Esc\n(Sonnet 5.5)",
    ]
    far_vals = [100.0, 28.9, 22.2, 19.3, 7.4, 4.4]
    far_err = [0.0, 0.0, 0.0, 3.4, 1.3, 0.0]
    colors = ["#b35806", "#d95f02", "#e6ab02", "#7570b3", "#1b9e77", "#386cb0"]
    x = np.arange(len(methods))
    bars = ax1.bar(x, far_vals, yerr=far_err, capsize=3.5, width=0.58, color=colors, edgecolor="#222")
    for b, v, e in zip(bars, far_vals, far_err):
        ax1.text(b.get_x() + b.get_width() / 2, v + e + 2.2, f"{v:.1f}%", ha="center", va="bottom", fontsize=7.9, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(methods, fontsize=7.8)
    ax1.set_ylabel("False-Accept Rate on Real GitHub Issues (%) ↓")
    ax1.set_ylim(0, 118)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) 45 Real Public GitHub Issues (90 Balanced Claims; 3-Seed Haiku)", fontsize=9.2, fontweight="bold", pad=8)

    # Panel (b): 14 Real Multi-Toggle Issues (Open->Closed->Open->Closed; set(new)-set(old) = empty)
    mt_methods = ["Latest\nEdit", "Ext-No-\nAlgebra", "Prompted\nJudge+Esc", "SetDiff\n+Esc", "TBV+Esc\n(Ours)"]
    mt_far = [8 / 14 * 100, 8 / 14 * 100, 5 / 14 * 100, 0.0, 0.0]
    mt_rec = [4 / 14 * 100, 6 / 14 * 100, 9 / 14 * 100, 14 / 14 * 100, 14 / 14 * 100]
    x2 = np.arange(len(mt_methods))
    w = 0.35
    c1 = ax2.bar(x2 - w / 2, mt_far, w, label="False-Accept Rate (%) ↓", color="#d95f02", edgecolor="#222")
    c2 = ax2.bar(x2 + w / 2, mt_rec, w, label="True Recall (%) ↑", color="#1b9e77", edgecolor="#222")
    for b in list(c1) + list(c2):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 2.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.8, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(mt_methods, fontsize=8.1)
    ax2.set_ylabel("Rate (%)")
    ax2.set_ylim(0, 128)
    ax2.legend(frameon=False, loc="upper left", ncol=2, fontsize=8.0)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) 14 Real Multi-Toggle Issues (Haiku 4.5; TBV uses 20% fewer esc. than SetDiff)", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig3_confirmatory_and_longmemeval.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig2()
    make_fig3()
    print("Regenerated clean Figure 2 and Figure 3 (.png and .pdf) with zero legend overlap!")
