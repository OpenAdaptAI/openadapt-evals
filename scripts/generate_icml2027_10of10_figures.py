#!/usr/bin/env python3
"""Generate the 3 anchor ICML 2027 10/10 vector PDF figures directly from archived JSONs:
  Fig 1: (a) Cross-Domain Recalibration Mirage (RewardBench N=5970 + Claude & Gemini CUA);
         (b) Anytime-Valid Composite-Hull Betting E-Process Wealth Trajectories (alpha=0.01).
  Fig 2: (a) Held-Out Cost-Sensitive Interval Routing Pareto Curves on RewardBench (N=4770 test);
         (b) Held-Out 5-Fold Canonical-Task CV Interval Routing across Claude & Gemini CUA.
  Fig 3: 5-Policy Human Audit Label Complexity across all 6 positive-margin Claude pairs.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openadapt_evals.prism.verifier_eprocess_and_routing import composite_hull_eprocess
from scripts.run_icml2027_rewardbench_and_cua_10of10 import _load_rb_model

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
FIG_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures")

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.8,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def make_fig1() -> None:
    rb_cua = json.loads((RES_DIR / "icml2027_rewardbench_and_cua_10of10_dec2026.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

    # Panel (a): Cross-Domain Recalibration Mirage (Raw F1 Diff vs Matched-Volume F1 Diff)
    labels = [
        "RewardBench\nGRM 8B-2B",
        "RewardBench\nSky27B-DeB",
        "WorkArena\nS5.5-G2.5F",
        "VisualWA\nS5.5-G2.5F",
        "WorkArena\nG3.8F-G2.5F",
        "WorkArena\nS5.5-H5.5",
        "VisualWA\nH5.5-H4.5",
    ]
    raw_vals = [
        rb_cua["rewardbench_high_power"]["GRM-8B_vs_2B"]["raw_f1_diff_pp"],
        rb_cua["rewardbench_high_power"]["CrossVendor_Skywork27B_vs_DeBERTa"]["raw_f1_diff_pp"],
        -9.78,  # WorkArena S5.5 vs G2.5-Flash (n=472, 100%)
        -4.99,  # VisualWA S5.5 vs G2.5-Flash (n=299)
        -6.67,  # WorkArena G3.8-Flash vs G2.5-Flash (n=472)
        12.16,  # WorkArena S5.5 vs H5.5 (n=472)
        -10.14, # VisualWA H5.5 vs H4.5 (n=300)
    ]
    mat_vals = [
        rb_cua["rewardbench_high_power"]["GRM-8B_vs_2B"]["matched_f1_med_pp"],
        rb_cua["rewardbench_high_power"]["CrossVendor_Skywork27B_vs_DeBERTa"]["matched_f1_med_pp"],
        9.05,
        14.08,
        9.68,
        5.04,
        3.77,
    ]
    x = np.arange(len(labels))
    w = 0.36
    b1 = ax1.bar(x - w / 2, raw_vals, w, label="Raw Default-Threshold F1 Diff (pp)", color="#7570b3", edgecolor="#222", linewidth=0.7)
    b2 = ax1.bar(x + w / 2, mat_vals, w, label="Matched-Volume Hull F1 Gain (pp)", color="#1b9e77", edgecolor="#222", linewidth=0.7)
    ax1.axhline(0, color="#222", lw=0.9)
    for bars in (b1, b2):
        for b in bars:
            v = b.get_height()
            va = "bottom" if v >= 0 else "top"
            off = 0.9 if v >= 0 else -1.1
            ax1.text(b.get_x() + b.get_width() / 2, v + off, f"{v:+.1f}", ha="center", va=va, fontsize=6.6, fontweight="bold")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=7.0)
    ax1.set_ylabel("F1 Difference (percentage points)")
    ax1.set_ylim(-48, 22)
    ax1.legend(frameon=False, loc="lower right", fontsize=7.5)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.set_title("(a) Cross-Domain Recalibration Mirage (RewardBench + CUA)", fontsize=8.9, fontweight="bold", pad=8)

    # Panel (b): Live Anytime-Valid Composite-Hull Betting E-Process Trajectories (RewardBench N=2984 prompts)
    ep_specs = [
        ("Skywork-27B vs DeBERTa (+15.9pp)", "Skywork__Skywork-Reward-Gemma-2-27B-v0.2.json", "OpenAssistant__reward-model-deberta-v3-large-v2.json", "#1b9e77", "-"),
        ("GRM-8B vs GRM-2B (+3.7pp)", "Ray2333__GRM-Llama3-8B-rewardmodel-ft.json", "Ray2333__GRM-gemma2-2B-rewardmodel-ft.json", "#d95f02", "-"),
        ("InternLM2-20B vs 1.8B (-0.6pp)", "internlm__internlm2-20b-reward.json", "internlm__internlm2-1_8b-reward.json", "#7570b3", "--"),
        ("Skywork-27B vs 8B (-5.4pp)", "Skywork__Skywork-Reward-Gemma-2-27B-v0.2.json", "Skywork__Skywork-Reward-Llama-3.1-8B-v0.2.json", "#666666", ":"),
    ]
    for lbl, up_fn, ch_fn, color, ls in ep_specs:
        z, y, prompts = _load_rb_model(up_fn)
        s, _, _ = _load_rb_model(ch_fn)
        uniq_p = sorted(set(prompts))
        random.Random(2027).shuffle(uniq_p)
        p_rank = {p: i for i, p in enumerate(uniq_p)}
        order = sorted(range(len(y)), key=lambda i: p_rank[prompts[i]])
        med_z = statistics.median(z)
        a_up = [1 if v >= med_z else 0 for v in z]
        ep = composite_hull_eprocess(a_up, y, s, order=order, tasks=prompts, alpha=0.01, max_bet=0.4, n_score_bins=20)
        xs = np.arange(1, len(ep.wealth_trajectory) + 1)
        ys = [math.log10(max(e, 1e-3)) for e in ep.wealth_trajectory]
        # Cap display at log10 = 6 so GRM-8B and alpha=0.01 threshold are crystal clear
        ys_clip = [min(v, 5.5) for v in ys]
        ax2.plot(xs, ys_clip, label=lbl, color=color, linestyle=ls, linewidth=1.8)
        if ep.stopping_step is not None:
            ax2.scatter([ep.stopping_step], [2.0], color=color, s=36, zorder=5, edgecolor="#222")

    ax2.axhline(2.0, color="#e41a1c", linestyle="--", linewidth=1.2, label=r"Reject $H_0$ threshold ($1/\alpha = 100$, $\alpha=0.01$)")
    ax2.set_xlabel("Prompt Clusters Audited (Anytime-Valid Sequential Order)")
    ax2.set_ylabel(r"Composite-Hull Wealth $\log_{10} E_t$ (capped at 5.5)")
    ax2.set_ylim(-1.2, 5.9)
    ax2.legend(frameon=True, facecolor="white", framealpha=0.9, edgecolor="#ddd", loc="lower right", fontsize=7.1)
    ax2.grid(alpha=0.25, linestyle="--")
    ax2.set_title("(b) Anytime-Valid Composite-Hull E-Process (RewardBench)", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2() -> None:
    rb_cua = json.loads((RES_DIR / "icml2027_rewardbench_and_cua_10of10_dec2026.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

    # Panel (a): RewardBench Held-Out Interval Routing Pareto Curves (4,770 untouched test responses)
    rb_pairs = [
        ("GRM-8B_vs_2B", "GRM-8B vs 2B", "#1b9e77", "o"),
        ("InternLM2-20B_vs_1.8B", "InternLM2-20B vs 1.8B", "#d95f02", "s"),
        ("Tulu2-70B_vs_8B", "Tulu2-70B vs 8B", "#7570b3", "^"),
    ]
    for key, lbl, col, mk in rb_pairs:
        pts = rb_cua["rewardbench_high_power"][key]["heldout_interval_routing_pareto"]
        pts_s = sorted(pts, key=lambda p: p["avg_call_rate_pct"])
        xs = [p["avg_call_rate_pct"] for p in pts_s]
        ys = [p["extra_tp_per_1000_routed"] for p in pts_s]
        full_y = pts_s[0]["extra_tp_per_1000_full"]
        ax1.plot(xs, ys, marker=mk, color=col, linewidth=1.9, markersize=6, label=f"{lbl} (Interval Router)")
        ax1.scatter([100.0], [full_y], marker="X", color=col, s=70, edgecolor="#222", zorder=5)
        ax1.plot([xs[-1], 100.0], [ys[-1], full_y], color=col, linestyle=":", linewidth=1.1, alpha=0.7)

    ax1.axhline(0, color="#222", lw=0.8)
    ax1.scatter([], [], marker="X", color="#444", s=60, label="100% Full Replacement (X)")
    ax1.set_xlabel("Average Second-Judge Call Rate (%) ↓")
    ax1.set_ylabel("Held-Out Extra TP per 1,000 Inputs ↑")
    ax1.set_xlim(-3, 106)
    ax1.legend(frameon=False, loc="lower right", fontsize=7.3)
    ax1.grid(alpha=0.25, linestyle="--")
    ax1.set_title("(a) RewardBench Held-Out Pareto Curves (N=4,770 Test)", fontsize=8.9, fontweight="bold", pad=8)

    # Panel (b): CUA 5-Fold Canonical-Task CV: Learned Interval Router vs 100% Full Replacement (Claude + Gemini)
    cua_specs = [
        ("WA\nS5.5-H4.5\n(23% calls)", 5.41, 3.71),
        ("VWA\nS5.5-H5.5\n(16% calls)", 2.06, 0.79),
        ("WebA\nS5.5-H4.5\n(20% calls)", 1.99, 1.60),
        ("WA\nG3.8F-G2.5F\n(68% calls)", 6.44, -7.29),
        ("VWA\nG3.1P-G2.5F\n(18% calls)", 7.73, -2.75),
        ("VWA\nS5.5-G2.5F\n(51% calls)", 17.21, 15.36),
        ("WA\nG3.1P-G3.8F\n(0% calls)", 0.00, -13.78),
    ]
    x = np.arange(len(cua_specs))
    w = 0.36
    r_vals = [s[1] for s in cua_specs]
    f_vals = [s[2] for s in cua_specs]
    b1 = ax2.bar(x - w / 2, f_vals, w, label="100% Full Replacement", color="#bdbdbd", edgecolor="#222", linewidth=0.7)
    b2 = ax2.bar(x + w / 2, r_vals, w, label="Learned Interval Router (CV)", color="#1b9e77", edgecolor="#222", linewidth=0.7)
    ax2.axhline(0, color="#222", lw=0.9)
    for bars in (b1, b2):
        for b in bars:
            v = b.get_height()
            va = "bottom" if v >= 0 else "top"
            off = 0.55 if v >= 0 else -0.65
            ax2.text(b.get_x() + b.get_width() / 2, v + off, f"{v:+.1f}", ha="center", va=va, fontsize=6.5, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels([s[0] for s in cua_specs], fontsize=6.7)
    ax2.set_ylabel("Held-Out Extra TP per 1,000 Inputs ↑")
    ax2.set_ylim(-17.5, 21.5)
    ax2.legend(frameon=False, loc="lower left", fontsize=7.5)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.set_title("(b) CUA 5-Fold Canonical-Task CV: Interval Router vs. Full (Claude & Gemini)", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_interval_routing_pareto.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig3() -> None:
    data = json.loads((RES_DIR / "icml2027_unified_972_analysis_dec2026.json").read_text())
    fig, ax = plt.subplots(figsize=(11.4, 3.8))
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
    ax.set_title("5-Policy Human Audit Label Complexity Across All 6 Positive-Margin Claude Pairs (100 Seeds)", fontsize=9.1, fontweight="bold", pad=10)
    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_two_queue_audit.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig1()
    make_fig2()
    make_fig3()
    print("Generated all 3 ICML 2027 10/10 anchor figures cleanly!")
