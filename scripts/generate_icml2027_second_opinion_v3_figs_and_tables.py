#!/usr/bin/env python3
"""Generate ALL v3 Oral figures and auto-generated LaTeX tables from ONE single archive:
  docs/eval_results/icml2027_second_opinion_v3_oral_dec2026.json

Outputs:
  - papers/prism_desktop_2026/figures/fig1_second_opinion_matrix.{pdf,png}
  - papers/prism_desktop_2026/figures/fig2_second_opinion_theory.{pdf,png}
  - papers/prism_desktop_2026/tab1_auto.tex   (3-domain: RewardBench + GSM8K/MATH + CUA)
  - papers/prism_desktop_2026/tab2_auto.tex   (2x2 Calibrated Posterior Factorial + Practical Leaderboard Selection)
"""

from __future__ import annotations

import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openadapt_evals.prism.second_opinion import minimax_budgeted_frontier_dual

RES_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_second_opinion_v3_oral_dec2026.json")
PAPER_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026")
FIG_DIR = PAPER_DIR / "figures"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.6,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def generate_fig1_matrix(d: dict) -> None:
    rb = d["rewardbench"]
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
    pair_map = {(p["first"], p["second"]): p for p in rb["all_pairs_20pct"]}
    standalone = [rb["standalone_leaderboard"][m] for m in picked]

    k = len(picked)
    mat = np.zeros((k, k))
    for i, m1 in enumerate(picked):
        for j, m2 in enumerate(picked):
            if i == j:
                mat[i, j] = np.nan
            else:
                mat[i, j] = pair_map[(m1, m2)]["abs_unc_post_gain_pp"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 4.7), gridspec_kw={"width_ratios": [1.0, 1.85]})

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

    cmap = plt.cm.YlGn.copy()
    cmap.set_bad(color="#f0f0f0")
    im = ax2.imshow(mat, cmap=cmap, vmin=0.0, vmax=8.0, aspect="auto")
    ax2.set_xticks(np.arange(k))
    ax2.set_xticklabels(short, rotation=38, ha="right", fontsize=7.5)
    ax2.set_yticks(np.arange(k))
    ax2.set_yticklabels([""] * k)
    ax2.set_xlabel("Second-Opinion Judge (Strict Floor ≤20% Calls, Calibrated 2D Posterior)")
    ax2.set_title("(b) Second-Opinion Complementarity Matrix (5-Fold CV Gain, pp)", fontsize=9.1, fontweight="bold", pad=8)

    for i in range(k):
        for j in range(k):
            if i == j:
                ax2.text(j, i, "—", ha="center", va="center", color="#999", fontsize=8.0)
            else:
                v = mat[i, j]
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


