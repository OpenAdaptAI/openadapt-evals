#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v13.2:
  (a) LiveCodeBench (GPT-4o mini -> O4-Mini High, 194 calls, 388 held-out problems):
      +5.22 pp [+2.00, +8.43] from 1 signed count (exploratory)
  (b) LiveBench 57-Model 32-Byte Codec Validation (1,596 stronger-specialist pairs,
      50% exact quota, quota-preserving stratified 2,000-draw question 95% CIs):
      Disjoint IF vs Language (ZERO LCB overlap) AND Coding vs Language across
      Uniform, Incumbent-risk, and Model mean-score ordering
  (c) CIFAR-10 Expanded Allocation Audit (73/80 -> 0/80 after 9 counts, 400/400 pure-report decoding)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v13_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

EVALS_ROOT = Path(__file__).resolve().parents[1]
VERIFIED_JSONL = EVALS_ROOT / "docs" / "eval_results" / "icml2027_v12_cifar10_expanded_audit_verified.jsonl"
LIVEBENCH_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_v13_livebench_confirmation_dec2026.json"
PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    lb_all = json.loads(LIVEBENCH_JSON.read_text())
    lb_disj = lb_all["disjoint_if_vs_language"]["primary_stronger_specialist_panel"]
    lb_cod = lb_all["coding_vs_language_with_lcb_overlap"]["primary_stronger_specialist_panel"]

    lines = VERIFIED_JSONL.read_text().strip().splitlines()
    recs = [json.loads(ln) for ln in lines if '"incumbent"' in ln]
    counts = np.array([r["unstable"] for r in recs], dtype=int).sum(axis=0)  # [39, 56, 73]

    INK, SOFT, TEAL, TEAL_LIGHT, ORANGE, SLATE = "#172935", "#4a616e", "#10677a", "#4fa3b5", "#c4410e", "#8fa3b0"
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

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(12.0, 3.18))
    fig.subplots_adjust(left=0.055, right=0.985, top=0.81, bottom=0.22, wspace=0.31)

    # Panel (a): LiveCodeBench Pass@1 at exact 194 calls (388 chronological held-out problems)
    lbls = ["Platform ×\ndifficulty", "Published /\noverlap", "Hindsight\n3-diff", "Compact\n(+1 count)"]
    vals = [57.86, 58.23, 61.28, 63.45]
    cols = [SLATE, ORANGE, "#607d8b", TEAL]
    x0 = np.arange(len(lbls))
    bars = ax0.bar(x0, vals, width=0.56, color=cols)
    ax0.set_ylim(54.0, 66.8)
    ax0.set_xticks(x0, lbls, fontsize=7.2)
    ax0.set_ylabel("Held-out Pass@1 at 194 calls (%)")
    ax0.set_title("(a) LiveCodeBench: +5.22 pp (exploratory)", fontsize=8.1, fontweight="bold", loc="left", pad=6)
    for b, v in zip(bars, vals):
        ax0.text(b.get_x() + b.get_width() / 2, v + 0.25, f"{v:.2f}%", ha="center", va="bottom", fontsize=7.1, fontweight="bold")
    ax0.annotate(
        "+5.22 pp\n[+2.00, +8.43]",
        xy=(3, 63.45),
        xytext=(1.35, 64.5),
        fontsize=7.0,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.0),
    )
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b): LiveBench 57-model 32-byte codec (Disjoint IF vs Lang & Coding vs Lang)
    keys = ["vs_uniform", "vs_incumbent_risk", "vs_model_mean_order"]
    blbls = ["vs. Uniform\n50%", "vs. Inc.\nrisk", "vs. Model\nmean order"]
    x1 = np.arange(len(keys))
    w1 = 0.36
    m_d = [lb_disj[k]["mean_pp"] for k in keys]
    lo_d = [lb_disj[k]["mean_pp"] - lb_disj[k]["ci95_stratified_question_bootstrap_pp"][0] for k in keys]
    hi_d = [lb_disj[k]["ci95_stratified_question_bootstrap_pp"][1] - lb_disj[k]["mean_pp"] for k in keys]
    m_c = [lb_cod[k]["mean_pp"] for k in keys]
    lo_c = [lb_cod[k]["mean_pp"] - lb_cod[k]["ci95_stratified_question_bootstrap_pp"][0] for k in keys]
    hi_c = [lb_cod[k]["ci95_stratified_question_bootstrap_pp"][1] - lb_cod[k]["mean_pp"] for k in keys]

    ax1.axhline(0.0, color=INK, linewidth=0.8)
    ax1.bar(x1 - w1 / 2, m_d, width=w1, color=TEAL, label="Disjoint IF vs. Lang")
    ax1.errorbar(x1 - w1 / 2, m_d, yerr=[lo_d, hi_d], fmt="none", ecolor=INK, elinewidth=1.1, capsize=2.8)
    ax1.bar(x1 + w1 / 2, m_c, width=w1, color=TEAL_LIGHT, label="Coding vs. Lang")
    ax1.errorbar(x1 + w1 / 2, m_c, yerr=[lo_c, hi_c], fmt="none", ecolor=INK, elinewidth=1.1, capsize=2.8)
    for idx in range(len(keys)):
        ax1.text(idx - w1 / 2, m_d[idx] + hi_d[idx] + 0.08, f"+{m_d[idx]:.2f}", ha="center", va="bottom", fontsize=6.8, fontweight="bold", color=TEAL)
        ax1.text(idx + w1 / 2, m_c[idx] + hi_c[idx] + 0.08, f"+{m_c[idx]:.2f}", ha="center", va="bottom", fontsize=6.8, fontweight="bold", color="#2d6e7e")
    ax1.set_ylim(-0.15, 2.95)
    ax1.set_xticks(x1, blbls, fontsize=7.1)
    ax1.set_ylabel("32-byte codec gain (pp, 95% strat. CI)")
    ax1.set_title("(b) LiveBench (57 models, 1,596 pairs)", fontsize=8.1, fontweight="bold", loc="left", pad=6)
    ax1.legend(frameon=False, fontsize=6.9, loc="upper right")
    ax1.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (c): Expanded CIFAR-10 allocation failures 39/56/73 -> 0/80 after 9 counts
    deltas = ["±10%", "±25%", "±50%"]
    x2 = np.arange(len(deltas))
    w = 0.36
    b_pre = ax2.bar(x2 - w / 2, counts, width=w, color=ORANGE, label="Overlap report")
    b_post = ax2.bar(x2 + w / 2, [0, 0, 0], width=w, color=TEAL, label="+9 counts repair")
    for b in b_pre:
        h = int(b.get_height())
        ax2.text(b.get_x() + b.get_width() / 2, h + 1.8, f"{h}/80", ha="center", va="bottom", fontsize=7.3, fontweight="bold", color=ORANGE)
    for b in b_post:
        ax2.text(b.get_x() + b.get_width() / 2, 1.8, "0/80", ha="center", va="bottom", fontsize=7.3, fontweight="bold", color=TEAL)
    ax2.set_xticks(x2, deltas)
    ax2.set_ylim(0, 88)
    ax2.set_ylabel("Incumbents with no common optimum")
    ax2.set_xlabel("Allowed row-weight perturbation δ")
    ax2.set_title("(c) CIFAR-10: 73/80 → 0/80 (+9 counts)", fontsize=8.1, fontweight="bold", loc="left", pad=6)
    ax2.legend(frameon=False, fontsize=7.0, loc="upper left")
    ax2.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v13_lcb_and_mmlu_prox.{ext}", dpi=220)
    plt.close(fig)
    print("Wrote v13.2 fig1_v13_lcb_and_mmlu_prox.pdf/png")


if __name__ == "__main__":
    main()
