#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v14.2 (Best Paper Shortlist Edition):
  (a) Contrast chambers (M=3, H=2 braid arrangement): all 6 cones clearly labeled at
      print-readable font size, annotations well clear of hyperplane boundaries.
  (b) Exact analytic-breakpoint staircase for Theorem 3 (M=57, balanced-histogram LB vs
      midpoint-hedging UB): discontinuities placed at exact eps_pp = 50 / B for integer B,
      hitting exact values at 0.5 pp (255-255), 1 pp (248-255), 5 pp (168-190),
      10 pp (122-133), and 20 pp (85-91).
  (c) LiveCodeBench end-of-Sept-1 UTC chronological replay (194 calls, +5.22 pp;
      exact midnight cutoff +5.06 pp) resolving the 23.08 pp August Hard gap.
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


def thm3_balanced_bounds_for_B(M: int, B: int) -> tuple[int, int]:
    exact = (math.factorial(M) - 1).bit_length()
    if B <= 1:
        return 0, 0
    q, r = divmod(M, B)
    denom = (math.factorial(q) ** (B - r)) * (math.factorial(q + 1) ** r)
    n_distinct = math.factorial(M) // denom
    lb = (n_distinct - 1).bit_length() if n_distinct > 1 else 0
    ub = min(exact, math.ceil(M * math.log2(B)))
    return lb, ub


def exact_staircase_series(M: int, eps_max_pp: float = 21.0) -> tuple[list[float], list[int], list[int]]:
    """Construct exact right-continuous / left-closed staircase polygon coordinates at
    analytic breakpoints eps_pp = 50 / B, since B_eps = ceil(50 / eps_pp) is constant = B
    on the interval (50/B, 50/(B-1)] ... wait: B = ceil(50/eps_pp) <=> B-1 < 50/eps_pp <= B
    <=> 50/B <= eps_pp < 50/(B-1)! Thus the step is CONSTANT = f(B) on [50/B, 50/(B-1))."""
    xs: list[float] = []
    lbs: list[int] = []
    ubs: list[int] = []
    # Highest B needed so 50/B <= 0.25 pp is B = 200; lowest B for eps_max_pp=21 is B = ceil(50/21)=3
    B_max = 200
    B_min = max(2, math.ceil(50.0 / eps_max_pp))
    # Start from 0.0 pp at exact bound
    exact = (math.factorial(M) - 1).bit_length()
    xs.append(0.0)
    lbs.append(exact)
    ubs.append(exact)
    for B in range(B_max, B_min - 1, -1):
        x_left = 50.0 / B
        x_right = min(eps_max_pp, 50.0 / (B - 1))
        if x_left >= eps_max_pp:
            continue
        lb, ub = thm3_balanced_bounds_for_B(M, B)
        xs.extend([x_left, x_right])
        lbs.extend([lb, lb])
        ubs.extend([ub, ub])
    return xs, lbs, ubs


