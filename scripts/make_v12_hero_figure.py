#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v12:
  (a) Incumbent 14: Same single specialist, opposite schedules (zero-centered sensitivity interval + 9-count repair)
  (b) Expanded CIFAR-10 (80 incumbents): 39/80 (+/-10%), 56/80 (+/-25%), 73/80 (+/-50%) unstable -> 0/80 after 9 integers
  (c) Certified minimax regret lower bounds across all 80 incumbents (mean 0.117 pp, 46/80 > 0.10 pp, max 0.312 pp)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v12_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

EVALS_ROOT = Path(__file__).resolve().parents[1]
VERIFIED_JSONL = EVALS_ROOT / "docs" / "eval_results" / "icml2027_v12_cifar10_expanded_audit_verified.jsonl"
PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    lines = VERIFIED_JSONL.read_text().strip().splitlines()
    recs = [json.loads(ln) for ln in lines if '"incumbent"' in ln]
    assert len(recs) == 80, f"Expected 80 incumbent records, got {len(recs)}"
    lbs = np.array([float(r["lb_pp"]) for r in recs], dtype=float)
    unst = np.array([r["unstable"] for r in recs], dtype=int)  # (80, 3) for [0.10, 0.25, 0.50]
    counts = unst.sum(axis=0)  # [39, 56, 73]
    after9 = sum(int(r["after_nine_unstable"]) for r in recs)
    assert after9 == 0

    INK, SOFT, TEAL, ORANGE, SLATE = "#172935", "#4a616e", "#10677a", "#c4410e", "#8fa3b0"
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.1,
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

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(11.8, 3.05))
    fig.subplots_adjust(left=0.06, right=0.985, top=0.81, bottom=0.22, wspace=0.33)

    # Panel (a): Incumbent 14 zero-centered sensitivity interval (before vs after 9-count repair)
    y_pos = [1.0, 0.0]
    # Before repair: [-0.6248, +0.6260], center +0.00063
    ax0.plot([-0.6248, 0.6260], [1.0, 1.0], color=ORANGE, linewidth=3.2, solid_capstyle="round", zorder=3)
    ax0.scatter([-0.6248, 0.6260], [1.0, 1.0], color=ORANGE, s=34, zorder=4)
    ax0.scatter([0.00063], [1.0], color=INK, s=30, marker="D", zorder=5)
    ax0.text(-0.6248, 1.16, "−0.625", ha="center", va="bottom", fontsize=7.2, fontweight="bold", color=ORANGE)
    ax0.text(0.6260, 1.16, "+0.626", ha="center", va="bottom", fontsize=7.2, fontweight="bold", color=ORANGE)
    ax0.text(0.0, 0.72, "Regret LB ≥ 0.312 pp", ha="center", va="top", fontsize=7.0, color=ORANGE, fontweight="bold")

    # After 9-count repair: exact point +0.00063
    ax0.scatter([0.00063], [0.0], color=TEAL, s=46, marker="o", zorder=5)
    ax0.text(0.0, 0.16, "+0.0006 (exact; 0 regret)", ha="center", va="bottom", fontsize=7.1, fontweight="bold", color=TEAL)

    ax0.axvline(0.0, color=INK, linestyle="--", linewidth=0.9, alpha=0.8)
    ax0.set_yticks(y_pos, ["Overlap\nreport", "+9 counts\nrepair"])
    ax0.set_xlim(-0.82, 0.82)
    ax0.set_ylim(-0.45, 1.55)
    ax0.set_xlabel("Schedule A − Schedule B (pp, sensitivity)")
    ax0.set_title("(a) Incumbent 14: same partner, opposite calls", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    ax0.grid(axis="x", linestyle=":", alpha=0.4)

    # Panel (b): Unstable incumbents across delta in {10%, 25%, 50%} (overlap report vs +9 counts)
    deltas = ["±10%", "±25%", "±50%"]
    x = np.arange(len(deltas))
    w = 0.36
    b_pre = ax1.bar(x - w / 2, counts, width=w, color=ORANGE, label="Overlap report")
    b_post = ax1.bar(x + w / 2, [0, 0, 0], width=w, color=TEAL, label="+9 counts repair")
    for bar in b_pre:
        h = int(bar.get_height())
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.8, f"{h}/80", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color=ORANGE)
    for bar in b_post:
        ax1.text(bar.get_x() + bar.get_width() / 2, 1.8, "0/80", ha="center", va="bottom", fontsize=7.5, fontweight="bold", color=TEAL)
    ax1.set_xticks(x, deltas)
    ax1.set_ylim(0, 88)
    ax1.set_ylabel("Incumbents with no common optimum")
    ax1.set_xlabel("Allowed row-weight perturbation δ")
    ax1.set_title("(b) Expanded CIFAR-10: 73/80 → 0/80", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    ax1.legend(frameon=False, fontsize=7.2, loc="upper left")
    ax1.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (c): Sorted certified minimax regret lower bounds across all 80 incumbents at delta=0.50
    lbs_sorted = np.sort(lbs)
    ranks = np.arange(1, 81)
    ax2.fill_between(ranks, 0.0, lbs_sorted, color=TEAL, alpha=0.22)
    ax2.plot(ranks, lbs_sorted, color=TEAL, linewidth=1.8, label=f"Mean LB = {lbs.mean():.3f} pp")
    ax2.axhline(0.10, color=SLATE, linestyle=":", linewidth=1.0)
    ax2.text(3, 0.108, f"{int((lbs > 0.10).sum())}/80 > 0.10 pp", fontsize=7.0, color=SOFT)
    ax2.scatter([80], [lbs_sorted[-1]], color=ORANGE, s=28, zorder=5)
    ax2.text(78, lbs_sorted[-1] + 0.014, f"Inc. 14: {lbs_sorted[-1]:.3f}", ha="right", va="bottom", fontsize=7.1, fontweight="bold", color=ORANGE)
    ax2.set_xlim(1, 82)
    ax2.set_ylim(0.0, 0.365)
    ax2.set_xlabel("Incumbent rank (80 CIFAR-10 models)")
    ax2.set_ylabel("Certified regret LB at δ=0.50 (pp)")
    ax2.set_title("(c) Certified regret lower bounds (all 80)", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    ax2.legend(frameon=False, fontsize=7.2, loc="upper left")
    ax2.grid(linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v12_incumbent14_and_repair.{ext}", dpi=220)
    plt.close(fig)
    print(f"Wrote fig1_v12_incumbent14_and_repair.pdf/png (counts={counts.tolist()}, mean_lb={lbs.mean():.6f}, max_lb={lbs.max():.6f})")


if __name__ == "__main__":
    main()