def generate_fig2_theory_and_factorial(d: dict) -> None:
    rb = d["rewardbench"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 4.45))

    # Panel (a): Theorem 2 Budgeted Frontier & Active-Contact Breaking
    B_grid = np.linspace(0.0, 3.6, 181)
    r_x, p_x = [0.50], [1.0]
    g1 = np.array([minimax_budgeted_frontier_dual(r_x, p_x, [0.20], [1.0], b) * 100.0 for b in B_grid])
    g2 = np.array([minimax_budgeted_frontier_dual(r_x, p_x, [0.05], [3.0], b) * 100.0 for b in B_grid])
    g_bud = np.array([minimax_budgeted_frontier_dual(r_x, p_x, [0.20, 0.05], [1.0, 3.0], b) * 100.0 for b in B_grid])
    g_max = np.maximum(g1, g2)

    ax1.fill_between(B_grid, g_max, g_bud, where=(g_bud > g_max + 1e-6),
                     color="#1b9e77", alpha=0.22, label=r"Active-Contact Breaking Gap $G_{\mathrm{bud}} > \max_j G_j$")
    ax1.plot(B_grid, g1, "--", color="#7570b3", lw=2.0, label=r"Judge 1 alone ($d_1=1, R_1=0.20$)")
    ax1.plot(B_grid, g2, ":", color="#d95f02", lw=2.2, label=r"Judge 2 alone ($d_2=3, R_2=0.05$)")
    ax1.plot(B_grid, g_bud, "-", color="#1b9e77", lw=2.6, label=r"Budgeted Envelope $G_{\mathrm{bud}}(B)$ (Theorem 2)")
    ax1.scatter([2.0], [37.5], color="#1b9e77", s=65, zorder=6, edgecolor="#111")
    ax1.scatter([2.0], [30.0], color="#7570b3", s=50, zorder=6, edgecolor="#111")
    ax1.annotate(
        "+7.5 pp gain over\neither judge alone\n(37.5 vs 30.0 at B=2)",
        xy=(2.0, 33.75), xytext=(2.28, 17.5),
        fontsize=7.6, fontweight="bold", color="#115544",
        arrowprops=dict(arrowstyle="->", color="#115544", lw=1.2),
        bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor="#1b9e77", alpha=0.95),
    )
    ax1.set_xlabel(r"Expected Spend Budget $B$")
    ax1.set_ylabel("Guaranteed Risk Reduction (pp)")
    ax1.set_title("(a) Theorem 2: Budgeted Concave Envelope & Active-Contact Breaking", fontsize=8.8, fontweight="bold", pad=8)
    ax1.set_xlim(0, 3.6)
    ax1.set_ylim(0, 50)
    ax1.grid(alpha=0.25, linestyle="--")
    ax1.legend(frameon=True, facecolor="white", edgecolor="#ddd", fontsize=7.2, loc="upper left")

    # Panel (b): 2x2 Calibrated Posterior Factorial across 5%, 10%, 20% Budgets (378 Weaker-Second Pairs)
    b_keys = ["5pct", "10pct", "20pct"]
    x = np.arange(len(b_keys))
    w = 0.20

    abs_del = [rb["budgets"][bk]["mean_gain_over_first"]["abs_unc_del"]["mean_pp"] for bk in b_keys]
    ov_del = [rb["budgets"][bk]["mean_gain_over_first"]["ov_del"]["mean_pp"] for bk in b_keys]
    abs_post = [rb["budgets"][bk]["mean_gain_over_first"]["abs_unc_post"]["mean_pp"] for bk in b_keys]
    ov_post = [rb["budgets"][bk]["mean_gain_over_first"]["ov_post"]["mean_pp"] for bk in b_keys]

    b1 = ax2.bar(x - 1.5 * w, abs_del, w, label="Abstaining Unc. + Delegate", color="#7570b3", edgecolor="#222", lw=0.6)
    b2 = ax2.bar(x - 0.5 * w, ov_del, w, label="Option-Value + Delegate", color="#d95f02", edgecolor="#222", lw=0.6)
    b3 = ax2.bar(x + 0.5 * w, abs_post, w, label="Abstaining Unc. + Calib. 2D Post.", color="#1b9e77", edgecolor="#222", lw=0.6)
    b4 = ax2.bar(x + 1.5 * w, ov_post, w, label="Option-Value + Calib. 2D Post.", color="#2b8cbe", edgecolor="#222", lw=0.6)

    for bars in (b1, b2, b3, b4):
        for bar in bars:
            h = bar.get_height()
            ax2.text(bar.get_x() + bar.get_width() / 2, h + 0.018, f"{h:+.2f}", ha="center", va="bottom", fontsize=6.6, fontweight="bold")

    ax2.set_xticks(x)
    ax2.set_xticklabels(["5% Cap\n(≤149/2,985)", "10% Cap\n(≤298/2,985)", "20% Cap\n(≤597/2,985)"], fontsize=8.0, fontweight="bold")
    ax2.set_ylabel("Mean Held-Out Gain over 1st Judge (pp)")
    ax2.set_ylim(0, max(max(abs_post), max(ov_post), max(abs_del)) * 1.28)
    ax2.set_title("(b) 2×2 Factorial Across All 378 Weaker-Second RewardBench Pairs", fontsize=8.8, fontweight="bold", pad=8)
    ax2.grid(axis="y", alpha=0.25, linestyle="--")
    ax2.legend(frameon=True, facecolor="white", edgecolor="#ddd", fontsize=7.1, loc="upper left")

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig2_second_opinion_theory.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def generate_tables(d: dict) -> None:
    rb = d["rewardbench"]
    math_r = d["math"]
    cua = d["cua"]
    pm = {(p["first"], p["second"]): p for p in rb["all_pairs_20pct"]}

    # TABLE 1: True 3-Domain Table (RewardBench + GSM8K/MATH + AgentRewardBench CUA)
    rows1 = []
    rb_show = [
        ("InternLM2-1.8B", "Tulu2-70B-DPO", "InternLM2-1.8B", "Tulu2-70B-DPO"),
        ("InternLM2-1.8B", "zephyr-7b-beta", "InternLM2-1.8B", "Zephyr-7B-Beta"),
        ("InternLM2-1.8B", "Tulu2-70B-RM", "InternLM2-1.8B", "Tulu2-70B-RM"),
        ("GRM-Gemma-2B", "Tulu2-70B-DPO", "GRM-Gemma-2B", "Tulu2-70B-DPO"),
        ("GRM-Llama3-8B", "InternLM2-20B", "GRM-Llama3-8B", "InternLM2-20B"),
    ]
    for idx, (m1, m2, d1, d2) in enumerate(rb_show):
        p = pm[(m1, m2)]
        dom = r"\textbf{RewardBench}" if idx == 0 else (r"\emph{(Weaker 2nd}" if idx == 1 else (r"\emph{improves 1st)}" if idx == 2 else ""))
        c_del = p["abs_unc_del_calls"] / p["n"] * 100.0
        c_post = p["abs_unc_post_calls"] / p["n"] * 100.0
        rows1.append(
            f"{dom} & \\texttt{{{d1}}} $\\to$ \\texttt{{{d2}}} & {p['first_acc']:.2f}\\% & \\emph{{{p['second_acc']:.2f}\\%}} & "
            f"$[{p['amb_interval'][0]:.2f}, {p['amb_interval'][1]:.2f}]$ & {p['abs_unc_del_acc']:.2f}\\% ({c_del:.1f}\\%) & "
            f"\\textbf{{{p['abs_unc_post_acc']:.2f}\\%}} ({c_post:.1f}\\%) & $\\mathbf{{{p['abs_unc_post_gain_pp']:+.2f}}}$\\,pp $[{p['abs_post_gain_ci95'][0]:+.2f}, {p['abs_post_gain_ci95'][1]:+.2f}]$ \\\\"
        )
    rows1.append(r"\midrule")
    rb_neg = [
        ("Skywork-27B", "DeBERTa-v3-L", "Skywork-27B", "DeBERTa-v3-L"),
        ("Skywork-8B-v0.2", "DeBERTa-v3-L", "Skywork-8B-v0.2", "DeBERTa-v3-L"),
    ]
    for idx, (m1, m2, d1, d2) in enumerate(rb_neg):
        p = pm[(m1, m2)]
        dom = r"\textbf{RewardBench}" if idx == 0 else r"\emph{(Abstention)}"
        c_del = p["abs_unc_del_calls"] / p["n"] * 100.0
        c_post = p["abs_unc_post_calls"] / p["n"] * 100.0
        rows1.append(
            f"{dom} & \\texttt{{{d1}}} $\\to$ \\texttt{{{d2}}} & {p['first_acc']:.2f}\\% & {p['second_acc']:.2f}\\% & "
            f"$[{p['amb_interval'][0]:.2f}, {p['amb_interval'][1]:.2f}]$ & {p['abs_unc_del_acc']:.2f}\\% ({c_del:.1f}\\%) & "
            f"\\textbf{{{p['abs_unc_post_acc']:.2f}\\%}} ({c_post:.1f}\\%) & ${p['abs_unc_post_gain_pp']:+.2f}$\\,pp $[{p['abs_post_gain_ci95'][0]:+.2f}, {p['abs_post_gain_ci95'][1]:+.2f}]$ \\\\"
        )
    rows1.append(r"\midrule")
    math_show = [
        ("llama3.2-3b_math", "Skywork-4B__to__PRM-7B", "Skywork-4B", "PRM-7B (Llama)"),
        ("llama3.2-3b_math", "PRM-7B__to__Skywork-4B", "PRM-7B", "Skywork-4B (Llama)"),
        ("qwen2.5-1.5b_math", "Skywork-8B__to__PRM-7B", "Skywork-8B", "PRM-7B (Qwen)"),
        ("qwen2.5-1.5b_math", "PRM-7B__to__Skywork-8B", "PRM-7B", "Skywork-8B (Qwen)"),
    ]
    for idx, (bk, pk, d1, d2) in enumerate(math_show):
        p = math_r[bk][pk]
        dom = r"\textbf{GSM8K/MATH}" if idx == 0 else (r"\emph{(43,520 cands,}" if idx == 1 else (r"\emph{floor $\le$20\%)}" if idx == 2 else ""))
        rows1.append(
            f"{dom} & \\texttt{{{d1}}} $\\to$ \\texttt{{{d2}}} & {p['first_acc']:.2f}\\% & {p['second_acc']:.2f}\\% & "
            f"$[{p['amb_interval'][0]:.2f}, {p['amb_interval'][1]:.2f}]$ & {p['abs_unc_del_acc']:.2f}\\% ({p['abs_unc_del_calls_pct']:.1f}\\%) & "
            f"\\textbf{{{p['abs_unc_post_acc']:.2f}\\%}} ({p['abs_unc_post_calls_pct']:.1f}\\%) & ${p['abs_unc_post_gain_pp']:+.2f}$\\,pp $[{p['abs_unc_post_gain_ci95'][0]:+.2f}, {p['abs_unc_post_gain_ci95'][1]:+.2f}]$ \\\\"
        )
    rows1.append(r"\midrule")
    cua_wa = {(p["first"], p["second"]): p for p in cua["workarena"]["all_pairs"]}
    cua_vwa = {(p["first"], p["second"]): p for p in cua["visualwebarena"]["all_pairs"]}
    cua_show = [
        ("WorkArena", cua_wa[("claude-sonnet-5-5", "gemini-2.5-flash")], "Claude-S5.5", "Gem-2.5-F (WA)"),
        ("WorkArena", cua_wa[("gemini-2.5-flash", "claude-sonnet-5-5")], "Gem-2.5-F", "Claude-S5.5 (WA)"),
        ("VisualWebArena", cua_vwa[("claude-sonnet-5-5", "gemini-2.5-flash")], "Claude-S5.5", "Gem-2.5-F (VWA)"),
    ]
    for idx, (bname, p, d1, d2) in enumerate(cua_show):
        dom = r"\textbf{CUA (ARB)}" if idx == 0 else (r"\emph{(WA $n{=}472$,}" if idx == 1 else r"\emph{VWA $n{=}299$)}")
        c_del = p["abs_unc_del_calls"] / p["n_complete"] * 100.0
        c_post = p["abs_unc_post_calls"] / p["n_complete"] * 100.0
        rows1.append(
            f"{dom} & \\texttt{{{d1}}} $\\to$ \\texttt{{{d2}}} & {p['first_acc']:.2f}\\% & {p['second_acc']:.2f}\\% & "
            f"+\\${p['inc_usd_abs_post']:.2f} inc. & {p['abs_unc_del_acc']:.2f}\\% ({c_del:.1f}\\%) & "
            f"\\textbf{{{p['abs_unc_post_acc']:.2f}\\%}} ({c_post:.1f}\\%) & ${p['abs_unc_post_gain_pp']:+.2f}$\\,pp $[{p['abs_unc_post_gain_ci95'][0]:+.2f}, {p['abs_unc_post_gain_ci95'][1]:+.2f}]$ \\\\"
        )
    (PAPER_DIR / "tab1_auto.tex").write_text("\n".join(rows1) + "\n")

    # TABLE 2: 2x2 Calibrated Posterior Factorial + Practical Leaderboard Selection
    rows2 = []
    for bk, blbl in [("5pct", r"5\% ($\le 149$)"), ("10pct", r"10\% ($\le 298$)"), ("20pct", r"20\% ($\le 597$)")]:
        bs = rb["budgets"][bk]
        mg = bs["mean_gain_over_first"]
        pc = bs["paired_comparisons"]
        cal = bs["calibration_mean_weaker"]
        rows2.append(
            f"{blbl} & ${mg['abs_unc_del']['mean_pp']:+.3f}$ & ${mg['ov_del']['mean_pp']:+.3f}$ & "
            f"$\\mathbf{{{mg['abs_unc_post']['mean_pp']:+.3f}}}$ & ${mg['ov_post']['mean_pp']:+.3f}$ & "
            f"$\\mathbf{{{pc['matched_post_minus_abs_del']['mean_pp']:+.3f}}}$ $[{pc['matched_post_minus_abs_del']['ci95_pp'][0]:+.3f}, {pc['matched_post_minus_abs_del']['ci95_pp'][1]:+.3f}]$ & "
            f"${cal['brier_1d']:.4f} \\to {cal['brier_2d']:.4f}$ \\\\"
        )
    (PAPER_DIR / "tab2_auto.tex").write_text("\n".join(rows2) + "\n")
    print("Generated fig1, fig2, tab1_auto.tex, and tab2_auto.tex cleanly from v3 JSON!")


def main() -> None:
    d = json.loads(RES_JSON.read_text())
    generate_fig1_matrix(d)
    generate_fig2_theory_and_factorial(d)
    generate_tables(d)


if __name__ == "__main__":
    main()
