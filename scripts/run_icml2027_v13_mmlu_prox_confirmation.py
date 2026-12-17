#!/usr/bin/env python3
"""ICML 2027 v13 Prespecified Independent Confirmation on MMLU-ProX (gililior/mmlu-prox-eval-predictions).

Prespecified protocol (recorded BEFORE inspecting any MMLU-ProX outcomes):
1. Primary pair: openai__gpt-oss-20b -> openai__gpt-oss-120b, English (en) vs. Swahili (sw), 50% exact quota.
2. Match translations strictly by original `doc['question_id']`, verifying answer alignment and duplicate handling.
3. Fit strictly on the first 7 alphabetically ordered subjects:
     biology, business, chemistry, computer_science, economics, engineering, health
   Hold out the remaining 7 subjects:
     history, law, math, other, philosophy, physics, psychology
4. Publish the single contrast bit learned from training:
     c_j = s_{j,en} - s_{j,sw}; prioritize en iff c_spec > c_inc (else sw).
5. Compare against uniform 50%, higher incumbent error (incumbent risk), and both unconditional language priorities,
   with paired 1,000-draw bootstrap 95% CIs clustered by original `question_id`, and report all 7 held-out subjects.
6. Secondary panel: All 25 models (600 ordered pairs) using exact per-subject `results_*.json` files on en and sw,
   evaluating the ceil(log2(25!)) = 84-bit contrast-permutation decoder.
"""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

EVALS_ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = EVALS_ROOT.parents[1] / "scratch" / "v13_mmlu_prox"
OUT_JSON = EVALS_ROOT / "docs" / "eval_results" / "icml2027_v13_mmlu_prox_confirmation_dec2026.json"

TRAIN_SUBJECTS = [
    "biology",
    "business",
    "chemistry",
    "computer_science",
    "economics",
    "engineering",
    "health",
]
TEST_SUBJECTS = [
    "history",
    "law",
    "math",
    "other",
    "philosophy",
    "physics",
    "psychology",
]
ALL_SUBJECTS = TRAIN_SUBJECTS + TEST_SUBJECTS
BASE_API = "https://huggingface.co/api/datasets/gililior/mmlu-prox-eval-predictions/tree/main"
BASE_RAW = "https://huggingface.co/datasets/gililior/mmlu-prox-eval-predictions/resolve/main"


def _curl_json(url: str) -> Any:
    out = subprocess.check_output(["curl", "-4", "-fsSL", url], text=True)
    return json.loads(out)


def _download_file(rel_path: str) -> Path:
    dst = CACHE_DIR / rel_path
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.check_call(["curl", "-4", "-fsSL", f"{BASE_RAW}/{rel_path}", "-o", str(dst)])
    return dst


def _load_primary_model_lang(model: str, lang: str) -> dict[str, dict[int, tuple[float, int]]]:
    """Return {subject: {question_id: (exact_match, answer_index)}} for a primary model & language."""
    entries = _curl_json(f"{BASE_API}/mmlu_prox_{lang}/{model}")
    by_subj: dict[str, dict[int, tuple[float, int]]] = {}
    for subj in ALL_SUBJECTS:
        matches = [e["path"] for e in entries if f"samples_mmlu_prox_{lang}_{subj}_" in e["path"]]
        assert len(matches) == 1, f"Expected 1 file for {model}/{lang}/{subj}, got {matches}"
        p = _download_file(matches[0])
        recs: dict[int, tuple[float, int]] = {}
        with p.open() as fh:
            for line in fh:
                r = json.loads(line)
                doc = r["doc"]
                qid = int(doc["question_id"])
                ans_idx = int(doc["answer_index"])
                em = float(r["exact_match"])
                assert em in (0.0, 1.0), f"Unexpected exact_match={em}"
                # Keep first if duplicate (and assert consistency)
                if qid in recs:
                    assert recs[qid][1] == ans_idx, f"Duplicate qid {qid} answer mismatch"
                    continue
                recs[qid] = (em, ans_idx)
        by_subj[subj] = recs
    return by_subj


