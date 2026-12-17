#!/usr/bin/env python3
"""v15 Track C: Pre-registered NPULH/LLMRouterBench 12-bit star test + rank-d Effective Routing Dimension.

Protocol committed at 78c38fe before inspecting any score columns:
docs/eval_results/v15_llmrouterbench_protocol.md
"""

from __future__ import annotations

import hashlib
import json
import math
import tarfile
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np

TAR_PATH = Path("/Users/abrichr/oa/scratch/v15_data/llmrouterbench/bench-release.tar.gz")
EXTRACT_ROOT = Path("/Users/abrichr/oa/scratch/v15_data/llmrouterbench")
EXPECTED_SHA256 = "b79f8cde1a6f029c2efa663a3a3b6f7748defb22341fe59f328cebef6648c8f1"
OUT_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/icml2027_v15_llmrouterbench_dec2026.json"
)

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
    s = unicodedata.normalize("NFC", text or "")
    return " ".join(s.split())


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


def eval_two_group_alloc(
    y_inc: np.ndarray, y_rep: np.ndarray, is_long: np.ndarray, order_long_first: bool, quota_frac: float = 0.5
) -> float:
    """Exact expected accuracy at exact quota Q = quota_frac * N under uniform sampling within partial group."""
    n = len(y_inc)
    if n == 0:
        return 0.0
    q = quota_frac * n
    idx_first = np.where(is_long if order_long_first else ~is_long)[0]
    idx_second = np.where(~is_long if order_long_first else is_long)[0]
    n1 = len(idx_first)
    n2 = len(idx_second)
    w = np.zeros(n, dtype=float)
    if q <= n1:
        if n1 > 0:
            w[idx_first] = q / n1
    else:
        if n1 > 0:
            w[idx_first] = 1.0
        rem = q - n1
        if n2 > 0:
            w[idx_second] = rem / n2
    return float(np.mean(y_inc + w * (y_rep - y_inc)))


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
    """Maximize p_a*x_a*(s_rep_a - s_inc_a) + (1-p_a)*x_b*(s_rep_b - s_inc_b)
    subject to p_a*x_a*c_rep_a + (1-p_a)*x_b*c_rep_b <= budget_extra, x_a, x_b in [0,1]."""
    p_b = 1.0 - p_a
    ga = s_rep_a - s_inc_a
    gb = s_rep_b - s_inc_b
    # Greedy by gain per unit cost (allow stopping if gain <= 0)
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


