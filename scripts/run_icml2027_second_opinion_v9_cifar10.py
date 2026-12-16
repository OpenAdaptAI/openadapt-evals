#!/usr/bin/env python3
"""ICML 2027 v10 CIFAR-10 Two-Regime & Multi-Menu Predictive Evaluation (Karimi et al., AISTATS 2021).

Independently evaluates 80 real public CIFAR-10 models (10,000 images, 5 contiguous folds,
10 observable cells = incumbent predicted class 0..9, explicitly validated zero empty responses)
across:
  1. Primary two-regime contrast:
     - Original 79 partners (`cifar10_4070`)
     - Expanded (+1 strong partner selected by train accuracy from `cifar10_5592`)
  2. Prespecified 12-menu predictive sweep (varying partner-pool strength strictly on training folds)
     testing whether training Gamma_1 quantitatively predicts held-out singleton compression loss
     while separating menu compression from additive-table information compression.

All policies match Corollary 2's stopping-enabled budget constraint (sum_h w_h^test q_h <= B,
stopping whenever training score <= 0) allocated on observable held-out cell frequencies w_h^test
(zero test labels), with exact analytical integration over B in [0, 1].

Outputs:
  - docs/eval_results/icml2027_second_opinion_v9_cifar10_dec2026.json
  - papers/prism_desktop_2026/tab6_v9_cifar10_auto.tex
  - papers/prism_desktop_2026/figures/fig5_v9_cifar10_regime_shift.{pdf,png}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl_v10_cache")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openadapt_evals.prism.second_opinion import menu_compression_gamma_k

EVALS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = Path(os.environ.get("CIFAR10_DATA_DIR", str(EVALS_ROOT.parents[1] / "scratch" / "v9_cifar10_data")))
DEFAULT_OUT_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_second_opinion_v9_cifar10_dec2026.json"
DEFAULT_PAPER_DIR = Path(
    os.environ.get(
        "PAPER_DIR",
        str(EVALS_ROOT.parents[0] / "openadapt-internal--prism-desktop-paper" / "papers" / "prism_desktop_2026"),
    )
)


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load_dataset(data_dir: Path, prefix: str) -> tuple[np.ndarray, np.ndarray, dict[str, str]]:
    """Return (y_true (N,), preds (N, M), sha256_map) with explicit range validation (0..9)."""
    oracle_p = data_dir / f"{prefix}__oracle.npy"
    pred_p = data_dir / f"{prefix}__predictions.npy"
    if not pred_p.exists():
        raise FileNotFoundError(f"Expected {pred_p} in {data_dir}")
    y_raw = np.load(oracle_p)
    P_raw = np.load(pred_p)
    assert np.all(np.isfinite(y_raw)), f"Non-finite values found in {oracle_p}"
    assert np.all(np.isfinite(P_raw)), f"Non-finite values found in {pred_p}"
    assert np.all(y_raw == np.floor(y_raw)), f"Non-integer oracle labels found in {oracle_p}"
    assert np.all(P_raw == np.floor(P_raw)), f"Non-integer predictions found in {pred_p}"
    y = y_raw.astype(int).reshape(-1)
    P = P_raw.astype(int)
    if P.shape[0] != len(y) and P.shape[1] == len(y):
        P = P.T
    assert P.shape[0] == len(y), f"Shape mismatch: y={y.shape}, P={P.shape}"
    assert np.all((y >= 0) & (y <= 9)), f"Oracle labels outside 0..9 in {oracle_p}"
    assert np.all((P >= 0) & (P <= 9)), f"Predictions outside 0..9 in {pred_p} (empty/invalid responses found)"
    return y, P, {oracle_p.name: _sha256(oracle_p), pred_p.name: _sha256(pred_p)}


def _budgeted_allocation(
    w_h: np.ndarray, scores_h: np.ndarray, budget: float, *, allow_stopping: bool = True
) -> np.ndarray:
    """Exact fractional cell allocation q_h in [0, 1] maximizing sum_h w_h q_h scores_h
    subject to sum_h w_h q_h <= budget (when allow_stopping=True, cells with scores_h <= 0
    receive q_h = 0, matching Corollary 2 exactly)."""
    H = len(w_h)
    q = np.zeros(H, dtype=float)
    order = np.argsort(-scores_h, kind="mergesort")
    rem = float(budget)
    for h in order:
        if rem <= 1e-15:
            break
        if allow_stopping and scores_h[h] <= 0.0:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        take = min(1.0, rem / wh)
        q[h] = take
        rem -= take * wh
    return q


def _exact_integrated_q(w_h: np.ndarray, scores_h: np.ndarray, *, allow_stopping: bool = True) -> np.ndarray:
    """Exact analytical integral int_0^1 q_h(B) dB for piecewise-linear priority allocation.
    For each active cell h with cumulative higher-priority mass A_h and mass w_h > 0:
      int_0^1 q_h(B) dB = 1 - A_h - w_h / 2.
    Inactive cells (scores_h <= 0 when allow_stopping=True) have integral 0."""
    H = len(w_h)
    q_int = np.zeros(H, dtype=float)
    order = np.argsort(-scores_h, kind="mergesort")
    cum_mass = 0.0
    for h in order:
        if allow_stopping and scores_h[h] <= 0.0:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        q_int[h] = max(0.0, 1.0 - cum_mass - 0.5 * wh)
        cum_mass += wh
    return q_int


def _eval_regime(
    y: np.ndarray,
    P_inc: np.ndarray,
    P_extra_pool: np.ndarray | None,
    *,
    partner_cap_rank: int | None = None,
    n_extra_strong: int = 0,
    n_folds: int = 5,
    seed: int = 2027,
    n_boot: int = 1000,
    compute_boot: bool = True,
) -> dict[str, Any]:
    """Evaluate stopping-enabled Corollary 2 policies across all 80 incumbents (5-fold CV).

    partner_cap_rank: if set (e.g., 40), restrict original partner pool to the bottom `partner_cap_rank`
                      models by training-fold accuracy (excluding the incumbent).
    n_extra_strong: number of top-training-accuracy models to append from P_extra_pool.
    """
    N, M = P_inc.shape
    fold_size = N // n_folds
    C_inc = (P_inc == y[:, None]).astype(float)  # (N, 80)
    C_extra = (P_extra_pool == y[:, None]).astype(float) if P_extra_pool is not None else None

    budgets = [0.20, 0.50, 1.00]
    methods = (
        "incumbent",
        "task_risk",
        "class_cond",
        "overlap_ctrl",
        "full_aligned",
        "same_calls_top1",
        "same_calls_overlap",
        "hindsight_single",
    )
    acc_by_q = {m: np.zeros((len(budgets), N), dtype=float) for m in methods}
    calls_by_q = {m: np.zeros((len(budgets), M), dtype=float) for m in methods}
    inc_acc_50 = {m: np.zeros(M, dtype=float) for m in methods}
    integ_acc = {
        m: np.zeros(N, dtype=float)
        for m in ("task_risk", "class_cond", "overlap_ctrl", "full_aligned", "hindsight_single")
    }
    gamma1_list: list[float] = []
    gamma1_te_list: list[float] = []
    fold_extra_indices: list[list[int]] = []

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

        # Training-fold accuracy ranking of original 80 models (for prespecified cap sweep)
        tr_acc_orig = C_inc_tr.mean(axis=0)
        orig_order = np.argsort(tr_acc_orig, kind="mergesort")  # ascending accuracy

        extra_tr_cols = extra_te_cols = None
        chosen_extra_idx: list[int] = []
        if n_extra_strong > 0 and C_extra is not None:
            tr_acc_ext = C_extra[tr_idx].mean(axis=0)
            top_e = np.argsort(-tr_acc_ext, kind="mergesort")[:n_extra_strong]
            chosen_extra_idx = [int(i) for i in top_e]
            extra_tr_cols = C_extra[tr_idx][:, top_e]
            extra_te_cols = C_extra[te_idx][:, top_e]
        fold_extra_indices.append(chosen_extra_idx)

        for inc in range(M):
            if partner_cap_rank is not None:
                allowed = set(int(j) for j in orig_order[:partner_cap_rank])
                other = [j for j in range(M) if j != inc and j in allowed]
            else:
                other = [j for j in range(M) if j != inc]
            C_p_tr = C_inc_tr[:, other]
            C_p_te = C_inc_te[:, other]
            if extra_tr_cols is not None and extra_te_cols is not None:
                C_p_tr = np.hstack([C_p_tr, extra_tr_cols])
                C_p_te = np.hstack([C_p_te, extra_te_cols])
            J = C_p_tr.shape[1]

            c0_tr, c0_te = C_inc_tr[:, inc], C_inc_te[:, inc]
            h_tr, h_te = P_inc_tr[:, inc], P_inc_te[:, inc]

            # Fit cell weights & tables strictly on train
            w_tr = np.array([np.mean(h_tr == h) for h in range(10)], dtype=float)
            p0_h = np.array([c0_tr[h_tr == h].mean() if np.any(h_tr == h) else c0_tr.mean() for h in range(10)])
            p_j_glob = C_p_tr.mean(axis=0)
            top1_j = int(np.argmax(p_j_glob))

            # 1. Task means + cell risk: D_tr_risk[h, j] = p_j_glob - p0_h
            D_tr_risk = p_j_glob[None, :] - p0_h[:, None]

            # 2. Class-conditional marginal control: sum_y P(Y=y|h) P(Y_j=y|Y=y) - p0_h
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

            # 2b. Stronger class-and-correctness overlap control:
            # D_overlap[h, j] = sum_{y,c} P(y,c|h) P(C_j=1 | Y=y, C_0=c) - p0_h
            # Captures all information in a full item-by-model correctness matrix + confusion matrix,
            # discarding only *which wrong class* the incumbent emitted.
            D_ov = np.zeros((10, J), dtype=float)
            p_j_yc = np.zeros((10, 2, J), dtype=float)
            for y_cls in range(10):
                for c_val in (0, 1):
                    mask_yc = (y_tr == y_cls) & (c0_tr == c_val)
                    if np.any(mask_yc):
                        p_j_yc[y_cls, c_val] = C_p_tr[mask_yc].mean(axis=0)
                    else:
                        p_j_yc[y_cls, c_val] = rec_jy[y_cls]
            for h in range(10):
                hm = h_tr == h
                if np.any(hm):
                    acc_h = np.zeros(J, dtype=float)
                    for y_cls in range(10):
                        # If y == h, c0 == 1; if y != h, c0 == 0
                        c_val = 1 if y_cls == h else 0
                        w_yh = conf_hy[h, y_cls]
                        if w_yh > 0.0:
                            acc_h += w_yh * p_j_yc[y_cls, c_val]
                    D_ov[h] = acc_h - p0_h[h]
                else:
                    D_ov[h] = p_j_glob - p0_h[h]

            # 3. Full aligned table: D_full[h, j] = E[c_j - c_0 | h]
            D_full = np.zeros((10, J), dtype=float)
            for h in range(10):
                hm = h_tr == h
                if np.any(hm):
                    D_full[h] = (C_p_tr[hm] - c0_tr[hm, None]).mean(axis=0)
                else:
                    D_full[h] = p_j_glob - p0_h[h]

            # Exact Gamma_1 compression diagnostic on training table
            g1, _ = menu_compression_gamma_k(w_tr, D_full, k=1, exact=True)
            gamma1_list.append(g1 * 100.0)

            best_j_risk = np.argmax(D_tr_risk, axis=1)
            score_risk = D_tr_risk[np.arange(10), best_j_risk]
            best_j_ci = np.argmax(D_ci, axis=1)
            score_ci = D_ci[np.arange(10), best_j_ci]
            best_j_ov = np.argmax(D_ov, axis=1)
            score_ov = D_ov[np.arange(10), best_j_ov]
            best_j_full = np.argmax(D_full, axis=1)
            score_full = D_full[np.arange(10), best_j_full]

            # Observable held-out cell frequencies (NO test labels used!)
            w_te = np.array([np.mean(h_te == h) for h in range(10)], dtype=float)
            # True test gains strictly for the hindsight single-partner upper bound & true held-out Gamma_1
            D_te_true = np.zeros((10, J), dtype=float)
            for h in range(10):
                hm = h_te == h
                if np.any(hm):
                    D_te_true[h] = (C_p_te[hm] - c0_te[hm, None]).mean(axis=0)
            g1_te, _ = menu_compression_gamma_k(w_te, D_te_true, k=1, exact=True)
            gamma1_te_list.append(g1_te * 100.0)

            def _eval_policy_on_te(q_h: np.ndarray, chosen_j_h: np.ndarray) -> np.ndarray:
                q_img = q_h[h_te]
                j_img = chosen_j_h[h_te]
                p_img = C_p_te[np.arange(len(te_idx)), j_img]
                return (1.0 - q_img) * c0_te + q_img * p_img

            # Evaluate at 20%, 50%, 100% stopping-enabled budgets on observable w_te
            for qi, b_val in enumerate(budgets):
                q_r = _budgeted_allocation(w_te, score_risk, b_val, allow_stopping=True)
                q_c = _budgeted_allocation(w_te, score_ci, b_val, allow_stopping=True)
                q_ov = _budgeted_allocation(w_te, score_ov, b_val, allow_stopping=True)
                q_f = _budgeted_allocation(w_te, score_full, b_val, allow_stopping=True)

                v_inc = c0_te
                v_r = _eval_policy_on_te(q_r, best_j_risk)
                v_c = _eval_policy_on_te(q_c, best_j_ci)
                v_ov = _eval_policy_on_te(q_ov, best_j_ov)
                v_f = _eval_policy_on_te(q_f, best_j_full)
                v_same = _eval_policy_on_te(q_f, np.full(10, top1_j, dtype=int))
                v_same_ov = _eval_policy_on_te(q_f, best_j_ov)

                # Hindsight best single partner at stopping-enabled budget b_val on test
                best_hs_val = -1e9
                best_hs_vec = v_inc
                best_hs_calls = 0.0
                for j_hs in range(J):
                    q_hs = _budgeted_allocation(w_te, D_te_true[:, j_hs], b_val, allow_stopping=True)
                    v_hs = _eval_policy_on_te(q_hs, np.full(10, j_hs, dtype=int))
                    m_hs = float(v_hs.mean())
                    if m_hs > best_hs_val:
                        best_hs_val = m_hs
                        best_hs_vec = v_hs
                        best_hs_calls = float(np.sum(w_te * q_hs))

                for m_name, vec, c_rate in [
                    ("incumbent", v_inc, 0.0),
                    ("task_risk", v_r, float(np.sum(w_te * q_r))),
                    ("class_cond", v_c, float(np.sum(w_te * q_c))),
                    ("overlap_ctrl", v_ov, float(np.sum(w_te * q_ov))),
                    ("full_aligned", v_f, float(np.sum(w_te * q_f))),
                    ("same_calls_top1", v_same, float(np.sum(w_te * q_f))),
                    ("same_calls_overlap", v_same_ov, float(np.sum(w_te * q_f))),
                    ("hindsight_single", best_hs_vec, best_hs_calls),
                ]:
                    acc_by_q[m_name][qi, te_idx] += vec / M
                    calls_by_q[m_name][qi, inc] += c_rate / n_folds
                    if qi == 1:  # 50% budget
                        inc_acc_50[m_name][inc] += float(vec.sum()) / N

            # Exact analytical integral over B in [0, 1] (stopping-enabled, zero grid error!)
            q_int_r = _exact_integrated_q(w_te, score_risk, allow_stopping=True)
            q_int_c = _exact_integrated_q(w_te, score_ci, allow_stopping=True)
            q_int_ov = _exact_integrated_q(w_te, score_ov, allow_stopping=True)
            q_int_f = _exact_integrated_q(w_te, score_full, allow_stopping=True)
            integ_acc["task_risk"][te_idx] += _eval_policy_on_te(q_int_r, best_j_risk) / M
            integ_acc["class_cond"][te_idx] += _eval_policy_on_te(q_int_c, best_j_ci) / M
            integ_acc["overlap_ctrl"][te_idx] += _eval_policy_on_te(q_int_ov, best_j_ov) / M
            integ_acc["full_aligned"][te_idx] += _eval_policy_on_te(q_int_f, best_j_full) / M

            # Exact analytical integral of hindsight single partner (best single j in hindsight per integral)
            best_hs_int_val = -1e9
            best_hs_int_vec = c0_te
            for j_hs in range(J):
                q_int_hs = _exact_integrated_q(w_te, D_te_true[:, j_hs], allow_stopping=True)
                v_int_hs = _eval_policy_on_te(q_int_hs, np.full(10, j_hs, dtype=int))
                m_int = float(v_int_hs.mean())
                if m_int > best_hs_int_val:
                    best_hs_int_val = m_int
                    best_hs_int_vec = v_int_hs
            integ_acc["hindsight_single"][te_idx] += best_hs_int_vec / M

    rng = np.random.default_rng(seed)
    boot_idx = rng.integers(0, N, size=(n_boot, N)) if compute_boot else None

    def _ci_diff(a_vec: np.ndarray, b_vec: np.ndarray) -> dict[str, Any]:
        diff = (a_vec - b_vec) * 100.0
        mean_pp = round(float(diff.mean()), 4)
        if boot_idx is None:
            return {"mean_pp": mean_pp}
        b_means = diff[boot_idx].mean(axis=1)
        lo, hi = np.percentile(b_means, [2.5, 97.5])
        return {"mean_pp": mean_pp, "ci95_pp": [round(float(lo), 3), round(float(hi), 3)]}

    quota_out = {}
    for qi, b_val in enumerate(budgets):
        q_key = f"{int(round(b_val * 100))}pct"
        quota_out[q_key] = {
            "mean_acc_pct": {m: round(float(acc_by_q[m][qi].mean() * 100.0), 4) for m in methods},
            "mean_calls_pct": {m: round(float(calls_by_q[m][qi].mean() * 100.0), 4) for m in methods},
            "full_minus_task_risk": _ci_diff(acc_by_q["full_aligned"][qi], acc_by_q["task_risk"][qi]),
            "full_minus_class_cond": _ci_diff(acc_by_q["full_aligned"][qi], acc_by_q["class_cond"][qi]),
            "full_minus_overlap_ctrl": _ci_diff(acc_by_q["full_aligned"][qi], acc_by_q["overlap_ctrl"][qi]),
            "full_minus_same_calls_overlap": _ci_diff(
                acc_by_q["full_aligned"][qi], acc_by_q["same_calls_overlap"][qi]
            ),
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
        "partner_cap_rank": partner_cap_rank,
        "n_extra_strong": n_extra_strong,
        "fold_extra_model_indices": fold_extra_indices,
        "gamma_1_mean_pp": round(float(np.mean(gamma1_list)), 4),
        "gamma_1_median_pp": round(float(np.median(gamma1_list)), 4),
        "gamma_1_n_positive": int(np.sum(np.array(gamma1_list) > 1e-6)),
        "gamma_1_total_fits": len(gamma1_list),
        "heldout_true_gamma_1_mean_pp": round(float(np.mean(gamma1_te_list)), 4),
        "quotas": quota_out,
        "wins_50pct": {
            "full_vs_task_risk": int(np.sum(inc_acc_50["full_aligned"] > inc_acc_50["task_risk"] + 1e-12)),
            "full_vs_class_cond": int(np.sum(inc_acc_50["full_aligned"] > inc_acc_50["class_cond"] + 1e-12)),
            "full_vs_overlap_ctrl": int(np.sum(inc_acc_50["full_aligned"] > inc_acc_50["overlap_ctrl"] + 1e-12)),
            "full_vs_hindsight_single": int(
                np.sum(inc_acc_50["full_aligned"] > inc_acc_50["hindsight_single"] + 1e-12)
            ),
        },
        "integrated_curve_exact": {
            "full_minus_task_risk": _ci_diff(integ_acc["full_aligned"], integ_acc["task_risk"]),
            "full_minus_class_cond": _ci_diff(integ_acc["full_aligned"], integ_acc["class_cond"]),
            "full_minus_overlap_ctrl": _ci_diff(integ_acc["full_aligned"], integ_acc["overlap_ctrl"]),
            "full_minus_hindsight_single": _ci_diff(integ_acc["full_aligned"], integ_acc["hindsight_single"]),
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


def _run_multimenu_sweep(y: np.ndarray, P4070: np.ndarray, P5592: np.ndarray) -> dict[str, Any]:
    """12 prespecified partner menus varying pool strength (strictly defined on train folds):
      - 10 accuracy-capped submenus from cifar10_4070 (cap_rank = 16, 24, 32, 40, 48, 56, 64, 72, 76, 80)
      - 2 expanded menus (+1 strong from 5592, +5 strong from 5592)
    Tests whether training Gamma_1 quantitatively predicts held-out singleton compression loss
    (100% stopping-enabled full - hindsight_single) across menus.
    """
    specs = [
        ("cap_16", 16, 0),
        ("cap_24", 24, 0),
        ("cap_32", 32, 0),
        ("cap_40", 40, 0),
        ("cap_48", 48, 0),
        ("cap_56", 56, 0),
        ("cap_64", 64, 0),
        ("cap_72", 72, 0),
        ("cap_76", 76, 0),
        ("orig_79", None, 0),
        ("plus_1_strong", None, 1),
        ("plus_5_strong", None, 5),
    ]
    rows = []
    for name, cap, n_ext in specs:
        r = _eval_regime(
            y,
            P4070,
            P5592 if n_ext > 0 else None,
            partner_cap_rank=cap,
            n_extra_strong=n_ext,
            compute_boot=False,
        )
        rows.append(
            {
                "menu": name,
                "partner_cap_rank": cap,
                "n_extra_strong": n_ext,
                "train_gamma1_pp": r["gamma_1_mean_pp"],
                "heldout_true_gamma1_pp": r["heldout_true_gamma_1_mean_pp"],
                "heldout_100pct_full_minus_hindsight_single_pp": r["quotas"]["100pct"][
                    "full_minus_hindsight_single"
                ]["mean_pp"],
                "heldout_50pct_full_minus_task_risk_pp": r["quotas"]["50pct"]["full_minus_task_risk"]["mean_pp"],
                "heldout_50pct_full_minus_class_cond_pp": r["quotas"]["50pct"]["full_minus_class_cond"]["mean_pp"],
                "heldout_50pct_full_minus_overlap_ctrl_pp": r["quotas"]["50pct"]["full_minus_overlap_ctrl"]["mean_pp"],
                "heldout_integ_full_minus_task_risk_pp": r["integrated_curve_exact"]["full_minus_task_risk"][
                    "mean_pp"
                ],
            }
        )

    g_arr = np.array([row["train_gamma1_pp"] for row in rows], dtype=float)
    gte_arr = np.array([row["heldout_true_gamma1_pp"] for row in rows], dtype=float)
    s_arr = np.array([row["heldout_100pct_full_minus_hindsight_single_pp"] for row in rows], dtype=float)
    t_arr = np.array([row["heldout_50pct_full_minus_task_risk_pp"] for row in rows], dtype=float)
    c_arr = np.array([row["heldout_50pct_full_minus_class_cond_pp"] for row in rows], dtype=float)
    ov_arr = np.array([row["heldout_50pct_full_minus_overlap_ctrl_pp"] for row in rows], dtype=float)

    def _corr_stats(x: np.ndarray, y_v: np.ndarray) -> dict[str, float]:
        r_p = float(np.corrcoef(x, y_v)[0, 1])
        # Spearman rank correlation
        rx = np.argsort(np.argsort(x)).astype(float)
        ry = np.argsort(np.argsort(y_v)).astype(float)
        r_s = float(np.corrcoef(rx, ry)[0, 1])
        slope, intercept = np.polyfit(x, y_v, 1)
        return {
            "pearson_r": round(r_p, 4),
            "r_squared": round(r_p * r_p, 4),
            "spearman_rho": round(r_s, 4),
            "slope": round(float(slope), 4),
            "intercept": round(float(intercept), 4),
        }

    return {
        "n_menus": len(rows),
        "menus": rows,
        "gamma1_vs_heldout_true_gamma1": _corr_stats(g_arr, gte_arr),
        "gamma1_vs_heldout_true_gamma1_orig_only_10": _corr_stats(g_arr[:10], gte_arr[:10]),
        "gamma1_vs_heldout_full_minus_hindsight_single_100pct": _corr_stats(g_arr, s_arr),
        "gamma1_vs_heldout_full_minus_task_risk_50pct": _corr_stats(g_arr, t_arr),
        "gamma1_vs_heldout_full_minus_class_cond_50pct": _corr_stats(g_arr, c_arr),
        "gamma1_vs_heldout_full_minus_overlap_ctrl_50pct": _corr_stats(g_arr, ov_arr),
        "gamma1_vs_heldout_full_minus_overlap_ctrl_50pct_orig_only_10": _corr_stats(g_arr[:10], ov_arr[:10]),
    }


def _write_table_and_fig(
    paper_dir: Path, res_orig: dict, res_exp: dict, sweep: dict
) -> None:
    fig_dir = paper_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    def _fmt(d: dict) -> str:
        return f"{d['mean_pp']:+.2f} [{d['ci95_pp'][0]:+.2f}, {d['ci95_pp'][1]:+.2f}]"

    q50_o = res_orig["quotas"]["50pct"]
    q50_e = res_exp["quotas"]["50pct"]
    lines = [
        f"Incumbent alone (0\\% calls) & {q50_o['mean_acc_pct']['incumbent']:.2f}\\% & {q50_e['mean_acc_pct']['incumbent']:.2f}\\% \\\\",
        f"Task means + cell risk (50\\% cap; calls {q50_o['mean_calls_pct']['task_risk']:.1f}\\% / {q50_e['mean_calls_pct']['task_risk']:.1f}\\%) & {q50_o['mean_acc_pct']['task_risk']:.2f}\\% & {q50_e['mean_acc_pct']['task_risk']:.2f}\\% \\\\",
        f"Class-conditional marginal (50\\% cap; calls {q50_o['mean_calls_pct']['class_cond']:.1f}\\% / {q50_e['mean_calls_pct']['class_cond']:.1f}\\%) & {q50_o['mean_acc_pct']['class_cond']:.2f}\\% & {q50_e['mean_acc_pct']['class_cond']:.2f}\\% \\\\",
        f"Class-\\&-correctness overlap control (50\\% cap; calls {q50_o['mean_calls_pct']['overlap_ctrl']:.1f}\\% / {q50_e['mean_calls_pct']['overlap_ctrl']:.1f}\\%) & {q50_o['mean_acc_pct']['overlap_ctrl']:.2f}\\% & {q50_e['mean_acc_pct']['overlap_ctrl']:.2f}\\% \\\\",
        f"\\textbf{{Full aligned Leaderboard 2.0}} (calls {q50_o['mean_calls_pct']['full_aligned']:.1f}\\% / {q50_e['mean_calls_pct']['full_aligned']:.1f}\\%) & \\textbf{{{q50_o['mean_acc_pct']['full_aligned']:.2f}\\%}} & \\textbf{{{q50_e['mean_acc_pct']['full_aligned']:.2f}\\%}} \\\\",
        "\\midrule",
        f"Full $-$ Task means + cell risk (50\\% cap) & \\textbf{{{_fmt(q50_o['full_minus_task_risk'])}}} ({res_orig['wins_50pct']['full_vs_task_risk']}/80) & {_fmt(q50_e['full_minus_task_risk'])} ({res_exp['wins_50pct']['full_vs_task_risk']}/80) \\\\",
        f"Full $-$ Class-conditional control (50\\% cap) & \\textbf{{{_fmt(q50_o['full_minus_class_cond'])}}} ({res_orig['wins_50pct']['full_vs_class_cond']}/80) & {_fmt(q50_e['full_minus_class_cond'])} ({res_exp['wins_50pct']['full_vs_class_cond']}/80) \\\\",
        f"Full $-$ Class-\\&-correctness overlap (50\\% cap) & \\textbf{{{_fmt(q50_o['full_minus_overlap_ctrl'])}}} ({res_orig['wins_50pct']['full_vs_overlap_ctrl']}/80) & {_fmt(q50_e['full_minus_overlap_ctrl'])} ({res_exp['wins_50pct']['full_vs_overlap_ctrl']}/80) \\\\",
        f"Full $-$ Hindsight single-partner (50\\% cap) & \\textbf{{{_fmt(q50_o['full_minus_hindsight_single'])}}} & {_fmt(q50_e['full_minus_hindsight_single'])} \\\\",
        f"Full $-$ Same-calls standalone top-1 (50\\% cap) & \\textbf{{{_fmt(q50_o['full_minus_same_calls_top1'])}}} & {_fmt(q50_e['full_minus_same_calls_top1'])} \\\\",
        f"Exact analytical integral $[0, 100\\%]$ vs.\\ task risk / overlap & \\textbf{{{res_orig['integrated_curve_exact']['full_minus_task_risk']['mean_pp']:+.2f} / {res_orig['integrated_curve_exact']['full_minus_overlap_ctrl']['mean_pp']:+.2f}}} & {res_exp['integrated_curve_exact']['full_minus_task_risk']['mean_pp']:+.2f} / {res_exp['integrated_curve_exact']['full_minus_overlap_ctrl']['mean_pp']:+.2f} \\\\",
        f"Compression diagnostic $\\Gamma_1$ (train mean; positive fits) & \\textbf{{{res_orig['gamma_1_mean_pp']:.2f}\\,pp}} ({res_orig['gamma_1_n_positive']}/400) & {res_exp['gamma_1_mean_pp']:.4f}\\,pp ({res_exp['gamma_1_n_positive']}/400) \\\\",
    ]
    (paper_dir / "tab6_v9_cifar10_auto.tex").write_text("\n".join(lines) + "\n")

    # 3-panel Figure: (a) Two-regime contrast, (b) 50% controls, (c) 12-menu predictive validation
    INK, SOFT, TEAL, ORANGE = "#172935", "#4a616e", "#10677a", "#c4410e"
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.2,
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
    fig.subplots_adjust(left=0.055, right=0.985, top=0.82, bottom=0.21, wspace=0.31)

    # Panel (a)
    cats = ["20%\ncap", "50%\ncap", "100%\ncap", "Exact int.\n[0, 100%]"]
    o_vals = [
        res_orig["quotas"]["20pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["quotas"]["50pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["quotas"]["100pct"]["full_minus_task_risk"]["mean_pp"],
        res_orig["integrated_curve_exact"]["full_minus_task_risk"]["mean_pp"],
    ]
    e_vals = [
        res_exp["quotas"]["20pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["quotas"]["50pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["quotas"]["100pct"]["full_minus_task_risk"]["mean_pp"],
        res_exp["integrated_curve_exact"]["full_minus_task_risk"]["mean_pp"],
    ]
    x = np.arange(len(cats))
    w = 0.35
    b1 = ax0.bar(x - w / 2, o_vals, width=w, color=TEAL, label=f"Orig. 79 ($\\Gamma_1$={res_orig['gamma_1_mean_pp']:.2f} pp)")
    b2 = ax0.bar(x + w / 2, e_vals, width=w, color=ORANGE, label=f"+1 strong ($\\Gamma_1$={res_exp['gamma_1_mean_pp']:.4f} pp)")
    ax0.axhline(0.0, color=INK, linewidth=0.8)
    ax0.set_xticks(x, cats)
    ax0.set_ylim(-0.5, max(o_vals) + 2.4)
    ax0.set_ylabel("Full aligned − Task-risk (pp)")
    ax0.set_title("(a) Adding 1 strong partner collapses gain", fontsize=8.4, fontweight="bold", loc="left", pad=6)
    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax0.text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.14 if h >= 0 else h - 0.38,
                f"{h:+.2f}",
                ha="center",
                va="bottom",
                fontsize=7.2,
                fontweight="bold",
            )
    ax0.legend(frameon=False, fontsize=7.1, loc="upper left")
    ax0.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (b)
    comp_lbls = ["Task means\n+ cell risk", "Class-cond.\nmarginal", "Hindsight\nsingle", "Error-overlap\ncontrol"]
    comp_keys = ["full_minus_task_risk", "full_minus_class_cond", "full_minus_hindsight_single", "full_minus_overlap_ctrl"]
    pts = [q50_o[k]["mean_pp"] for k in comp_keys]
    lo = [q50_o[k]["mean_pp"] - q50_o[k]["ci95_pp"][0] for k in comp_keys]
    hi = [q50_o[k]["ci95_pp"][1] - q50_o[k]["mean_pp"] for k in comp_keys]
    x1 = np.arange(len(comp_lbls))
    ax1.bar(x1, pts, width=0.52, color=TEAL, alpha=0.9)
    ax1.errorbar(x1, pts, yerr=[lo, hi], fmt="none", ecolor=INK, elinewidth=1.1, capsize=3)
    ax1.axhline(0.0, color=INK, linewidth=0.8)
    ax1.set_xticks(x1, comp_lbls, fontsize=7.4)
    ax1.set_ylim(0, max(p + h_e for p, h_e in zip(pts, hi)) + 0.55)
    ax1.set_ylabel("Full aligned gain at 50% cap (pp)")
    ax1.set_title("(b) Original 79 partners beat every control", fontsize=8.4, fontweight="bold", loc="left", pad=6)
    for xi, p, h_e in zip(x1, pts, hi):
        ax1.text(xi, p + h_e + 0.07, f"{p:+.2f}", ha="center", va="bottom", fontsize=7.4, fontweight="bold")
    ax1.grid(axis="y", linestyle=":", alpha=0.4)

    # Panel (c): 12-menu predictive sweep (true nonnegative held-out Gamma_1 + overlap gap)
    g_vals = np.array([row["train_gamma1_pp"] for row in sweep["menus"]])
    gte_vals = np.array([row["heldout_true_gamma1_pp"] for row in sweep["menus"]])
    ov_vals = np.array([row["heldout_50pct_full_minus_overlap_ctrl_pp"] for row in sweep["menus"]])
    st_g = sweep["gamma1_vs_heldout_true_gamma1"]
    ax2.scatter(g_vals, gte_vals, color=TEAL, s=34, zorder=4, label=f"Held-out $\\Gamma_1$ (r={st_g['pearson_r']:.3f})")
    ax2.scatter(g_vals, ov_vals, color=ORANGE, marker="s", s=26, zorder=4, label="vs. Overlap ctrl (50%)")
    xs_line = np.linspace(0.0, float(g_vals.max()) * 1.04, 50)
    ax2.plot(xs_line, st_g["slope"] * xs_line + st_g["intercept"], color=TEAL, linestyle="--", linewidth=1.1, alpha=0.8)
    ax2.axhline(0.0, color=INK, linewidth=0.7)
    ax2.set_xlabel("Train compression diagnostic $\\Gamma_1$ (pp)")
    ax2.set_ylabel("Held-out $\\Gamma_1$ / overlap gain (pp)")
    ax2.set_title("(c) 12-menu sweep (CIFAR-10)", fontsize=8.4, fontweight="bold", loc="left", pad=6)
    ax2.legend(frameon=False, fontsize=7.0, loc="upper left")
    ax2.grid(linestyle=":", alpha=0.4)

    for ext in ("pdf", "png"):
        fig.savefig(fig_dir / f"fig5_v9_cifar10_regime_shift.{ext}", dpi=220)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description="ICML 2027 v10 CIFAR-10 evaluation runner.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    parser.add_argument("--paper-dir", type=Path, default=DEFAULT_PAPER_DIR)
    args = parser.parse_args()

    y4070, P4070, sha4070 = _load_dataset(args.data_dir, "cifar10_4070")
    y5592, P5592, sha5592 = _load_dataset(args.data_dir, "cifar10_5592")
    assert np.array_equal(y4070, y5592), "Ground truth vectors differ between cifar10_4070 and cifar10_5592!"
    n_identical_cols = sum(
        1 for j in range(P4070.shape[1]) if any(np.array_equal(P4070[:, j], P5592[:, k]) for k in range(P5592.shape[1]))
    )
    print(f"Verified identical 10,000-image ground truth (0..9, zero empty) & {n_identical_cols} identical columns.")

    res_orig = _eval_regime(y4070, P4070, None, n_extra_strong=0, compute_boot=True)
    res_exp = _eval_regime(y4070, P4070, P5592, n_extra_strong=1, compute_boot=True)
    sweep = _run_multimenu_sweep(y4070, P4070, P5592)
    hand = _hand_example(y4070, P4070)

    payload = {
        "meta": {
            "script": Path(__file__).name,
            "source_repo": "DS3Lab/online-active-model-selection@b56c7386e240f220600b3e1559b47993c8632c91",
            "objective": "Corollary 2 stopping-enabled budget constraint (sum_h w_h^test q_h <= B, q_h=0 if train_score<=0) on observable held-out cell frequencies w_h^test; exact analytical integral over B in [0, 1].",
            "n_images": int(len(y4070)),
            "n_models_4070": int(P4070.shape[1]),
            "n_models_5592": int(P5592.shape[1]),
            "n_identical_columns": int(n_identical_cols),
            "sha256": {**sha4070, **sha5592},
        },
        "original_79_partners": res_orig,
        "expanded_plus_1_strong_partner": res_exp,
        "multimenu_predictive_sweep_12": sweep,
        "hand_verifiable_reversal": hand,
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(payload, indent=2) + "\n")
    _write_table_and_fig(args.paper_dir, res_orig, res_exp, sweep)

    print("Original 50% calls:", res_orig["quotas"]["50pct"]["mean_calls_pct"])
    print("Original 50% Full - TaskRisk:", res_orig["quotas"]["50pct"]["full_minus_task_risk"], "wins:", res_orig["wins_50pct"]["full_vs_task_risk"])
    print("Original 50% Full - ClassCond:", res_orig["quotas"]["50pct"]["full_minus_class_cond"], "wins:", res_orig["wins_50pct"]["full_vs_class_cond"])
    print("Original 50% Full - HindsightSingle:", res_orig["quotas"]["50pct"]["full_minus_hindsight_single"])
    print("Original Exact Integrated vs TaskRisk:", res_orig["integrated_curve_exact"]["full_minus_task_risk"])
    print("Expanded 50% Full - TaskRisk:", res_exp["quotas"]["50pct"]["full_minus_task_risk"], "Gamma_1:", res_exp["gamma_1_mean_pp"], "pos:", res_exp["gamma_1_n_positive"])
    print("Original 50% Full - OverlapCtrl:", res_orig["quotas"]["50pct"]["full_minus_overlap_ctrl"], "wins:", res_orig["wins_50pct"]["full_vs_overlap_ctrl"])
    print("Original 50% Full - SameCallsOverlap:", res_orig["quotas"]["50pct"]["full_minus_same_calls_overlap"])
    print("Original Exact Integrated vs OverlapCtrl:", res_orig["integrated_curve_exact"]["full_minus_overlap_ctrl"])
    print("12-Menu Sweep Gamma_1 vs True Heldout Gamma_1:", sweep["gamma1_vs_heldout_true_gamma1"])
    print("12-Menu Sweep Gamma_1 vs Heldout Full-HindsightSingle:", sweep["gamma1_vs_heldout_full_minus_hindsight_single_100pct"])
    print("12-Menu Sweep Gamma_1 vs Heldout OverlapCtrl 50%:", sweep["gamma1_vs_heldout_full_minus_overlap_ctrl_50pct"])


if __name__ == "__main__":
    main()
