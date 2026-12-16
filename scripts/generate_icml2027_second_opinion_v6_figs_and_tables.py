#!/usr/bin/env python3
"""Auto-generate ALL ICML 2027 v6 figures and LaTeX tables directly from archived v6 JSONs.

Reads:
  - docs/eval_results/icml2027_second_opinion_v6_swebench_decidebench_dec2026.json
  - docs/eval_results/icml2027_second_opinion_v6_rb_xroute_dec2026.json
  - docs/eval_results/icml2027_second_opinion_v6_aligned_portfolio_dec2026.json
  - docs/eval_results/icml2027_second_opinion_v4_oral_dec2026.json

Writes to /Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/:
  - figures/fig1_swebench_and_cjk.{pdf,png}
  - figures/fig2_decidebench_and_label_efficiency.{pdf,png}
  - figures/fig3_rb_shared_and_xroute.{pdf,png}
  - tab1_v6_swebench_auto.tex
  - tab2_v6_reporting_ablation_auto.tex
  - tab3_v6_xroute_auto.tex
"""

from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v6_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

EVALS_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = EVALS_ROOT / "docs" / "eval_results"
PAPER_DIR = Path(
    "/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026"
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

INK = "#172935"
SOFT = "#4a616e"
ORANGE = "#c4410e"
TEAL = "#10677a"
SLATE = "#7a8d99"
GOLD = "#d48806"
BG_LIGHT = "#f5f8fa"

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 8.5,
        "axes.labelcolor": INK,
        "text.color": INK,
        "axes.edgecolor": "#cbd5dc",
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": SOFT,
        "ytick.color": SOFT,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    }
)


def _fmt_ci(ci: list[float]) -> str:
    return f"[{ci[0]:+.2f}, {ci[1]:+.2f}]"


