#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v14 (Best Paper Edition):
  (a) One Geometric Object (M=3, H=2 braid arrangement): 2D contrast plane (c1-c3, c2-c3)
      tiled into 6 optimal-policy cones; green blob inside one cone = Supported (Thm 1),
      orange blob crossing a boundary = Insufficient (Thm 1); Thm 2 counts the cones.
  (b) Bits vs. Tolerated Regret epsilon (Theorem 3, M=57): accepting 1 pp regret saves at
      most 35 of 255 bits (220-255 bits), proving exact bit minimality is not fragile.
  (c) 20 Live Public ML Leaderboards Ecosystem Audit: 11/20 main-page Supported, 4/20
      main-page Insufficient (rescued by public logs), 5/20 Insufficient / Closed.
"""
from __future__ import annotations

import json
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
AUDIT_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_v14_leaderboard_ecosystem_audit_dec2026.json"
PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def thm3_bounds(M: int, eps: float) -> tuple[int, int]:
    exact = (math.factorial(M) - 1).bit_length()
    if eps <= 0.0:
        return exact, exact
    B = math.ceil(1.0 / (2.0 * eps))
    lb = math.ceil(M * math.log2(B) - math.log2(math.comb(M + B - 1, M)))
    ub = min(exact, math.ceil(M * math.log2(B)))
    return lb, ub


def main() -> None:
    audit = json.loads(AUDIT_JSON.read_text())["meta"]["summary"]

    INK, SOFT, TEAL, ORANGE, SLATE, GOLD = "#172935", "#4a616e", "#10677a", "#c4410e", "#607d8b", "#d97706"
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.0,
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

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(12.2, 3.35))
    fig.subplots_adjust(left=0.048, right=0.985, top=0.82, bottom=0.20, wspace=0.31)

    # Panel (a): M=3, H=2 braid arrangement (6 cones in contrast-difference plane)
    lim = 1.0
    # Light alternating wedge fills
    theta_edges = [0, np.pi / 4, np.pi / 2, np.pi, 5 * np.pi / 4, 3 * np.pi / 2, 2 * np.pi]
    wedge_cols = ["#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa"]
    for idx in range(6):
        t1, t2 = theta_edges[idx], theta_edges[idx + 1]
        ts = np.linspace(t1, t2, 20)
        xs = np.concatenate([[0], 1.6 * np.cos(ts)])
        ys = np.concatenate([[0], 1.6 * np.sin(ts)])
        ax0.fill(xs, ys, color=wedge_cols[idx], zorder=0)
    # 3 hyperplanes: x=0 (c1=c3), y=0 (c2=c3), y=x (c1=c2)
    ax0.axvline(0, color=INK, lw=1.2, ls="-", zorder=2)
    ax0.axhline(0, color=INK, lw=1.2, ls="-", zorder=2)
    ax0.plot([-lim, lim], [-lim, lim], color=INK, lw=1.2, ls="-", zorder=2)
    # Supported blob strictly inside one cone (c1 > c2 > c3 -> x > y > 0)
    supp = patches.Ellipse((0.62, 0.24), 0.30, 0.16, angle=15, facecolor=TEAL, alpha=0.30, edgecolor=TEAL, lw=1.6, zorder=4)
    ax0.add_patch(supp)
    ax0.plot(0.62, 0.24, "o", color=TEAL, ms=3.5, zorder=5)
    ax0.text(0.60, 0.05, "Supported\n(inside 1 cone)", fontsize=6.7, fontweight="bold", color=TEAL, ha="center")
    # Insufficient blob crossing c1=c2 boundary (y=x)
    insuff = patches.Ellipse((-0.45, -0.42), 0.36, 0.20, angle=-35, facecolor=ORANGE, alpha=0.28, edgecolor=ORANGE, lw=1.6, zorder=4)
    ax0.add_patch(insuff)
    ax0.plot(-0.45, -0.42, "o", color=ORANGE, ms=3.5, zorder=5)
    ax0.text(-0.50, -0.82, "Insufficient\n(crosses $c_1{=}c_2$)", fontsize=6.7, fontweight="bold", color=ORANGE, ha="center")
    # Label a few cones
    ax0.text(0.28, 0.78, "$c_2{>}c_1{>}c_3$", fontsize=6.3, color=SOFT, ha="center")
    ax0.text(-0.55, 0.62, "$c_2{>}c_3{>}c_1$", fontsize=6.3, color=SOFT, ha="center")
    ax0.text(0.55, -0.55, "$c_1{>}c_3{>}c_2$", fontsize=6.3, color=SOFT, ha="center")
    ax0.set_xlim(-lim, lim)
    ax0.set_ylim(-lim, lim)
    ax0.set_xticks([-0.5, 0, 0.5])
    ax0.set_yticks([-0.5, 0, 0.5])
    ax0.set_xlabel("Contrast diff. $c_1 - c_3$")
    ax0.set_ylabel("Contrast diff. $c_2 - c_3$")
    ax0.set_title("(a) One geometry: cones & sufficiency", fontsize=8.2, fontweight="bold", loc="left", pad=6)

    # Panel (b): Bits vs Tolerated Regret epsilon (Theorem 3, M=57)
    eps_grid = np.array([0.0, 0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.10, 0.15, 0.20])
    lbs, ubs = zip(*(thm3_bounds(57, float(e)) for e in eps_grid))
    eps_pp = eps_grid * 100.0
    ax1.fill_between(eps_pp, lbs, ubs, color=TEAL, alpha=0.18, label="Thm 3 band ($M{=}57$)")
    ax1.plot(eps_pp, ubs, color=TEAL, lw=1.8, marker="o", ms=3.2, label="Upper bound")
    ax1.plot(eps_pp, lbs, color=ORANGE, lw=1.8, ls="--", marker="s", ms=3.2, label="Lower bound")
    ax1.annotate(
        "1 pp regret:\n220–255 bits",
        xy=(1.0, 220),
        xytext=(4.8, 226),
        fontsize=6.9,
        fontweight="bold",
        color=ORANGE,
        arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.0),
    )
    ax1.set_xlim(-0.6, 20.8)
    ax1.set_ylim(60, 272)
    ax1.set_xlabel("Tolerated per-example regret $\\varepsilon$ (pp)")
    ax1.set_ylabel("Required report length (bits)")
    ax1.set_title("(b) Exact bits are not fragile (Thm 3)", fontsize=8.2, fontweight="bold", loc="left", pad=6)
    ax1.legend(frameon=False, fontsize=6.8, loc="lower left")
    ax1.grid(linestyle=":", alpha=0.4)

    # Panel (c): 20-Leaderboard Ecosystem Audit
    cats = [
        "Main page\nSupported",
        "Main page Insuff.\n(Public logs rescue)",
        "Insuff. / Closed\n(4–32B repairs)",
    ]
    vals = [
        audit["main_page_supported"],
        audit["full_release_supported"] - audit["main_page_supported"],
        audit["full_release_insufficient_or_closed"],
    ]
    cols = [TEAL, GOLD, ORANGE]
    y2 = np.arange(len(cats))[::-1]
    bars = ax2.barh(y2, vals, height=0.52, color=cols, alpha=0.92)
    for b, v in zip(bars, vals):
        ax2.text(v + 0.35, b.get_y() + b.get_height() / 2, f"{v}/20 ({v*5}%)", va="center", ha="left", fontsize=7.4, fontweight="bold", color=INK)
    ax2.set_yticks(y2, cats, fontsize=7.1)
    ax2.set_xlim(0, 15.8)
    ax2.set_xlabel("Public AI leaderboards (n = 20)")
    ax2.set_title("(c) 9/20 main pages fail; 5/20 closed", fontsize=8.2, fontweight="bold", loc="left", pad=6)
    ax2.grid(axis="x", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v14_cones_bits_audit.{ext}", dpi=220)
    plt.close(fig)
    print("Wrote fig1_v14_cones_bits_audit.pdf/png")


if __name__ == "__main__":
    main()
