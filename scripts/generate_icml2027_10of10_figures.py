#!/usr/bin/env python3
"""Generate the 3 anchor ICML 2027 v7 vector PDF figures directly from archived JSONs:
  Fig 1: (a) Cross-Domain Recalibration Mirage (RewardBench N=5970 + Claude & Gemini CUA);
         (b) Airtight Split-Sample Composite-Hull Betting E-Process Wealth Trajectories (alpha=0.01, 2233 untouched test prompts).
  Fig 2: (a) Held-Out Cost-Sensitive Interval Routing Pareto Curves on RewardBench (2233 untouched test prompts);
         (b) Held-Out 5-Fold Canonical-Task CV Interval Routing across Claude & Gemini CUA (from archived JSONs).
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

from openadapt_evals.prism.verifier_eprocess_and_routing import split_sample_composite_hull_eprocess
from scripts.run_icml2027_rewardbench_and_cua_10of10 import CANON_PROMPTS, _load_rb_model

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
    gem = json.loads((RES_DIR / "icml2027_gemini_crossvendor_972_analysis_dec2026.json").read_text())
    cl = json.loads((RES_DIR / "icml2027_unified_972_analysis_dec2026.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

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
        rb_cua["rewardbench_high_power"]["pairs"]["GRM-8B_vs_2B"]["raw_f1_diff_pp"],
        rb_cua["rewardbench_high_power"]["pairs"]["CrossVendor_Skywork27B_vs_DeBERTa"]["raw_f1_diff_pp"],
        gem["workarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["raw_f1_pp"],
        gem["visualwebarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["raw_f1_pp"],
        gem["workarena"]["pairs"]["gemini-3.8-flash__vs__gemini-2.5-flash"]["raw_f1_pp"],
        cl["WorkArena-472"]["pairs"]["claude-sonnet-5-5__vs__claude-haiku-5-5"]["raw_f1_pp"],
        cl["VisualWebArena-300"]["pairs"]["claude-haiku-5-5__vs__claude-haiku-4-5-20251001"]["raw_f1_pp"],
    ]
    mat_vals = [
        rb_cua["rewardbench_high_power"]["pairs"]["GRM-8B_vs_2B"]["matched_f1_pp"],
        rb_cua["rewardbench_high_power"]["pairs"]["CrossVendor_Skywork27B_vs_DeBERTa"]["matched_f1_pp"],
        gem["workarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["matched_f1_pp"],
        gem["visualwebarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["matched_f1_pp"],
        gem["workarena"]["pairs"]["gemini-3.8-flash__vs__gemini-2.5-flash"]["matched_f1_pp"],
        cl["WorkArena-472"]["pairs"]["claude-sonnet-5-5__vs__claude-haiku-5-5"]["matched_f1_pp"],
        cl["VisualWebArena-300"]["pairs"]["claude-haiku-5-5__vs__claude-haiku-4-5-20251001"]["matched_f1_pp"],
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

    # Panel (b): Airtight Split-Sample Composite-Hull Betting E-Process (500 cal -> 2,233 untouched test prompts)
    uniq_p = sorted(set(CANON_PROMPTS))
    random.Random(2027).shuffle(uniq_p)
    cal_prompts = set(uniq_p[:500])
    p_rank = {p: i for i, p in enumerate(uniq_p)}

    ep_specs = [
        ("Skywork-27B vs DeBERTa (+15.9pp)", "Skywork__Skywork-Reward-Gemma-2-27B-v0.2.json", "OpenAssistant__reward-model-deberta-v3-large-v2.json", "#1b9e77", "-"),
        ("GRM-8B vs GRM-2B (+3.7pp)", "Ray2333__GRM-Llama3-8B-rewardmodel-ft.json", "Ray2333__GRM-gemma2-2B-rewardmodel-ft.json", "#d95f02", "-"),
        ("InternLM2-20B vs 1.8B (-0.5pp)", "internlm__internlm2-20b-reward.json", "internlm__internlm2-1_8b-reward.json", "#7570b3", "--"),
        ("Skywork-27B vs 8B (-5.4pp)", "Skywork__Skywork-Reward-Gemma-2-27B-v0.2.json", "Skywork__Skywork-Reward-Llama-3.1-8B-v0.2.json", "#666666", ":"),
    ]
    for lbl, up_fn, ch_fn, color, ls in ep_specs:
        z, y, prompts = _load_rb_model(up_fn)
        s, _, _ = _load_rb_model(ch_fn)
        cal_idx = [i for i, p in enumerate(prompts) if p in cal_prompts]
        te_idx = sorted([i for i, p in enumerate(prompts) if p not in cal_prompts], key=lambda i: p_rank[prompts[i]])
        med_cal = statistics.median(z[i] for i in cal_idx)
        a_cal = [1 if z[i] >= med_cal else 0 for i in cal_idx]
        a_te = [1 if z[i] >= med_cal else 0 for i in te_idx]
        ep = split_sample_composite_hull_eprocess(
            a_cal, [s[i] for i in cal_idx],
            a_te, [y[i] for i in te_idx], [s[i] for i in te_idx],
            tasks_test=[prompts[i] for i in te_idx], alpha=0.01, max_bet=0.4, n_thresholds=20,
        )
        xs = np.arange(1, len(ep.wealth_trajectory) + 1)
        ys_clip = [min(math.log10(max(e, 1e-3)), 5.5) for e in ep.wealth_trajectory]
        ax2.plot(xs, ys_clip, label=lbl, color=color, linestyle=ls, linewidth=1.8)
        if ep.stopping_step is not None:
            ax2.scatter([ep.stopping_step], [2.0], color=color, s=36, zorder=5, edgecolor="#222")

    ax2.axhline(2.0, color="#e41a1c", linestyle="--", linewidth=1.2, label=r"Reject $H_0$ ($1/\alpha = 100$, $\alpha=0.01$)")
    ax2.set_xlabel("Untouched Test Prompt Clusters Audited (Split-Sample i.i.d.)")
    ax2.set_ylabel(r"Composite-Hull Wealth $\log_{10} E_t$ (capped at 5.5)")
    ax2.set_ylim(-1.2, 5.9)
    ax2.legend(frameon=True, facecolor="white", framealpha=0.9, edgecolor="#ddd", loc="lower right", fontsize=7.0)
    ax2.grid(alpha=0.25, linestyle="--")
    ax2.set_title("(b) Split-Sample Composite-Hull E-Process (2,233 Test Prompts)", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig1_recalibration_mirage.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_fig2() -> None:
    rb_cua = json.loads((RES_DIR / "icml2027_rewardbench_and_cua_10of10_dec2026.json").read_text())
    gem = json.loads((RES_DIR / "icml2027_gemini_crossvendor_972_analysis_dec2026.json").read_text())
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.35))

    rb_pairs = [
        ("GRM-8B_vs_2B", "GRM-8B vs 2B", "#1b9e77", "o"),
        ("InternLM2-20B_vs_1.8B", "InternLM2-20B vs 1.8B", "#d95f02", "s"),
        ("Tulu2-70B_vs_8B", "Tulu2-70B vs 8B", "#7570b3", "^"),
    ]
    for key, lbl, col, mk in rb_pairs:
        pts = rb_cua["rewardbench_high_power"]["pairs"][key]["heldout_interval_routing_pareto"]
        pts_s = sorted(pts, key=lambda p: p["avg_call_rate_pct"])
        xs = [p["avg_call_rate_pct"] for p in pts_s]
        ys = [p["extra_tp_per_1000_routed"] for p in pts_s]
        full_y = pts_s[0]["extra_tp_per_1000_full"]
        ax1.plot(xs, ys, marker=mk, color=col, linewidth=1.9, markersize=6, label=f"{lbl} (Interval Router)")
        ax1.scatter([100.0], [full_y], marker="X", color=col, s=70, edgecolor="#222", zorder=5)
        ax1.plot([xs[-1], 100.0], [ys[-1], full_y], color=col, linestyle=":", linewidth=1.1, alpha=0.7)

    ax1.axhline(0, color="#222", lw=0.8)
    ax1.scatter([], [], marker="X", color="#444", s=60, label="100% Full Replacement (X)")
    ax1.set_xlabel("All-Volume Expected Second-Judge Call Rate (%) ↓")
    ax1.set_ylabel("Held-Out Extra TP per 1,000 Inputs ↑")
    ax1.set_xlim(-3, 106)
    ax1.legend(frameon=False, loc="lower right", fontsize=7.3)
    ax1.grid(alpha=0.25, linestyle="--")
    ax1.set_title("(a) RewardBench Held-Out Pareto Curves (2,233 Test Prompts)", fontsize=8.9, fontweight="bold", pad=8)

    cua = rb_cua["agentrewardbench_cua"]
    cua_specs = [
        ("WA\nS5.5-H4.5\n(23%)", cua["WorkArena-472"]["claude-sonnet-5-5__vs__claude-haiku-4-5-20251001"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_routed"], cua["WorkArena-472"]["claude-sonnet-5-5__vs__claude-haiku-4-5-20251001"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_full"]),
        ("VWA\nS5.5-H5.5\n(12%)", cua["VisualWebArena-300"]["claude-sonnet-5-5__vs__claude-haiku-5-5"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_routed"], cua["VisualWebArena-300"]["claude-sonnet-5-5__vs__claude-haiku-5-5"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_full"]),
        ("WebA\nS5.5-H4.5\n(20%)", cua["WebArena-200"]["claude-sonnet-5-5__vs__claude-haiku-4-5-20251001"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_routed"], cua["WebArena-200"]["claude-sonnet-5-5__vs__claude-haiku-4-5-20251001"]["cv5_interval_routing_price0005"]["mean_extra_tp_per_1000_full"]),
        ("WA\nG3.8F-G2.5F\n(68%)", gem["workarena"]["pairs"]["gemini-3.8-flash__vs__gemini-2.5-flash"]["cv5_interval_routing"]["routed"], gem["workarena"]["pairs"]["gemini-3.8-flash__vs__gemini-2.5-flash"]["cv5_interval_routing"]["full"]),
        ("VWA\nG3.1P-G2.5F\n(18%)", gem["visualwebarena"]["pairs"]["gemini-3.1-pro-preview__vs__gemini-2.5-flash"]["cv5_interval_routing"]["routed"], gem["visualwebarena"]["pairs"]["gemini-3.1-pro-preview__vs__gemini-2.5-flash"]["cv5_interval_routing"]["full"]),
        ("VWA\nS5.5-G2.5F\n(51%)", gem["visualwebarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["cv5_interval_routing"]["routed"], gem["visualwebarena"]["pairs"]["claude-sonnet-5-5__vs__gemini-2.5-flash"]["cv5_interval_routing"]["full"]),
        ("WA\nG3.1P-G3.8F\n(0%)", gem["workarena"]["pairs"]["gemini-3.1-pro-preview__vs__gemini-3.8-flash"]["cv5_interval_routing"]["routed"], gem["workarena"]["pairs"]["gemini-3.1-pro-preview__vs__gemini-3.8-flash"]["cv5_interval_routing"]["full"]),
    ]
    x = np.arange(len(cua_specs))
    w = 0.36
    r_vals = [s[1] for s in cua_specs]
    f_vals = [s[2] for s in cua_specs]
    b1 = ax2.bar(x - w / 2, f_vals, w, label="100% Full Replacement", color="#bdbdbd", edgecolor="#222", linewidth=0.7)
    b2 = ax2.bar(x + w / 2, r_vals, w, label="Learned Interval Router (CV, λ=0.005)", color="#1b9e77", edgecolor="#222", linewidth=0.7)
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
    ax2.set_title("(b) CUA 5-Fold Canonical-Task CV: Interval Router vs. Full", fontsize=8.9, fontweight="bold", pad=8)

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_interval_routing_pareto.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_fig1()
    make_fig2()
    print("Regenerated v7 Figure 1 and Figure 2 directly from archived JSONs!")
