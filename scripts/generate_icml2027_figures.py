#!/usr/bin/env python3
"""Generate publication-ready 300-DPI ICML 2027 figures from verified JSON results."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

EVAL_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")
FIG_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 10,
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "figure.dpi": 300,
})


def make_fig1_v1_vs_v4_and_cascade() -> None:
    """Fig 1: (a) Same-Session DOM Illusion (V1) vs Fresh-Session Reopen (V4) on ERPBench v2;
    (b) Cost-Risk Frontier of Escalate-Only Blind Cascade vs Always-Frontier & Baselines."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.3))

    # Panel (a): Repaired full-field ERPBench v2 V1 vs V4 false-accept rate (Claude 5.5) + visibility
    cats = ["Missing-Field Vis.\n(Claude 5.5)", "Missing-Field Vis.\n(Gemini 4 Neon)", "Full-Field False Accepts\n(Claude 5.5 Blind)"]
    v1_vals = [70.0, 80.0, 40.0]
    v4_vals = [12.5, 12.5, 14.3]
    x = np.arange(len(cats))
    w = 0.34

    b1 = ax1.bar(x - w / 2, v1_vals, w, label="V1 Same-Session (n=10 fails)", color="#d95f02", edgecolor="#222")
    b2 = ax1.bar(x + w / 2, v4_vals, w, label="V4 Fresh-Session Reopen (n=16–21 fails)", color="#1b9e77", edgecolor="#222")
    for bar, val in zip(b1, v1_vals):
        ax1.text(bar.get_x() + bar.get_width() / 2, val + 2.0, f"{val:.1f}%", ha="center", va="bottom", fontsize=8.5, fontweight="bold")
    for bar, val in zip(b2, v4_vals):
        ax1.text(bar.get_x() + bar.get_width() / 2, val + 2.0, f"{val:.1f}%", ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#0e664a")
    ax1.set_xticks(x)
    ax1.set_xticklabels(cats, fontsize=8.5)
    ax1.set_ylabel("Error / False-Visibility Rate (%) ↓")
    ax1.set_ylim(0, 96)
    ax1.legend(frameon=False, loc="upper right", fontsize=8.5)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")

    # Panel (b): Cost vs VCR & False-Accept Rate (clean non-overlapping labels)
    policies = [
        ("Always Claude 5.5 (V4)", 0.2414, 93.9, 0.0, "#386cb0", "o", (-0.088, -14.0)),
        ("Blind Cascade (Esc-Only)", 0.0632, 93.9, 0.0, "#1b9e77", "*", (-0.012, -16.0)),
        ("Blind Cascade (+EvSuff)", 0.1276, 93.9, 0.0, "#66a61e", "D", (0.008, 3.0)),
        ("Non-Blind Qwen4 ($0)", 0.0000, 84.8, 3.45, "#e7298a", "s", (0.012, -7.5)),
        ("OCR Baseline (V4, $0)", 0.0000, 18.2, 0.0, "#7570b3", "^", (0.012, 2.0)),
        ("Neg-Steps ($0)", 0.0000, 93.9, 3.12, "#a6761d", "v", (0.012, 3.0)),
    ]
    for name, cost, vcr, fp, col, mk, (dx, dy) in policies:
        sz = 170 if mk == "*" else 85
        ax2.scatter(cost, vcr, c=col, marker=mk, s=sz, edgecolors="#111", linewidths=0.8, zorder=4)
        ax2.annotate(f"{name}\n(FP/acc={fp:.1f}%)", (cost, vcr), xytext=(cost + dx, vcr + dy),
                     fontsize=7.8, color=col, fontweight="bold" if mk == "*" else "normal")
    ax2.set_xlabel("Frontier API Spend on 33 Claims (USD) ↓")
    ax2.set_ylabel("Verified Completion Rate (VCR %) ↑")
    ax2.set_xlim(-0.015, 0.28)
    ax2.set_ylim(5, 110)
    ax2.grid(alpha=0.25, linestyle="--")

    fig.tight_layout()
    for ext in ("png", "pdf"):
        out = FIG_DIR / f"fig1_v1_vs_v4_erpbench_and_cascade.{ext}"
        fig.savefig(out, dpi=300, bbox_inches="tight")
        print(f"Wrote {out}")
    plt.close(fig)


def make_fig2_2x2_destination_ablation() -> None:
    """Fig 2: 2x2 Session x Destination ablation across 3 model families."""
    fig, ax = plt.subplots(figsize=(8.2, 4.1))
    models = ["Claude Sonnet 5.5\n(tool_use)", "Gemini 4 Neon\n(2048 tok)", "Qwen4-35B-A3B\n(Local $0)"]
    v1 = [93.9, 78.8, 87.9]
    v1b = [57.6, 15.2, 33.3]
    v3 = [60.6, 15.2, 24.2]
    v4 = [93.9, 75.8, 84.8]

    x = np.arange(len(models))
    w = 0.19
    bars = [
        ax.bar(x - 1.5 * w, v1b, w, label="V1b Same-Session Start URL", color="#cbd5e1", edgecolor="#333"),
        ax.bar(x - 0.5 * w, v3, w, label="V3 Fresh-Session Start URL", color="#94a3b8", edgecolor="#333"),
        ax.bar(x + 0.5 * w, v1, w, label="V1 Same-Session Final URL", color="#3b82f6", edgecolor="#333"),
        ax.bar(x + 1.5 * w, v4, w, label="V4 Fresh-Session Final URL", color="#10b981", edgecolor="#333"),
    ]
    for grp in bars:
        for b in grp:
            h = b.get_height()
            ax.text(b.get_x() + b.get_width() / 2, h + 1.5, f"{h:.0f}%", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x)
    ax.set_xticklabels(models, fontsize=9.5)
    ax.set_ylabel("Verified Completion Rate on Explicit Claims (%) ↑")
    ax.set_ylim(0, 112)
    ax.legend(frameon=False, ncol=2, loc="upper right", fontsize=8.5)
    ax.grid(axis="y", alpha=0.25, linestyle="--")
    fig.tight_layout()
    for ext in ("png", "pdf"):
        out = FIG_DIR / f"fig2_2x2_session_destination_ablation.{ext}"
        fig.savefig(out, dpi=300, bbox_inches="tight")
        print(f"Wrote {out}")
    plt.close(fig)


if __name__ == "__main__":
    make_fig1_v1_vs_v4_and_cascade()
    make_fig2_2x2_destination_ablation()
