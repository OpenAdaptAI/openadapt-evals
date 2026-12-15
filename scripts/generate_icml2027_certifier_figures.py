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
    "font.size": 8.8,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig1(data: dict) -> None:
    """(a) All 3 models: Raw default-0.5 vs. Tuned 50-Seed OOF 5-Fold Task CV F1 across all 3 subsets;
       (b) All 9 pairs: Raw vs. Matched-Volume F1 Gain across all 3 subsets."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 4.4))

    benches = [
        ("WorkArena-472", "WorkArena\n(n=472, 118 tasks)"),
        ("VisualWebArena-300", "VisualWebArena\n(n=300, 100 tasks)"),
        ("WebArena-200", "WebArena\n(n=200, 100 tasks)"),
    ]
    series = [
        ("claude-haiku-4-5-20251001", "raw_f1_pct", "H4.5 raw", "#a6cee3"),
        ("claude-haiku-4-5-20251001", "tuned_oof_f1_median_pct", "H4.5 tuned", "#1b9e77"),
        ("claude-haiku-5-5", "raw_f1_pct", "H5.5 raw", "#cab2d6"),
        ("claude-haiku-5-5", "tuned_oof_f1_median_pct", "H5.5 tuned", "#7570b3"),
        ("claude-sonnet-5-5", "raw_f1_pct", "S5.5 raw (2×)", "#fdbf6f"),
        ("claude-sonnet-5-5", "tuned_oof_f1_median_pct", "S5.5 tuned (2×)", "#d95f02"),
    ]

    x = np.arange(len(benches))
    w = 0.135
    for idx, (mkey, fkey, label, color) in enumerate(series):
        vals = [data[bk]["symmetric_tuned_cv_50seeds"][mkey][fkey] for bk, _ in benches]
        bars = ax1.bar(x + (idx - 2.5) * w, vals, w, label=label, color=color, edgecolor="#222", linewidth=0.65)
        for b in bars:
            h = b.get_height()
            ax1.text(b.get_x() + b.get_width() / 2, h + 0.9, f"{h:.0f}", ha="center", va="bottom", fontsize=6.4, fontweight="bold")

    ax1.set_xticks(x)
    ax1.set_xticklabels([lbl for _, lbl in benches], fontsize=7.9)
    ax1.set_ylabel("Pooled Out-of-Fold F1 (%) ↑")
    ax1.set_ylim(0, 102)
    ax1.legend(frameon=False, loc="upper left", ncol=3, fontsize=7.0)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) All 3 Judges: Default 0.5 vs. Tuned Task CV (50 Seeds)", fontsize=8.9, fontweight="bold", pad=8)

    # Panel (b): ALL 9 pairs across all 3 benchmarks
    pair_specs = [
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WA\nS5.5-H5.5"),
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WA\nS5.5-H4.5"),
        ("WorkArena-472", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "WA\nH5.5-H4.5"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "VWA\nS5.5-H4.5"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-5-5", "VWA\nS5.5-H5.5"),
        ("VisualWebArena-300", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "VWA\nH5.5-H4.5"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WebA\nS5.5-H5.5"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WebA\nS5.5-H4.5"),
        ("WebArena-200", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "WebA\nH5.5-H4.5"),
    ]
    raw_f1 = [data[b]["pairs"][pk]["raw_f1_pp"] for b, pk, _ in pair_specs]
    mat_f1 = [data[b]["pairs"][pk]["matched_f1_pp"] for b, pk, _ in pair_specs]

    x2 = np.arange(len(pair_specs))
    w2 = 0.37
    c1 = ax2.bar(x2 - w2 / 2, raw_f1, w2, label="Raw F1 Diff (pp)", color="#7570b3", edgecolor="#222", linewidth=0.65)
    c2 = ax2.bar(x2 + w2 / 2, mat_f1, w2, label="Matched-Volume F1 2D/(K+Σy) (pp)", color="#1b9e77", edgecolor="#222", linewidth=0.65)
    ax2.axhline(0, color="#222", lw=0.9)
    for bars in (c1, c2):
        for b in bars:
            val = b.get_height()
            va = "bottom" if val >= 0 else "top"
            off = 0.45 if val >= 0 else -0.55
            ax2.text(b.get_x() + b.get_width() / 2, val + off, f"{val:+.1f}", ha="center", va=va, fontsize=6.1, fontweight="bold")
    ax2.set_xticks(x2)
    ax2.set_xticklabels([lbl for _, _, lbl in pair_specs], fontsize=6.8)
    ax2.set_ylabel("F1 Difference (percentage points)")
    ax2.set_ylim(-13.5, 15.8)
    ax2.legend(frameon=False, loc="upper right", fontsize=7.4)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) All 9 Pairs: Raw vs. Matched-Volume F1 Difference", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2(data: dict) -> None:
    """5-Policy Human Audit Label Complexity across all 6 positive-margin upgrades (100 random tie-break seeds)."""
    fig, ax = plt.subplots(figsize=(11.4, 3.95))

    specs = [
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "WorkArena\nS5.5 vs H4.5\n(n=472)"),
        ("WorkArena-472", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WorkArena\nS5.5 vs H5.5\n(n=472)"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nS5.5 vs H4.5\n(n=300)"),
        ("VisualWebArena-300", "claude-haiku-5-5__vs__claude-haiku-4-5-20251001", "VisualWA\nH5.5 vs H4.5\n(n=300)"),
        ("VisualWebArena-300", "claude-sonnet-5-5__vs__claude-haiku-5-5", "VisualWA\nS5.5 vs H5.5\n(n=300)"),
        ("WebArena-200", "claude-sonnet-5-5__vs__claude-haiku-5-5", "WebArena\nS5.5 vs H5.5\n(n=200)"),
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
                ax.text(bar.get_x() + bar.get_width() / 2, h + 1.3, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.2, fontweight="bold")

    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, _, lbl in specs], fontsize=7.8)
    ax.set_ylabel("Median Human Labels to Certify D(y⁻) > 0 (%) ↓")
    ax.set_ylim(0, 114)
    ax.legend(frameon=False, loc="upper center", ncol=5, fontsize=7.6)
    ax.grid(axis="y", alpha=0.25, linestyle="--")
    ax.set_title("5-Policy Human Audit Label Complexity Across All 6 Positive-Margin Pairs (100 Random Tie-Break Seeds)", fontsize=9.1, fontweight="bold", pad=10)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_two_queue_audit.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    d = json.loads(DATA_JSON.read_text())
    make_fig1(d)
    make_fig2(d)
    print("Regenerated v5 Figure 1 (all 3 models & all 9 pairs) and Figure 2 (all 6 positive-margin pairs) cleanly!")
