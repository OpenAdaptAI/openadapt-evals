#!/usr/bin/env python3
"""Generate clean vector PDF & 300-DPI PNG figures for ICML 2027 (no shell escaping bugs)."""

from __future__ import annotations

from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")
plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 9.5,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig2() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 3.9))
    labels = ["Full-DOM\n($0)", "Naive Active\n(K=1..2)", "Provenance-Typed\n(K=2)", "Prompted Judge\n(K=2)"]
    erp_vals = [100.0, 100.0, 0.0, 0.0]
    git_vals = [100.0, 66.7, 0.0, 0.0]
    x = np.arange(len(labels))
    w = 0.35
    b1 = ax1.bar(x - w / 2, erp_vals, w, label="ERPNext v15 (n=20 on-screen stale neg)", color="#d95f02", edgecolor="#222")
    b2 = ax1.bar(x + w / 2, git_vals, w, label="Gitea 1.23.6 (n=15 on-screen stale neg)", color="#7570b3", edgecolor="#222")
    for b in list(b1) + list(b2):
        h = b.get_height()
        ax1.text(b.get_x() + b.get_width() / 2, h + 2.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.3)
    ax1.set_ylabel("Stale-Evidence False-Accept Rate (%) ↓")
    ax1.set_ylim(0, 115)
    ax1.legend(frameon=False, loc="upper right", fontsize=8.2)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")

    ks = [0, 1, 2]
    ax2.plot(ks, [28.6, 85.7, 85.7], "o-", color="#d95f02", lw=2.3, ms=7, label="Naive Active V4 (Claude 5.5, n=35)")
    ax2.plot(ks, [0.0, 0.0, 0.0], "D-", color="#1b9e77", lw=2.5, ms=7.5, label="Provenance-Typed / Prompted Judge (0/35)")
    ax2.axhline(100.0, color="#666", ls=":", lw=1.6, label="Full-DOM Text Match ($0, K=0: 35/35)")
    ax2.set_xticks(ks)
    ax2.set_xticklabels(["K=0\n(Single-Shot)", "K=1\n(+1 Scroll)", "K=2\n(+2 Scrolls)"])
    ax2.set_ylabel("On-Screen Stale-Evidence FAR (%, n=35) ↓")
    ax2.set_ylim(-5, 110)
    ax2.legend(frameon=False, loc="center right", fontsize=8.0)
    ax2.grid(alpha=0.25, linestyle="--")

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_stale_evidence_2x2_and_doseresponse.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.4, 3.9))
    regimes = ["4-Hop Revisits\n(n=16 neg)", "Sym. Cycles\n(n=8 neg)", "Silent-Write\n(n=8 neg)"]
    x = np.arange(len(regimes))
    w = 0.26
    wa_far = [100.0, 100.0, 100.0]
    judge_far = [0.0, 0.0, 0.0]
    tbv_far = [0.0, 0.0, 0.0]

    b1 = ax1.bar(x - w, wa_far, w, label="WebArena HTML must_include ($0)", color="#d95f02", edgecolor="#222")
    b2 = ax1.bar(x, judge_far, w, label="Prompted Judge (s0+s1, 0/32)", color="#7570b3", edgecolor="#222")
    b3 = ax1.bar(x + w, tbv_far, w, label="TransitionBalance (s0+s1, 0/32)", color="#1b9e77", edgecolor="#222")
    for b in list(b1) + list(b2) + list(b3):
        h = b.get_height()
        ax1.text(b.get_x() + b.get_width() / 2, h + 2.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(regimes, fontsize=8.5)
    ax1.set_ylabel("False-Accept Rate (%) ↓")
    ax1.set_ylim(0, 118)
    ax1.legend(frameon=False, loc="center right", fontsize=8.0)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")

    # Panel (b): Three-Valued Outcomes on Fair 64-Record Multi-Hop Benchmark (Equal [s0, s1] Screenshots)
    cats = ["4-Hop Revisits\n(n=32)", "Sym. Cycles\n(n=16)", "Silent-Write\n(n=16)"]
    x2 = np.arange(len(cats))
    w2 = 0.26
    j_rec = [15 / 16 * 100, 8 / 8 * 100, 8 / 8 * 100]
    tbv_rec = [16 / 16 * 100, 4 / 8 * 100, 8 / 8 * 100]
    tbv_inc = [0.0, 8 / 16 * 100, 0.0]

    c1 = ax2.bar(x2 - w2, j_rec, w2, label="Prompted Judge Recall (%)", color="#7570b3", edgecolor="#222")
    c2 = ax2.bar(x2, tbv_rec, w2, label="TransitionBalance Recall (%)", color="#1b9e77", edgecolor="#222")
    c3 = ax2.bar(x2 + w2, tbv_inc, w2, label="TransitionBalance Certified Inconclusive (%)", color="#f59e0b", edgecolor="#222")
    for b in list(c1) + list(c2) + list(c3):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 2.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.8, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(cats, fontsize=8.5)
    ax2.set_ylabel("Rate (%)")
    ax2.set_ylim(0, 118)
    ax2.legend(frameon=False, loc="lower left", fontsize=7.8)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig3_confirmatory_and_longmemeval.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig2()
    make_fig3()
    print("Regenerated clean Figure 2 and Figure 3 (.png and .pdf) with proper $0 labels!")
