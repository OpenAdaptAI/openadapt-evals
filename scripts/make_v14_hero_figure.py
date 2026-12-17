#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v14.1 (Best Paper Edition):
  (a) Geometry of decision cones (M=3, H=2 braid arrangement): all 6 cones labeled,
      clean non-overlapping Supported & Insufficient blobs, print-scale fonts.
  (b) True staircase Theorem 3 bounds (balanced-histogram LB vs midpoint-hedging UB, M=57):
      0.5 pp -> 255-255 bits (zero savings!), 1 pp -> 248-255 bits (at most 7 bits saved!).
  (c) LiveCodeBench August Hard exact 23.08 pp witness (12/13 vs 2/13) & +5.22 pp repair.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v14_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import numpy as np

EVALS_ROOT = Path(__file__).resolve().parents[1]
PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def thm3_balanced_bounds(M: int, eps: float) -> tuple[int, int]:
    exact = (math.factorial(M) - 1).bit_length()
    if eps <= 0.0:
        return exact, exact
    B = math.ceil(1.0 / (2.0 * eps))
    if B <= 1:
        return 0, 0
    q, r = divmod(M, B)
    denom = (math.factorial(q) ** (B - r)) * (math.factorial(q + 1) ** r)
    n_distinct = math.factorial(M) // denom
    lb = (n_distinct - 1).bit_length() if n_distinct > 1 else 0
    ub = min(exact, math.ceil(M * math.log2(B)))
    return lb, ub


