#!/usr/bin/env python3
"""Auto-generate v8 12-task xRouteBench matched-cost table and figure directly from archived JSON.

Reads:
  docs/eval_results/icml2027_second_opinion_v8_xroutebench_summary_dec2026.json

Writes:
  - /Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/tab5_v8_xroute_auto.tex
  - /Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026/figures/fig4_v8_xroute_matched_cost.{pdf,png}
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
SUMM_PATH = (
    EVALS_ROOT
    / "docs"
    / "eval_results"
    / "icml2027_second_opinion_v8_xroutebench_summary_dec2026.json"
)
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


def _fmt_ci(vec: list[float]) -> str:
    return f"[{vec[1]:+.2f}, {vec[2]:+.2f}]"


def main() -> None:
    d = json.loads(SUMM_PATH.read_text())

    # Build Table 5: Primary ($0.020/1k) and Prespecified Sensitivity ($0.010/1k)
    # Using exact common-bill matched arms + joint hindsight bound + task-plus-risk control
    rows_spec = [
        ("Incumbent alone (\\$0 add.)", "incumbent"),
        ("Standalone top-1", "common_top1"),
        ("Blind mixture", "common_blind"),
        ("Task-only mixture", "common_task"),
        ("Best single (all cells)", "common_single"),
        ("\\textbf{Aligned Leaderboard 2.0}", "common_aligned"),
        ("Strongest hindsight bound (3 arms)", "bound_joint"),
        ("Task means + cell risk (control)", "common_task_risk"),
    ]

    lines = []
    for lbl, key in rows_spec:
        b20 = d["20"][key]
        b10 = d["10"][key]
        acc20 = (
            b20["accuracy_pct"][0]
            if "accuracy_pct" in b20
            else d["20"]["common_aligned"]["accuracy_pct"][0] - b20["delta_pp"][0]
        )
        acc10 = (
            b10["accuracy_pct"][0]
            if "accuracy_pct" in b10
            else d["10"]["common_aligned"]["accuracy_pct"][0] - b10["delta_pp"][0]
        )
        if key == "common_aligned":
            d20_s = "\\textbf{Ref.}"
            d10_s = "\\textbf{Ref.}"
        else:
            d20 = b20["delta_pp"]
            d10 = b10["delta_pp"]
            d20_s = f"{d20[0]:+.2f} {_fmt_ci(d20)}"
            d10_s = f"{d10[0]:+.2f} {_fmt_ci(d10)}"
        if key == "bound_joint":
            lines.append("\\midrule")
        lines.append(
            f"{lbl} & {acc20:.2f}\\% & {d20_s} & {acc10:.2f}\\% & {d10_s} \\\\"
        )
    (PAPER_DIR / "tab5_v8_xroute_auto.tex").write_text("\n".join(lines) + "\n")

    # Build Figure 4: 2-panel matched-cost comparison ($0.020/1k primary & $0.010/1k sensitivity)
    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.15))
    fig.subplots_adjust(left=0.22, right=0.98, top=0.82, bottom=0.19, wspace=0.35)

    plot_arms = [
        ("Standalone top-1", "common_top1", SLATE),
        ("Blind mixture", "common_blind", SLATE),
        ("Task-only mixture", "common_task", "#5b7c8d"),
        ("Best single (all cells)", "common_single", "#5b7c8d"),
        ("Strongest hindsight bound", "bound_joint", GOLD),
        ("Task means + cell risk", "common_task_risk", ORANGE),
    ]
    y_pos = np.arange(len(plot_arms))[::-1]

    for ax, b_key, title in [
        (ax0, "20", "(a) Primary (0.020 USD/1k; common 0.0921 USD)"),
        (ax1, "10", "(b) Sensitivity (0.010 USD/1k; common 0.0408 USD)"),
    ]:
        pts = [d[b_key][k]["delta_pp"][0] for _, k, _ in plot_arms]
        lo = [d[b_key][k]["delta_pp"][0] - d[b_key][k]["delta_pp"][1] for _, k, _ in plot_arms]
        hi = [d[b_key][k]["delta_pp"][2] - d[b_key][k]["delta_pp"][0] for _, k, _ in plot_arms]
        cols = [c for _, _, c in plot_arms]

        ax.axvline(0.0, color=INK, linewidth=0.9, linestyle="--")
        ax.barh(y_pos, pts, height=0.56, color=cols, alpha=0.9)
        ax.errorbar(pts, y_pos, xerr=[lo, hi], fmt="none", ecolor=INK, elinewidth=1.1, capsize=2.8)
        ax.set_yticks(y_pos, [lbl for lbl, _, _ in plot_arms] if ax is ax0 else [""] * len(plot_arms), fontsize=7.9)
        ax.set_xlim(-1.8, 10.6)
        ax.set_xlabel("Aligned Leaderboard 2.0 − Control (pp, 3,000 refits)", fontsize=7.9)
        ax.set_title(title, fontsize=8.6, fontweight="bold", loc="left", pad=6)
        for y, p, h_err in zip(y_pos, pts, hi):
            off = p + h_err + 0.18 if p >= 0 else p + h_err + 0.18
            ax.text(off, y, f"{p:+.2f}", va="center", fontsize=7.6, fontweight="bold", color=INK)
        ax.grid(axis="x", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig4_v8_xroute_matched_cost.{ext}", dpi=220)
    plt.close(fig)
    print("Generated tab5_v8_xroute_auto.tex and fig4_v8_xroute_matched_cost.{pdf,png} cleanly.")


if __name__ == "__main__":
    main()