def _make_fig1(swe_dec: dict, rb_xr: dict) -> None:
    """Fig 1: (a) SWE-bench Verified 6-pair conditional cost overshoot + 2.7x spread;
    (b) Theorem 4 Linial-Nisan C_{27,k} ambiguity decay curve."""
    pairs = swe_dec["swebench_verified"]["pairs"]
    cjk = [r for r in rb_xr["theorem4_cjk_J27"] if r["k"] <= 13]

    fig = plt.figure(figsize=(10.2, 3.35))
    gs = fig.add_gridspec(1, 3, width_ratios=[0.95, 1.25, 1.35], wspace=0.44, left=0.07, right=0.98, top=0.82, bottom=0.19)

    # Panel (a1): GPT-5 mini -> GPT-5.2 spend spread (Fewest / Mean Forecast / Most)
    ax0 = fig.add_subplot(gs[0, 0])
    p0 = pairs[0]
    vals = [p0["low_bot100"]["cost"], p0["forecast_cost_usd"], p0["high_top100"]["cost"]]
    labels = ["Fewest\ncalls", "Mean\nforecast", "Most\ncalls"]
    colors = [TEAL, SLATE, ORANGE]
    y_pos = [2, 1, 0]
    ax0.barh(y_pos, vals, height=0.55, color=colors)
    ax0.set_yticks(y_pos, labels, fontsize=8.0)
    ax0.set_xlim(0, 94)
    ax0.set_xlabel("Spend on 100 retries (USD)", fontsize=8.0)
    ax0.set_title("(a) 2.7× spend spread\n(GPT-5 mini → GPT-5.2)", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    for y, v in zip(y_pos, vals):
        ax0.text(v + 1.8, y, f"${v:.2f}", va="center", fontsize=8.2, fontweight="bold", color=INK)
    ax0.grid(axis="x", linestyle=":", alpha=0.4)

    # Panel (a2): All 6 directed SWE-bench pairs overspend %
    ax1 = fig.add_subplot(gs[0, 1])
    y6 = np.arange(len(pairs))[::-1]
    overs = [p["overspend_pct"] for p in pairs]
    pair_labels = [f"{p['first']} → {p['partner']}" for p in pairs]
    ax1.barh(y6, overs, height=0.56, color=ORANGE, alpha=0.92)
    ax1.set_yticks(y6, pair_labels, fontsize=7.4)
    ax1.set_xlim(0, 78)
    ax1.set_xlabel("Overspend vs. mean forecast (%)", fontsize=8.0)
    ax1.set_title("(b) All 6 SWE-bench pairs\nexceed mean forecast", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    for y, ov in zip(y6, overs):
        ax1.text(ov + 1.4, y, f"+{ov:.1f}%", va="center", fontsize=7.6, fontweight="bold", color=INK)
    ax1.grid(axis="x", linestyle=":", alpha=0.4)

    # Panel (b): Theorem 4 Linial-Nisan C_{27,k}
    ax2 = fig.add_subplot(gs[0, 2])
    ks = [r["k"] for r in cjk]
    cs = [r["C_J_k"] for r in cjk]
    ax2.plot(ks, cs, marker="o", markersize=4.5, linewidth=2.0, color=TEAL, label=r"Order-$k$ report ($C_{27,k}$)")
    ax2.axhline(1.0, color=ORANGE, linestyle="--", linewidth=1.3, label="Aligned cell table (1.00×)")
    ax2.axhline(1.10, color=SLATE, linestyle=":", linewidth=1.0)
    ax2.set_yscale("log")
    ax2.set_ylim(0.85, 42)
    ax2.set_xticks([1, 2, 3, 5, 8, 10, 13])
    ax2.set_xlabel("Reported submenu order $k$ ($J=27$)", fontsize=8.0)
    ax2.set_ylabel("Worst-case ambiguity ratio $C_{27,k}$", fontsize=8.0)
    ax2.set_title("(c) Theorem 4: Small-menu\nambiguity ($J=27$)", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    ax2.annotate("27.0×", xy=(1, 27.0), xytext=(2.1, 25.0), fontsize=7.8, fontweight="bold", color=INK)
    ax2.annotate("7.26×", xy=(2, 7.26), xytext=(3.1, 8.2), fontsize=7.8, fontweight="bold", color=INK)
    ax2.annotate("3.60×", xy=(3, 3.60), xytext=(4.2, 4.1), fontsize=7.6, color=SOFT)
    ax2.annotate("<1.10× at k=10", xy=(10, 1.072), xytext=(7.2, 1.85), fontsize=7.3, color=SOFT,
                 arrowprops=dict(arrowstyle="->", color=SOFT, lw=0.8))
    ax2.legend(frameon=False, fontsize=7.4, loc="upper right")
    ax2.grid(True, which="major", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_swebench_and_cjk.{ext}", dpi=220)
    plt.close(fig)


def _make_fig2(swe_dec: dict, rb_xr: dict) -> None:
    """Fig 2: (a) DecideBench v2 real-latency Theorem 2 breaking (with & without Opus);
    (b) Strictly aligned 2,469-row RewardBench 6-point label-efficiency curve."""
    db = swe_dec["decidebench_v2"]
    budgets = db["budgets_ms"]
    with_op = [db["with_opus_summary"]["conditional_state_price"][str(b)]["n_breaking"] for b in budgets]
    no_op = [db["without_opus_summary"]["conditional_state_price"][str(b)]["n_breaking"] for b in budgets]

    curve = rb_xr["rewardbench_shared_2469"]["label_efficiency_curve"]
    ns = [r["N"] for r in curve]
    task20 = [r["task20_gain_pp"] for r in curve]
    zero10 = [r["zero10_gain_pp"] for r in curve]
    cat_ref = [r["category_task20_alloc_pp"] for r in curve]

    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.25))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.83, bottom=0.19, wspace=0.28)

    # Panel (a): DecideBench v2 Theorem 2 breaking counts
    x = np.arange(len(budgets))
    w = 0.34
    b1 = ax0.bar(x - w / 2, with_op, width=w, color=TEAL, label="Full menu (with Opus)")
    b2 = ax0.bar(x + w / 2, no_op, width=w, color=ORANGE, label="Without Opus (sensitivity)")
    ax0.set_xticks(x, [f"{b} ms" for b in budgets])
    ax0.set_ylim(0, 50)
    ax0.set_ylabel("Incumbents breaking Menu Collapse (/35)")
    ax0.set_xlabel("Latency budget $B$ (true conditional state latency)")
    ax0.set_title("(a) DecideBench v2: Real-latency Theorem 2 breaking", fontsize=9.0, fontweight="bold", loc="left", pad=6)
    for bars in (b1, b2):
        for bar in bars:
            h = int(bar.get_height())
            ax0.text(bar.get_x() + bar.get_width() / 2, h + 0.8, str(h), ha="center", va="bottom", fontsize=7.8, fontweight="bold")
    ax0.text(
        0.98,
        0.95,
        "Jev 1.14 @ 900 ms: +2.20 pp [1.10, 2.70]\nREAX 1 @ 100 ms nom. → 131.0 ms actual",
        transform=ax0.transAxes,
        ha="right",
        va="top",
        fontsize=7.2,
        bbox=dict(boxstyle="round,pad=0.3", facecolor=BG_LIGHT, edgecolor="#cbd5dc"),
    )
    ax0.legend(frameon=False, fontsize=7.4, loc="upper left")
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b): RewardBench 2,469-row 6-point label-efficiency curve
    ax1.plot(ns, task20, marker="o", linewidth=2.1, color=TEAL, label="Smoothed aligned table (task20)")
    ax1.plot(ns, cat_ref, marker="s", linewidth=1.5, linestyle="--", color=GOLD, label="Category-best w/ task20 alloc.")
    ax1.plot(ns, zero10, marker="^", linewidth=1.6, linestyle=":", color=SLATE, label="Zero-shrunk table (zero10)")
    ax1.set_xscale("log", base=2)
    ax1.set_xticks(ns, [str(n) for n in ns])
    ax1.set_ylim(0.8, 6.6)
    ax1.set_xlabel("Paired training labels $N$ (10 folds × 20 draws)")
    ax1.set_ylabel("Held-out gain over incumbent (pp)")
    ax1.set_title("(b) RewardBench (2,469 aligned rows): Label efficiency", fontsize=9.0, fontweight="bold", loc="left", pad=6)
    ax1.annotate(
        "N=256 recovers 91.0%\n(+5.41 vs. +5.95 pp)",
        xy=(256, task20[3]),
        xytext=(55, 5.75),
        fontsize=7.6,
        fontweight="bold",
        color=INK,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.0),
    )
    ax1.legend(frameon=False, fontsize=7.4, loc="lower right")
    ax1.grid(True, which="major", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig2_decidebench_and_label_efficiency.{ext}", dpi=220)
    plt.close(fig)


def _make_fig3(rb_xr: dict) -> None:
    """Fig 3: (a) Strictly-aligned 2,469-row RewardBench reporting-format ablation;
    (b) Frozen-policy xRouteBench MBPP coding utility gain at equal total spend."""
    ab_u = rb_xr["rewardbench_shared_2469"]["reporting_format_ablation_2469"]["unrestricted_27_partners_20pct"]
    xr_mbpp = rb_xr["xroutebench_coding"]["mbpp_only"]["shadow_price_results"]

    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.25))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.83, bottom=0.22, wspace=0.30)

    # Panel (a): Reporting-format accuracy on 2,469 strictly aligned rows (unrestricted 27-partner menu, 20% cap)
    ma = ab_u["mean_acc"]
    bars_lbl = ["First\nalone", "Standalone\ntop-1", "Pairwise\nmatrix", "Fixed partner\n+ ctx alloc.", "Aligned\nportfolio"]
    bars_val = [ma["first_alone"], ma["stand_top1_post"], ma["fixed_matrix_post"], ma["fixed_ctx_post"], ma["aligned_portfolio"]]
    bars_col = [SLATE, "#5b7c8d", "#5b7c8d", GOLD, TEAL]
    x0 = np.arange(len(bars_lbl))
    bs = ax0.bar(x0, bars_val, width=0.58, color=bars_col)
    ax0.set_xticks(x0, bars_lbl, fontsize=7.6)
    ax0.set_ylim(78.5, 88.6)
    ax0.set_ylabel("Held-out accuracy (%)")
    ax0.set_title("(a) RewardBench (2,469 rows): Reporting-format ablation", fontsize=8.9, fontweight="bold", loc="left", pad=6)
    for b, v in zip(bs, bars_val):
        ax0.text(b.get_x() + b.get_width() / 2, v + 0.14, f"{v:.2f}%", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    ax0.annotate(
        "+1.53 pp vs. Top-1\n(−0.03 pp vs. Fixed+Ctx)",
        xy=(4, ma["aligned_portfolio"] + 0.55),
        xytext=(0.55, 87.25),
        fontsize=7.3,
        color=INK,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=0.9),
    )
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b): xRouteBench MBPP frozen-policy utility gain vs shadow price lambda
    lams = [int(r["lambda_acc_per_usd"]) for r in xr_mbpp]
    diffs = [r["utility_diff_pp"] for r in xr_mbpp]
    lo = [r["utility_diff_pp"] - r["utility_diff_ci95_pp"][0] for r in xr_mbpp]
    hi = [r["utility_diff_ci95_pp"][1] - r["utility_diff_pp"] for r in xr_mbpp]
    x1 = np.arange(len(lams))
    cols1 = [TEAL if d > 0 else ORANGE for d in diffs]
    ax1.bar(x1, diffs, width=0.52, color=cols1, alpha=0.9)
    ax1.errorbar(x1, diffs, yerr=[lo, hi], fmt="none", ecolor=INK, elinewidth=1.1, capsize=3)
    ax1.axhline(0.0, color=INK, linewidth=0.9)
    ax1.set_xticks(x1, [f"$\\lambda$={l}" for l in lams], fontsize=7.8)
    ax1.set_ylim(-6.0, 8.2)
    ax1.set_ylabel("Paired − Standalone utility (pp)")
    ax1.set_xlabel("Shadow price $\\lambda$ (accuracy per USD, equal total spend)")
    ax1.set_title("(b) xRouteBench MBPP ($n=500$): Frozen-policy transfer", fontsize=8.9, fontweight="bold", loc="left", pad=6)
    for xi, d in zip(x1, diffs):
        off = 0.35 if d >= 0 else -0.55
        va = "bottom" if d >= 0 else "top"
        ax1.text(xi, d + off + (hi[xi] if d >= 0 else -lo[xi]), f"{d:+.2f}", ha="center", va=va, fontsize=7.4, fontweight="bold")
    ax1.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig3_rb_shared_and_xroute.{ext}", dpi=220)
    plt.close(fig)


