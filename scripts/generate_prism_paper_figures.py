#!/usr/bin/env python3
"""Generate publication-quality figures and summary tables from PRISM-Desktop JSON logs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load(results_dir: Path, name: str) -> dict[str, Any] | None:
    p = results_dir / name
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate PRISM-Desktop paper figures")
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results"),
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures"),
    )
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    # --- Figure 1: 3-Family Unwrapped vs Oracle-Free +Macro (SR, VCR, SER) + Blind Replay ---
    models = [
        ("Gemini 3 Flash\n($0.28)", "prism_v2_r3_gemini_3_flash_unwrapped_2026_12_12.json", "prism_v2_r3_gemini_3_flash_macro_2026_12_12.json"),
        ("Qwen4-35B-A3B\nGSQ-RCO ($0.00)", "prism_v2_r3_qwen4_35b_gsq_rco_unwrapped_2026_12_12.json", "prism_v2_r3_qwen4_35b_gsq_rco_macro_2026_12_12.json"),
        ("Claude Sonnet 4.6\n($3.90)", "prism_v2_r3_claude_4_6_unwrapped_2026_12_12.json", "prism_v2_r3_claude_4_6_macro_2026_12_12.json"),
    ]
    labels, sr_u, vcr_u, ser_u, ser_m, br_static, br_varied = [], [], [], [], [], [], []
    for label, u_file, m_file in models:
        du = _load(args.results_dir, u_file)
        dm = _load(args.results_dir, m_file)
        if not du or not dm:
            continue
        labels.append(label)
        sr_u.append(100.0 * du["success"]["mean"])
        vcr_u.append(100.0 * du["vcr"]["mean"])
        ser_u.append(100.0 * du["ser"]["mean"])
        ser_m.append(100.0 * dm["ser"]["mean"])
        bl = du.get("live_blind_replay") or {}
        br_static.append(100.0 * bl.get("static_success", 0.0))
        br_varied.append(100.0 * bl.get("varied_success", 0.0))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.4), dpi=200)
    x = np.arange(len(labels))
    w = 0.25
    ax1.bar(x - w, sr_u, w, label="Success Rate (SR)", color="#2563eb")
    ax1.bar(x, vcr_u, w, label="Verified Completion (VCR)", color="#059669")
    ax1.bar(x + w, ser_u, w, label="Silent Error (SER, unwrapped)", color="#dc2626")
    for i in range(len(labels)):
        ax1.text(x[i] - w, sr_u[i] + 1.5, f"{sr_u[i]:.1f}%", ha="center", fontsize=8, fontweight="bold")
        ax1.text(x[i], vcr_u[i] + 1.5, f"{vcr_u[i]:.1f}%", ha="center", fontsize=8)
        ax1.text(x[i] + w, ser_u[i] + 1.5, f"{ser_u[i]:.1f}%", ha="center", fontsize=8, color="#991b1b")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9)
    ax1.set_ylim(0, 115)
    ax1.set_ylabel("Percentage (%)")
    ax1.set_title("A. 3-Family Real-Docker Leaderboard (Gitea, Memos, Vikunja)")
    ax1.legend(frameon=False, fontsize=8, loc="upper right")
    ax1.grid(axis="y", linestyle="--", alpha=0.35)

    ax2.bar(x - 0.18, br_static, 0.34, label="Static Config Replay", color="#64748b")
    ax2.bar(x + 0.18, br_varied, 0.34, label="PRISM-Varied Replay (<15% target)", color="#f59e0b")
    ax2.axhline(15.0, color="#dc2626", linestyle="--", linewidth=1.2, label="Pre-registered 15% threshold")
    for i in range(len(labels)):
        ax2.text(x[i] - 0.18, br_static[i] + 1.5, f"{br_static[i]:.1f}%", ha="center", fontsize=8, fontweight="bold")
        ax2.text(x[i] + 0.18, br_varied[i] + 1.5, f"{br_varied[i]:.1f}%", ha="center", fontsize=8, fontweight="bold")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=9)
    ax2.set_ylim(0, 130)
    ax2.set_ylabel("Blind Replay Success (%)")
    ax2.set_title("B. Live Screen-Blind Replay Collapse (~2.5–3.5 KB Policies)")
    ax2.legend(frameon=False, fontsize=8, loc="upper right")
    ax2.grid(axis="y", linestyle="--", alpha=0.35)

    plt.tight_layout()
    fig1_path = args.out_dir / "fig1_leaderboard_and_blind_replay.png"
    fig.savefig(fig1_path, dpi=200)
    plt.close(fig)

    # --- Figure 2: Cross-Vendor Unfused CUA Focus-Loop Probe + ActionDiffROI (+Micro) ---
    gf_f = _load(args.results_dir, "prism_v2_r3_gemini_3_flash_unwrapped_2026_12_12.json")
    gf_u = _load(args.results_dir, "prism_v2_r3_gemini_3_flash_unfused_unwrapped_2026_12_12.json")
    gf_m = _load(args.results_dir, "prism_v2_r3_gemini_3_flash_unfused_micro_2026_12_12.json")
    if gf_f and gf_u and gf_m:
        fig2, (bx1, bx2) = plt.subplots(1, 2, figsize=(10.5, 4.2), dpi=200)
        arms = ["Fused\ntype(x,y,text)", "Unfused\nclick → type", "Unfused +\nActionDiffROI (+Micro)"]
        vcr_vals = [100.0 * d["vcr"]["mean"] for d in (gf_f, gf_u, gf_m)]
        mad_vals = [d["axis_mad"]["display_theme"]["excess_mad"] for d in (gf_f, gf_u, gf_m)]
        colors = ["#2563eb", "#dc2626", "#059669"]
        bx1.bar(arms, vcr_vals, color=colors, width=0.55)
        for i, v in enumerate(vcr_vals):
            bx1.text(i, v + 1.5, f"{v:.1f}%", ha="center", fontsize=9, fontweight="bold")
        bx1.set_ylim(0, 108)
        bx1.set_ylabel("Verified Completion Rate (%)")
        bx1.set_title("A. Gemini 3 Flash VCR Under Separated click → type")
        bx1.grid(axis="y", linestyle="--", alpha=0.35)

        bx2.bar(arms, mad_vals, color=colors, width=0.55)
        for i, v in enumerate(mad_vals):
            bx2.text(i, v + 0.01, f"+{v:.4f}", ha="center", fontsize=9, fontweight="bold")
        bx2.set_ylim(0, 0.45)
        bx2.set_ylabel("Noise-Corrected display_theme excess_mad")
        bx2.set_title("B. Display/DPI Fragility Spike & +Micro Recovery")
        bx2.grid(axis="y", linestyle="--", alpha=0.35)

        plt.tight_layout()
        fig2_path = args.out_dir / "fig2_unfused_focus_loop_and_micro.png"
        fig2.savefig(fig2_path, dpi=200)
        plt.close(fig2)

    # --- Figure 3: Dec 2026 Frozen-Trajectory Verifier Benchmark (AUROC & Ver/Rev-Hr @ 0% SER) ---
    fb = _load(args.results_dir, "prism_frozen_verifier_bench_dec2026.json")
    if fb and "verifiers" in fb:
        view_order = [
            ("V1_same_session", "V1\nSame-Session"),
            ("V2_action_diff", "V2\n+ActionDiff"),
            ("V3_start_url_reload", "V3\nstart_url"),
            ("V4_last_url_reload", "V4\nlast_url"),
            ("V5_two_scale_bundle", "V5\nTwo-Scale"),
        ]
        fig3, (cx1, cx2) = plt.subplots(1, 2, figsize=(12.0, 4.4), dpi=200)
        xv = np.arange(len(view_order))
        bw = 0.36
        g_views = fb["verifiers"].get("gemini-4-neon", {})
        c_views = fb["verifiers"].get("claude-sonnet-5-5", {})

        g_auc = [g_views[k]["auroc"] for k, _ in view_order]
        c_auc = [c_views[k]["auroc"] for k, _ in view_order]
        cx1.bar(xv - bw / 2, g_auc, bw, label="Gemini 4 Neon ($0.0005/claim)", color="#2563eb")
        cx1.bar(xv + bw / 2, c_auc, bw, label="Claude Sonnet 5.5 ($0.007/claim)", color="#7c3aed")
        cx1.axhline(0.5, color="#dc2626", linestyle="--", linewidth=1.1, label="Random abstention (AUROC=0.50)")
        for i in range(len(view_order)):
            cx1.text(xv[i] - bw / 2, g_auc[i] + 0.015, f"{g_auc[i]:.3f}", ha="center", fontsize=8, fontweight="bold")
            cx1.text(xv[i] + bw / 2, c_auc[i] + 0.015, f"{c_auc[i]:.3f}", ha="center", fontsize=8)
        cx1.set_xticks(xv)
        cx1.set_xticklabels([lbl for _, lbl in view_order], fontsize=8.5)
        cx1.set_ylim(0.4, 1.05)
        cx1.set_ylabel("AUROC (144 Identical Frozen Claims)")
        cx1.set_title("A. Verification Discrimination Beyond Mere Abstention")
        cx1.legend(frameon=False, fontsize=8, loc="upper left")
        cx1.grid(axis="y", linestyle="--", alpha=0.35)

        def _vhr_at_zero_ser(vdict: dict[str, Any]) -> float:
            pts = [p for p in vdict.get("risk_coverage_curve", []) if p.get("selective_ser") == 0.0]
            return max((p["verified_per_reviewer_hour"] for p in pts), default=0.0)

        g_vhr = [_vhr_at_zero_ser(g_views[k]) for k, _ in view_order]
        c_vhr = [_vhr_at_zero_ser(c_views[k]) for k, _ in view_order]
        cx2.bar(xv - bw / 2, g_vhr, bw, label="Gemini 4 Neon", color="#059669")
        cx2.bar(xv + bw / 2, c_vhr, bw, label="Claude Sonnet 5.5", color="#f59e0b")
        for i in range(len(view_order)):
            cx2.text(xv[i] - bw / 2, g_vhr[i] + 1.4, f"{g_vhr[i]:.1f}", ha="center", fontsize=8, fontweight="bold")
            cx2.text(xv[i] + bw / 2, c_vhr[i] + 1.4, f"{c_vhr[i]:.1f}", ha="center", fontsize=8)
        cx2.set_xticks(xv)
        cx2.set_xticklabels([lbl for _, lbl in view_order], fontsize=8.5)
        cx2.set_ylim(0, 84)
        cx2.set_ylabel("Verified Completions / Reviewer-Hour (at 0.0% SER)")
        cx2.set_title("B. Human-Review Economics at Zero Silent Errors")
        cx2.legend(frameon=False, fontsize=8, loc="upper left")
        cx2.grid(axis="y", linestyle="--", alpha=0.35)

        plt.tight_layout()
        fig3_path = args.out_dir / "fig3_frozen_verifier_auroc_and_economics.png"
        fig3.savefig(fig3_path, dpi=200)
        plt.close(fig3)

    print("Generated figures in:", args.out_dir)
    for p in sorted(args.out_dir.glob("*.png")):
        print(" ", p.name, p.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
