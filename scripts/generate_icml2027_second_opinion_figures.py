#!/usr/bin/env python3
"""Generate Page-1 Killer Figure & Hero Figures for 'The Value of a Second Opinion: What AI Leaderboards Cannot Tell You':
  Fig 1: Standalone Leaderboard vs. Second-Opinion Complementarity Matrix (10 diverse RewardBench models, 5-fold canonical-prompt CV, zero leakage!)
  Fig 2: (a) Blackwell Option-Value Factorization (Cheap Uncertainty mu(1-mu) vs. Conditional Lift TV_s across real Math & RewardBench bins);
         (b) Option-Value Superlevel Routing vs. Uncertainty Routing vs. Sharp Leaderboard Ambiguity Intervals across all 3 domains (RewardBench, GSM8K/MATH, CUA)!
"""

from __future__ import annotations

import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.7,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_page1_matrix() -> None:
    d = json.loads((RES_DIR / "icml2027_second_opinion_756pairs_dec2026.json").read_text())
    # Pick 10 diverse representative models spanning 8 families & 60%->95% standalone accuracy
    picked = [
        "Skywork-27B-v0.2",
        "Skywork-8B-v0.2",
        "GRM-Llama3-8B",
        "InternLM2-20B",
        "GRM-Gemma2-2B",
        "InternLM2-1.8B",
        "Tulu2-70B-DPO",
        "zephyr-7b-beta",
        "Tulu2-70B-RM",
        "DeBERTa-v3-L",
    ]
    short = [
        "Skywork-27B", "Skywork-8B", "GRM-8B", "InternLM-20B", "GRM-2B",
        "InternLM-1.8B", "Tulu2-70B-DPO", "Zephyr-7B", "Tulu2-70B-RM", "DeBERTa-L",
    ]
    pair_map = {(p["first"], p["second"]): p for p in d["all_pairs"]}
    standalone = [d["standalone_leaderboard"][m] for m in picked]

    k = len(picked)
    mat = np.zeros((k, k))
    for i, m1 in enumerate(picked):
        for j, m2 in enumerate(picked):
            if i == j:
                mat[i, j] = np.nan
            else:
                mat[i, j] = pair_map[(m1, m2)]["cv_ov_gain_pp"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 4.7), gridspec_kw={"width_ratios": [1.0, 1.85]})

    # Left: Conventional Standalone Leaderboard
    y = np.arange(k)
    bars = ax1.barh(y, standalone, color="#7570b3", edgecolor="#222", linewidth=0.7)
    ax1.set_yticks(y)
    ax1.set_yticklabels(short, fontsize=8.0, fontweight="bold")
    ax1.invert_yaxis()
    ax1.set_xlim(50, 102)
    ax1.set_xlabel("Standalone Preference Accuracy (%)")
    ax1.set_title("(a) Conventional Standalone Leaderboard", fontsize=9.1, fontweight="bold", pad=8)
    ax1.grid(axis="x", alpha=0.25, linestyle="--")
    for b, val in zip(bars, standalone):
        ax1.text(val + 0.6, b.get_y() + b.get_height() / 2, f"{val:.1f}%", va="center", fontsize=7.4, fontweight="bold")

    # Right: Second-Opinion Complementarity Matrix (5-fold canonical-prompt CV gain at <=20% calls)
    cmap = plt.cm.YlGn
    cmap.set_bad(color="#f0f0f0")
    im = ax2.imshow(mat, cmap=cmap, vmin=0.0, vmax=8.0, aspect="auto")
    ax2.set_xticks(np.arange(k))
    ax2.set_xticklabels(short, rotation=38, ha="right", fontsize=7.5)
    ax2.set_yticks(np.arange(k))
    ax2.set_yticklabels([""] * k)
    ax2.set_xlabel("Second-Opinion Judge (≤20% calls, 5-Fold Canonical-Prompt CV)")
    ax2.set_title("(b) Second-Opinion Complementarity Matrix (Gain over Row Judge, pp)", fontsize=9.1, fontweight="bold", pad=8)

    for i in range(k):
        for j in range(k):
            if i == j:
                ax2.text(j, i, "—", ha="center", va="center", color="#999", fontsize=8.0)
            else:
                v = mat[i, j]
                # Highlight weaker-improves-stronger cells (j > i and v >= 1.0) with a bold border!
                is_weaker_win = (j > i) and (v >= 1.0)
                txt_col = "white" if v >= 4.5 else "#111"
                ax2.text(j, i, f"{v:+.1f}", ha="center", va="center", color=txt_col,
                         fontsize=7.0, fontweight="bold" if is_weaker_win or v >= 2.0 else "normal")
                if is_weaker_win:
                    rect = plt.Rectangle((j - 0.48, i - 0.48), 0.96, 0.96, fill=False, edgecolor="#d95f02", linewidth=1.6)
                    ax2.add_patch(rect)

    cbar = fig.colorbar(im, ax=ax2, fraction=0.035, pad=0.02)
    cbar.set_label("Held-Out CV Gain (pp)", fontsize=8.0)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_second_opinion_matrix.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2_ambiguity_and_option_value() -> None:
    rb = json.loads((RES_DIR / "icml2027_second_opinion_756pairs_dec2026.json").read_text())
    math_d = json.loads((RES_DIR / "icml2027_second_opinion_math_bon_dec2026.json").read_text())
    pair_map = {(p["first"], p["second"]): p for p in rb["all_pairs"]}

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

    # Panel (a): Standalone Leaderboard Ambiguity Intervals vs Realized 20% Cascade Accuracy (Theorem 1!)
    cases = [
        ("RB: GRM-8B\n+20% Int-20B", pair_map[("GRM-Llama3-8B", "InternLM2-20B")]),
        ("RB: Int-1.8B\n+20% Tulu70-DPO", pair_map[("InternLM2-1.8B", "Tulu2-70B-DPO")]),
        ("RB: GRM-2B\n+20% Tulu70-RM", pair_map[("GRM-Gemma2-2B", "Tulu2-70B-RM")]),
        ("RB: Sky-27B\n+20% DeBERTa", pair_map[("Skywork-27B-v0.2", "DeBERTa-v3-L")]),
        ("MATH (Qwen):\nSky-8B + PRM-7B", math_d["qwen2.5-1.5b_math"]["directions"]["Skywork-8B__to__PRM-7B"]),
        ("MATH (Llama):\nSky-4B + PRM-7B", math_d["llama3.2-3b_math"]["directions"]["Skywork-4B__to__PRM-7B"]),
    ]
    x = np.arange(len(cases))
    for i, (lbl, rec) in enumerate(cases):
        lo, hi = rec["leaderboard_amb_interval"]
        ax1.plot([i, i], [lo, hi], color="#bdbdbd", linewidth=7.5, solid_capstyle="round", zorder=1,
                 label="Leaderboard Ambiguity Range [min, max]" if i == 0 else "")
        ax1.scatter([i], [rec["first_acc"]], color="#7570b3", s=55, zorder=3, edgecolor="#222",
                    label="First Judge Alone" if i == 0 else "")
        ax1.scatter([i], [rec["cv_unc_acc"]], color="#d95f02", marker="s", s=50, zorder=4, edgecolor="#222",
                    label="20% Uncertainty Cascade (CV)" if i == 0 else "")
        ax1.scatter([i], [rec["cv_ov_acc"]], color="#1b9e77", marker="^", s=65, zorder=5, edgecolor="#222",
                    label="Option-Value Router (CV, ≤20%)" if i == 0 else "")
    ax1.set_xticks(x)
    ax1.set_xticklabels([c[0] for c in cases], fontsize=7.2)
    ax1.set_ylabel("Accuracy (%) ↑")
    ax1.set_ylim(35, 100)
    ax1.legend(frameon=True, facecolor="white", framealpha=0.9, edgecolor="#ddd", loc="lower left", fontsize=7.2)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Leaderboard Ambiguity Bounds vs. Realized Second-Opinion Accuracy", fontsize=8.8, fontweight="bold", pad=8)

    # Panel (b): Blackwell Option-Value Factorization on Real Math Pool (Qwen1.5B, 33,920 candidates: PRM-7B -> Skywork-8B)
    prof = math_d["qwen2.5-1.5b_math"]["blackwell_profile_m1_to_m2"]
    bx = np.arange(len(prof))
    unc = [b["uncertainty"] for b in prof]
    tv = [b["tv_lift"] for b in prof]
    ov = [b["max_option_value"] for b in prof]
    w = 0.27
    ax2.bar(bx - w, unc, w, label=r"Cheap Uncertainty $\mu(s)(1-\mu(s))$", color="#7570b3", edgecolor="#222", linewidth=0.6)
    ax2.bar(bx, tv, w, label=r"Second-Judge Lift $\mathrm{TV}_s$", color="#d95f02", edgecolor="#222", linewidth=0.6)
    ax2.bar(bx + w, ov, w, label=r"Option Value $\mu(1-\mu)\cdot\mathrm{TV}_s$", color="#1b9e77", edgecolor="#222", linewidth=0.6)
    ax2.set_xticks(bx)
    ax2.set_xticklabels([f"Bin {i+1}\n(μ={b['mu']:.2f})" for i, b in enumerate(prof)], fontsize=7.0)
    ax2.set_ylabel("Magnitude (Theorem 2 Factorization)")
    ax2.legend(frameon=False, loc="upper left", fontsize=7.4)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) Blackwell Factorization Across Score Bins (Math, N=33,920)", fontsize=8.8, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_second_opinion_theory.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_page1_matrix()
    make_fig2_ambiguity_and_option_value()
    print("Generated Page-1 Complementarity Matrix & Figure 2 cleanly!")