def _run_primary() -> dict[str, Any]:
    inc_m = "openai__gpt-oss-20b"
    spec_m = "openai__gpt-oss-120b"
    inc_en = _load_primary_model_lang(inc_m, "en")
    inc_sw = _load_primary_model_lang(inc_m, "sw")
    spec_en = _load_primary_model_lang(spec_m, "en")
    spec_sw = _load_primary_model_lang(spec_m, "sw")

    # Align by (subject, question_id) across all 4 tables and verify identical answer_index
    tr_rows = []  # (subj, qid, inc_en, spec_en, inc_sw, spec_sw)
    te_rows = []
    for subj in ALL_SUBJECTS:
        qids = sorted(
            set(inc_en[subj]) & set(inc_sw[subj]) & set(spec_en[subj]) & set(spec_sw[subj])
        )
        for qid in qids:
            ie, ae1 = inc_en[subj][qid]
            se, ae2 = spec_en[subj][qid]
            isw, as1 = inc_sw[subj][qid]
            ssw, as2 = spec_sw[subj][qid]
            assert ae1 == ae2 == as1 == as2, f"Answer alignment mismatch on {subj}/{qid}"
            row = (subj, qid, ie, se, isw, ssw)
            if subj in TRAIN_SUBJECTS:
                tr_rows.append(row)
            else:
                te_rows.append(row)

    tr_arr = np.array([[r[2], r[3], r[4], r[5]] for r in tr_rows], dtype=float)
    te_arr = np.array([[r[2], r[3], r[4], r[5]] for r in te_rows], dtype=float)

    # Training stats (first 7 subjects)
    s_inc_en, s_spec_en, s_inc_sw, s_spec_sw = tr_arr.mean(axis=0)
    gain_en_tr = s_spec_en - s_inc_en
    gain_sw_tr = s_spec_sw - s_inc_sw
    c_inc_tr = s_inc_en - s_inc_sw
    c_spec_tr = s_spec_en - s_spec_sw
    # Single contrast bit: prioritize en iff c_spec > c_inc (equivalently gain_en > gain_sw)
    bit_prioritize_en = bool(c_spec_tr > c_inc_tr)
    # Incumbent-risk policy: prioritize language with HIGHER incumbent error (lower s_inc)
    risk_prioritize_en = bool(s_inc_en < s_inc_sw)

    # Held-out evaluation at 50% exact quota across the balanced paired pool (en + sw, 2 * n_te queries)
    # Per source question qid (2 queries: 1 en + 1 sw), at 50% exact quota:
    # - en_first: escalate all en (q_en=1, q_sw=0) -> avg acc = 0.5*(spec_en + inc_sw)
    # - sw_first: escalate all sw (q_en=0, q_sw=1) -> avg acc = 0.5*(inc_en + spec_sw)
    # - uniform:  q_en=0.5, q_sw=0.5 -> avg acc = 0.25*(inc_en + spec_en + inc_sw + spec_sw)
    ie_te, se_te, isw_te, ssw_te = te_arr[:, 0], te_arr[:, 1], te_arr[:, 2], te_arr[:, 3]
    v_inc = 0.5 * (ie_te + isw_te)
    v_unif = 0.25 * (ie_te + se_te + isw_te + ssw_te)
    v_en_first = 0.5 * (se_te + isw_te)
    v_sw_first = 0.5 * (ie_te + ssw_te)

    v_bit = v_en_first if bit_prioritize_en else v_sw_first
    v_risk = v_en_first if risk_prioritize_en else v_sw_first

    rng = np.random.default_rng(2027)
    n_te = len(te_rows)
    boot_idx = rng.integers(0, n_te, size=(1000, n_te))

    def _ci(a: np.ndarray, b: np.ndarray) -> dict[str, Any]:
        diff = (a - b) * 100.0
        b_m = diff[boot_idx].mean(axis=1)
        lo, hi = np.percentile(b_m, [2.5, 97.5])
        return {"mean_pp": round(float(diff.mean()), 4), "ci95_pp": [round(float(lo), 3), round(float(hi), 3)]}

    per_subject_te = {}
    for subj in TEST_SUBJECTS:
        idx = [k for k, r in enumerate(te_rows) if r[0] == subj]
        per_subject_te[subj] = {
            "n_questions": len(idx),
            "inc_en_pct": round(float(ie_te[idx].mean() * 100.0), 2),
            "spec_en_pct": round(float(se_te[idx].mean() * 100.0), 2),
            "inc_sw_pct": round(float(isw_te[idx].mean() * 100.0), 2),
            "spec_sw_pct": round(float(ssw_te[idx].mean() * 100.0), 2),
            "bit_minus_uniform_pp": round(float((v_bit[idx] - v_unif[idx]).mean() * 100.0), 3),
            "bit_minus_risk_pp": round(float((v_bit[idx] - v_risk[idx]).mean() * 100.0), 3),
        }

    return {
        "incumbent": inc_m,
        "specialist": spec_m,
        "languages": ["en", "sw"],
        "n_train_questions": len(tr_rows),
        "n_test_questions": n_te,
        "train_stats_pct": {
            "inc_en": round(float(s_inc_en * 100.0), 2),
            "spec_en": round(float(s_spec_en * 100.0), 2),
            "inc_sw": round(float(s_inc_sw * 100.0), 2),
            "spec_sw": round(float(s_spec_sw * 100.0), 2),
            "gain_en": round(float(gain_en_tr * 100.0), 2),
            "gain_sw": round(float(gain_sw_tr * 100.0), 2),
            "c_inc": round(float(c_inc_tr * 100.0), 2),
            "c_spec": round(float(c_spec_tr * 100.0), 2),
            "contrast_bit_prioritizes": "en" if bit_prioritize_en else "sw",
            "incumbent_risk_prioritizes": "en" if risk_prioritize_en else "sw",
        },
        "heldout_50pct_acc_pct": {
            "incumbent_alone": round(float(v_inc.mean() * 100.0), 4),
            "uniform_50pct": round(float(v_unif.mean() * 100.0), 4),
            "incumbent_risk": round(float(v_risk.mean() * 100.0), 4),
            "en_first": round(float(v_en_first.mean() * 100.0), 4),
            "sw_first": round(float(v_sw_first.mean() * 100.0), 4),
            "contrast_bit_policy": round(float(v_bit.mean() * 100.0), 4),
        },
        "heldout_comparisons": {
            "bit_minus_uniform": _ci(v_bit, v_unif),
            "bit_minus_incumbent_risk": _ci(v_bit, v_risk),
            "en_first_minus_sw_first": _ci(v_en_first, v_sw_first),
        },
        "per_heldout_subject": per_subject_te,
    }