def run_star_experiment(
    name: str,
    model_records: dict[str, list[dict[str, Any]]],
    use_utf8_bytes: bool = False,
    external_train_bits: dict[str, bool] | None = None,
    external_median: float | None = None,
) -> dict[str, Any]:
    present = [m for m in ALL_13 if m in model_records]
    if INCUMBENT not in present:
        return {"error": f"Incumbent {INCUMBENT} missing in {name}", "present": present}
    reps = [m for m in REPLACEMENTS if m in present]

    # Index by record index
    by_idx: dict[str, dict[Any, dict[str, Any]]] = {}
    for m in present:
        by_idx[m] = {r["index"]: r for r in model_records[m]}
    common_ids = sorted(set.intersection(*(set(by_idx[m].keys()) for m in present)), key=lambda x: str(x))

    # Verify origin_query equality & cluster stems
    stems = []
    for cid in common_ids:
        q0 = norm_stem(by_idx[INCUMBENT][cid].get("origin_query", ""))
        stems.append(q0)
    unique_stems = sorted(set(stems), key=sha256_str)
    half = len(unique_stems) // 2
    train_stems = set(unique_stems[:half])

    train_mask = np.array([s in train_stems for s in stems], dtype=bool)
    test_mask = ~train_mask
    stem_ids = np.array([unique_stems.index(s) for s in stems], dtype=int)

    # Extract arrays
    scores = {m: np.array([float(by_idx[m][cid]["score"]) for cid in common_ids], dtype=float) for m in present}
    # Normalize score scale if 0..100
    max_s = max(float(np.max(v)) for v in scores.values())
    if max_s > 1.5:
        scores = {m: v / 100.0 for m, v in scores.items()}

    costs = {m: np.array([float(by_idx[m][cid].get("cost", 0.0)) for cid in common_ids], dtype=float) for m in present}
    if use_utf8_bytes:
        inc_len = np.array(
            [len((by_idx[INCUMBENT][cid].get("prediction") or "").encode("utf-8")) for cid in common_ids], dtype=float
        )
    else:
        inc_len = np.array(
            [float(by_idx[INCUMBENT][cid].get("completion_tokens", 0.0)) for cid in common_ids], dtype=float
        )

    med = float(np.median(inc_len[train_mask])) if external_median is None else external_median
    is_long = inc_len > med

    y_inc_tr, y_inc_te = scores[INCUMBENT][train_mask], scores[INCUMBENT][test_mask]
    long_tr, long_te = is_long[train_mask], is_long[test_mask]
    p_a_tr = float(np.mean(~long_tr))
    p_a_te = float(np.mean(~long_te))

    # Incumbent-risk direction on train: escalate lower incumbent-score group first
    inc_short_tr = float(np.mean(y_inc_tr[~long_tr]))
    inc_long_tr = float(np.mean(y_inc_tr[long_tr]))
    risk_long_first = inc_long_tr < inc_short_tr

    # Panel mean direction on train: escalate lower panel-mean group first
    panel_tr = np.mean([scores[m][train_mask] for m in present], axis=0)
    panel_long_first = float(np.mean(panel_tr[long_tr])) < float(np.mean(panel_tr[~long_tr]))

    pair_results = []
    bits_map: dict[str, bool] = {}

    # Per-test-item diffs for paired cluster bootstrap
    n_te = int(np.sum(test_mask))
    item_star_vs_unif = np.zeros(n_te, dtype=float)
    item_star_vs_risk = np.zeros(n_te, dtype=float)
    item_star_vs_long = np.zeros(n_te, dtype=float)
    item_star_vs_short = np.zeros(n_te, dtype=float)

    for rep in reps:
        y_rep_tr, y_rep_te = scores[rep][train_mask], scores[rep][test_mask]
        c_rep_tr, c_rep_te = costs[rep][train_mask], costs[rep][test_mask]

        # Contrast on train: (s_rep_long - s_inc_long) vs (s_rep_short - s_inc_short)
        gain_long_tr = float(np.mean(y_rep_tr[long_tr] - y_inc_tr[long_tr]))
        gain_short_tr = float(np.mean(y_rep_tr[~long_tr] - y_inc_tr[~long_tr]))
        star_long_first = (gain_long_tr > gain_short_tr) if external_train_bits is None else external_train_bits[rep]
        bits_map[rep] = bool(star_long_first)

        # Held-out accuracies at 50% quota
        acc_unif = float(np.mean(0.5 * y_inc_te + 0.5 * y_rep_te))
        acc_star = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, star_long_first, 0.5)
        acc_risk = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, risk_long_first, 0.5)
        acc_long = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, True, 0.5)
        acc_short = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, False, 0.5)
        acc_panel = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, panel_long_first, 0.5)

        # Hindsight oracle on test
        gain_long_te = float(np.mean(y_rep_te[long_te] - y_inc_te[long_te]))
        gain_short_te = float(np.mean(y_rep_te[~long_te] - y_inc_te[~long_te]))
        acc_oracle = eval_two_group_alloc(y_inc_te, y_rep_te, long_te, gain_long_te > gain_short_te, 0.5)

        # Item-level weights for bootstrap
        def weights_vec(lf: bool) -> np.ndarray:
            w = np.zeros(n_te, dtype=float)
            i1 = np.where(long_te if lf else ~long_te)[0]
            i2 = np.where(~long_te if lf else long_te)[0]
            q = 0.5 * n_te
            if q <= len(i1):
                w[i1] = q / len(i1)
            else:
                w[i1] = 1.0
                w[i2] = (q - len(i1)) / len(i2)
            return w

        w_star = weights_vec(star_long_first)
        w_risk = weights_vec(risk_long_first)
        w_long = weights_vec(True)
        w_short = weights_vec(False)
        delta_y = y_rep_te - y_inc_te
        item_star_vs_unif += (w_star - 0.5) * delta_y / len(reps)
        item_star_vs_risk += (w_star - w_risk) * delta_y / len(reps)
        item_star_vs_long += (w_star - w_long) * delta_y / len(reps)
        item_star_vs_short += (w_star - w_short) * delta_y / len(reps)

        # Equal-spend money check (budget = 50% blind replacement spend on train)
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
        acc_spend = float(np.mean(y_inc_te + w_spend * delta_y))
        bill_spend = float(np.mean(costs[INCUMBENT][test_mask] + w_spend * c_rep_te))
        # Best blind mixture at same training spend
        blind_p = 0.5 if float(np.mean(y_rep_tr - y_inc_tr)) > 0 else 0.0
        acc_blind_spend = float(np.mean(y_inc_te + blind_p * delta_y))
        bill_blind_spend = float(np.mean(costs[INCUMBENT][test_mask] + blind_p * c_rep_te))

        pair_results.append(
            {
                "replacement": rep,
                "star_long_first": bool(star_long_first),
                "oracle_long_first": bool(gain_long_te > gain_short_te),
                "matched_oracle": bool(star_long_first == (gain_long_te > gain_short_te)),
                "differs_from_risk": bool(star_long_first != risk_long_first),
                "acc_incumbent": float(np.mean(y_inc_te)),
                "acc_replacement": float(np.mean(y_rep_te)),
                "acc_unif": acc_unif,
                "acc_star": acc_star,
                "acc_risk": acc_risk,
                "acc_long": acc_long,
                "acc_short": acc_short,
                "acc_panel": acc_panel,
                "acc_oracle": acc_oracle,
                "delta_vs_unif_pp": 100.0 * (acc_star - acc_unif),
                "delta_vs_risk_pp": 100.0 * (acc_star - acc_risk),
                "delta_vs_long_pp": 100.0 * (acc_star - acc_long),
                "delta_vs_short_pp": 100.0 * (acc_star - acc_short),
                "equal_spend_acc_pp": 100.0 * acc_spend,
                "equal_spend_blind_acc_pp": 100.0 * acc_blind_spend,
                "equal_spend_delta_pp": 100.0 * (acc_spend - acc_blind_spend),
                "equal_spend_bill": bill_spend,
                "equal_spend_blind_bill": bill_blind_spend,
            }
        )

    # Conditional test-only cluster bootstrap (2,000 resamples over unique test stems)
    te_stems = stem_ids[test_mask]
    uniq_te, inv = np.unique(te_stems, return_inverse=True)
    rng = np.random.default_rng(20261217)
    n_boot = 2000

    def boot_ci(vec: np.ndarray) -> list[float]:
        # Aggregate by stem cluster
        cluster_sums = np.bincount(inv, weights=vec)
        cluster_cnts = np.bincount(inv)
        n_c = len(uniq_te)
        idx = rng.integers(0, n_c, size=(n_boot, n_c))
        means = 100.0 * np.sum(cluster_sums[idx], axis=1) / np.sum(cluster_cnts[idx], axis=1)
        return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]

    return {
        "dataset": name,
        "feature": "utf8_bytes" if use_utf8_bytes else "completion_tokens",
        "n_common": len(common_ids),
        "n_unique_stems": len(unique_stems),
        "n_train": int(np.sum(train_mask)),
        "n_test": int(np.sum(test_mask)),
        "train_median_cutoff": med,
        "p_short_train": p_a_tr,
        "p_short_test": p_a_te,
        "inc_acc_short_train": inc_short_tr,
        "inc_acc_long_train": inc_long_tr,
        "risk_long_first": bool(risk_long_first),
        "panel_long_first": bool(panel_long_first),
        "n_star_long_first": sum(1 for r in pair_results if r["star_long_first"]),
        "n_star_short_first": sum(1 for r in pair_results if not r["star_long_first"]),
        "n_matched_oracle": sum(1 for r in pair_results if r["matched_oracle"]),
        "n_differs_from_risk": sum(1 for r in pair_results if r["differs_from_risk"]),
        "mean_delta_vs_unif_pp": float(np.mean([r["delta_vs_unif_pp"] for r in pair_results])),
        "ci_vs_unif_pp": boot_ci(item_star_vs_unif),
        "mean_delta_vs_risk_pp": float(np.mean([r["delta_vs_risk_pp"] for r in pair_results])),
        "ci_vs_risk_pp": boot_ci(item_star_vs_risk),
        "mean_delta_vs_long_pp": float(np.mean([r["delta_vs_long_pp"] for r in pair_results])),
        "ci_vs_long_pp": boot_ci(item_star_vs_long),
        "mean_delta_vs_short_pp": float(np.mean([r["delta_vs_short_pp"] for r in pair_results])),
        "ci_vs_short_pp": boot_ci(item_star_vs_short),
        "worst_loss_vs_unif_pp": float(np.min([r["delta_vs_unif_pp"] for r in pair_results])),
        "mean_equal_spend_delta_pp": float(np.mean([r["equal_spend_delta_pp"] for r in pair_results])),
        "bits_map": bits_map,
        "pairs": pair_results,
    }