def main() -> None:
    INK, SOFT, TEAL, ORANGE, SLATE = "#172935", "#4a616e", "#10677a", "#c4410e", "#607d8b"
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9.2,
            "axes.labelcolor": INK,
            "text.color": INK,
            "axes.edgecolor": "#cbd5dc",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "xtick.color": SOFT,
            "ytick.color": SOFT,
            "pdf.fonttype": 42,
        }
    )

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(12.4, 3.65))
    fig.subplots_adjust(left=0.055, right=0.988, top=0.84, bottom=0.19, wspace=0.32)

    # Panel (a): M=3, H=2 braid arrangement — all 6 cones cleanly labeled, zero overlap
    lim = 1.0
    theta_edges = [0, np.pi / 4, np.pi / 2, np.pi, 5 * np.pi / 4, 3 * np.pi / 2, 2 * np.pi]
    wedge_cols = ["#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa"]
    for idx in range(6):
        t1, t2 = theta_edges[idx], theta_edges[idx + 1]
        ts = np.linspace(t1, t2, 20)
        xs = np.concatenate([[0], 1.6 * np.cos(ts)])
        ys = np.concatenate([[0], 1.6 * np.sin(ts)])
        ax0.fill(xs, ys, color=wedge_cols[idx], zorder=0)
    ax0.axvline(0, color=INK, lw=1.3, zorder=2)
    ax0.axhline(0, color=INK, lw=1.3, zorder=2)
    ax0.plot([-lim, lim], [-lim, lim], color=INK, lw=1.3, zorder=2)

    supp = patches.Ellipse((0.64, 0.22), 0.28, 0.14, angle=14, facecolor=TEAL, alpha=0.30, edgecolor=TEAL, lw=1.8, zorder=4)
    ax0.add_patch(supp)
    ax0.plot(0.64, 0.22, "o", color=TEAL, ms=4.0, zorder=5)
    ax0.annotate(
        "Supported",
        xy=(0.64, 0.29),
        xytext=(0.56, 0.56),
        fontsize=8.2,
        fontweight="bold",
        color=TEAL,
        ha="center",
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.1),
    )

    insuff = patches.Ellipse((-0.44, -0.42), 0.34, 0.18, angle=-35, facecolor=ORANGE, alpha=0.28, edgecolor=ORANGE, lw=1.8, zorder=4)
    ax0.add_patch(insuff)
    ax0.plot(-0.44, -0.42, "o", color=ORANGE, ms=4.0, zorder=5)
    ax0.text(-0.50, -0.84, "Insufficient\n(crosses $c_1{=}c_2$)", fontsize=8.0, fontweight="bold", color=ORANGE, ha="center")

    # Label all 6 cones cleanly
    ax0.text(0.30, 0.84, "$c_2{>}c_1{>}c_3$", fontsize=7.6, color=SOFT, ha="center")
    ax0.text(-0.54, 0.54, "$c_2{>}c_3{>}c_1$", fontsize=7.6, color=SOFT, ha="center")
    ax0.text(0.54, -0.52, "$c_1{>}c_3{>}c_2$", fontsize=7.6, color=SOFT, ha="center")
    ax0.text(0.84, 0.05, "$c_1{>}c_2{>}c_3$", fontsize=7.0, color=SOFT, ha="center")
    ax0.text(-0.82, -0.10, "$c_3{>}c_2{>}c_1$", fontsize=7.0, color=SOFT, ha="center")
    ax0.text(-0.18, -0.92, "$c_3{>}c_1{>}c_2$", fontsize=7.0, color=SOFT, ha="center")
    ax0.set_xlim(-lim, lim)
    ax0.set_ylim(-lim, lim)
    ax0.set_xticks([-0.5, 0, 0.5])
    ax0.set_yticks([-0.5, 0, 0.5])
    ax0.set_xlabel("Contrast diff. $c_1 - c_3$")
    ax0.set_ylabel("Contrast diff. $c_2 - c_3$")
    ax0.set_title("(a) Contrast chambers (M=3, H=2)", fontsize=9.2, fontweight="bold", loc="left", pad=7)

    # Panel (b): True staircase Theorem 3 bounds (balanced-histogram LB vs UB, M=57)
    eps_dense = np.linspace(0.001, 0.22, 600)
    lbs, ubs = zip(*(thm3_balanced_bounds(57, float(e)) for e in eps_dense))
    eps_pp = eps_dense * 100.0
    ax1.fill_between(eps_pp, lbs, ubs, step="post", color=TEAL, alpha=0.18, label="Thm 3 band ($M{=}57$)")
    ax1.step(eps_pp, ubs, where="post", color=TEAL, lw=2.0, label="Upper bound")
    ax1.step(eps_pp, lbs, where="post", color=ORANGE, lw=2.0, ls="--", label="Balanced-hist. LB")
    ax1.annotate(
        "1 pp regret:\n248–255 bits\n(≤ 7 bits saved)",
        xy=(1.0, 248),
        xytext=(5.8, 224),
        fontsize=8.0,
        fontweight="bold",
        color=ORANGE,
        arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.2),
    )
    ax1.set_xlim(0.0, 21.0)
    ax1.set_ylim(70, 272)
    ax1.set_xlabel("Tolerated per-example regret $\\varepsilon$ (pp)")
    ax1.set_ylabel("Required report length (bits)")
    ax1.set_title("(b) Exact bits are sharp (Thm 3)", fontsize=9.2, fontweight="bold", loc="left", pad=7)
    ax1.legend(frameon=False, fontsize=7.8, loc="lower left")
    ax1.grid(linestyle=":", alpha=0.4)

    # Panel (c): LiveCodeBench two-leaderboard witness & +5.22 pp exploratory repair
    lbls = ["Platform ×\ndifficulty", "Published /\noverlap", "Hindsight\n3-diff", "Compact\n(+1 count)"]
    vals = [57.86, 58.23, 61.28, 63.45]
    cols = [SLATE, ORANGE, "#8fa3b0", TEAL]
    x2 = np.arange(len(lbls))
    bars = ax2.bar(x2, vals, width=0.56, color=cols)
    ax2.set_ylim(54.5, 67.0)
    ax2.set_xticks(x2, lbls, fontsize=8.0)
    ax2.set_ylabel("Held-out Pass@1 at 194 calls (%)")
    ax2.set_title("(c) LiveCodeBench: 23.08 pp gap", fontsize=9.2, fontweight="bold", loc="left", pad=7)
    for b, v in zip(bars, vals):
        ax2.text(b.get_x() + b.get_width() / 2, v + 0.25, f"{v:.2f}%", ha="center", va="bottom", fontsize=8.0, fontweight="bold")
    ax2.annotate(
        "+5.22 pp\n[+2.00, +8.43]",
        xy=(3, 63.45),
        xytext=(1.15, 64.5),
        fontsize=8.0,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.2),
    )
    ax2.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v14_cones_bits_audit.{ext}", dpi=220)
    plt.close(fig)
    print("Wrote v14.1 fig1_v14_cones_bits_audit.pdf/png")


if __name__ == "__main__":
    main()
