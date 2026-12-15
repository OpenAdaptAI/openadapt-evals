#!/usr/bin/env python3
"""Generate Figure 3 for ICML 2027 v5 Oral:
  (a) Context-Aware Theorem 3 Theoretical Option-Value Routing vs. Context-Aware Uncertainty Routing
      (identical category-conditional 2D posterior, matched call budget, 5%/10%/20% strict foldwise caps)
  (b) Out-of-Fold Reliability Curve & Calibration Slope on the 73,893 Pooled Matched Calls (1D vs 2D Posterior)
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
V5_JSON = RES_DIR / "icml2027_second_opinion_v5_oral_routing_dec2026.json"
V4_JSON = RES_DIR / "icml2027_second_opinion_v4_oral_dec2026.json"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 8.6,
    "axes.spines.top": False,
    "axes.spines.right": False,
})


def main() -> None:
    v5 = json.loads(V5_JSON.read_text())
    ctx = v5["context_aware_routing"]
    rel = v5["reliability_20pct_matched"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.8, 4.35))

    # Panel (a): Context-Aware Theorem 3 Theoretical Option-Value Routing vs Context-Aware Uncertainty
    b_keys = ["5pct", "10pct", "20pct"]
    x = np.arange(len(b_keys))
    w = 0.25

    sc_unc = [ctx[bk]["mean_gain_over_first"]["scalar_unc_cat2d"]["mean_pp"] for bk in b_keys]
    ctx_unc = [ctx[bk]["mean_gain_over_first"]["context_unc_cat2d"]["mean_pp"] for bk in b_keys]
    mat_ov = [ctx[bk]["mean_gain_over_first"]["matched_theo_ov_cat2d"]["mean_pp"] for bk in b_keys]

    b1 = ax1.bar(x - w, sc_unc, w, label=r"Scalar $|s|$ Unc. + Cat. 2D Post.", color="#9e9ac8", edgecolor="#222", lw=0.6)
    b2 = ax1.bar(x, ctx_unc, w, label=r"Context Unc. $r(\hat{\mu})$ + Cat. 2D Post.", color="#7570b3", edgecolor="#222", lw=0.6)
    b3 = ax1.bar(x + w, mat_ov, w, label=r"Theorem 3 Option-Value (Matched Calls)", color="#1b9e77", edgecolor="#222", lw=0.6)

    for bars in (b1, b2, b3):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 0.02, f"{h:+.2f}", ha="center", va="bottom", fontsize=7.0, fontweight="bold")

    ax1.set_xticks(x)
    ax1.set_xticklabels([
        f"5% Cap\n(≤{ctx['5pct']['foldwise_cap']}/2,985)",
        f"10% Cap\n(≤{ctx['10pct']['foldwise_cap']}/2,985)",
        f"20% Cap\n(≤{ctx['20pct']['foldwise_cap']}/2,985)",
    ], fontsize=8.0, fontweight="bold")
    ax1.set_ylabel("Mean Held-Out Gain over 1st Judge (pp)")
    ax1.set_ylim(0, max(max(mat_ov), max(ctx_unc)) * 1.28)
    ax1.set_title("(a) Theorem 3 Option-Value Routing vs. Uncertainty (Identical Posterior & Calls)", fontsize=8.5, fontweight="bold", pad=8)
    ax1.grid(axis="y", alpha=0.25, linestyle="--")
    ax1.legend(frameon=True, facecolor="white", edgecolor="#ddd", fontsize=7.1, loc="upper left")

    # Panel (b): Reliability / Calibration Curve on 73,893 Pooled Matched Calls
    ax2.plot([0, 1], [0, 1], "--", color="#888", lw=1.2, label="Perfect Calibration ($y = x$)")
    b1d = rel["cal_1d"]["bins"]
    b2d = rel["cal_2d"]["bins"]
    ax2.plot([b["mean_pred"] for b in b1d], [b["mean_obs"] for b in b1d], "o-", color="#7570b3", lw=2.0, ms=5.5,
             label=f"1D Posterior $\\hat{{\\mu}}_{{\\mathcal{{Q}}}}$ (Brier={rel['brier_1d']:.4f}, slope={rel['cal_1d']['slope']:.2f}, ECE={rel['cal_1d']['ece']:.3f})")
    ax2.plot([b["mean_pred"] for b in b2d], [b["mean_obs"] for b in b2d], "s-", color="#1b9e77", lw=2.2, ms=5.8,
             label=f"2D Posterior $\\hat{{\\nu}}_{{\\mathcal{{Q}}}}$ (Brier={rel['brier_2d']:.4f}, slope={rel['cal_2d']['slope']:.2f}, ECE={rel['cal_2d']['ece']:.3f})")
    ax2.set_xlabel(r"Predicted Probability $P(Y = 1 \mid \cdot)$")
    ax2.set_ylabel("Observed Empirical Frequency")
    ax2.set_xlim(0.0, 1.0)
    ax2.set_ylim(0.0, 1.0)
    ax2.set_title(f"(b) Out-of-Fold Calibration Curve ({rel['n_matched_calls']:,} Pooled Matched Calls)", fontsize=8.5, fontweight="bold", pad=8)
    ax2.grid(alpha=0.25, linestyle="--")
    ax2.legend(frameon=True, facecolor="white", edgecolor="#ddd", fontsize=7.0, loc="upper left")

    fig.tight_layout()
    for ext in ("png", "pdf"):
        fig.savefig(FIG_DIR / f"fig3_routing_and_calibration.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)

    rows = []
    for bk in ("5pct", "10pct", "20pct"):
        b = ctx[bk]
        pct = int(round(b["budget"] * 100))
        cap = b["foldwise_cap"]
        mg = b["mean_gain_over_first"]
        pc = b["paired_comparisons"]["matched_theo_ov_minus_context_unc"]
        wtl = b["win_tie_loss_matched_ov_vs_context_unc"]
        rows.append(
            f"{pct}\\% ($\\le {cap}$) & ${mg['scalar_unc_cat2d']['mean_pp']:+.3f}$ & "
            f"${mg['context_unc_cat2d']['mean_pp']:+.3f}$ ({b['mean_calls_pct']['context_unc']:.1f}\\%) & "
            f"$\\mathbf{{{mg['matched_theo_ov_cat2d']['mean_pp']:+.3f}}}$ ({b['mean_calls_pct']['matched_theo_ov']:.1f}\\%) & "
            f"${mg['theo_ov_cat2d']['mean_pp']:+.3f}$ ({b['mean_calls_pct']['theo_ov']:.1f}\\%) & "
            f"$\\mathbf{{{pc['mean_pp']:+.3f}}}$ $[{pc['ci95_pp'][0]:+.3f}, {pc['ci95_pp'][1]:+.3f}]$ & {wtl[0]}/{wtl[1]}/{wtl[2]} \\\\"
        )
    (FIG_DIR.parent / "tab3_auto.tex").write_text("\n".join(rows) + "\n")
    print("Generated Figure 3 and tab3_auto.tex cleanly!")


if __name__ == "__main__":
    main()