def _run_secondary_25models() -> dict[str, Any]:
    """Download lightweight results_*.json (~49 KB each) for all 25 models on en and sw,
    compute exact 7-train vs 7-test subject weighted accuracies, and test the 84-bit
    contrast-permutation decoder across all 600 ordered pairs (and 300 unordered pairs)."""
    models = sorted(x["path"].split("/")[-1] for x in _curl_json(f"{BASE_API}/mmlu_prox_en"))
    M = len(models)
    tr_en = np.zeros(M)
    tr_sw = np.zeros(M)
    te_en = np.zeros(M)
    te_sw = np.zeros(M)

    for mi, m in enumerate(models):
        for lang, tr_arr, te_arr in [("en", tr_en, te_en), ("sw", tr_sw, te_sw)]:
            entries = _curl_json(f"{BASE_API}/mmlu_prox_{lang}/{m}")
            res_files = [e["path"] for e in entries if "/results_" in e["path"] and e["path"].endswith(".json")]
            assert len(res_files) == 1, f"Expected 1 results json for {m}/{lang}, got {res_files}"
            p = _download_file(res_files[0])
            data = json.loads(p.read_text())
            n_samples = data.get("n-samples", {})
            results = data.get("results", {})

            def _agg(subjs: list[str]) -> float:
                num = 0.0
                den = 0.0
                for s in subjs:
                    key = f"mmlu_prox_{lang}_{s}"
                    acc = results[key]["exact_match,custom-extract"]
                    cnt = n_samples[key]["effective"]
                    num += acc * cnt
                    den += cnt
                return num / den

            tr_arr[mi] = _agg(TRAIN_SUBJECTS)
            te_arr[mi] = _agg(TEST_SUBJECTS)

    # 84-bit contrast permutation learned strictly on train subjects
    c_tr = tr_en - tr_sw
    perm_bits = math.ceil(math.log2(math.factorial(M)))

    # Evaluate across all 600 ordered pairs (inc i -> spec j, i != j) at 50% exact quota
    bit_vs_unif = []
    bit_vs_risk = []
    bit_wins_unif = 0
    bit_wins_risk = 0
    for i in range(M):
        for j in range(M):
            if i == j:
                continue
            bit_en = c_tr[j] > c_tr[i]
            risk_en = tr_en[i] < tr_sw[i]
            acc_unif = 0.25 * (te_en[i] + te_en[j] + te_sw[i] + te_sw[j])
            acc_en = 0.5 * (te_en[j] + te_sw[i])
            acc_sw = 0.5 * (te_en[i] + te_sw[j])
            acc_bit = acc_en if bit_en else acc_sw
            acc_risk = acc_en if risk_en else acc_sw
            du = (acc_bit - acc_unif) * 100.0
            dr = (acc_bit - acc_risk) * 100.0
            bit_vs_unif.append(du)
            bit_vs_risk.append(dr)
            if du > 1e-12:
                bit_wins_unif += 1
            if dr > 1e-12:
                bit_wins_risk += 1

    # Also stronger-specialist pairs only (where spec overall train acc > inc overall train acc)
    strong_du = []
    strong_dr = []
    strong_dm = []
    strong_no_gpt = []
    strong_wins_u = 0
    strong_wins_r = 0
    for i in range(M):
        for j in range(M):
            if i == j:
                continue
            if 0.5 * (tr_en[j] + tr_sw[j]) <= 0.5 * (tr_en[i] + tr_sw[i]):
                continue
            bit_en = c_tr[j] > c_tr[i]
            risk_en = tr_en[i] < tr_sw[i]
            acc_unif = 0.25 * (te_en[i] + te_en[j] + te_sw[i] + te_sw[j])
            acc_en = 0.5 * (te_en[j] + te_sw[i])
            acc_sw = 0.5 * (te_en[i] + te_sw[j])
            acc_bit = acc_en if bit_en else acc_sw
            acc_risk = acc_en if risk_en else acc_sw
            du = (acc_bit - acc_unif) * 100.0
            dr = (acc_bit - acc_risk) * 100.0
            dm = (acc_bit - acc_en) * 100.0  # model mean ordering prioritizes EN for stronger specialist
            strong_du.append(du)
            strong_dr.append(dr)
            strong_dm.append(dm)
            if "gpt-oss" not in models[i] and "gpt-oss" not in models[j]:
                strong_no_gpt.append(du)
            if du > 1e-12:
                strong_wins_u += 1
            if dr > 1e-12:
                strong_wins_r += 1

    return {
        "n_models": M,
        "min_bits_ceil_log2_M_fact": perm_bits,
        "n_ordered_pairs": len(bit_vs_unif),
        "all_600_ordered_pairs": {
            "mean_bit_minus_uniform_pp": round(float(np.mean(bit_vs_unif)), 4),
            "median_bit_minus_uniform_pp": round(float(np.median(bit_vs_unif)), 4),
            "wins_vs_uniform": bit_wins_unif,
            "mean_bit_minus_risk_pp": round(float(np.mean(bit_vs_risk)), 4),
            "median_bit_minus_risk_pp": round(float(np.median(bit_vs_risk)), 4),
            "wins_vs_risk": bit_wins_risk,
        },
        "stronger_specialist_300_pairs": {
            "n_pairs": len(strong_du),
            "mean_bit_minus_uniform_pp": round(float(np.mean(strong_du)), 4),
            "wins_vs_uniform": strong_wins_u,
            "mean_bit_minus_risk_pp": round(float(np.mean(strong_dr)), 4),
            "wins_vs_risk": strong_wins_r,
            "vs_model_mean_order": {
                "mean_pp": round(float(np.mean(strong_dm)), 4),
                "wins": int(sum(x > 1e-12 for x in strong_dm)),
                "ties": int(sum(abs(x) <= 1e-12 for x in strong_dm)),
                "losses": int(sum(x < -1e-12 for x in strong_dm)),
            },
        },
        "stronger_specialist_excluding_gpt_oss_253_pairs": {
            "n_pairs": len(strong_no_gpt),
            "mean_bit_minus_uniform_pp": round(float(np.mean(strong_no_gpt)), 4),
            "wins_vs_uniform": int(sum(x > 1e-12 for x in strong_no_gpt)),
            "losses_vs_uniform": int(sum(x < -1e-12 for x in strong_no_gpt)),
        },
    }


def main() -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    primary = _run_primary()
    secondary = _run_secondary_25models()
    payload = {
        "meta": {
            "dataset": "gililior/mmlu-prox-eval-predictions",
            "protocol": "Prespecified before inspecting outcomes: GPT-OSS-20B -> GPT-OSS-120B, en vs sw, 50% exact quota, first 7 alphabetical subjects train / last 7 test.",
        },
        "primary_gpt_oss_20b_to_120b": primary,
        "secondary_25_models_84bit_permutation": secondary,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2) + "\n")
    print("Wrote", OUT_JSON)
    print("PRIMARY:", json.dumps(primary, indent=2))
    print("SECONDARY:", json.dumps(secondary, indent=2))


if __name__ == "__main__":
    main()
