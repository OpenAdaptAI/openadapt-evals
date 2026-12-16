#!/usr/bin/env python3
"""ICML 2027 v11 Moonshot #1 (Identifiability Certificate Sweep) & Moonshot #4 (EmoContext Replication).

1. Moonshot #1: Full 80-incumbent CIFAR-10 identifiability certificate sweep (Fold 0 training set,
   n=8,000, original 79 partners + expanded +1 strong partner, 50% exact quota, delta in {0.10, 0.25, 0.50})
   preserving EVERY image, EVERY prediction, the incumbent's complete confusion matrix, and EVERY
   class-conditional incumbent-partner correctness overlap.
   Also runs the zero-radius sanity check (adding full aligned cell-partner gain columns -> radius = 0).

2. Moonshot #4: Independent text replication on DS3Lab EmoContext (`emotion_detection`, 5,509 rows,
   8 classifiers, 4 classes) using the prespecified SHA-256 `second-opinion-v11/<idx>` 40% holdout split.

Outputs:
  - docs/eval_results/icml2027_second_opinion_v11_moonshots_dec2026.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import numpy as np
from scipy.optimize import linprog
from scipy.sparse import csc_matrix

from openadapt_evals.prism.second_opinion import menu_compression_gamma_k

EVALS_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CIFAR_DIR = Path(
    os.environ.get("CIFAR10_DATA_DIR", str(EVALS_ROOT.parents[1] / "scratch" / "v9_cifar10_data"))
)
DEFAULT_EMO_DIR = Path(
    os.environ.get("EMOCONTEXT_DATA_DIR", str(EVALS_ROOT.parents[1] / "scratch" / "v11_emocontext_data"))
)
DEFAULT_OUT_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_second_opinion_v11_moonshots_dec2026.json"


def _sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _load_validated(data_dir: Path, prefix: str, n_classes: int) -> tuple[np.ndarray, np.ndarray, dict[str, str]]:
    oracle_p = data_dir / f"{prefix}__oracle.npy"
    pred_p = data_dir / f"{prefix}__predictions.npy"
    y_raw = np.load(oracle_p)
    P_raw = np.load(pred_p)
    assert np.all(np.isfinite(y_raw)) and np.all(y_raw == np.floor(y_raw))
    assert np.all(np.isfinite(P_raw)) and np.all(P_raw == np.floor(P_raw))
    y = y_raw.astype(int).reshape(-1)
    P = P_raw.astype(int)
    if P.shape[0] != len(y) and P.shape[1] == len(y):
        P = P.T
    assert P.shape[0] == len(y)
    assert np.all((y >= 0) & (y < n_classes))
    assert np.all((P >= 0) & (P < n_classes))
    return y, P, {oracle_p.name: _sha256_file(oracle_p), pred_p.name: _sha256_file(pred_p)}


def _exact_quota(w_h: np.ndarray, scores: np.ndarray, quota: float) -> np.ndarray:
    q = np.zeros(len(w_h), dtype=float)
    rem = float(quota)
    for h in np.argsort(-scores, kind="mergesort"):
        if rem <= 1e-15:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        take = min(1.0, rem / wh)
        q[h] = take
        rem -= take * wh
    return q


def _stopping_budget(w_h: np.ndarray, scores: np.ndarray, budget: float) -> np.ndarray:
    q = np.zeros(len(w_h), dtype=float)
    rem = float(budget)
    for h in np.argsort(-scores, kind="mergesort"):
        if rem <= 1e-15 or scores[h] <= 0.0:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        take = min(1.0, rem / wh)
        q[h] = take
        rem -= take * wh
    return q


def _exact_int_q(w_h: np.ndarray, scores: np.ndarray) -> np.ndarray:
    q_int = np.zeros(len(w_h), dtype=float)
    cum = 0.0
    for h in np.argsort(-scores, kind="mergesort"):
        if scores[h] <= 0.0:
            break
        wh = float(w_h[h])
        if wh <= 0.0:
            continue
        q_int[h] = max(0.0, 1.0 - cum - 0.5 * wh)
        cum += wh
    return q_int


def _cifar_identifiability_sweep(
    y: np.ndarray, P4070: np.ndarray, P5592: np.ndarray | None, *, expanded: bool
) -> dict[str, Any]:
    """Full 80-incumbent identifiability certificate sweep on Fold 0 training set (indices 2000..9999, n=8000).
    For each incumbent, holds fixed:
      - every incumbent-correct row (z_i = 0),
      - among incumbent errors, separately for each true class y in 0..9:
        * predicted-label counts (complete incumbent confusion matrix),
        * every partner's correct count on (Y=y, C_0=0) (complete class-conditional overlap matrix).
    Solves the exact LP max_{A^T z = 0, |z| <= 1} v^T z for the contrast v between the empirical optimal
    50%-quota policy and its runner-up on identical calls (separately per true class y, since constraints
    decompose cleanly by true class y!).
    """
    tr_idx = np.arange(2000, len(y))
    y_tr = y[tr_idx]
    P_tr = P4070[tr_idx]
    C_tr = (P_tr == y_tr[:, None]).astype(np.int8)
    n = len(tr_idx)
    M = P_tr.shape[1]

    extra_col = None
    if expanded and P5592 is not None:
        C_ext = (P5592[tr_idx] == y_tr[:, None]).astype(np.int8)
        best_e = int(np.argmax(C_ext.mean(axis=0)))
        extra_col = C_ext[:, best_e : best_e + 1]

    gaps_pp: list[float] = []
    unit_radii_pp: list[float] = []  # radius at delta = 1.0 (so radius(delta) = delta * unit_radius)
    regret_lb_050_pp: list[float] = []
    min_delta_rev: list[float | None] = []
    max_eq_resid = 0.0
    n_lps_solved = 0
    zero_radius_check_max = 0.0
    zero_radius_check_ran = False

    for inc in range(M):
        other = [j for j in range(M) if j != inc]
        Cp = C_tr[:, other]
        if extra_col is not None:
            Cp = np.hstack([Cp, extra_col])
        J = Cp.shape[1]
        c0 = C_tr[:, inc]
        h_tr = P_tr[:, inc]

        w_h = np.array([np.mean(h_tr == h) for h in range(10)], dtype=float)
        D_full = np.zeros((10, J), dtype=float)
        for h in range(10):
            hm = h_tr == h
            if np.any(hm):
                D_full[h] = (Cp[hm] - c0[hm, None]).mean(axis=0)

        order_j = np.argsort(-D_full, axis=1, kind="mergesort")
        best_j = order_j[:, 0]
        second_j = order_j[:, 1]
        scores = D_full[np.arange(10), best_j]
        q_h = _exact_quota(w_h, scores, 0.50)

        # Row-level payoff difference v_i = q[h_i] * (C_{best[h_i]} - C_{second[h_i]})
        b_col = Cp[np.arange(n), best_j[h_tr]].astype(float)
        s_col = Cp[np.arange(n), second_j[h_tr]].astype(float)
        v = q_h[h_tr] * (b_col - s_col)
        gap_pp = float(np.mean(v)) * 100.0

        # Decompose LP across true classes y in 0..9 on incumbent-error rows (c0 == 0)
        total_opt = 0.0
        for y_cls in range(10):
            idx = np.where((y_tr == y_cls) & (c0 == 0))[0]
            m_y = len(idx)
            if m_y == 0:
                continue
            v_y = v[idx]
            if np.all(np.abs(v_y) < 1e-15):
                continue
            # Constraints on z_idx:
            # 1) sum_{i: h_i == h} z_i = 0 for each h != y_cls (9 rows, includes sum z_i = 0)
            # 2) sum_i Cp[i, j] * z_i = 0 for each j in 0..J-1 (J rows)
            h_sub = h_tr[idx]
            h_rows = np.zeros((9, m_y), dtype=float)
            r_k = 0
            for h in range(10):
                if h == y_cls:
                    continue
                h_rows[r_k] = (h_sub == h).astype(float)
                r_k += 1
            A_eq = np.vstack([h_rows, Cp[idx].T.astype(float)])
            # Drop all-zero constraint rows for speed
            nz = np.any(A_eq != 0.0, axis=1)
            A_eq = csc_matrix(A_eq[nz])
            res = linprog(
                c=-v_y,
                A_eq=A_eq,
                b_eq=np.zeros(A_eq.shape[0], dtype=float),
                bounds=(-1.0, 1.0),
                method="highs",
            )
            if not res.success or res.fun is None or res.x is None:
                raise RuntimeError(f"LP failed for inc={inc}, y_cls={y_cls}, expanded={expanded}: {res.message}")
            n_lps_solved += 1
            eq_resid = float(np.max(np.abs(A_eq @ res.x)))
            if eq_resid > 1e-7:
                raise RuntimeError(f"Equality residual too large ({eq_resid}) for inc={inc}, y_cls={y_cls}")
            max_eq_resid = max(max_eq_resid, eq_resid)
            total_opt += max(0.0, float(-res.fun))

            # Non-circular zero-radius sanity check on inc == 27 (BOTH regimes!):
            # Build independent aligned cell-by-partner indicator columns 1{h_i == h} * Cp[i, j]
            # for the active cell-partner pairs (best_j[h], second_j[h]) without passing v_y directly.
            if inc == 27:
                zero_radius_check_ran = True
                aligned_rows = []
                for h in range(10):
                    if h == y_cls or q_h[h] <= 0.0:
                        continue
                    hm = (h_sub == h).astype(float)
                    if not np.any(hm):
                        continue
                    for j_act in (int(best_j[h]), int(second_j[h])):
                        aligned_rows.append(hm * Cp[idx, j_act].astype(float))
                if aligned_rows:
                    A_full = csc_matrix(np.vstack([A_eq.toarray(), np.vstack(aligned_rows)]))
                    res_chk = linprog(
                        c=-v_y,
                        A_eq=A_full,
                        b_eq=np.zeros(A_full.shape[0], dtype=float),
                        bounds=(-1.0, 1.0),
                        method="highs",
                    )
                    if not res_chk.success or res_chk.fun is None:
                        raise RuntimeError(f"Zero-radius check LP failed: {res_chk.message}")
                    zero_radius_check_max = max(zero_radius_check_max, abs(float(res_chk.fun)) / n * 100.0)

        unit_rad_pp = (total_opt / n) * 100.0
        gaps_pp.append(gap_pp)
        unit_radii_pp.append(unit_rad_pp)
        # At delta = 0.50: lower endpoint = gap_pp - 0.5 * unit_rad_pp; if < 0, strict reversal with R >= -lo / 2
        lo_050 = gap_pp - 0.5 * unit_rad_pp
        regret_lb_050_pp.append(max(0.0, -lo_050 / 2.0))
        if unit_rad_pp > 1e-12 and gap_pp > 1e-12:
            d_star = gap_pp / unit_rad_pp
            min_delta_rev.append(d_star if d_star <= 1.0 else None)
        else:
            min_delta_rev.append(0.0 if gap_pp <= 1e-12 and unit_rad_pp > 1e-12 else None)

    gaps_arr = np.array(gaps_pp)
    urad_arr = np.array(unit_radii_pp)
    rev_010 = int(np.sum(gaps_arr - 0.10 * urad_arr < -1e-9))
    rev_025 = int(np.sum(gaps_arr - 0.25 * urad_arr < -1e-9))
    rev_050 = int(np.sum(gaps_arr - 0.50 * urad_arr < -1e-9))
    rev_100 = int(np.sum(gaps_arr - 1.00 * urad_arr < -1e-9))
    d_stars = [d for d in min_delta_rev if d is not None]

    return {
        "regime": "expanded_plus_1_strong" if expanded else "original_79_partners",
        "n_incumbents": M,
        "n_train_rows": n,
        "n_lps_solved": n_lps_solved,
        "max_equality_residual": max_eq_resid,
        "mean_center_gap_pp": round(float(gaps_arr.mean()), 4),
        "mean_radius_at_delta_050_pp": round(float((0.50 * urad_arr).mean()), 4),
        "median_radius_at_delta_050_pp": round(float(np.median(0.50 * urad_arr)), 4),
        "strict_reversals": {
            "delta_010": rev_010,
            "delta_025": rev_025,
            "delta_050": rev_050,
            "delta_100": rev_100,
        },
        "zero_radius_incumbents": int(np.sum(urad_arr <= 1e-9)),
        "regret_lb_at_delta_050_pp": {
            "mean": round(float(np.mean(regret_lb_050_pp)), 4),
            "median": round(float(np.median(regret_lb_050_pp)), 4),
            "max": round(float(np.max(regret_lb_050_pp)), 4),
            "n_positive": int(np.sum(np.array(regret_lb_050_pp) > 1e-9)),
        },
        "min_delta_for_reversal_among_reversible": {
            "count": len(d_stars),
            "median": round(float(np.median(d_stars)), 4) if d_stars else None,
            "p25": round(float(np.percentile(d_stars, 25)), 4) if d_stars else None,
            "p75": round(float(np.percentile(d_stars, 75)), 4) if d_stars else None,
        },
        "incumbent_27_witness": {
            "center_gap_pp": round(float(gaps_pp[27]), 4),
            "delta_050_lo_pp": round(float(gaps_pp[27] - 0.50 * unit_radii_pp[27]), 4),
            "delta_050_hi_pp": round(float(gaps_pp[27] + 0.50 * unit_radii_pp[27]), 4),
            "regret_lb_050_pp": round(float(regret_lb_050_pp[27]), 4),
            "zero_radius_sanity_check_ran": zero_radius_check_ran,
            "zero_radius_sanity_check_pp": round(float(zero_radius_check_max), 12),
        },
        "per_incumbent_center_gap_pp": [round(float(x), 6) for x in gaps_pp],
        "per_incumbent_unit_radius_pp": [round(float(x), 6) for x in unit_radii_pp],
    }


def _eval_emocontext(data_dir: Path, *, seed: int = 2027, n_boot: int = 1000) -> dict[str, Any]:
    """Independent text replication on DS3Lab EmoContext (`emotion_detection`, 4 classes, 8 models).
    Follows the exact prespecified SHA-256 `second-opinion-v11/<idx>` 40% holdout protocol.
    """
    y, P, sha_map = _load_validated(data_dir, "emotion_detection", n_classes=4)
    N, M = P.shape
    K = 4

    # Prespecified deterministic SHA-256 40% holdout split
    hashes = [hashlib.sha256(f"second-opinion-v11/{i}".encode()).hexdigest() for i in range(N)]
    order = np.argsort(hashes, kind="mergesort")
    n_te = int(round(0.40 * N))
    te_idx = np.sort(order[:n_te])
    tr_idx = np.sort(order[n_te:])

    y_tr, y_te = y[tr_idx], y[te_idx]
    P_tr, P_te = P[tr_idx], P[te_idx]
    C_tr = (P_tr == y_tr[:, None]).astype(float)
    C_te = (P_te == y_te[:, None]).astype(float)

    methods = ("incumbent", "task_risk", "class_cond", "overlap_ctrl", "full_aligned", "same_calls_overlap")
    acc_50 = {m: np.zeros(n_te, dtype=float) for m in methods}
    integ_acc = {m: np.zeros(n_te, dtype=float) for m in ("task_risk", "class_cond", "overlap_ctrl", "full_aligned")}
    inc_50 = {m: np.zeros(M, dtype=float) for m in methods}
    gamma1_list: list[float] = []

    for inc in range(M):
        other = [j for j in range(M) if j != inc]
        Cp_tr, Cp_te = C_tr[:, other], C_te[:, other]
        J = Cp_tr.shape[1]
        c0_tr, c0_te = C_tr[:, inc], C_te[:, inc]
        h_tr, h_te = P_tr[:, inc], P_te[:, inc]

        w_tr = np.array([np.mean(h_tr == h) for h in range(K)], dtype=float)
        w_te = np.array([np.mean(h_te == h) for h in range(K)], dtype=float)
        p0_glob = float(c0_tr.mean())
        p0_h = np.array([c0_tr[h_tr == h].mean() if np.any(h_tr == h) else p0_glob for h in range(K)])
        p_j_glob = Cp_tr.mean(axis=0)

        D_risk = p_j_glob[None, :] - p0_h[:, None]

        rec_jy = np.zeros((K, J), dtype=float)
        for yc in range(K):
            ym = y_tr == yc
            rec_jy[yc] = Cp_tr[ym].mean(axis=0) if np.any(ym) else p_j_glob
        conf_hy = np.zeros((K, K), dtype=float)
        for h in range(K):
            hm = h_tr == h
            if np.any(hm):
                for yc in range(K):
                    conf_hy[h, yc] = np.mean(y_tr[hm] == yc)
        D_ci = (conf_hy @ rec_jy) - p0_h[:, None]

        p_j_yc = np.zeros((K, 2, J), dtype=float)
        for yc in range(K):
            for cv in (0, 1):
                m_yc = (y_tr == yc) & (c0_tr == cv)
                p_j_yc[yc, cv] = Cp_tr[m_yc].mean(axis=0) if np.any(m_yc) else rec_jy[yc]
        D_ov = np.zeros((K, J), dtype=float)
        for h in range(K):
            hm = h_tr == h
            if np.any(hm):
                acc_h = np.zeros(J, dtype=float)
                for yc in range(K):
                    cv = 1 if yc == h else 0
                    if conf_hy[h, yc] > 0.0:
                        acc_h += conf_hy[h, yc] * p_j_yc[yc, cv]
                D_ov[h] = acc_h - p0_h[h]
            else:
                D_ov[h] = p_j_glob - p0_glob

        D_full = np.zeros((K, J), dtype=float)
        for h in range(K):
            hm = h_tr == h
            if np.any(hm):
                D_full[h] = (Cp_tr[hm] - c0_tr[hm, None]).mean(axis=0)
            else:
                D_full[h] = p_j_glob - p0_glob

        g1, _ = menu_compression_gamma_k(w_tr, D_full, k=1, exact=True)
        gamma1_list.append(g1 * 100.0)

        bj_r = np.argmax(D_risk, axis=1)
        sc_r = D_risk[np.arange(K), bj_r]
        bj_c = np.argmax(D_ci, axis=1)
        sc_c = D_ci[np.arange(K), bj_c]
        bj_ov = np.argmax(D_ov, axis=1)
        sc_ov = D_ov[np.arange(K), bj_ov]
        bj_f = np.argmax(D_full, axis=1)
        sc_f = D_full[np.arange(K), bj_f]

        def _eval_te(q_h: np.ndarray, bj: np.ndarray) -> np.ndarray:
            q_i = q_h[h_te]
            p_i = Cp_te[np.arange(n_te), bj[h_te]]
            return (1.0 - q_i) * c0_te + q_i * p_i

        q_r = _stopping_budget(w_te, sc_r, 0.50)
        q_c = _stopping_budget(w_te, sc_c, 0.50)
        q_ov = _stopping_budget(w_te, sc_ov, 0.50)
        q_f = _stopping_budget(w_te, sc_f, 0.50)

        for m_name, vec in [
            ("incumbent", c0_te),
            ("task_risk", _eval_te(q_r, bj_r)),
            ("class_cond", _eval_te(q_c, bj_c)),
            ("overlap_ctrl", _eval_te(q_ov, bj_ov)),
            ("full_aligned", _eval_te(q_f, bj_f)),
            ("same_calls_overlap", _eval_te(q_f, bj_ov)),
        ]:
            acc_50[m_name] += vec / M
            inc_50[m_name][inc] = float(vec.mean())

        integ_acc["task_risk"] += _eval_te(_exact_int_q(w_te, sc_r), bj_r) / M
        integ_acc["class_cond"] += _eval_te(_exact_int_q(w_te, sc_c), bj_c) / M
        integ_acc["overlap_ctrl"] += _eval_te(_exact_int_q(w_te, sc_ov), bj_ov) / M
        integ_acc["full_aligned"] += _eval_te(_exact_int_q(w_te, sc_f), bj_f) / M

    rng = np.random.default_rng(seed)
    boot_idx = rng.integers(0, n_te, size=(n_boot, n_te))

    def _ci(a: np.ndarray, b: np.ndarray) -> dict[str, Any]:
        diff = (a - b) * 100.0
        b_m = diff[boot_idx].mean(axis=1)
        lo, hi = np.percentile(b_m, [2.5, 97.5])
        return {"mean_pp": round(float(diff.mean()), 4), "ci95_pp": [round(float(lo), 3), round(float(hi), 3)]}

    return {
        "n_total": N,
        "n_train": len(tr_idx),
        "n_test": n_te,
        "n_models": M,
        "n_classes": K,
        "sha256": sha_map,
        "gamma_1_mean_pp": round(float(np.mean(gamma1_list)), 4),
        "mean_acc_50pct": {m: round(float(acc_50[m].mean() * 100.0), 4) for m in methods},
        "full_minus_task_risk_50pct": _ci(acc_50["full_aligned"], acc_50["task_risk"]),
        "full_minus_class_cond_50pct": _ci(acc_50["full_aligned"], acc_50["class_cond"]),
        "full_minus_overlap_ctrl_50pct": _ci(acc_50["full_aligned"], acc_50["overlap_ctrl"]),
        "full_minus_same_calls_overlap_50pct": _ci(acc_50["full_aligned"], acc_50["same_calls_overlap"]),
        "exact_integrated_full_minus_overlap": _ci(integ_acc["full_aligned"], integ_acc["overlap_ctrl"]),
        "wins_50pct_vs_overlap": int(np.sum(inc_50["full_aligned"] > inc_50["overlap_ctrl"] + 1e-12)),
        "wins_50pct_vs_task_risk": int(np.sum(inc_50["full_aligned"] > inc_50["task_risk"] + 1e-12)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="ICML 2027 v11 Moonshot #1 & #4 runner.")
    parser.add_argument("--cifar-dir", type=Path, default=DEFAULT_CIFAR_DIR)
    parser.add_argument("--emo-dir", type=Path, default=DEFAULT_EMO_DIR)
    parser.add_argument("--out-json", type=Path, default=DEFAULT_OUT_JSON)
    args = parser.parse_args()

    y4070, P4070, _ = _load_validated(args.cifar_dir, "cifar10_4070", n_classes=10)
    y5592, P5592, _ = _load_validated(args.cifar_dir, "cifar10_5592", n_classes=10)
    assert np.array_equal(y4070, y5592)

    orig_cert = _cifar_identifiability_sweep(y4070, P4070, None, expanded=False)
    exp_cert = _cifar_identifiability_sweep(y4070, P4070, P5592, expanded=True)
    emo_res = _eval_emocontext(args.emo_dir)

    payload = {
        "meta": {
            "script": Path(__file__).name,
            "xroute_integer_upper_certificate_pp": 0.337439,
            "xroute_integer_fraction": "275688443383/81700233204480",
        },
        "moonshot1_cifar10_identifiability_original_79": orig_cert,
        "moonshot1_cifar10_identifiability_expanded_plus1": exp_cert,
        "moonshot4_emocontext_replication": emo_res,
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(payload, indent=2) + "\n")
    print("Wrote", args.out_json)
    print("CIFAR-10 Orig Identifiability:", json.dumps(orig_cert, indent=2))
    print("CIFAR-10 Exp  Identifiability:", json.dumps(exp_cert, indent=2))
    print("EmoContext Replication:", json.dumps(emo_res, indent=2))


if __name__ == "__main__":
    main()
