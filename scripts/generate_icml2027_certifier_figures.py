#!/usr/bin/env python3
"""Generate publication-grade ICML 2027 vector PDF figures directly from the unified 972-trajectory JSON."""

from __future__ import annotations

import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

DATA_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_unified_972_analysis_dec2026.json")
FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.9,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig1(data: dict) -> None:
    """(a) Symmetric Tuned-vs-Tuned 50-Seed OOF Task CV F1 across all 3 full benchmarks;
       (b) Raw vs. Matched-Volume F1 Gain across all 3 full benchmarks (2,916 complete calls)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.3))

    # Panel (a): Symmetric Tuned-vs-Tuned 5-Fold Task CV (50 seeds, pooled OOF F1)
    benches = [
        ("WorkArena-472", "WorkArena\n(n=472)"),
        ("VisualWebArena-300", "VisualWebArena\n(n=300)"),
        ("WebArena-200", "WebArena\n(n=200)"),
    ]
    h45_raw = [data[k]["symmetric_tuned_cv_50seeds"]["claude-haiku-4-5-20251001"]["raw_f1_pct"] for k, _ in benches]
    h45_tun = [data[k]["symmetric_tuned_cv_50seeds"]["claude-haiku-4-5-20251001"]["tuned_oof_f1_median_pct"] for k, _ in benches]
    s55_raw = [data[k]["symmetric_tuned_cv_50seeds"]["claude-sonnet-5-5"]["raw_f1_pct"] for k, _ in benches]
    s55_tun = [data[k]["symmetric_tuned_cv_50seeds"]["claude-sonnet-5-5"]["tuned_oof_f1_median_pct"] for k, _ in benches]

    x = np.arange(len(benches))
    w = 0.19
    b1 = ax1.bar(x - 1.5 * w, h45_raw, w, label="Haiku 4.5 (default 0.5)", color="#a6cee3", edgecolor="#222")
    b2 = ax1.bar(x - 0.5 * w, h45_tun, w, label="Haiku 4.5 (tuned CV)", color="#1b9e77", edgecolor="#222")
    b3 = ax1.bar(x + 0.5 * w, s55_raw, w, label="Sonnet 5.5 (default 0.5, 2× cost)", color="#fdbf6f", edgecolor="#222")
    b4 = ax1.bar(x + 1.5 * w, s55_tun, w, label="Sonnet 5.5 (tuned CV, 2× cost)", color="#d95f02", edgecolor="#222")

    for bars in (b1, b2, b3, b4):
        for b in bars:
            h = b.get_height()
            ax1.text(b.get_x() + b.get_width() / 2, h + 1.0, f"{h:.1f}", ha="center", va="bottom", fontsize=7.0, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels([lbl for _, lbl in benches], fontsize=8.3)
    ax1.set_ylabel("Pooled Out-of-Fold F1 (%) ↑")
    ax1.set_ylim(0, 99)
    ax1.legend(frameon=False, loc="upper left", ncol=2, fontsize=7.3)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Symmetric Tuned-vs-Tuned Task CV (50 Seeds, Pooled OOF)", fontsize=9.0, fontweight="bold", pad=8)

    # Panel (b): Raw vs. Matched-Volume F1 Gain across all 3 full benchmarks
    pair_specs = [
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WorkArena\nS5.5 vs H5.5"),
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WorkArena\nS5.5 vs H4.5"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-5-5", "VisualWA\nS5.5 vs H5.5"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nS5.5 vs H4.5"),
        ("VisualWebArena-300", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nH5.5 vs H4.5"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WebArena\nS5.5 vs H5.5"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WebArena\nS5.5 vs H4.5"),
    ]
    raw_f1 = [data[b]["pairs"][pk]["raw_f1_pp"] for b, pk, _ in pair_specs]
    mat_f1 = [data[b]["pairs"][pk]["matched_f1_pp"] for b, pk, _ in pair_specs]

    x2 = np.arange(len(pair_specs))
    w2 = 0.36
    c1 = ax2.bar(x2 - w2 / 2, raw_f1, w2, label="Raw F1 Gain (pp)", color="#7570b3", edgecolor="#222")
    c2 = ax2.bar(x2 + w2 / 2, mat_f1, w2, label="Matched-Volume F1 Gain 2D/(K+Σy) (pp)", color="#1b9e77", edgecolor="#222")
    ax2.axhline(0, color="#222", lw=0.9)
    for bars in (c1, c2):
        for b in bars:
            val = b.get_height()
            va = "bottom" if val >= 0 else "top"
            off = 0.45 if val >= 0 else -0.55
            ax2.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.1f}", ha="center", va=va, fontsize=6.9, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels([lbl for _, _, lbl in pair_specs], fontsize=7.2)
    ax2.set_ylabel("F1 Difference (percentage points)")
    ax2.set_ylim(-13.2, 15.8)
    ax2.legend(frameon=False, loc="lower left", fontsize=7.6)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) Raw F1 Inflation & Sign Reversals vs. Matched-Volume F1", fontsize=9.0, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2(data: dict) -> None:
    """5-Policy Human Audit Label Complexity across all 7 certified upgrades (ALL 3 full benchmarks)."""
    fig, ax = plt.subplots(figsize=(11.8, 4.0))

    specs = [
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WorkArena\nS5.5 vs H4.5\n(n=472)"),
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WorkArena\nS5.5 vs H5.5\n(n=472)"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nS5.5 vs H4.5\n(n=300)"),
        ("VisualWebArena-300", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nH5.5 vs H4.5\n(n=300)"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-5-5", "VisualWA\nS5.5 vs H5.5\n(n=300)"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WebArena\nS5.5 vs H5.5\n(n=200)"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WebArena\nS5.5 vs H4.5\n(n=200)"),
    ]
    policies = [
        ("random", "Random", "#bdbdbd"),
        ("disagreement_first", "Disagreement-First", "#d95f02"),
        ("uncertainty_first", "Uncertainty-First", "#7570b3"),
        ("contrast_weight_greedy", "Contrast-Weight Greedy", "#386cb0"),
        ("two_queue_ours", "Alternating Two-Queue (Ours)", "#1b9e77"),
    ]

    x = np.arange(len(specs))
    w = 0.16
    for idx, (pkey, label, color) in enumerate(policies):
        vals = [data[b]["pairs"][pk]["audit_5policies"][pkey]["median"] / data[b]["n"] * 100.0 for b, pk, _ in specs]
        bars = ax.bar(x + (idx - 2) * w, vals, w, label=label, color=color, edgecolor="#222", linewidth=0.7)
        if pkey in ("random", "two_queue_ours"):
            for bar in bars:
                h = bar.get_height()
                ax.text(bar.get_x() + bar.get_width() / 2, h + 1.3, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.0, fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in specs], fontsize=7.6)
    ax.set_ylabel("Median Human Labels to Certify D(y⁻) > 0 (%) ↓")
    ax.set_ylim(0, 114)
    ax.legend(frameon=False, loc="upper center", ncol=5, fontsize=7.6)
    ax.grid(axis="y", alpha=0.25, linestyle="--")
    ax.set_title("5-Policy Human Audit Label Complexity Across All 7 Certified Upgrades (100 Random Tie-Break Seeds)", fontsize=9.2, fontweight="bold", pad=10)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_two_queue_audit.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    d = json.loads(DATA_JSON.read_text())
    make_fig1(d)
    make_fig2(d)
    print("Regenerated unified 972-trajectory Figure 1 and Figure 2 cleanly!")