def run_rank_d_analysis(files_by_prefix: dict[str, list[Path]]) -> dict[str, Any]:
    # Find all dataset prefixes that contain ALL 13 flagship models
    candidate_prefixes = sorted(
        {
            p.rsplit("/", 1)[0]
            for p in files_by_prefix
            if all(f"{p.rsplit('/', 1)[0]}/{m}" in files_by_prefix for m in ALL_13)
        }
    )
    # Exclude subset_500 duplicates if full test exists
    filtered = []
    for p in candidate_prefixes:
        if "subset_500" in p and p.replace("subset_500", "test") in candidate_prefixes:
            continue
        filtered.append(p)

    # Load train/test score matrices (M x H) using 50/50 stem hash within each dataset
    M = len(ALL_13)
    H = len(filtered)
    S_tr = np.zeros((M, H), dtype=float)
    S_te = np.zeros((M, H), dtype=float)
    ds_sizes = []

    for h_idx, pref in enumerate(filtered):
        recs = load_dataset_models(files_by_prefix, pref, ALL_13)
        by_idx = {m: {r["index"]: r for r in recs[m]} for m in ALL_13}
        common = sorted(set.intersection(*(set(by_idx[m].keys()) for m in ALL_13)), key=lambda x: str(x))
        stems = [norm_stem(by_idx[INCUMBENT][cid].get("origin_query", str(cid))) for cid in common]
        uniq = sorted(set(stems), key=sha256_str)
        tr_set = set(uniq[: len(uniq) // 2])
        tr_mask = np.array([s in tr_set for s in stems], dtype=bool)
        te_mask = ~tr_mask
        ds_sizes.append({"dataset": pref, "n_common": len(common), "n_train": int(np.sum(tr_mask)), "n_test": int(np.sum(te_mask))})
        for m_idx, m in enumerate(ALL_13):
            arr = np.array([float(by_idx[m][cid]["score"]) for cid in common], dtype=float)
            if np.max(arr) > 1.5:
                arr = arr / 100.0
            S_tr[m_idx, h_idx] = float(np.mean(arr[tr_mask]))
            S_te[m_idx, h_idx] = float(np.mean(arr[te_mask]))

    # Double-center S_tr for SVD (or center columns/rows):
    # Note: overall model mean + task difficulty mean is the additive (rank-0 contrast / 1D) baseline!
    row_mean = S_tr.mean(axis=1, keepdims=True)
    col_mean = S_tr.mean(axis=0, keepdims=True)
    grand = S_tr.mean()
    # Raw SVD on column-centered S_tr (captures PC1 = overall ability + PC2.. = specialization)
    S_tr_colc = S_tr - col_mean
    U, svals, Vt = np.linalg.svd(S_tr_colc, full_matrices=False)
    total_var = float(np.sum(svals**2))

    # Evaluate multi-group (H groups, equal weights) cascade allocation at 50% quota for all M*(M-1) ordered pairs
    def eval_multi_group_from_hat(S_hat: np.ndarray) -> dict[str, float]:
        regrets_all, regrets_within, regrets_cross = [], [], []
        gains_all, oracle_all = [], []
        for i in range(M):
            for j in range(M):
                if i == j:
                    continue
                hat_g = S_hat[j] - S_hat[i]
                true_g = S_te[j] - S_te[i]
                # Exact 50% quota over H equal-weight groups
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
                regrets_all.append(reg)
                gains_all.append(100.0 * g_hat)
                oracle_all.append(100.0 * g_true)
                if MODEL_FAMILY[ALL_13[i]] == MODEL_FAMILY[ALL_13[j]]:
                    regrets_within.append(reg)
                else:
                    regrets_cross.append(reg)
        return {
            "mean_regret_all_pp": float(np.mean(regrets_all)),
            "mean_regret_within_pp": float(np.mean(regrets_within)) if regrets_within else 0.0,
            "mean_regret_cross_pp": float(np.mean(regrets_cross)) if regrets_cross else 0.0,
            "mean_gain_vs_unif_pp": float(np.mean(gains_all)),
            "mean_oracle_gain_pp": float(np.mean(oracle_all)),
        }

    # Rank-0 (additive / uniform), Rank-1..min(M,H)
    curve = []
    # Also compute incumbent-risk baseline (escalate lowest incumbent accuracy tasks first)
    risk_reg_all, risk_reg_within, risk_reg_cross = [], [], []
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
            risk_reg_all.append(reg)
            if MODEL_FAMILY[ALL_13[i]] == MODEL_FAMILY[ALL_13[j]]:
                risk_reg_within.append(reg)
            else:
                risk_reg_cross.append(reg)

    max_d = min(M, H)
    for d in range(1, max_d + 1):
        S_hat = col_mean + (U[:, :d] * svals[:d]) @ Vt[:d, :]
        var_exp = float(np.sum(svals[:d] ** 2) / total_var) if total_var > 0 else 1.0
        stats = eval_multi_group_from_hat(S_hat)
        stats["rank_d"] = d
        stats["variance_explained"] = var_exp
        curve.append(stats)

    return {
        "n_models": M,
        "n_datasets": H,
        "datasets": ds_sizes,
        "incumbent_risk_regret_all_pp": float(np.mean(risk_reg_all)),
        "incumbent_risk_regret_within_pp": float(np.mean(risk_reg_within)),
        "incumbent_risk_regret_cross_pp": float(np.mean(risk_reg_cross)),
        "rank_curve": curve,
    }


def main() -> None:
    h = hashlib.sha256()
    with open(TAR_PATH, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    actual_sha = h.hexdigest()
    assert actual_sha == EXPECTED_SHA256, f"SHA mismatch: {actual_sha} != {EXPECTED_SHA256}"

    files_by_prefix: dict[str, list[Path]] = {}
    for p in (EXTRACT_ROOT / "bench-release").rglob("*.json"):
        rel = p.relative_to(EXTRACT_ROOT).as_posix()
        pref = rel.rsplit("/", 1)[0]
        files_by_prefix.setdefault(pref, []).append(p)

    sqa_recs = load_dataset_models(files_by_prefix, "bench-release/simpleqa/test", ALL_13)
    hle_recs = load_dataset_models(files_by_prefix, "bench-release/hle/test", ALL_13)

    res_sqa = run_star_experiment("simpleqa/test", sqa_recs, use_utf8_bytes=False)
    res_sqa_bytes = run_star_experiment("simpleqa/test", sqa_recs, use_utf8_bytes=True)
    res_hle = run_star_experiment("hle/test", hle_recs, use_utf8_bytes=False)
    res_hle_transport = run_star_experiment(
        "hle/test (transported from SimpleQA)",
        hle_recs,
        use_utf8_bytes=False,
        external_train_bits=res_sqa["bits_map"],
        external_median=res_sqa["train_median_cutoff"],
    )
    res_rank_d = run_rank_d_analysis(files_by_prefix)

    payload = {
        "archive_sha256": actual_sha,
        "protocol_commit": "78c38fe",
        "simpleqa_star_tokens": res_sqa,
        "simpleqa_star_utf8_bytes": res_sqa_bytes,
        "hle_star_tokens": res_hle,
        "hle_transport_from_simpleqa": res_hle_transport,
        "effective_routing_dimension": res_rank_d,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2))
    print("Wrote", OUT_JSON)
    print("\n=== SUMMARY ===")
    for k in ["simpleqa_star_tokens", "simpleqa_star_utf8_bytes", "hle_star_tokens", "hle_transport_from_simpleqa"]:
        r = payload[k]
        print(
            f"{k}: n_test={r['n_test']} matched={r['n_matched_oracle']}/12 "
            f"star_long={r['n_star_long_first']}/12 differs_risk={r['n_differs_from_risk']}/12 "
            f"vs_unif={r['mean_delta_vs_unif_pp']:+.3f}pp {r['ci_vs_unif_pp']} "
            f"vs_risk={r['mean_delta_vs_risk_pp']:+.3f}pp {r['ci_vs_risk_pp']} "
            f"eq_spend={r['mean_equal_spend_delta_pp']:+.3f}pp"
        )
    rd = payload["effective_routing_dimension"]
    print(f"\n=== EFFECTIVE ROUTING DIMENSION (M={rd['n_models']}, H={rd['n_datasets']}) ===")
    print(
        f"Incumbent-risk regret: all={rd['incumbent_risk_regret_all_pp']:.3f}pp "
        f"within={rd['incumbent_risk_regret_within_pp']:.3f}pp cross={rd['incumbent_risk_regret_cross_pp']:.3f}pp"
    )
    for row in rd["rank_curve"][:6]:
        print(
            f"  d={row['rank_d']}: var={100*row['variance_explained']:.1f}% "
            f"regret_all={row['mean_regret_all_pp']:.3f}pp "
            f"within={row['mean_regret_within_pp']:.3f}pp cross={row['mean_regret_cross_pp']:.3f}pp "
            f"(gain={row['mean_gain_vs_unif_pp']:.3f}/{row['mean_oracle_gain_pp']:.3f}pp)"
        )


if __name__ == "__main__":
    main()
