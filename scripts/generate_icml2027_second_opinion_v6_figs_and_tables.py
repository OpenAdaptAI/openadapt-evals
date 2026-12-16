#!/usr/bin/env python3
"""Auto-generate ALL ICML 2027 v6.1 figures and LaTeX tables directly from archived v6 JSONs.

Reads:
  - docs/eval_results/icml2027_second_opinion_v6_swebench_decidebench_dec2026.json
  - docs/eval_results/icml2027_second_opinion_v6_rb_xroute_dec2026.json

Writes to /Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/:
  - figures/fig1_swebench_and_cjk.{pdf,png}
  - figures/fig2_decidebench_and_label_efficiency.{pdf,png}
  - figures/fig3_rb_reporting_ablation.{pdf,png}
  - tab1_v6_swebench_auto.tex
  - tab2_v6_reporting_ablation_auto.tex
  - tab3_v6_cjk_auto.tex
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

# Exact BigInt-certified rational representations for J=27 (verified in second_opinion_v6_certificate.js)
EXACT_FRACS_J27 = {
    1: "27/1",
    2: "196/27",
    3: "18/5",
    4: "115/49",
    5: "513/292",
    6: "9065/6192",
    7: "17787/13787",
    8: "247/207",
    9: "1056/941",
    10: "308791/287991",
    11: "1653/1583",
    12: "24973/24325",
    13: "432933/426949",
    27: "1/1",
}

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


def _fmt_ci(ci: list[float], dec: int = 2) -> str:
    return f"[{ci[0]:+.{dec}f}, {ci[1]:+.{dec}f}]"


def _make_fig1(swe_dec: dict, rb_xr: dict) -> None:
    """Fig 1: (a) SWE-bench Verified 2.70x spend spread; (b) All 6 pairs overspend;
    (c) Theorem 4 Linial-Nisan C_{27,k} ambiguity decay curve."""
    pairs = swe_dec["swebench_verified"]["pairs"]
    cjk = [r for r in rb_xr["theorem4_cjk_J27"] if r["k"] <= 13]

    fig = plt.figure(figsize=(10.2, 3.35))
    gs = fig.add_gridspec(
        1, 3, width_ratios=[0.95, 1.25, 1.35], wspace=0.44, left=0.07, right=0.98, top=0.82, bottom=0.19
    )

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
    ax0.set_title(
        f"(a) {p0['cost_spread_ratio']:.2f}× spend spread\n({p0['first']} → {p0['partner']})",
        fontsize=8.7,
        fontweight="bold",
        loc="left",
        pad=6,
    )
    for y, v in zip(y_pos, vals):
        ax0.text(v + 1.8, y, f"${v:.2f}", va="center", fontsize=8.2, fontweight="bold", color=INK)
    ax0.grid(axis="x", linestyle=":", alpha=0.4)

    ax1 = fig.add_subplot(gs[0, 1])
    y6 = np.arange(len(pairs))[::-1]
    overs = [p["overspend_pct"] for p in pairs]
    pair_labels = [f"{p['first']} → {p['partner']}" for p in pairs]
    ax1.barh(y6, overs, height=0.56, color=ORANGE, alpha=0.92)
    ax1.set_yticks(y6, pair_labels, fontsize=7.4)
    ax1.set_xlim(0, 78)
    ax1.set_xlabel("Overspend vs. mean forecast (%)", fontsize=8.0)
    ax1.set_title("(b) All 6 SWE-bench pairs\nexceed mean forecast", fontsize=8.7, fontweight="bold", loc="left", pad=6)
    for y, ov in zip(y6, overs):
        ax1.text(ov + 1.4, y, f"+{ov:.1f}%", va="center", fontsize=7.6, fontweight="bold", color=INK)
    ax1.grid(axis="x", linestyle=":", alpha=0.4)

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
    ax2.set_title("(c) Theorem 4: Small-menu\nambiguity ($J=27$)", fontsize=8.7, fontweight="bold", loc="left", pad=6)
    ax2.annotate(f"{cs[0]:.1f}×", xy=(1, cs[0]), xytext=(2.1, 25.0), fontsize=7.8, fontweight="bold", color=INK)
    ax2.annotate(f"{cs[1]:.2f}×", xy=(2, cs[1]), xytext=(3.1, 8.2), fontsize=7.8, fontweight="bold", color=INK)
    ax2.annotate(f"{cs[2]:.2f}×", xy=(3, cs[2]), xytext=(4.2, 4.1), fontsize=7.6, color=SOFT)
    ax2.annotate(
        "<1.10× at k=10",
        xy=(10, cs[9]),
        xytext=(7.2, 1.85),
        fontsize=7.3,
        color=SOFT,
        arrowprops=dict(arrowstyle="->", color=SOFT, lw=0.8),
    )
    ax2.legend(frameon=False, fontsize=7.4, loc="upper right")
    ax2.grid(True, which="major", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_swebench_and_cjk.{ext}", dpi=220)
    plt.close(fig)


def _make_fig2(swe_dec: dict, rb_xr: dict) -> None:
    """Fig 2: (a) DecideBench v2 real-latency Theorem 2 breaking (with & without Opus);
    (b) Reference-screened 2,469-row RewardBench 6-point label-efficiency curve."""
    db = swe_dec["decidebench_v2"]
    budgets = db["budgets_ms"]
    with_op = [db["with_opus_summary"]["conditional_state_price"][str(b)]["n_breaking"] for b in budgets]
    no_op = [db["without_opus_summary"]["conditional_state_price"][str(b)]["n_breaking"] for b in budgets]
    jev_b = db["jev_1_14_900ms_pair_cluster_bootstrap"]
    reax_ms = db["reax_1_nominal_100ms_actual_conditional_ms"]

    curve = rb_xr["rewardbench_shared_2469"]["label_efficiency_curve"]
    ns = [r["N"] for r in curve]
    task20 = [r["task20_gain_pp"] for r in curve]
    zero10 = [r["zero10_gain_pp"] for r in curve]
    cat_ref = [r["category_task20_alloc_pp"] for r in curve]

    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.25))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.83, bottom=0.19, wspace=0.28)

    x = np.arange(len(budgets))
    w = 0.34
    b1 = ax0.bar(x - w / 2, with_op, width=w, color=TEAL, label="Full menu (with Opus)")
    b2 = ax0.bar(x + w / 2, no_op, width=w, color=ORANGE, label="Without Opus (sensitivity)")
    ax0.set_xticks(x, [f"{b} ms" for b in budgets])
    ax0.set_ylim(0, 50)
    ax0.set_ylabel("Incumbents breaking Menu Collapse (/35)")
    ax0.set_xlabel("Latency budget $B$ (true conditional state latency)")
    ax0.set_title("(a) DecideBench v2 (450 items): Real-latency breaking", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    for bars in (b1, b2):
        for bar in bars:
            h = int(bar.get_height())
            ax0.text(bar.get_x() + bar.get_width() / 2, h + 0.8, str(h), ha="center", va="bottom", fontsize=7.8, fontweight="bold")
    ci_c = jev_b["conditional_price_ci95_pp"]
    ax0.text(
        0.98,
        0.95,
        f"Jev 1.14 @ 900 ms: +{jev_b['point_gap_pp']:.2f} pp [{ci_c[0]:.2f}, {ci_c[1]:.2f}]\n"
        f"REAX 1 @ 100 ms nom. → {reax_ms:.1f} ms actual",
        transform=ax0.transAxes,
        ha="right",
        va="top",
        fontsize=7.1,
        bbox=dict(boxstyle="round,pad=0.3", facecolor=BG_LIGHT, edgecolor="#cbd5dc"),
    )
    ax0.legend(frameon=False, fontsize=7.4, loc="upper left")
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    ax1.plot(ns, task20, marker="o", linewidth=2.1, color=TEAL, label="Smoothed aligned table (task20)")
    ax1.plot(ns, cat_ref, marker="s", linewidth=1.5, linestyle="--", color=GOLD, label="Category-best w/ task20 alloc.")
    ax1.plot(ns, zero10, marker="^", linewidth=1.6, linestyle=":", color=SLATE, label="Zero-shrunk table (zero10)")
    ax1.set_xscale("log", base=2)
    ax1.set_xticks(ns, [str(n) for n in ns])
    ax1.set_ylim(0.8, 6.6)
    ax1.set_xlabel("Paired labeled prompts $N$ (28 margins each)")
    ax1.set_ylabel("Held-out delegation gain (pp)")
    ax1.set_title("(b) RewardBench (2,469 rows): Delegation label curve", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    ax1.annotate(
        f"N=256 recovers {curve[3]['task20_pct_of_2000']:.1f}%\n(+{task20[3]:.2f} vs. +{task20[-1]:.2f} pp)",
        xy=(256, task20[3]),
        xytext=(48, 5.75),
        fontsize=7.5,
        fontweight="bold",
        color=INK,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.0),
    )
    ax1.legend(frameon=False, fontsize=7.3, loc="lower right")
    ax1.grid(True, which="major", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig2_decidebench_and_label_efficiency.{ext}", dpi=220)
    plt.close(fig)


def _make_fig3(rb_xr: dict) -> None:
    """Fig 3: RewardBench (2,469 screened rows) reporting-format ablation:
    (a) Unrestricted 27-partner menu; (b) Constrained weaker-partner menu."""
    ab = rb_xr["rewardbench_shared_2469"]["reporting_format_ablation_2469"]
    ab_u = ab["unrestricted_27_partners_20pct"]
    ab_w = ab["weaker_partners_only_20pct"]

    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.25))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.83, bottom=0.22, wspace=0.26)

    for ax, block, title, ylim in [
        (ax0, ab_u, "(a) Unrestricted 27-partner menu (2,469 rows)", (78.5, 88.6)),
        (ax1, ab_w, "(b) Constrained weaker-partner menu (2,469 rows)", (78.5, 86.0)),
    ]:
        ma = block["mean_acc"]
        pc = block["paired_comparisons"]
        bars_lbl = ["First\nalone", "Standalone\ntop-1", "Pairwise\nmatrix", "Single partner\n+ ctx alloc.", "Aligned\nportfolio"]
        bars_val = [ma["first_alone"], ma["stand_top1_post"], ma["fixed_matrix_post"], ma["fixed_ctx_post"], ma["aligned_portfolio"]]
        bars_col = [SLATE, "#5b7c8d", "#5b7c8d", GOLD, TEAL]
        x0 = np.arange(len(bars_lbl))
        bs = ax.bar(x0, bars_val, width=0.58, color=bars_col)
        ax.set_xticks(x0, bars_lbl, fontsize=7.5)
        ax.set_ylim(*ylim)
        ax.set_ylabel("Held-out accuracy (%)")
        ax.set_title(title, fontsize=8.8, fontweight="bold", loc="left", pad=6)
        for b, v in zip(bs, bars_val):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.14, f"{v:.2f}%", ha="center", va="bottom", fontsize=7.4, fontweight="bold")
        d_st = pc["portfolio_minus_stand_top1"]["mean_pp"]
        d_fc = pc["portfolio_minus_fixed_ctx"]["mean_pp"]
        ax.annotate(
            f"{d_st:+.2f} pp vs. Top-1\n({d_fc:+.2f} pp vs. Fixed+Ctx)",
            xy=(4, ma["aligned_portfolio"] + 0.52),
            xytext=(0.45, ylim[1] - 1.35),
            fontsize=7.2,
            color=INK,
            arrowprops=dict(arrowstyle="->", color=TEAL, lw=0.9),
        )
        ax.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig3_rb_reporting_ablation.{ext}", dpi=220)
    plt.close(fig)


def _write_tables(swe_dec: dict, rb_xr: dict, rel_cv: dict) -> None:
    # Table 1: SWE-bench Verified 6-pair conditional cost overshoot + descriptive equal-count/spend contrasts with CIs
    lines1 = []
    for p in swe_dec["swebench_verified"]["pairs"]:
        ci_ov = _fmt_ci(p["overspend_pct_ci95"], dec=1)
        ci_ec = _fmt_ci(p["targeted_minus_unif_eq_count_ci95"], dec=2)
        ci_es = _fmt_ci(p["targeted_minus_unif_eq_cost_ci95"], dec=2)
        lines1.append(
            f"{p['first']} $\\to$ {p['partner']} & "
            f"\\${p['forecast_cost_usd']:.2f} & "
            f"\\${p['high_top100']['cost']:.2f} & "
            f"+{p['overspend_pct']:.1f}\\% {ci_ov} & "
            f"{p['cost_spread_ratio']:.2f}$\\times$ & "
            f"{p['targeted_minus_unif_eq_count_pp']:+.2f} {ci_ec} & "
            f"{p['targeted_minus_unif_eq_cost_pp']:+.2f} {ci_es} \\\\"
        )
    (PAPER_DIR / "tab1_v6_swebench_auto.tex").write_text("\n".join(lines1) + "\n")

    # Table 2: RewardBench 2,469-row reporting-format ablation (BOTH unrestricted and weaker-only populated!)
    ab = rb_xr["rewardbench_shared_2469"]["reporting_format_ablation_2469"]
    ab_u = ab["unrestricted_27_partners_20pct"]
    ab_w = ab["weaker_partners_only_20pct"]
    lines2 = []
    for menu_lbl, block, include_first in [
        ("Unrestricted (27)", ab_u, True),
        ("Weaker-only (train-elig.)", ab_w, False),
    ]:
        pc = block["paired_comparisons"]
        ma = block["mean_acc"]
        mc = block["mean_calls_pct"]
        if include_first:
            lines2.append(
                f"{menu_lbl} & First judge alone & {ma['first_alone']:.2f}\\% & 0.00\\% & {pc['portfolio_minus_first']['mean_pp']:+.3f} {_fmt_ci(pc['portfolio_minus_first']['ci95_pp'])} & --- \\\\"
            )
        lines2.extend(
            [
                f"{menu_lbl} & Standalone top-1 (scalar alloc.) & {ma['stand_top1_post']:.2f}\\% & {mc['stand_top1_post']:.2f}\\% & {pc['portfolio_minus_stand_top1']['mean_pp']:+.3f} {_fmt_ci(pc['portfolio_minus_stand_top1']['ci95_pp'])} & {block['wins_port_vs_stand']}/28 \\\\",
                f"{menu_lbl} & Pairwise matrix (scalar alloc.) & {ma['fixed_matrix_post']:.2f}\\% & {mc['fixed_matrix_post']:.2f}\\% & {pc['portfolio_minus_fixed_matrix']['mean_pp']:+.3f} {_fmt_ci(pc['portfolio_minus_fixed_matrix']['ci95_pp'])} & {block['wins_port_vs_fixed']}/28 \\\\",
                f"{menu_lbl} & Single partner + context alloc. & {ma['fixed_ctx_post']:.2f}\\% & {mc['fixed_ctx_post']:.2f}\\% & {pc['portfolio_minus_fixed_ctx']['mean_pp']:+.3f} {_fmt_ci(pc['portfolio_minus_fixed_ctx']['ci95_pp'])} & {block['wins_port_vs_fixed_ctx']}/28 \\\\",
                f"{menu_lbl} & \\textbf{{Aligned cell-by-partner portfolio}} & \\textbf{{{ma['aligned_portfolio']:.2f}\\%}} & {mc['aligned_portfolio']:.2f}\\% & \\textbf{{Ref.}} & --- \\\\",
            ]
        )
        if include_first:
            lines2.append("\\midrule")
    (PAPER_DIR / "tab2_v6_reporting_ablation_auto.tex").write_text("\n".join(lines2) + "\n")

    # Table 3: Theorem 4 exact rational Linial-Nisan constants C_{27,k}
    from fractions import Fraction
    cjk_map = {r["k"]: r for r in rb_xr["theorem4_cjk_J27"]}
    lines3 = []
    for k in (1, 2, 3, 4, 5, 6, 9, 10, 27):
        r = cjk_map[k]
        num, den = (int(x) for x in EXACT_FRACS_J27[k].split("/"))
        frac_c = Fraction(num, den)
        add_pp = float(Fraction(5, 1) * (1 - Fraction(1, 1) / frac_c))  # R=25pp * B=0.20 * (1 - 1/C)
        n_curves = sum(
            int(round(np.prod([(27 - i) / (i + 1) for i in range(s)])))
            for s in range(1, min(k, 4) + 1)
        )
        curves_str = f"{n_curves:,}" if k <= 3 else (f"20,853" if k == 4 else (f"$>10^5$" if k < 27 else "$2^{27}-1$"))
        lines3.append(
            f"{k} & {curves_str} & ${EXACT_FRACS_J27[k]}$ & {float(frac_c):.4f}$\\times$ & {add_pp:.3f}\\,pp \\\\"
        )
    (PAPER_DIR / "tab3_v6_cjk_auto.tex").write_text("\n".join(lines3) + "\n")

    # Table 4: DecideBench v2 strictly release-only 5-fold pair-cluster CV (real held-out task accuracy!)
    lines4 = []
    for lbl, key in [("With Opus", "decidebench_release_only_cv"), ("No Opus", "decidebench_release_only_cv_no_opus")]:
        for r in rel_cv[key]["budgets"]:
            d_sp = r["aligned_minus_best_single_partner"]
            d_cb = r["aligned_minus_context_blind_mix"]
            lines4.append(
                f"{lbl} & {int(r['budget_ms'])}\\,ms & "
                f"{r['standalone_top1_acc_pct']:.2f}\\% & "
                f"{r['best_single_partner_acc_pct']:.2f}\\% & "
                f"{r['context_blind_mix_acc_pct']:.2f}\\% & "
                f"\\textbf{{{r['aligned_table_acc_pct']:.2f}\\%}} ({r['aligned_table_lat_ms']:.1f}\\,ms) & "
                f"{d_sp['mean_pp']:+.2f} {_fmt_ci(d_sp['ci95_pp'])} & "
                f"{d_cb['mean_pp']:+.2f} {_fmt_ci(d_cb['ci95_pp'])} \\\\"
            )
        if key == "decidebench_release_only_cv":
            lines4.append("\\midrule")
    (PAPER_DIR / "tab4_v7_release_only_auto.tex").write_text("\n".join(lines4) + "\n")


def main() -> None:
    swe_dec = json.loads(
        (RESULTS_DIR / "icml2027_second_opinion_v6_swebench_decidebench_dec2026.json").read_text()
    )
    rb_xr = json.loads(
        (RESULTS_DIR / "icml2027_second_opinion_v6_rb_xroute_dec2026.json").read_text()
    )
    rel_cv = json.loads(
        (RESULTS_DIR / "icml2027_second_opinion_v7_release_only_cv_dec2026.json").read_text()
    )
    _make_fig1(swe_dec, rb_xr)
    _make_fig2(swe_dec, rb_xr)
    _make_fig3(rb_xr)
    _write_tables(swe_dec, rb_xr, rel_cv)
    print("Generated all 3 v7 figures and 4 auto-generated v7 tables cleanly.")


if __name__ == "__main__":
    main()
