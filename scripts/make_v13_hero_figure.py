#!/usr/bin/env python3
"""Generate Figure 1 for ICML 2027 v13:
  (a) LiveCodeBench (GPT-4o mini -> O4-Mini High, 194 calls, 388 held-out problems):
      +5.22 pp [+2.00, +8.43] from 1 additional published count, plus 23.08 pp August Hard identification gap
  (b) MMLU-ProX Prespecified 25-Model Confirmation (84-bit permutation, 7 train -> 7 held-out subjects):
      300 stronger-specialist pairs: +2.88 pp vs incumbent-risk (135 wins, 158 ties, 7 losses; max +18.48 pp)
      and +2.65 pp vs uniform (277/300 wins)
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
MMLU_CACHE = EVALS_ROOT.parents[1] / "scratch" / "v13_mmlu_prox"
PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def _mmlu_stronger_diffs() -> tuple[np.ndarray, np.ndarray]:
    tr_s = ["biology", "business", "chemistry", "computer_science", "economics", "engineering", "health"]
    te_s = ["history", "law", "math", "other", "philosophy", "physics", "psychology"]
    models = sorted(p.name for p in (MMLU_CACHE / "mmlu_prox_en").iterdir() if p.is_dir())
    M = len(models)
    tr_en, tr_sw, te_en, te_sw = np.zeros(M), np.zeros(M), np.zeros(M), np.zeros(M)
    for mi, m in enumerate(models):
        for lang, tra, tea in [("en", tr_en, te_en), ("sw", tr_sw, te_sw)]:
            p = list((MMLU_CACHE / f"mmlu_prox_{lang}" / m).glob("results_*.json"))[0]
            d = json.loads(p.read_text())
            for subjs, arr in [(tr_s, tra), (te_s, tea)]:
                num = sum(
                    d["results"][f"mmlu_prox_{lang}_{s}"]["exact_match,custom-extract"]
                    * d["n-samples"][f"mmlu_prox_{lang}_{s}"]["effective"]
                    for s in subjs
                )
                den = sum(d["n-samples"][f"mmlu_prox_{lang}_{s}"]["effective"] for s in subjs)
                arr[mi] = num / den
    c_tr = tr_en - tr_sw
    d_unif, d_risk = [], []
    for i in range(M):
        for j in range(M):
            if i == j or 0.5 * (tr_en[j] + tr_sw[j]) <= 0.5 * (tr_en[i] + tr_sw[i]):
                continue
            bit_en = c_tr[j] > c_tr[i]
            risk_en = tr_en[i] < tr_sw[i]
            acc_unif = 0.25 * (te_en[i] + te_en[j] + te_sw[i] + te_sw[j])
            acc_bit = 0.5 * (te_en[j] + te_sw[i]) if bit_en else 0.5 * (te_en[i] + te_sw[j])
            acc_risk = 0.5 * (te_en[j] + te_sw[i]) if risk_en else 0.5 * (te_en[i] + te_sw[j])
            d_unif.append((acc_bit - acc_unif) * 100.0)
            d_risk.append((acc_bit - acc_risk) * 100.0)
    return np.array(d_unif), np.array(d_risk)


def main() -> None:
    d_unif, d_risk = _mmlu_stronger_diffs()
    lines = VERIFIED_JSONL.read_text().strip().splitlines()
    recs = [json.loads(ln) for ln in lines if '"incumbent"' in ln]
    counts = np.array([r["unstable"] for r in recs], dtype=int).sum(axis=0)  # [39, 56, 73]

    INK, SOFT, TEAL, ORANGE, SLATE = "#172935", "#4a616e", "#10677a", "#c4410e", "#8fa3b0"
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

    fig, (ax0, ax1, ax2) = plt.subplots(1, 3, figsize=(11.9, 3.1))
    fig.subplots_adjust(left=0.055, right=0.985, top=0.81, bottom=0.22, wspace=0.31)

    # Panel (a): LiveCodeBench Pass@1 at exact 194 calls (388 chronological held-out problems)
    lbls = ["Platform ×\ndifficulty", "Published /\noverlap", "Hindsight\n3-diff", "Compact\n(+1 count)"]
    vals = [57.86, 58.23, 61.28, 63.45]
    cols = [SLATE, ORANGE, "#607d8b", TEAL]
    x0 = np.arange(len(lbls))
    bars = ax0.bar(x0, vals, width=0.56, color=cols)
    ax0.set_ylim(54.0, 66.8)
    ax0.set_xticks(x0, lbls, fontsize=7.3)
    ax0.set_ylabel("Held-out Pass@1 at 194 calls (%)")
    ax0.set_title("(a) LiveCodeBench: +5.22 pp (+1 count)", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    for b, v in zip(bars, vals):
        ax0.text(b.get_x() + b.get_width() / 2, v + 0.25, f"{v:.2f}%", ha="center", va="bottom", fontsize=7.2, fontweight="bold")
    ax0.annotate(
        "+5.22 pp\n[+2.00, +8.43]",
        xy=(3, 63.45),
        xytext=(1.35, 64.5),
        fontsize=7.2,
        fontweight="bold",
        color=TEAL,
        arrowprops=dict(arrowstyle="->", color=TEAL, lw=1.0),
    )
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b): MMLU-ProX 300 stronger-specialist pairs (84-bit permutation, 7 train -> 7 held-out subjects)
    ranks = np.arange(1, len(d_risk) + 1)
    ax1.axhline(0.0, color=INK, linewidth=0.8)
    ax1.plot(ranks, np.sort(d_risk), color=TEAL, linewidth=1.8, label=f"vs. Inc. risk (+{d_risk.mean():.2f} pp)")
    ax1.fill_between(ranks, 0.0, np.sort(d_risk), color=TEAL, alpha=0.18)
    ax1.plot(ranks, np.sort(d_unif), color=ORANGE, linewidth=1.5, linestyle="--", label=f"vs. Uniform (+{d_unif.mean():.2f} pp)")
    ax1.set_xlim(1, 305)
    ax1.set_ylim(-4.5, 20.5)
    ax1.set_xlabel("Stronger-specialist pair rank (300 pairs)")
    ax1.set_ylabel("Held-out 50%-quota gain (pp)")
    ax1.set_title("(b) MMLU-ProX: 84-bit permutation", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    ax1.text(12, 11.8, "135 wins, 158 ties,\n7 losses vs. risk", fontsize=7.0, color=TEAL, fontweight="bold")
    ax1.legend(frameon=False, fontsize=7.1, loc="upper left")
    ax1.grid(linestyle=":", alpha=0.4)

    # Panel (c): Expanded CIFAR-10 allocation failures 39/56/73 -> 0/80 after 9 counts
    deltas = ["±10%", "±25%", "±50%"]
    x2 = np.arange(len(deltas))
    w = 0.36
    b_pre = ax2.bar(x2 - w / 2, counts, width=w, color=ORANGE, label="Overlap report")
    b_post = ax2.bar(x2 + w / 2, [0, 0, 0], width=w, color=TEAL, label="+9 counts repair")
    for b in b_pre:
        h = int(b.get_height())
        ax2.text(b.get_x() + b.get_width() / 2, h + 1.8, f"{h}/80", ha="center", va="bottom", fontsize=7.4, fontweight="bold", color=ORANGE)
    for b in b_post:
        ax2.text(b.get_x() + b.get_width() / 2, 1.8, "0/80", ha="center", va="bottom", fontsize=7.4, fontweight="bold", color=TEAL)
    ax2.set_xticks(x2, deltas)
    ax2.set_ylim(0, 88)
    ax2.set_ylabel("Incumbents with no common optimum")
    ax2.set_xlabel("Allowed row-weight perturbation δ")
    ax2.set_title("(c) CIFAR-10: 73/80 → 0/80 (+9 counts)", fontsize=8.3, fontweight="bold", loc="left", pad=6)
    ax2.legend(frameon=False, fontsize=7.1, loc="upper left")
    ax2.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig1_v13_lcb_and_mmlu_prox.{ext}", dpi=220)
    plt.close(fig)
    print(f"Wrote fig1_v13_lcb_and_mmlu_prox.pdf/png (mmlu_unif={d_unif.mean():+.2f}, mmlu_risk={d_risk.mean():+.2f})")


if __name__ == "__main__":
    main()
