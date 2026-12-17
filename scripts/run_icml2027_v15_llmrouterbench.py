#!/usr/bin/env python3
"""v15.1 Track C: Pre-registered NPULH/LLMRouterBench 12-bit star test (with shared paired bootstrap,
full refit-inside-bootstrap, ridge challenger, call share moved, raw_output UTF-8 check) +
11-task disjoint double-centered Effective Routing Rank curve.

Set V15_LRB_DIR to override the default extracted archive directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
LRB_DIR = Path(os.environ.get("V15_LRB_DIR", str(REPO_ROOT / "data" / "llmrouterbench")))
TAR_PATH = LRB_DIR / "bench-release.tar.gz"
EXPECTED_SHA256 = "b79f8cde1a6f029c2efa663a3a3b6f7748defb22341fe59f328cebef6648c8f1"
OUT_JSON = REPO_ROOT / "docs" / "eval_results" / "icml2027_v15_llmrouterbench_dec2026.json"

INCUMBENT = "gemini-2.5-flash"
REPLACEMENTS = [
    "gemini-2.5-pro",
    "claude-sonnet-4",
    "gpt-5-chat",
    "gpt-5",
    "qwen3-235b-a22b-2507",
    "qwen3-235b-a22b-thinking-2507",
    "deepseek-v3-0324",
    "deepseek-v3.1-terminus",
    "deepseek-r1-0528",
    "glm-4.6",
    "kimi-k2-0905",
    "intern-s1",
]
ALL_13 = [INCUMBENT] + REPLACEMENTS

MODEL_FAMILY = {
    "gemini-2.5-flash": "google",
    "gemini-2.5-pro": "google",
    "claude-sonnet-4": "anthropic",
    "gpt-5-chat": "openai",
    "gpt-5": "openai",
    "qwen3-235b-a22b-2507": "qwen",
    "qwen3-235b-a22b-thinking-2507": "qwen",
    "deepseek-v3-0324": "deepseek",
    "deepseek-v3.1-terminus": "deepseek",
    "deepseek-r1-0528": "deepseek",
    "glm-4.6": "glm",
    "kimi-k2-0905": "kimi",
    "intern-s1": "intern",
}


def norm_stem(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def sha256_str(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def load_dataset_models(
    files_by_prefix: dict[str, list[Path]], prefix: str, models: list[str]
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for m in models:
        key = f"{prefix}/{m}"
        cands = sorted(files_by_prefix.get(key, []), key=lambda x: x.name)
        if not cands:
            continue
        raw = json.loads(cands[-1].read_text(encoding="utf-8"))
        out[m] = raw["records"] if isinstance(raw, dict) and "records" in raw else raw
    return out


def two_group_weights(is_long: np.ndarray, long_first: bool, quota_frac: float = 0.5) -> np.ndarray:
    n = len(is_long)
    w = np.zeros(n, dtype=float)
    if n == 0:
        return w
    i1 = np.where(is_long if long_first else ~is_long)[0]
    i2 = np.where(~is_long if long_first else is_long)[0]
    q = quota_frac * n
    if q <= len(i1):
        if len(i1) > 0:
            w[i1] = q / len(i1)
    else:
        if len(i1) > 0:
            w[i1] = 1.0
        if len(i2) > 0:
            w[i2] = (q - len(i1)) / len(i2)
    return w


def solve_equal_spend_two_cell(
    s_inc_a: float,
    s_inc_b: float,
    s_rep_a: float,
    s_rep_b: float,
    c_rep_a: float,
    c_rep_b: float,
    p_a: float,
    budget_extra: float,
) -> tuple[float, float]:
    p_b = 1.0 - p_a
    ga = s_rep_a - s_inc_a
    gb = s_rep_b - s_inc_b
    cells = []
    if ga > 0 and p_a > 0:
        cells.append(("a", ga / max(c_rep_a, 1e-12), p_a, c_rep_a))
    if gb > 0 and p_b > 0:
        cells.append(("b", gb / max(c_rep_b, 1e-12), p_b, c_rep_b))
    cells.sort(key=lambda t: t[1], reverse=True)
    x = {"a": 0.0, "b": 0.0}
    rem = budget_extra
    for name, _, prob, cost in cells:
        max_cost = prob * cost
        if max_cost <= 1e-15:
            x[name] = 1.0
        elif rem >= max_cost:
            x[name] = 1.0
            rem -= max_cost
        else:
            x[name] = max(0.0, min(1.0, rem / max_cost))
            rem = 0.0
    return x["a"], x["b"]


def fit_ridge_weights(
    X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, quota_frac: float = 0.5
) -> np.ndarray:
    """Simple 5-fold CV ridge regression on continuous features, escalating top-50% predicted gain."""
    mu = X_tr.mean(axis=0)
    sd = np.maximum(X_tr.std(axis=0), 1e-8)
    Z_tr = (X_tr - mu) / sd
    Z_te = (X_te - mu) / sd
    Z_tr_b = np.column_stack([np.ones(len(Z_tr)), Z_tr])
    Z_te_b = np.column_stack([np.ones(len(Z_te)), Z_te])
    d = Z_tr_b.shape[1]
    reg_mat = np.eye(d)
    reg_mat[0, 0] = 0.0  # do not penalize intercept

    best_lam = 10.0
    best_mse = float("inf")
    n = len(Z_tr_b)
    fold_ids = np.arange(n) % 5
    for lam in (0.1, 1.0, 10.0, 100.0, 1000.0):
        mse = 0.0
        for f in range(5):
            tr = fold_ids != f
            va = ~tr
            beta = np.linalg.solve(Z_tr_b[tr].T @ Z_tr_b[tr] + lam * reg_mat, Z_tr_b[tr].T @ y_tr[tr])
            pred = Z_tr_b[va] @ beta
            mse += float(np.sum((y_tr[va] - pred) ** 2))
        if mse < best_mse:
            best_mse = mse
            best_lam = lam
    beta = np.linalg.solve(Z_tr_b.T @ Z_tr_b + best_lam * reg_mat, Z_tr_b.T @ y_tr)
    pred_te = Z_te_b @ beta
    n_te = len(pred_te)
    order = np.argsort(-pred_te, kind="mergesort")
    q = quota_frac * n_te
    k_full = int(math.floor(q))
    rem = q - k_full
    w = np.zeros(n_te, dtype=float)
    w[order[:k_full]] = 1.0
    if rem > 0 and k_full < n_te:
        w[order[k_full]] = rem
    return w


def run_star_experiment(
    name: str,
    model_records: dict[str, list[dict[str, Any]]],
    use_utf8_bytes: bool = False,
    external_train_bits: dict[str, bool] | None = None,
    external_median: float | None = None,
    n_refit_boot: int = 400,
) -> dict[str, Any]:
    present = [m for m in ALL_13 if m in model_records]
    reps = [m for m in REPLACEMENTS if m in present]
    by_idx = {m: {r["index"]: r for r in model_records[m]} for m in present}
    common_ids = sorted(set.intersection(*(set(by_idx[m].keys()) for m in present)), key=lambda x: str(x))

    stems = [norm_stem(by_idx[INCUMBENT][cid].get("origin_query", "")) for cid in common_ids]
    unique_stems = sorted(set(stems), key=sha256_str)
    stem_to_id = {s: i for i, s in enumerate(unique_stems)}
    stem_ids = np.array([stem_to_id[s] for s in stems], dtype=int)
    half = len(unique_stems) // 2
    train_mask = stem_ids < half
    test_mask = ~train_mask

    scores = {m: np.array([float(by_idx[m][cid]["score"]) for cid in common_ids], dtype=float) for m in present}
    if max(float(np.max(v)) for v in scores.values()) > 1.5:
        scores = {m: v / 100.0 for m, v in scores.items()}
    costs = {m: np.array([float(by_idx[m][cid].get("cost", 0.0)) for cid in common_ids], dtype=float) for m in present}

    prompt_lens = np.array([float(by_idx[INCUMBENT][cid].get("prompt_tokens", 0.0)) for cid in common_ids], dtype=float)
    if use_utf8_bytes:
        inc_len = np.array(
            [
                len((by_idx[INCUMBENT][cid].get("raw_output") or by_idx[INCUMBENT][cid].get("prediction") or "").encode("utf-8"))
                for cid in common_ids
            ],
            dtype=float,
        )
    else:
        inc_len = np.array([float(by_idx[INCUMBENT][cid].get("completion_tokens", 0.0)) for cid in common_ids], dtype=float)

    med = float(np.median(inc_len[train_mask])) if external_median is None else external_median
    is_long = inc_len > med
    if int(np.sum(is_long[train_mask])) == 0 or int(np.sum(~is_long[train_mask])) == 0:
        return {"dataset": name, "feature": "utf8_bytes" if use_utf8_bytes else "completion_tokens", "degenerate_split": True}

    y_inc_tr, y_inc_te = scores[INCUMBENT][train_mask], scores[INCUMBENT][test_mask]
    long_tr, long_te = is_long[train_mask], is_long[test_mask]
    p_a_tr = float(np.mean(~long_tr))

    inc_short_tr = float(np.mean(y_inc_tr[~long_tr]))
    inc_long_tr = float(np.mean(y_inc_tr[long_tr]))
    risk_long_first = inc_long_tr < inc_short_tr

    panel_tr = np.mean([scores[m][train_mask] for m in present], axis=0)
    panel_long_first = float(np.mean(panel_tr[long_tr])) < float(np.mean(panel_tr[~long_tr]))

    X_feat = np.column_stack([prompt_lens, inc_len, np.log1p(np.maximum(prompt_lens, 0.0)), np.log1p(np.maximum(inc_len, 0.0))])
    X_tr, X_te = X_feat[train_mask], X_feat[test_mask]

    n_te = int(np.sum(test_mask))
    pair_results = []
    bits_map: dict[str, bool] = {}

    # Shared item-level diffs for paired cluster bootstrap
    diffs = {k: np.zeros(n_te, dtype=float) for k in ("unif", "risk", "long", "short", "panel", "ridge")}
    calls_moved_fracs = []
    bill_ratios = []
    total_spend_bill = 0.0
    total_blind_bill = 0.0

    for rep in reps:
        y_rep_tr, y_rep_te = scores[rep][train_mask], scores[rep][test_mask]
        c_rep_tr, c_rep_te = costs[rep][train_mask], costs[rep][test_mask]
        delta_tr = y_rep_tr - y_inc_tr
        delta_te = y_rep_te - y_inc_te

        gain_long_tr = float(np.mean(delta_tr[long_tr]))
        gain_short_tr = float(np.mean(delta_tr[~long_tr]))
        star_long_first = (gain_long_tr > gain_short_tr) if external_train_bits is None else external_train_bits[rep]
        bits_map[rep] = bool(star_long_first)

        w_star = two_group_weights(long_te, star_long_first, 0.5)
        w_risk = two_group_weights(long_te, risk_long_first, 0.5)
        w_long = two_group_weights(long_te, True, 0.5)
        w_short = two_group_weights(long_te, False, 0.5)
        w_panel = two_group_weights(long_te, panel_long_first, 0.5)
        w_ridge = fit_ridge_weights(X_tr, delta_tr, X_te, 0.5) if external_train_bits is None else np.full(n_te, 0.5)

        gain_long_te = float(np.mean(delta_te[long_te]))
        gain_short_te = float(np.mean(delta_te[~long_te]))
        w_oracle = two_group_weights(long_te, gain_long_te > gain_short_te, 0.5)

        def acc(w: np.ndarray) -> float:
            return float(np.mean(y_inc_te + w * delta_te))

        acc_star = acc(w_star)
        acc_unif = acc(np.full(n_te, 0.5))
        acc_risk = acc(w_risk)
        acc_long = acc(w_long)
        acc_short = acc(w_short)
        acc_panel = acc(w_panel)
        acc_ridge = acc(w_ridge)
        acc_oracle = acc(w_oracle)

        diffs["unif"] += (w_star - 0.5) * delta_te / len(reps)
        diffs["risk"] += (w_star - w_risk) * delta_te / len(reps)
        diffs["long"] += (w_star - w_long) * delta_te / len(reps)
        diffs["short"] += (w_star - w_short) * delta_te / len(reps)
        diffs["panel"] += (w_star - w_panel) * delta_te / len(reps)
        diffs["ridge"] += (w_star - w_ridge) * delta_te / len(reps)
        calls_moved_fracs.append(float(0.5 * np.mean(np.abs(w_star - 0.5)) / 0.5))

        # Separate cost-aware two-cell stopping policy (same expected training spend as 50% blind)
        budget_tr = 0.5 * float(np.mean(c_rep_tr))
        xa, xb = solve_equal_spend_two_cell(
            float(np.mean(y_inc_tr[~long_tr])),
            float(np.mean(y_inc_tr[long_tr])),
            float(np.mean(y_rep_tr[~long_tr])),
            float(np.mean(y_rep_tr[long_tr])),
            float(np.mean(c_rep_tr[~long_tr])),
            float(np.mean(c_rep_tr[long_tr])),
            p_a_tr,
            budget_tr,
        )
        w_spend = np.where(long_te, xb, xa)
        acc_spend = acc(w_spend)
        bill_spend = float(np.mean(costs[INCUMBENT][test_mask] + w_spend * c_rep_te))
        blind_p = 0.5 if float(np.mean(delta_tr)) > 0 else 0.0
        acc_blind_spend = acc(np.full(n_te, blind_p))
        bill_blind_spend = float(np.mean(costs[INCUMBENT][test_mask] + blind_p * c_rep_te))
        total_spend_bill += bill_spend
        total_blind_bill += bill_blind_spend
        if bill_blind_spend > 0:
            bill_ratios.append(bill_spend / bill_blind_spend - 1.0)

        pair_results.append(
            {
                "replacement": rep,
                "star_long_first": bool(star_long_first),
                "oracle_long_first": bool(gain_long_te > gain_short_te),
                "matched_oracle": bool(star_long_first == (gain_long_te > gain_short_te)),
                "differs_from_risk": bool(star_long_first != risk_long_first),
                "delta_vs_unif_pp": 100.0 * (acc_star - acc_unif),
                "delta_vs_risk_pp": 100.0 * (acc_star - acc_risk),
                "delta_vs_long_pp": 100.0 * (acc_star - acc_long),
                "delta_vs_short_pp": 100.0 * (acc_star - acc_short),
                "delta_vs_panel_pp": 100.0 * (acc_star - acc_panel),
                "delta_vs_ridge_pp": 100.0 * (acc_star - acc_ridge),
                "equal_spend_delta_pp": 100.0 * (acc_spend - acc_blind_spend),
                "equal_spend_bill_diff_pct": 100.0 * (bill_spend / bill_blind_spend - 1.0) if bill_blind_spend > 0 else 0.0,
            }
        )

    # 1. Shared paired test-only cluster bootstrap (2,000 draws, IDENTICAL indices across all controls!)
    te_stems = stem_ids[test_mask]
    uniq_te, inv_te = np.unique(te_stems, return_inverse=True)
    n_c_te = len(uniq_te)
    rng = np.random.default_rng(20261217)
    n_boot = 2000
    boot_idx = rng.integers(0, n_c_te, size=(n_boot, n_c_te))
    c_cnts_te = np.bincount(inv_te)
    denom_te = np.sum(c_cnts_te[boot_idx], axis=1)

    test_only_cis = {}
    for k, vec in diffs.items():
        cs = np.bincount(inv_te, weights=vec)
        means = 100.0 * np.sum(cs[boot_idx], axis=1) / denom_te
        test_only_cis[k] = [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]

    # 2. Full refit-inside-bootstrap (resampling train stems AND test stems jointly, rebuilding median & bits!)
    refit_cis = {}
    if external_train_bits is None and n_refit_boot > 0:
        tr_stems = stem_ids[train_mask]
        uniq_tr, inv_tr = np.unique(tr_stems, return_inverse=True)
        n_c_tr = len(uniq_tr)
        # Pre-group indices by cluster for fast resampling
        tr_groups = [np.where(inv_tr == c)[0] for c in range(n_c_tr)]
        te_groups = [np.where(inv_te == c)[0] for c in range(n_c_te)]
        inc_len_tr = inc_len[train_mask]
        inc_len_te = inc_len[test_mask]
        deltas_tr_mat = np.stack([scores[r][train_mask] - y_inc_tr for r in reps], axis=0)
        deltas_te_mat = np.stack([scores[r][test_mask] - y_inc_te for r in reps], axis=0)

        rng_rf = np.random.default_rng(20261219)
        rf_unif, rf_risk = [], []
        for _ in range(n_refit_boot):
            tr_c = rng_rf.integers(0, n_c_tr, size=n_c_tr)
            te_c = rng_rf.integers(0, n_c_te, size=n_c_te)
            tr_i = np.concatenate([tr_groups[c] for c in tr_c])
            te_i = np.concatenate([te_groups[c] for c in te_c])
            m_b = float(np.median(inc_len_tr[tr_i]))
            lt_b = inc_len_tr[tr_i] > m_b
            le_b = inc_len_te[te_i] > m_b
            if np.sum(lt_b) == 0 or np.sum(~lt_b) == 0:
                continue
            r_lf = float(np.mean(y_inc_tr[tr_i][lt_b])) < float(np.mean(y_inc_tr[tr_i][~lt_b]))
            w_r_b = two_group_weights(le_b, r_lf, 0.5)
            du, dr = 0.0, 0.0
            for ri in range(len(reps)):
                d_tr = deltas_tr_mat[ri, tr_i]
                d_te = deltas_te_mat[ri, te_i]
                lf = float(np.mean(d_tr[lt_b])) > float(np.mean(d_tr[~lt_b]))
                w_s_b = two_group_weights(le_b, lf, 0.5)
                du += float(np.mean((w_s_b - 0.5) * d_te))
                dr += float(np.mean((w_s_b - w_r_b) * d_te))
            rf_unif.append(100.0 * du / len(reps))
            rf_risk.append(100.0 * dr / len(reps))
        refit_cis["unif"] = [float(np.percentile(rf_unif, 2.5)), float(np.percentile(rf_unif, 97.5))]
        refit_cis["risk"] = [float(np.percentile(rf_risk, 2.5)), float(np.percentile(rf_risk, 97.5))]

    return {
        "dataset": name,
        "feature": "utf8_bytes_raw_output" if use_utf8_bytes else "completion_tokens",
        "n_common": len(common_ids),
        "n_unique_stems": len(unique_stems),
        "n_train": int(np.sum(train_mask)),
        "n_test": int(np.sum(test_mask)),
        "train_median_cutoff": med,
        "risk_long_first": bool(risk_long_first),
        "panel_long_first": bool(panel_long_first),
        "n_star_long_first": sum(1 for r in pair_results if r["star_long_first"]),
        "n_star_short_first": sum(1 for r in pair_results if not r["star_long_first"]),
        "n_matched_oracle": sum(1 for r in pair_results if r["matched_oracle"]),
        "n_differs_from_risk": sum(1 for r in pair_results if r["differs_from_risk"]),
        "mean_calls_moved_frac": float(np.mean(calls_moved_fracs)),
        "mean_delta_vs_unif_pp": float(np.mean([r["delta_vs_unif_pp"] for r in pair_results])),
        "mean_delta_vs_risk_pp": float(np.mean([r["delta_vs_risk_pp"] for r in pair_results])),
        "mean_delta_vs_long_pp": float(np.mean([r["delta_vs_long_pp"] for r in pair_results])),
        "mean_delta_vs_short_pp": float(np.mean([r["delta_vs_short_pp"] for r in pair_results])),
        "mean_delta_vs_panel_pp": float(np.mean([r["delta_vs_panel_pp"] for r in pair_results])),
        "mean_delta_vs_ridge_pp": float(np.mean([r["delta_vs_ridge_pp"] for r in pair_results])),
        "worst_loss_vs_unif_pp": float(np.min([r["delta_vs_unif_pp"] for r in pair_results])),
        "test_only_cis_pp": test_only_cis,
        "refit_cis_pp": refit_cis,
        "mean_equal_spend_delta_pp": float(np.mean([r["equal_spend_delta_pp"] for r in pair_results])),
        "mean_equal_spend_bill_diff_pct": 100.0 * float(np.mean(bill_ratios)) if bill_ratios else 0.0,
        "pooled_equal_spend_bill_diff_pct": 100.0 * (total_spend_bill / total_blind_bill - 1.0) if total_blind_bill > 0 else 0.0,
        "bits_map": bits_map,
        "pairs": pair_results,
    }


def run_disjoint_double_centered_rank(files_by_prefix: dict[str, list[Path]]) -> dict[str, Any]:
    """11 disjoint flagship tasks (excluding aggregate arenahard), global stem hash split (0 leakage),
    and double-centered SVD P_M S P_H matching Proposition 1."""
    candidate_prefixes = sorted(
        {
            p.rsplit("/", 1)[0]
            for p in files_by_prefix
            if all(f"{p.rsplit('/', 1)[0]}/{m}" in files_by_prefix for m in ALL_13)
        }
    )
    filtered = []
    for p in candidate_prefixes:
        if "subset_500" in p and p.replace("subset_500", "test") in candidate_prefixes:
            continue
        # Exclude aggregate arenahard (union of arenahard_coding/creative_writing/math)
        if p == "bench-release/arenahard":
            continue
        filtered.append(p)

    # First pass: collect ALL normalized stems globally so no stem ever crosses train/test across tasks!
    all_global_stems: set[str] = set()
    loaded_tasks = []
    for pref in filtered:
        recs = load_dataset_models(files_by_prefix, pref, ALL_13)
        by_idx = {m: {r["index"]: r for r in recs[m]} for m in ALL_13}
        common = sorted(set.intersection(*(set(by_idx[m].keys()) for m in ALL_13)), key=lambda x: str(x))
        stems = [norm_stem(by_idx[INCUMBENT][cid].get("origin_query", str(cid))) for cid in common]
        all_global_stems.update(stems)
        loaded_tasks.append((pref, by_idx, common, stems))

    # Global hash split (bit 0 of sha256(stem) -> 0=train, 1=test; strictly disjoint across all tasks!)
    M = len(ALL_13)
    H = len(loaded_tasks)
    S_tr = np.zeros((M, H), dtype=float)
    S_te = np.zeros((M, H), dtype=float)
    ds_sizes = []

    for h_idx, (pref, by_idx, common, stems) in enumerate(loaded_tasks):
        tr_mask = np.array([(int(sha256_str(s)[:8], 16) % 2) == 0 for s in stems], dtype=bool)
        te_mask = ~tr_mask
        ds_sizes.append({"dataset": pref, "n_common": len(common), "n_train": int(np.sum(tr_mask)), "n_test": int(np.sum(te_mask))})
        for m_idx, m in enumerate(ALL_13):
            arr = np.array([float(by_idx[m][cid]["score"]) for cid in common], dtype=float)
            if np.max(arr) > 1.5:
                arr = arr / 100.0
            S_tr[m_idx, h_idx] = float(np.mean(arr[tr_mask]))
            S_te[m_idx, h_idx] = float(np.mean(arr[te_mask]))

    # Double-centered matrix C = P_M S_tr P_H (matching Proposition 1!)
    row_mean = S_tr.mean(axis=1, keepdims=True)
    col_mean = S_tr.mean(axis=0, keepdims=True)
    grand = float(S_tr.mean())
    C_tr = S_tr - row_mean - col_mean + grand
    U, svals, Vt = np.linalg.svd(C_tr, full_matrices=False)
    total_var = float(np.sum(svals**2))

    def eval_multi_group_from_hat(S_hat: np.ndarray) -> dict[str, float]:
        reg_all, reg_within, reg_cross, gains, oracles = [], [], [], [], []
        for i in range(M):
            for j in range(M):
                if i == j:
                    continue
                hat_g = S_hat[j] - S_hat[i]
                true_g = S_te[j] - S_te[i]
                order_hat = np.argsort(-hat_g, kind="mergesort")
                order_true = np.argsort(-true_g, kind="mergesort")
                k_full = H // 2
                rem = 0.5 * H - k_full
                w_hat = np.zeros(H)
                w_hat[order_hat[:k_full]] = 1.0
                if rem > 0:
                    w_hat[order_hat[k_full]] = rem
                w_true = np.zeros(H)
                w_true[order_true[:k_full]] = 1.0
                if rem > 0:
                    w_true[order_true[k_full]] = rem
                g_hat = float(np.mean((w_hat - 0.5) * true_g))
                g_true = float(np.mean((w_true - 0.5) * true_g))
                reg = 100.0 * (g_true - g_hat)
                reg_all.append(reg)
                gains.append(100.0 * g_hat)
                oracles.append(100.0 * g_true)
                if MODEL_FAMILY[ALL_13[i]] == MODEL_FAMILY[ALL_13[j]]:
                    reg_within.append(reg)
                else:
                    reg_cross.append(reg)
        return {
            "mean_regret_all_pp": float(np.mean(reg_all)),
            "mean_regret_within_pp": float(np.mean(reg_within)),
            "mean_regret_cross_pp": float(np.mean(reg_cross)),
            "mean_gain_vs_unif_pp": float(np.mean(gains)),
            "mean_oracle_gain_pp": float(np.mean(oracles)),
        }

    # Incumbent-risk baseline
    risk_all, risk_within, risk_cross = [], [], []
    for i in range(M):
        for j in range(M):
            if i == j:
                continue
            order_risk = np.argsort(S_tr[i], kind="mergesort")
            true_g = S_te[j] - S_te[i]
            order_true = np.argsort(-true_g, kind="mergesort")
            k_full = H // 2
            rem = 0.5 * H - k_full
            w_r = np.zeros(H)
            w_r[order_risk[:k_full]] = 1.0
            if rem > 0:
                w_r[order_risk[k_full]] = rem
            w_t = np.zeros(H)
            w_t[order_true[:k_full]] = 1.0
            if rem > 0:
                w_t[order_true[k_full]] = rem
            reg = 100.0 * float(np.mean((w_t - w_r) * true_g))
            risk_all.append(reg)
            if MODEL_FAMILY[ALL_13[i]] == MODEL_FAMILY[ALL_13[j]]:
                risk_within.append(reg)
            else:
                risk_cross.append(reg)

    curve = []
    # Rank r=0 (additive / uniform: all contrasts = 0)
    max_r = min(M - 1, H - 1)
    for r in range(1, max_r + 1):
        C_hat = (U[:, :r] * svals[:r]) @ Vt[:r, :]
        S_hat = row_mean + col_mean - grand + C_hat
        stats = eval_multi_group_from_hat(S_hat)
        stats["interaction_rank_r"] = r
        stats["interaction_var_explained"] = float(np.sum(svals[:r] ** 2) / total_var) if total_var > 0 else 1.0
        curve.append(stats)

    return {
        "n_models": M,
        "n_datasets": H,
        "centering": "double_centered_P_M_S_P_H",
        "split_rule": "global_sha256_stem_parity_zero_cross_task_leakage",
        "datasets": ds_sizes,
        "incumbent_risk_regret_all_pp": float(np.mean(risk_all)),
        "incumbent_risk_regret_within_pp": float(np.mean(risk_within)),
        "incumbent_risk_regret_cross_pp": float(np.mean(risk_cross)),
        "rank_curve": curve,
    }


def main() -> None:
    actual_sha = None
    if TAR_PATH.exists():
        h = hashlib.sha256()
        with open(TAR_PATH, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        actual_sha = h.hexdigest()
        assert actual_sha == EXPECTED_SHA256, f"SHA mismatch: {actual_sha} != {EXPECTED_SHA256}"

    files_by_prefix: dict[str, list[Path]] = {}
    for p in (LRB_DIR / "bench-release").rglob("*.json"):
        rel = p.relative_to(LRB_DIR).as_posix()
        pref = rel.rsplit("/", 1)[0]
        files_by_prefix.setdefault(pref, []).append(p)

    sqa_recs = load_dataset_models(files_by_prefix, "bench-release/simpleqa/test", ALL_13)
    hle_recs = load_dataset_models(files_by_prefix, "bench-release/hle/test", ALL_13)

    res_sqa = run_star_experiment("simpleqa/test", sqa_recs, use_utf8_bytes=False)
    res_sqa_bytes = run_star_experiment("simpleqa/test", sqa_recs, use_utf8_bytes=True, n_refit_boot=0)
    res_hle = run_star_experiment("hle/test", hle_recs, use_utf8_bytes=False)
    res_hle_transport = run_star_experiment(
        "hle/test (transported from SimpleQA)",
        hle_recs,
        use_utf8_bytes=False,
        external_train_bits=res_sqa["bits_map"],
        external_median=res_sqa["train_median_cutoff"],
        n_refit_boot=0,
    )
    res_rank = run_disjoint_double_centered_rank(files_by_prefix)

    payload = {
        "archive_sha256": actual_sha,
        "protocol_commit": "78c38fe",
        "simpleqa_star_tokens": res_sqa,
        "simpleqa_star_utf8_bytes": res_sqa_bytes,
        "hle_star_tokens": res_hle,
        "hle_transport_from_simpleqa": res_hle_transport,
        "effective_routing_rank_11task_double_centered": res_rank,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2, allow_nan=False))
    print("Wrote", OUT_JSON)
    for k in ["simpleqa_star_tokens", "simpleqa_star_utf8_bytes", "hle_star_tokens", "hle_transport_from_simpleqa"]:
        r = payload[k]
        if r.get("degenerate_split"):
            print(f"{k}: degenerate_split")
            continue
        print(
            f"{k}: matched={r['n_matched_oracle']}/12 long={r['n_star_long_first']}/12 "
            f"vs_unif={r['mean_delta_vs_unif_pp']:+.3f}pp testCI={r['test_only_cis_pp']['unif']} refitCI={r['refit_cis_pp'].get('unif')} | "
            f"vs_risk={r['mean_delta_vs_risk_pp']:+.3f}pp testCI={r['test_only_cis_pp']['risk']} refitCI={r['refit_cis_pp'].get('risk')} | "
            f"vs_ridge={r['mean_delta_vs_ridge_pp']:+.3f}pp worst={r['worst_loss_vs_unif_pp']:+.3f}pp "
            f"moved={100*r['mean_calls_moved_frac']:.1f}% eq_spend={r['mean_equal_spend_delta_pp']:+.3f}pp (bill {r['mean_equal_spend_bill_diff_pct']:+.2f}%)"
        )
    rd = payload["effective_routing_rank_11task_double_centered"]
    print(f"\n=== 11-TASK DOUBLE-CENTERED INTERACTION RANK (M={rd['n_models']}, H={rd['n_datasets']}) ===")
    print(f"Incumbent-risk regret: all={rd['incumbent_risk_regret_all_pp']:.3f}pp within={rd['incumbent_risk_regret_within_pp']:.3f}pp cross={rd['incumbent_risk_regret_cross_pp']:.3f}pp")
    for row in rd["rank_curve"][:6]:
        print(
            f"  r={row['interaction_rank_r']}: int_var={100*row['interaction_var_explained']:.1f}% "
            f"all={row['mean_regret_all_pp']:.3f}pp within={row['mean_regret_within_pp']:.3f}pp cross={row['mean_regret_cross_pp']:.3f}pp "
            f"(gain={row['mean_gain_vs_unif_pp']:.3f}/{row['mean_oracle_gain_pp']:.3f}pp)"
        )


if __name__ == "__main__":
    main()