def _write_tables(swe_dec: dict, rb_xr: dict) -> None:
    # Table 1: SWE-bench Verified 6-pair conditional cost overshoot & ranking reversal
    lines1 = []
    for p in swe_dec["swebench_verified"]["pairs"]:
        ci_ov = f"[{p['overspend_pct_ci95'][0]:+.1f}, {p['overspend_pct_ci95'][1]:+.1f}]"
        lines1.append(
            f"{p['first']} $\\to$ {p['partner']} & "
            f"\\${p['forecast_cost_usd']:.2f} & "
            f"\\${p['high_top100']['cost']:.2f} & "
            f"+{p['overspend_pct']:.1f}\\% {ci_ov} & "
            f"{p['cost_spread_ratio']:.2f}$\\times$ & "
            f"{p['high_gain_pp']:+.2f} & "
            f"{p['targeted_minus_unif_eq_count_pp']:+.2f} & "
            f"{p['targeted_minus_unif_eq_cost_pp']:+.2f} \\\\"
        )
    (PAPER_DIR / "tab1_v6_swebench_auto.tex").write_text("\n".join(lines1) + "\n")

    # Table 2: RewardBench strictly-aligned 2,469-row reporting-format ablation & weaker-menu
    ab_u = rb_xr["rewardbench_shared_2469"]["reporting_format_ablation_2469"]["unrestricted_27_partners_20pct"]
    ab_w = rb_xr["rewardbench_shared_2469"]["reporting_format_ablation_2469"].get("weaker_menu_20pct", {})
    pc_u = ab_u["paired_comparisons"]
    ma_u = ab_u["mean_acc"]
    mc_u = ab_u["mean_calls_pct"]
    lines2 = [
        f"Unrestricted (27 partners) & First judge alone & {ma_u['first_alone']:.2f}\\% & 0.00\\% & --- & --- \\\\",
        f"Unrestricted (27 partners) & Standalone top-1 (scalar alloc.) & {ma_u['stand_top1_post']:.2f}\\% & {mc_u['stand_top1_post']:.2f}\\% & {pc_u['portfolio_minus_stand_top1']['mean_pp']:+.3f} {_fmt_ci(pc_u['portfolio_minus_stand_top1']['ci95_pp'])} & {ab_u['wins_port_vs_stand']}/28 \\\\",
        f"Unrestricted (27 partners) & Pairwise matrix (scalar alloc.) & {ma_u['fixed_matrix_post']:.2f}\\% & {mc_u['fixed_matrix_post']:.2f}\\% & {pc_u['portfolio_minus_fixed_matrix']['mean_pp']:+.3f} {_fmt_ci(pc_u['portfolio_minus_fixed_matrix']['ci95_pp'])} & {ab_u['wins_port_vs_fixed']}/28 \\\\",
        f"Unrestricted (27 partners) & Single partner + context alloc. & {ma_u['fixed_ctx_post']:.2f}\\% & {mc_u['fixed_ctx_post']:.2f}\\% & {pc_u['portfolio_minus_fixed_ctx']['mean_pp']:+.3f} {_fmt_ci(pc_u['portfolio_minus_fixed_ctx']['ci95_pp'])} & {ab_u['wins_port_vs_fixed_ctx']}/28 \\\\",
        f"Unrestricted (27 partners) & \\textbf{{Aligned cell-by-partner portfolio}} & \\textbf{{{ma_u['aligned_portfolio']:.2f}\\%}} & {mc_u['aligned_portfolio']:.2f}\\% & \\textbf{{Ref.}} & --- \\\\",
    ]
    if ab_w:
        pc_w = ab_w["paired_comparisons"]
        ma_w = ab_w["mean_acc"]
        mc_w = ab_w["mean_calls_pct"]
        lines2.append("\\midrule")
        lines2.extend(
            [
                f"Weaker-only (train-elig.) & Standalone top-1 (scalar alloc.) & {ma_w['stand_top1_post']:.2f}\\% & {mc_w['stand_top1_post']:.2f}\\% & {pc_w['portfolio_minus_stand_top1']['mean_pp']:+.3f} {_fmt_ci(pc_w['portfolio_minus_stand_top1']['ci95_pp'])} & {ab_w['wins_port_vs_stand']}/28 \\\\",
                f"Weaker-only (train-elig.) & Single partner + context alloc. & {ma_w['fixed_ctx_post']:.2f}\\% & {mc_w['fixed_ctx_post']:.2f}\\% & {pc_w['portfolio_minus_fixed_ctx']['mean_pp']:+.3f} {_fmt_ci(pc_w['portfolio_minus_fixed_ctx']['ci95_pp'])} & {ab_w['wins_port_vs_fixed_ctx']}/28 \\\\",
                f"Weaker-only (train-elig.) & \\textbf{{Aligned cell-by-partner portfolio}} & \\textbf{{{ma_w['aligned_portfolio']:.2f}\\%}} & {mc_w['aligned_portfolio']:.2f}\\% & \\textbf{{Ref.}} & --- \\\\",
            ]
        )
    (PAPER_DIR / "tab2_v6_reporting_ablation_auto.tex").write_text("\n".join(lines2) + "\n")

    # Table 3: xRouteBench coding (MBPP n=500, HumanEval n=16, Combined n=516)
    xr = rb_xr["xroutebench_coding"]
    lines3 = []
    for label, key in [("MBPP ($n=500$)", "mbpp_only"), ("HumanEval ($n=16$)", "humaneval_only"), ("Combined ($n=516$)", "combined_coding")]:
        rows = xr[key]["shadow_price_results"]
        for r in rows:
            if r["lambda_acc_per_usd"] not in (100.0, 200.0, 400.0, 800.0):
                continue
            lines3.append(
                f"{label} & {int(r['lambda_acc_per_usd'])} & "
                f"{r['standalone_acc_pct']:.1f}\\% (\\${r['standalone_cost_usd_per_1k']:.3f}) & "
                f"{r['paired_acc_pct']:.1f}\\% (\\${r['paired_total_cost_usd_per_1k']:.3f}) & "
                f"\\textbf{{{r['utility_diff_pp']:+.2f}}} {_fmt_ci(r['utility_diff_ci95_pp'])} \\\\"
            )
        if key != "combined_coding":
            lines3.append("\\midrule")
    (PAPER_DIR / "tab3_v6_xroute_auto.tex").write_text("\n".join(lines3) + "\n")


def main() -> None:
    swe_dec = json.loads(
        (RESULTS_DIR / "icml2027_second_opinion_v6_swebench_decidebench_dec2026.json").read_text()
    )
    rb_xr = json.loads(
        (RESULTS_DIR / "icml2027_second_opinion_v6_rb_xroute_dec2026.json").read_text()
    )
    _make_fig1(swe_dec, rb_xr)
    _make_fig2(swe_dec, rb_xr)
    _make_fig3(rb_xr)
    _write_tables(swe_dec, rb_xr)
    print("Generated all 3 v6 figures and 3 auto-generated v6 tables cleanly.")


if __name__ == "__main__":
    main()