def main() -> None:
    INK, SOFT, TEAL, ORANGE, SLATE = "#172935", "#4a616e", "#10677a", "#c4410e", "#607d8b"
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10.5,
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

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(12.6, 3.85))
    fig.subplots_adjust(left=0.058, right=0.988, top=0.85, bottom=0.19, wspace=0.32)

    # Panel (a): M=3, H=2 braid arrangement — print-readable fonts, annotations clear of lines
    lim = 1.0
    theta_edges = [0, np.pi / 4, np.pi / 2, np.pi, 5 * np.pi / 4, 3 * np.pi / 2, 2 * np.pi]
    wedge_cols = ["#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa", "#eaf4f6", "#f5f8fa"]
    for idx in range(6):
        t1, t2 = theta_edges[idx], theta_edges[idx + 1]
        ts = np.linspace(t1, t2, 20)
        ax0.fill(np.concatenate([[0], 1.6 * np.cos(ts)]), np.concatenate([[0], 1.6 * np.sin(ts)]), color=wedge_cols[idx], zorder=0)
    ax0.axvline(0, color=INK, lw=1.4, zorder=2)
    ax0.axhline(0, color=INK, lw=1.4, zorder=2)
    ax0.plot([-lim, lim], [-lim, lim], color=INK, lw=1.4, zorder=2)

    supp = patches.Ellipse((0.68, 0.28), 0.28, 0.14, angle=14, facecolor=TEAL, alpha=0.32, edgecolor=TEAL, lw=2.0, zorder=4)
    ax0.add_patch(supp)
    ax0.plot(0.68, 0.28, "o", color=TEAL, ms=4.2, zorder=5)
    ax0.text(0.56, 0.08, "Supported", fontsize=9.5, fontweight="bold", color=TEAL, ha="center", zorder=6)

    insuff = patches.Ellipse((-0.44, -0.44), 0.34, 0.17, angle=-40, facecolor=ORANGE, alpha=0.30, edgecolor=ORANGE, lw=2.0, zorder=4)
    ax0.add_patch(insuff)
    ax0.plot(-0.44, -0.44, "o", color=ORANGE, ms=4.2, zorder=5)
    ax0.annotate(
        "Insufficient",
        xy=(-0.48, -0.35),
        xytext=(-0.56, 0.20),
        fontsize=9.5,
        fontweight="bold",
        color=ORANGE,
        ha="center",
        arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.3),
        zorder=6,
    )

    # All 6 chambers cleanly labeled, well clear of lines & blobs
    ax0.text(0.32, 0.80, "$c_2{>}c_1{>}c_3$", fontsize=8.8, color=SOFT, ha="center")
    ax0.text(-0.54, 0.66, "$c_2{>}c_3{>}c_1$", fontsize=8.8, color=SOFT, ha="center")
    ax0.text(0.54, -0.52, "$c_1{>}c_3{>}c_2$", fontsize=8.8, color=SOFT, ha="center")
    ax0.text(0.96, 0.48, "$c_1{>}c_2{>}c_3$", fontsize=8.0, color=SOFT, ha="right")
    ax0.text(-0.74, -0.14, "$c_3{>}c_2{>}c_1$", fontsize=8.0, color=SOFT, ha="center")
    ax0.text(-0.26, -0.84, "$c_3{>}c_1{>}c_2$", fontsize=8.0, color=SOFT, ha="center")
    ax0.set_xlim(-lim, lim)
    ax0.set_ylim(-lim, lim)
    ax0.set_xticks([-0.5, 0, 0.5])
    ax0.set_yticks([-0.5, 0, 0.5])
    ax0.set_xlabel("Contrast diff. $c_1 - c_3$")
    ax0.set_ylabel("Contrast diff. $c_2 - c_3$")
    ax0.set_title("(a) Contrast chambers (M=3, H=2)", fontsize=10.2, fontweight="bold", loc="left", pad=7)

    # Panel (b): Exact analytic-breakpoint staircase for Theorem 3 (M=57)
    xs, lbs, ubs = exact_staircase_series(57, eps_max_pp=21.0)
    ax1.fill_between(xs, lbs, ubs, color=TEAL, alpha=0.18, label="Thm 3 band ($M{=}57$)")
    ax1.plot(xs, ubs, color=TEAL, lw=2.1, label="Upper bound")
    ax1.plot(xs, lbs, color=ORANGE, lw=2.1, ls="--", label="Balanced-hist. LB")
    ax1.plot([1.0], [248], "o", color=ORANGE, ms=4.5, zorder=6)
    ax1.annotate(
        "1 pp: 248–255 bits\n(≤ 7 bits saved)",
        xy=(1.0, 248),
        xytext=(5.8, 224),
        fontsize=8.8,
        fontweight="bold",
        color=ORANGE,
        arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.3),
    )
    ax1.set_xlim(0.0, 21.0)
    ax1.set_ylim(75, 272)
    ax1.set_xlabel("Tolerated regret $\\varepsilon$ (pp)")
    ax1.set_ylabel("Required report length (bits)")
    ax1.set_title("(b) Exact bits are sharp (Thm 3)", fontsize=10.2, fontweight="bold", loc="left", pad=7)
    ax1.legend(frameon=False, fontsize=8.6, loc="lower left")
    ax1.grid(linestyle=":", alpha=0.4)

    # Panel (c): Zero-Parameter Contrast-SNR Reproducibility Law across 9 real public benchmarks
    import json as _json
    v16_json = Path(__file__).resolve().parent.parent / "docs" / "eval_results" / "icml2027_v16_reproducible_bits_law_dec2026.json"
    d_law = _json.loads(v16_json.read_text())
    snrs = np.array([p["snr_half_debiased"] for p in d_law["panels"]], dtype=float)
    tau_c = np.array([p["tau_contrast_obs"] for p in d_law["panels"]], dtype=float)
    tau_o = np.array([p["tau_overall_obs"] for p in d_law["panels"]], dtype=float)
    names = [p["panel"] for p in d_law["panels"]]

    s_grid = np.geomspace(0.45, 28.0, 200)
    tau_th = (2.0 / np.pi) * np.arcsin((s_grid**2) / (s_grid**2 + 1.0))

    ax2.plot(s_grid, tau_th, color=TEAL, lw=2.2, label=r"Gaussian approx. ($R^2{=}0.88$)", zorder=3)
    ax2.scatter(snrs, tau_o, marker="^", s=34, facecolors="none", edgecolors="#7c8b99", lw=1.2, label=r"Overall $\tau$ (0.80–0.99)", zorder=4)
    ax2.scatter(snrs, tau_c, marker="o", s=44, color=ORANGE, edgecolors="white", lw=0.7, label=r"Contrast $\tau$ (9 bench.)", zorder=5)

    for s, tc, nm in zip(snrs, tau_c, names):
        if nm.startswith("SWE-bench"):
            ax2.annotate("SWE-bench\n(τ=0.17 vs 0.90)", xy=(s, tc), xytext=(0.52, 0.36), fontsize=7.6, fontweight="bold", color=ORANGE, arrowprops=dict(arrowstyle="->", color=ORANGE, lw=1.0))
        elif nm.startswith("RouterBench"):
            ax2.annotate("RouterBench", xy=(s, tc), xytext=(5.5, 0.80), fontsize=7.6, fontweight="bold", color=INK, arrowprops=dict(arrowstyle="->", color=SOFT, lw=0.9))
    ax2.set_xscale("log")
    ax2.set_xlim(0.45, 28.0)
    ax2.set_ylim(0.0, 1.08)
    ax2.set_xlabel("De-biased Contrast SNR (log)")
    ax2.set_ylabel(r"Split-half Kendall $\tau$")
    ax2.set_title("(c) Contrast-SNR fit (9 panels)", fontsize=10.2, fontweight="bold", loc="left", pad=7)
    ax2.legend(frameon=True, facecolor="white", edgecolor="#d8e0e8", fontsize=7.8, loc="lower right")
    ax2.grid(linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v14_cones_bits_audit.{ext}", dpi=220)
    plt.close(fig)
    print("Wrote v16 fig1_v14_cones_bits_audit.pdf/png")


if __name__ == "__main__":
    main()
