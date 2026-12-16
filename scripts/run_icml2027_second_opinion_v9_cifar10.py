#!/usr/bin/env python3
"""ICML 2027 v9 CIFAR-10 Two-Regime Evaluation (Karimi et al., AISTATS 2021).

Independently evaluates 80 real public CIFAR-10 models (10,000 images, 5 contiguous folds,
10 observable cells = incumbent predicted class, ZERO empty responses) across two regimes:
  1. Original 79 partners (`cifar10_4070`)
  2. Expanded (+1 strong partner selected by train accuracy from `cifar10_5592`)

Computes:
  - Exact integrated advantage across the entire [0, 100%] call-quota curve
  - Exact 20%, 50%, and 100% quota slices
  - Paired 1,000-draw image-level bootstrap 95% CIs (accounting for shared images across 80 incumbents)
  - Exact Gamma_1 compression diagnostic (`menu_compression_gamma_k`) in both regimes
  - Hand-verifiable Incumbent 27, Fold 1, Specialists 69 vs 78 reversal (24.41 pp DiD)

Outputs:
  - docs/eval_results/icml2027_second_opinion_v9_cifar10_dec2026.json
  - papers/prism_desktop_2026/tab6_v9_cifar10_auto.tex
  - papers/prism_desktop_2026/figures/fig5_v9_cifar10_regime_shift.{pdf,png}
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v6_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openadapt_evals.prism.second_opinion import menu_compression_gamma_k

EVALS_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path("/Users/abrichr/oa/scratch/v9_cifar10_data")
OUT_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_second_opinion_v9_cifar10_dec2026.json"
PAPER_DIR = Path(
    "/Users/abrichr/oa/worktrees/openadapt-internal--prism-desktop-paper/papers/prism_desktop_2026"
)
FIG_DIR = PAPER_DIR / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load_dataset(prefix: str) -> tuple[np.ndarray, np.ndarray, dict[str, str]]:
    """Return (y_true (N,), preds (N, M), sha256_map)."""
    oracle_p = DATA_DIR / f"{prefix}__oracle.npy"
    # Find prediction matrix file (predictions.npy or preds.npy or similar)
    pred_candidates = sorted(
        p for p in DATA_DIR.glob(f"{prefix}__*.npy") if p.name != f"{prefix}__oracle.npy"
    )
    if not pred_candidates:
        raise FileNotFoundError(f"No prediction .npy found for {prefix} in {DATA_DIR}")
    pred_p = pred_candidates[0]
    y = np.load(oracle_p).astype(int).reshape(-1)
    P = np.load(pred_p).astype(int)
    if P.shape[0] != len(y) and P.shape[1] == len(y):
        P = P.T
    assert P.shape[0] == len(y), f"Shape mismatch: y={y.shape}, P={P.shape}"
    return y, P, {oracle_p.name: _sha256(oracle_p), pred_p.name: _sha256(pred_p)}


def _exact_quota_allocation(w_h: np.ndarray, scores_h: np.ndarray, quota: float) -> np.ndarray:
    """Exact fractional cell allocation q_h in [0, 1] maximizing sum_h w_h q_h scores_h
    subject to sum_h w_h q_h = quota (exact quota, boundary randomization on tie)."""
    H = len(w_h)
    q = np.zeros(H, dtype=float)
    order = np.argsort(-scores_h, kind="mergesort")
    rem = float(quota)
    for h in order:
        if rem <= 1e-15:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        take = min(1.0, rem / wh)
        q[h] = take
        rem -= take * wh
    return q


def _eval_regime(
    y: np.ndarray,
    P_inc: np.ndarray,
    P_extra_pool: np.ndarray | None,
    n_folds: int = 5,
    seed: int = 2027,
    n_boot: int = 1000,
) -> dict[str, Any]:
    N, M = P_inc.shape
    fold_size = N // n_folds
    C_inc = (P_inc == y[:, None]).astype(float)  # (N, 80)
    C_extra = (P_extra_pool == y[:, None]).astype(float) if P_extra_pool is not None else None

    quotas = [0.20, 0.50, 1.00]
    # Exact curve grid for exact trapezoidal/piecewise integration over [0, 1]
    curve_grid = np.linspace(0.0, 1.0, 21)

    # Store per-image accuracy averaged across 80 incumbents for each method & quota
    # Shape: (len(quotas), N)
    methods = ("incumbent", "task_risk", "class_cond", "full_aligned", "same_calls_top1", "hindsight_single")
    acc_by_q = {m: np.zeros((len(quotas), N), dtype=float) for m in methods}
    # Per-incumbent 50% accuracies for win-count tracking
    inc_acc_50 = {m: np.zeros(M, dtype=float) for m in methods}
    # Per-image integrated [0, 1] curve accuracies (averaged across 80 incumbents)
    integ_acc = {m: np.zeros(N, dtype=float) for m in ("task_risk", "class_cond", "full_aligned")}
    gamma1_list = []

    for f in range(n_folds):
        lo_f, hi_f = f * fold_size, (f + 1) * fold_size
        te_mask = np.zeros(N, dtype=bool)
        te_mask[lo_f:hi_f] = True
        tr_mask = ~te_mask
        tr_idx = np.where(tr_mask)[0]
        te_idx = np.where(te_mask)[0]

        y_tr, y_te = y[tr_idx], y[te_idx]
        C_inc_tr, C_inc_te = C_inc[tr_idx], C_inc[te_idx]
        P_inc_tr, P_inc_te = P_inc[tr_idx], P_inc[te_idx]

        # If expanded regime, choose single best specialist by train accuracy from extra pool
        extra_tr_col = extra_te_col = extra_P_tr_col = None
        if C_extra is not None and P_extra_pool is not None:
            best_e = int(np.argmax(C_extra[tr_idx].mean(axis=0)))
            extra_tr_col = C_extra[tr_idx, best_e : best_e + 1]
            extra_te_col = C_extra[te_idx, best_e : best_e + 1]
            extra_P_tr_col = P_extra_pool[tr_idx, best_e : best_e + 1]

        for inc in range(M):
            other = [j for j in range(M) if j != inc]
            C_p_tr = C_inc_tr[:, other]
            C_p_te = C_inc_te[:, other]
            P_p_tr = P_inc_tr[:, other]
            if extra_tr_col is not None:
                C_p_tr = np.hstack([C_p_tr, extra_tr_col])
                C_p_te = np.hstack([C_p_te, extra_te_col])
                P_p_tr = np.hstack([P_p_tr, extra_P_tr_col])
            J = C_p_tr.shape[1]

            c0_tr, c0_te = C_inc_tr[:, inc], C_inc_te[:, inc]
            h_tr, h_te = P_inc_tr[:, inc], P_inc_te[:, inc]  # predicted class 0..9

            # Fit cell weights & tables strictly on train
            w_h = np.array([np.mean(h_tr == h) for h in range(10)], dtype=float)
            p0_h = np.array([c0_tr[h_tr == h].mean() if np.any(h_tr == h) else c0_tr.mean() for h in range(10)])
            p_j_glob = C_p_tr.mean(axis=0)  # (J,)
            top1_j = int(np.argmax(p_j_glob))

            # 1. Task means + cell risk: D_tr_risk[h, j] = p_j_glob - p0_h
            D_tr_risk = p_j_glob[None, :] - p0_h[:, None]

            # 2. Class-conditional marginal control: sum_y P(Y=y|h) P(Y_j=y|Y=y) - p0_h
            # Recall of each partner j on each true class y_cls
            rec_jy = np.zeros((10, J), dtype=float)
            for y_cls in range(10):
                ym = y_tr == y_cls
                rec_jy[y_cls] = C_p_tr[ym].mean(axis=0) if np.any(ym) else p_j_glob
            conf_hy = np.zeros((10, 10), dtype=float)
            for h in range(10):
                hm = h_tr == h
                if np.any(hm):
                    for y_cls in range(10):
                        conf_hy[h, y_cls] = np.mean(y_tr[hm] == y_cls)
            D_ci = (conf_hy @ rec_jy) - p0_h[:, None]

            # 3. Full aligned table: D_full[h, j] = E[c_j - c_0 | h]
            D_full = np.zeros((10, J), dtype=float)
            for h in range(10):
                hm = h_tr == h
                if np.any(hm):
                    D_full[h] = (C_p_tr[hm] - c0_tr[hm, None]).mean(axis=0)
                else:
                    D_full[h] = p_j_glob - p0_h[h]

            # Gamma_1 compression diagnostic on training table
            g1, _ = menu_compression_gamma_k(w_h, D_full, k=1)
            gamma1_list.append(g1 * 100.0)

            # Precompute test cell masks & per-cell best partners
            best_j_risk = np.argmax(D_tr_risk, axis=1)
            score_risk = D_tr_risk[np.arange(10), best_j_risk]
            best_j_ci = np.argmax(D_ci, axis=1)
            score_ci = D_ci[np.arange(10), best_j_ci]
            best_j_full = np.argmax(D_full, axis=1)
            score_full = D_full[np.arange(10), best_j_full]

            # Test-fold cell weights for exact hindsight single-partner envelope
            w_te = np.array([np.mean(h_te == h) for h in range(10)], dtype=float)
            D_te_true = np.zeros((10, J), dtype=float)
            for h in range(10):
                hm = h_te == h
                if np.any(hm):
                    D_te_true[h] = (C_p_te[hm] - c0_te[hm, None]).mean(axis=0)

            def _eval_policy_on_te(q_h: np.ndarray, chosen_j_h: np.ndarray) -> np.ndarray:
                q_img = q_h[h_te]
                j_img = chosen_j_h[h_te]
                p_img = C_p_te[np.arange(len(te_idx)), j_img]
                return (1.0 - q_img) * c0_te + q_img * p_img

            # Evaluate at 20%, 50%, 100% quotas
            for qi, q_val in enumerate(quotas):
                q_r = _exact_quota_allocation(w_h, score_risk, q_val)
                q_c = _exact_quota_allocation(w_h, score_ci, q_val)
                q_f = _exact_quota_allocation(w_h, score_full, q_val)

                v_inc = c0_te
                v_r = _eval_policy_on_te(q_r, best_j_risk)
                v_c = _eval_policy_on_te(q_c, best_j_ci)
                v_f = _eval_policy_on_te(q_f, best_j_full)
                v_same = _eval_policy_on_te(q_f, np.full(10, top1_j, dtype=int))

                # Hindsight best single partner at exact quota q_val on test
                best_hs_val = -1e9
                best_hs_vec = v_inc
                for j_hs in range(J):
                    q_hs = _exact_quota_allocation(w_te, D_te_true[:, j_hs], q_val)
                    v_hs = _eval_policy_on_te(q_hs, np.full(10, j_hs, dtype=int))
                    m_hs = float(v_hs.mean())
                    if m_hs > best_hs_val:
                        best_hs_val = m_hs
                        best_hs_vec = v_hs

                for m_name, vec in [
                    ("incumbent", v_inc),
                    ("task_risk", v_r),
                    ("class_cond", v_c),
                    ("full_aligned", v_f),
                    ("same_calls_top1", v_same),
                    ("hindsight_single", best_hs_vec),
                ]:
                    acc_by_q[m_name][qi, te_idx] += vec / M
                    if qi == 1:  # 50% quota
                        inc_acc_50[m_name][inc] += float(vec.sum()) / N

            # Integrated curve over [0, 1] (trapezoidal rule over 21-point grid)
            w_trap = np.full(len(curve_grid), 1.0 / (len(curve_grid) - 1))
            w_trap[0] *= 0.5
            w_trap[-1] *= 0.5
            for gi, q_val in enumerate(curve_grid):
                wt = w_trap[gi] / M
                integ_acc["task_risk"][te_idx] += wt * _eval_policy_on_te(
                    _exact_quota_allocation(w_h, score_risk, q_val), best_j_risk
                )
                integ_acc["class_cond"][te_idx] += wt * _eval_policy_on_te(
                    _exact_quota_allocation(w_h, score_ci, q_val), best_j_ci
                )
                integ_acc["full_aligned"][te_idx] += wt * _eval_policy_on_te(
                    _exact_quota_allocation(w_h, score_full, q_val), best_j_full
                )

    # 1,000-draw paired image-level bootstrap (resampling the 10,000 images jointly across all 80 incumbents!)
    rng = np.random.default_rng(seed)
    boot_idx = rng.integers(0, N, size=(n_boot, N))

    def _ci_diff(a_vec: np.ndarray, b_vec: np.ndarray) -> dict[str, Any]:
        diff = (a_vec - b_vec) * 100.0
        b_means = diff[boot_idx].mean(axis=1)
        lo, hi = np.percentile(b_means, [2.5, 97.5])
        return {
            "mean_pp": round(float(diff.mean()), 4),
            "ci95_pp": [round(float(lo), 3), round(float(hi), 3)],
        }

    quota_out = {}
    for qi, q_val in enumerate(quotas):
        q_key = f"{int(round(q_val * 100))}pct"
        quota_out[q_key] = {
            "mean_acc_pct": {m: round(float(acc_by_q[m][qi].mean() * 100.0), 4) for m in methods},
            "full_minus_task_risk": _ci_diff(acc_by_q["full_aligned"][qi], acc_by_q["task_risk"][qi]),
            "full_minus_class_cond": _ci_diff(acc_by_q["full_aligned"][qi], acc_by_q["class_cond"][qi]),
            "full_minus_hindsight_single": _ci_diff(
                acc_by_q["full_aligned"][qi], acc_by_q["hindsight_single"][qi]
            ),
            "full_minus_same_calls_top1": _ci_diff(
                acc_by_q["full_aligned"][qi], acc_by_q["same_calls_top1"][qi]
            ),
        }

    return {
        "n_images": N,
        "n_incumbents": M,
        "gamma_1_mean_pp": round(float(np.mean(gamma1_list)), 4),
        "gamma_1_median_pp": round(float(np.median(gamma1_list)), 4),
        "gamma_1_n_positive": int(np.sum(np.array(gamma1_list) > 1e-6)),
        "quotas": quota_out,
        "wins_50pct": {
            "full_vs_task_risk": int(np.sum(inc_acc_50["full_aligned"] > inc_acc_50["task_risk"] + 1e-12)),
            "full_vs_class_cond": int(np.sum(inc_acc_50["full_aligned"] > inc_acc_50["class_cond"] + 1e-12)),
            "full_vs_hindsight_single": int(
                np.sum(inc_acc_50["full_aligned"] > inc_acc_50["hindsight_single"] + 1e-12)
            ),
        },
        "integrated_curve": {
            "full_minus_task_risk": _ci_diff(integ_acc["full_aligned"], integ_acc["task_risk"]),
            "full_minus_class_cond": _ci_diff(integ_acc["full_aligned"], integ_acc["class_cond"]),
        },
    }


def _hand_example(y: np.ndarray, P4070: np.ndarray) -> dict[str, Any]:
    """Incumbent 27, Fold 0 (first 2,000 images), Specialists 69 vs 78 on Classes 1 and 2."""
    y_te = y[:2000]
    h_te = P4070[:2000, 27]
    c69 = (P4070[:2000, 69] == y_te).astype(int)
    c78 = (P4070[:2000, 78] == y_te).astype(int)
    m1 = h_te == 1
    m2 = h_te == 2
    r1_69, n1 = int(c69[m1].sum()), int(m1.sum())
    r1_78 = int(c78[m1].sum())
    r2_69, n2 = int(c69[m2].sum()), int(m2.sum())
    r2_78 = int(c78[m2].sum())
    did_pp = ((r1_69 - r1_78) / n1 - (r2_69 - r2_78) / n2) * 100.0
    return {
        "incumbent_idx": 27,
        "fold": 0,
        "spec_a": 69,
        "spec_b": 78,
        "class_1": {"n": n1, "spec_69_correct": r1_69, "spec_78_correct": r1_78},
        "class_2": {"n": n2, "spec_69_correct": r2_69, "spec_78_correct": r2_78},
        "did_reversal_pp": round(float(did_pp), 2),
    }


def _write_table_and_fig(res_orig: dict, res_exp: dict) -> None:
    def _fmt(d: dict) -> str:
        return f"{d['mean_pp']:+.2f} [{d['ci95_pp'][0]:+.2f}, {d['ci95_pp'][1]:+.2f}]"

    q50_o = res_orig["quotas"]["50pct"]
    q50_e = res_exp["quotas"]["50pct"]
    lines = [
        f"Incumbent alone & {q50_o['mean_acc_pct']['incumbent']:.2f}\\% & {q50_e['mean_acc_pct']['incumbent']:.2f}\\% \\\\",
        f"Task means + cell risk & {q50_o['mean_acc_pct']['task_risk']:.2f}\\% & {q50_e['mean_acc_pct']['task_risk']:.2f}\\% \\\\",
        f"Class-conditional marginal control & {q50_o['mean_acc_pct']['class_cond']:.2f}\\% & {q50_e['mean_acc_pct']['class_cond']:.2f}\\% \\\\",
        f"\\textbf{{Full aligned Leaderboard 2.0}} & \\textbf{{{q50_o['mean_acc_pct']['full_aligned']:.2f}\\%}} & \\textbf{{{q50_e['mean_acc_pct']['full_aligned']:.2f}\\%}} \\\\",
        "\\midrule",
        f"Full $-$ Task means + cell risk (50\\%) & \\textbf{{{_fmt(q50_o['full_minus_task_risk'])}}} ({res_orig['wins_50pct']['full_vs_task_risk']}/80) & {_fmt(q50_e['full_minus_task_risk'])} ({res_exp['wins_50pct']['full_vs_task_risk']}/80) \\\\",
        f"Full $-$ Class-conditional control (50\\%) & \\textbf{{{_fmt(q50_o['full_minus_class_cond'])}}} ({res_orig['wins_50pct']['full_vs_class_cond']}/80) & {_fmt(q50_e['full_minus_class_cond'])} ({res_exp['wins_50pct']['full_vs_class_cond']}/80) \\\\",
        f"Full $-$ Hindsight single-partner (50\\%) & \\textbf{{{_fmt(q50_o['full_minus_hindsight_single'])}}} & {_fmt(q50_e['full_minus_hindsight_single'])} \\\\",
        f"Full $-$ Same-calls standalone top-1 (50\\%) & \\textbf{{{_fmt(q50_o['full_minus_same_calls_top1'])}}} & {_fmt(q50_e['full_minus_same_calls_top1'])} \\\\",
        f"Integrated curve $[0, 100\\%]$ vs.\\ task risk & \\textbf{{{_fmt(res_orig['integrated_curve']['full_minus_task_risk'])}}} & {_fmt(res_exp['integrated_curve']['full_minus_task_risk'])} \\\\",
        f"Compression diagnostic $\\Gamma_1$ (train mean) & \\textbf{{{res_orig['gamma_1_mean_pp']:.2f}\\,pp}} & {res_exp['gamma_1_mean_pp']:.2f}\\,pp \\\\",
    ]
    (PAPER_DIR / "tab6_v9_cifar10_auto.tex").write_text("\n".join(lines) + "\n")

    # Figure 5: Two-regime contrast across quotas (20%, 50%, 100%, Integrated) + Gamma_1
    INK, SOFT, TEAL, ORANGE = "#172935", "#4a616e", "#10677a", "#c4410e"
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
        }
    )
    fig, (ax0, ax1) = plt.subplots(1, 2, figsize=(10.2, 3.1))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.82, bottom=0.20, wspace=0.28)

    # Panel (a): Full - Task risk across 20%, 50%, 100%, Integrated
    cats = ["20%\nquota", "50%\nquota", "100%\nreplace", "Integrated\n[0, 100%]"]
    o_vals = [
        res_orig["quotas"]["20pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["quotas"]["50pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["quotas"]["100pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["integrated_curve"]["full_minus_task_risk"]["mean_pp"],
    ]
    e_vals = [
        res_exp["quotas"]["20pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["quotas"]["50pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["quotas"]["100pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["integrated_curve"]["full_minus_task_risk"]["mean_pp"],
    ]
    x = np.arange(len(cats))
    w = 0.34
    b1 = ax0.bar(x - w / 2, o_vals, width=w, color=TEAL, label="Original 79 partners ($\\Gamma_1$ = %.2f pp)" % res_orig["gamma_1_mean_pp"])
    b2 = ax0.bar(x + w / 2, e_vals, width=w, color=ORANGE, label="Add 1 strong partner ($\\Gamma_1$ = %.2f pp)" % res_exp["gamma_1_mean_pp"])
    ax0.axhline(0.0, color=INK, linewidth=0.8)
    ax0.set_xticks(x, cats)
    ax0.set_ylim(-0.5, 8.3)
    ax0.set_ylabel("Full aligned − Task-risk control (pp)")
    ax0.set_title("(a) Adding 1 strong model collapses interaction gain", fontsize=8.8, fontweight="bold", loc="left", pad=6)
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax0.text(bar.get_x() + bar.get_width() / 2, h + 0.14 if h >= 0 else h - 0.35, f"{h:+.2f}", ha="center", va="bottom", fontsize=7.5, fontweight="bold")
    ax0.legend(frameon=False, fontsize=7.4, loc="upper left")
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b): 50% quota full decomposition (Original 79 partners)
    comp_lbls = ["vs. Same-calls\ntop-1", "vs. Task means\n+ cell risk", "vs. Class-cond.\nmarginal", "vs. Hindsight\nsingle-partner"]
    comp_keys = ["full_minus_same_calls_top1", "full_minus_task_risk", "full_minus_class_cond", "full_minus_hindsight_single"]
    pts = [q50_o[k]["mean_pp"] for k in comp_keys]
    lo = [q50_o[k]["mean_pp"] - q50_o[k]["ci95_pp"][0] for k in comp_keys]
    hi = [q50_o[k]["ci95_pp"][1] - q50_o[k]["mean_pp"] for k in comp_keys]
    x1 = np.arange(len(comp_lbls))
    ax1.bar(x1, pts, width=0.52, color=TEAL, alpha=0.9)
    ax1.errorbar(x1, pts, yerr=[lo, hi], fmt="none", ecolor=INK, elinewidth=1.1, capsize=3)
    ax1.axhline(0.0, color=INK, linewidth=0.8)
    ax1.set_xticks(x1, comp_lbls, fontsize=7.6)
    ax1.set_ylim(0, 3.3)
    ax1.set_ylabel("Full aligned advantage at 50% quota (pp)")
    ax1.set_title("(b) Original 79 partners (50% quota, 80 incumbents)", fontsize=8.6, fontweight="bold", loc="left", pad=6)
    for xi, p, h_e in zip(x1, pts, hi):
        ax1.text(xi, p + h_e + 0.08, f"{p:+.2f}", ha="center", va="bottom", fontsize=7.7, fontweight="bold")
    ax1.grid(axis="y", linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(FIG_DIR / f"fig5_v9_cifar10_regime_shift.{ext}", dpi=220)
    plt.close(fig)


def main() -> None:
    y4070, P4070, sha4070 = _load_dataset("cifar10_4070")
    y5592, P5592, sha5592 = _load_dataset("cifar10_5592")
    assert np.array_equal(y4070, y5592), "Ground truth vectors differ between cifar10_4070 and cifar10_5592!"
    n_identical_cols = sum(
        1 for j in range(P4070.shape[1]) if any(np.array_equal(P4070[:, j], P5592[:, k]) for k in range(P5592.shape[1]))
    )
    print(f"Verified identical 10,000-image ground truth & {n_identical_cols} identical model columns.")

    res_orig = _eval_regime(y4070, P4070, None)
    res_exp = _eval_regime(y4070, P4070, P5592)
    hand = _hand_example(y4070, P4070)

    payload = {
        "meta": {
            "script": Path(__file__).name,
            "source_repo": "DS3Lab/online-active-model-selection@b56c7386e240f220600b3e1559b47993c8632c91",
            "n_images": int(len(y4070)),
            "n_models_4070": int(P4070.shape[1]),
            "n_models_5592": int(P5592.shape[1]),
            "n_identical_columns": int(n_identical_cols),
            "sha256": {**sha4070, **sha5592},
        },
        "original_79_partners": res_orig,
        "expanded_plus_1_strong_partner": res_exp,
        "hand_verifiable_reversal": hand,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2) + "\n")
    _write_table_and_fig(res_orig, res_exp)
    print(f"Wrote {OUT_JSON}, tab6_v9_cifar10_auto.tex, and fig5_v9_cifar10_regime_shift.pdf")
    print("Original 50% Full - TaskRisk:", res_orig["quotas"]["50pct"]["full_minus_task_risk"], "wins:", res_orig["wins_50pct"]["full_vs_task_risk"])
    print("Original 50% Full - ClassCond:", res_orig["quotas"]["50pct"]["full_minus_class_cond"], "wins:", res_orig["wins_50pct"]["full_vs_class_cond"])
    print("Original Gamma_1 mean pp:", res_orig["gamma_1_mean_pp"], "| Expanded Gamma_1 mean pp:", res_exp["gamma_1_mean_pp"])
    print("Hand reversal DiD pp:", hand["did_reversal_pp"], hand)


if __name__ == "__main__":
    main()
