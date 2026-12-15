#!/usr/bin/env python3
"""Final 100%-completion repair (last 5 http_400 + 7 max_tokens calls, ~$0.20) +
Symmetric Forward/Reverse Dominance + Held-Out Learned-Hull Evaluation (5-fold non-overlapping
task CV + 200 task-grouped splits) + Held-Out Re-Thresholded Cheap-Judge F1!
"""

from __future__ import annotations

import json
from pathlib import Path
import random
import ssl
import statistics
import time
from typing import Any
import urllib.request

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    minimum_audit_proof,
    threshold_library,
)
from scripts.repair_icml2027_factorials import (
    ARB_DIR,
    RES_DIR,
    WA_INDEX,
    _audit_curves,
    _find_source_file,
    _randomized_top_k_margin,
    _task_bootstrap_ci,
)
from scripts.run_icml2027_workarena_factorial import (
    JUDGE_TOOL,
    PRICING,
    SYSTEM_PROMPT,
    _extract_user_text,
    _load_key,
)


def _call_clean(api_key: str, model: str, user_text: str) -> dict[str, Any]:
    in_r, out_r = PRICING[model]
    payload = {
        "model": model,
        "max_tokens": 3072,
        "system": SYSTEM_PROMPT,
        "tools": [JUDGE_TOOL],
        "messages": [{"role": "user", "content": user_text}],
    }
    for attempt in range(6):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
                "Connection": "close",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usage", {})
            tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
            usd = round((tin * in_r + tout * out_r) / 1e6, 6)
            stop = str(d.get("stop_reason", ""))
            if stop == "max_tokens":
                time.sleep(1.0)
                continue
            for blk in d.get("content", []):
                if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                    inp = blk["input"]
                    p = max(0.0, min(1.0, float(inp.get("p_success", 0.5))))
                    return {
                        "parse_ok": True,
                        "verdict": str(inp.get("verdict", "unsuccessful")),
                        "p_success": round(p, 4),
                        "obs_ok": bool(inp.get("observation_sufficient", True)),
                        "reason": str(inp.get("brief_reason", ""))[:180],
                        "in_tok": tin,
                        "out_tok": tout,
                        "usd": usd,
                        "stop": stop,
                    }
        except Exception:
            pass
        time.sleep(2.0 * (attempt + 1))
    return {"parse_ok": False}


def _upper_concave_hull_thresholds(scores: list[float], y: list[int]) -> list[tuple[float, int, int]]:
    """Learn upper concave ROC-volume hull vertices (threshold, vol, tp) on training data using labels."""
    # Candidate thresholds including +inf (volume 0)
    uniq = sorted(set(scores), reverse=True)
    pts: list[tuple[int, int, float]] = [(0, 0, float("inf"))]
    for t in uniq:
        vol = sum(1 for s in scores if s >= t)
        tp = sum(yi for s, yi in zip(scores, y) if s >= t)
        pts.append((vol, tp, t))
    pts.sort(key=lambda x: (x[0], -x[1]))
    # Keep best TP for each volume
    dedup: list[tuple[int, int, float]] = []
    for vol, tp, t in pts:
        if not dedup or dedup[-1][0] != vol:
            dedup.append((vol, tp, t))
    # Upper concave hull via Andrew's monotone chain
    hull: list[tuple[int, int, float]] = []
    for p in dedup:
        while len(hull) >= 2:
            x1, y1, _ = hull[-2]
            x2, y2, _ = hull[-1]
            x3, y3, _ = p
            # Cross product >= 0 means non-concave (turn left or collinear) -> pop middle
            if (y2 - y1) * (x3 - x2) <= (y3 - y2) * (x2 - x1):
                hull.pop()
            else:
                break
        hull.append(p)
    return [(t, vol, tp) for vol, tp, t in hull]


def _heldout_learned_hull_eval(
    a_up: list[int], y: list[int], s_cheap: list[float], tasks: list[str], n_splits: int = 200
) -> dict[str, Any]:
    """Astra's exact held-out learned-hull protocol + Fable's held-out best-F1 re-thresholding!
    - Learn concave hull thresholds on train tasks (using train labels)
    - Mix adjacent learned hull thresholds to match a_up's approval volume on held-out test tasks (NO test labels!)
    - Also learn single best-F1 threshold on train tasks and compare against raw a_up on held-out test tasks!
    """
    by_task: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_task.setdefault(t, []).append(i)
    t_keys = sorted(by_task.keys())

    def _eval_split(tr_tasks: list[str], te_tasks: list[str]) -> tuple[float, float, float, float]:
        tr_idx = [i for t in tr_tasks for i in by_task[t]]
        te_idx = [i for t in te_tasks for i in by_task[t]]
        s_tr = [s_cheap[i] for i in tr_idx]
        y_tr = [y[i] for i in tr_idx]
        hull = _upper_concave_hull_thresholds(s_tr, y_tr)

        # Evaluate each learned hull threshold on held-out test tasks (volume only, NO test labels!)
        te_vols = [(sum(1 for i in te_idx if s_cheap[i] >= t), t) for t, _, _ in hull]
        te_vols.sort(key=lambda x: x[0])
        k_te = sum(a_up[i] for i in te_idx)
        tp_up = sum(a_up[i] * y[i] for i in te_idx)
        sum_y_te = sum(y[i] for i in te_idx)

        # Find adjacent learned hull thresholds bracketing k_te
        lo = te_vols[0]
        hi = te_vols[-1]
        for v_pt in te_vols:
            if v_pt[0] <= k_te:
                lo = v_pt
            if v_pt[0] >= k_te:
                hi = v_pt
                break
        tp_lo = sum(y[i] for i in te_idx if s_cheap[i] >= lo[1])
        tp_hi = sum(y[i] for i in te_idx if s_cheap[i] >= hi[1])
        if hi[0] == lo[0]:
            exp_tp_ch = float(tp_lo)
        else:
            lam = (hi[0] - k_te) / (hi[0] - lo[0])
            exp_tp_ch = lam * tp_lo + (1.0 - lam) * tp_hi
        d_te = tp_up - exp_tp_ch
        f1_gain_pp = (2.0 * d_te / max(k_te + sum_y_te, 1)) * 100.0

        # Fable's held-out best-F1 threshold on train tasks -> evaluate raw F1 on held-out test tasks!
        best_t = 0.5
        best_f1 = -1.0
        for t in sorted(set(s_tr)):
            tp_t = sum(yi for si, yi in zip(s_tr, y_tr) if si >= t)
            k_t = sum(1 for si in s_tr if si >= t)
            f1_t = 2.0 * tp_t / max(k_t + sum(y_tr), 1)
            if f1_t > best_f1:
                best_f1 = f1_t
                best_t = t
        tp_ch_best = sum(y[i] for i in te_idx if s_cheap[i] >= best_t)
        k_ch_best = sum(1 for i in te_idx if s_cheap[i] >= best_t)
        f1_ch_te = 2.0 * tp_ch_best / max(k_ch_best + sum_y_te, 1) * 100.0
        f1_up_te = 2.0 * tp_up / max(k_te + sum_y_te, 1) * 100.0
        return d_te, f1_gain_pp, f1_ch_te, f1_up_te

    # 1. 200 random 50/50 task splits
    rng = random.Random(42)
    f1_gains, ch_f1s, up_f1s = [], [], []
    for _ in range(n_splits):
        shuf = list(t_keys)
        rng.shuffle(shuf)
        _, g, cf, uf = _eval_split(shuf[: len(shuf) // 2], shuf[len(shuf) // 2 :])
        f1_gains.append(g)
        ch_f1s.append(cf)
        up_f1s.append(uf)

    # 2. Clean 5-fold non-overlapping task CV
    shuf5 = list(t_keys)
    random.Random(7).shuffle(shuf5)
    folds = [shuf5[k::5] for k in range(5)]
    cv5_gains, cv5_ch_f1, cv5_up_f1 = [], [], []
    for k in range(5):
        te = folds[k]
        tr = [t for j in range(5) if j != k for t in folds[j]]
        _, g, cf, uf = _eval_split(tr, te)
        cv5_gains.append(g)
        cv5_ch_f1.append(cf)
        cv5_up_f1.append(uf)

    return {
        "splits200_median_matched_f1_pp": round(statistics.median(f1_gains), 2),
        "splits200_frac_pos": round(sum(x > 0 for x in f1_gains) / len(f1_gains), 3),
        "cv5_mean_matched_f1_pp": round(statistics.mean(cv5_gains), 2),
        "cv5_folds_pos": sum(x > 0 for x in cv5_gains),
        "cv5_rethresh_cheap_f1_pct": round(statistics.mean(cv5_ch_f1), 2),
        "cv5_raw_upgraded_f1_pct": round(statistics.mean(cv5_up_f1), 2),
    }


def process_benchmark(api_key: str, fname: str, bench: str, max_chars: int, wa_idx: dict[str, Any]) -> None:
    p = RES_DIR / fname
    d = json.loads(p.read_text())
    rows = d["records"]
    models = list(d["summary"]["models"].keys())

    # 1. Repair remaining http_400 or max_tokens calls sequentially (tiny count: <=7!)
    extra_usd = 0.0
    fixed = 0
    for r in rows:
        for m in models:
            mv = r["models"][m]
            if (not mv.get("parse_ok")) or (mv.get("stop") == "max_tokens"):
                src_fp = _find_source_file(bench, r["agent"], r["task_id"], wa_idx)
                raw = json.loads(src_fp.read_text())
                txt, _ = _extract_user_text(raw, max_chars=max_chars)
                res = _call_clean(api_key, m, txt)
                if res.get("parse_ok"):
                    r["models"][m] = res
                    extra_usd += res["usd"]
                    fixed += 1

    # 2. Recompute 100%-complete metrics + Forward & Reverse D + Held-out Learned-Hull!
    y = [int(r["human_ok"]) for r in rows]
    tasks = [r["task_id"] for r in rows]
    n = len(rows)
    sum_y = sum(y)
    summ_models = {}
    for m in models:
        a = [1 if r["models"][m]["verdict"] == "successful" else 0 for r in rows]
        tp = sum(yi * ai for yi, ai in zip(y, a))
        fp = sum((1 - yi) * ai for yi, ai in zip(y, a))
        fn = sum(yi * (1 - ai) for yi, ai in zip(y, a))
        tn = sum((1 - yi) * (1 - ai) for yi, ai in zip(y, a))
        prec = tp / max(tp + fp, 1)
        rec = tp / max(tp + fn, 1)
        far = fp / max(fp + tn, 1)
        f1 = 2 * prec * rec / max(prec + rec, 1e-9)
        acc = (tp + tn) / n
        summ_models[m] = {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "far": round(far, 4), "prec": round(prec, 4), "rec": round(rec, 4),
            "f1": round(f1, 4), "acc": round(acc, 4),
            "parse_errors": sum(1 for r in rows if not r["models"][m]["parse_ok"]),
            "max_tokens_hits": sum(1 for r in rows if r["models"][m].get("stop") == "max_tokens"),
            "usd": round(sum(r["models"][m]["usd"] for r in rows), 4),
        }

    certs = {}
    for up_m, ch_m in [
        ("claude-sonnet-5-5", "claude-haiku-4-5-20251001"),
        ("claude-sonnet-5-5", "claude-haiku-5-5"),
        ("claude-haiku-5-5", "claude-haiku-4-5-20251001"),
    ]:
        a_up = [1 if r["models"][up_m]["verdict"] == "successful" else 0 for r in rows]
        s_up = [float(r["models"][up_m]["p_success"]) for r in rows]
        a_ch = [1 if r["models"][ch_m]["verdict"] == "successful" else 0 for r in rows]
        s_ch = [float(r["models"][ch_m]["p_success"]) for r in rows]

        rep_fwd = certify_incremental_value(a_up, y, threshold_library(s_ch), tasks=tasks, max_flips=15)
        rep_rev = certify_incremental_value(a_ch, y, threshold_library(s_up), tasks=tasks, max_flips=15)
        D = float(rep_fwd.margin)
        D_rev = float(rep_rev.margin)
        k_up = sum(a_up)
        ci_lo, ci_hi = _task_bootstrap_ci(a_up, y, s_ch, tasks, n_boot=400)
        ho = _heldout_learned_hull_eval(a_up, y, s_ch, tasks, n_splits=200)
        proof = minimum_audit_proof(a_up, y, s_ch, threshold_library(s_ch)) if rep_fwd.margin > 0 else {}
        curves = _audit_curves(a_up, y, s_ch, n_seeds=100) if rep_fwd.margin > 0 else {}

        dom = "strict_dominance" if (D > 0 and D_rev < 0) else ("crossing_curves" if (D > 0 and D_rev > 0) else ("inferior" if (D < 0 and D_rev > 0) else "both_neg_or_tie"))
        certs[f"{up_m}__vs__{ch_m}"] = {
            "margin_exact": str(rep_fwd.margin),
            "margin_float": round(D, 4),
            "reverse_margin_exact": str(rep_rev.margin),
            "reverse_margin_float": round(D_rev, 4),
            "dominance_regime": dom,
            "raw_f1_gain_pp": round((summ_models[up_m]["f1"] - summ_models[ch_m]["f1"]) * 100, 2),
            "matched_f1_gain_pp": round((2.0 * D / max(k_up + sum_y, 1)) * 100, 2),
            "raw_acc_gain_pp": round((summ_models[up_m]["acc"] - summ_models[ch_m]["acc"]) * 100, 2),
            "matched_acc_gain_pp": round((2.0 * D / n) * 100, 2),
            "rand_topk_margin": _randomized_top_k_margin(a_up, y, s_ch),
            "task_bootstrap_95ci_D": [ci_lo, ci_hi],
            "row_reversal_radius": rep_fwd.row_reversal_radius,
            "task_reversal_radius": rep_fwd.task_reversal_radius,
            "heldout_learned_hull": ho,
            "min_audit": proof,
            "audit_curves_100seeds": curves,
        }

    d["summary"]["models"] = summ_models
    d["summary"]["certifications"] = certs
    d["summary"]["total_usd"] = round(sum(v["usd"] for v in summ_models.values()), 4)
    p.write_text(json.dumps(d, indent=2))
    print(f"\n=== {fname} (fixed={fixed}, +${extra_usd:.4f}) ===", flush=True)
    print("  Errors/Trunc:", {m: (v["parse_errors"], v["max_tokens_hits"]) for m, v in summ_models.items()}, flush=True)
    for k, v in certs.items():
        ho = v["heldout_learned_hull"]
        print(f"  {k}: fwd={v['margin_exact']}({v['margin_float']:+.2f}) rev={v['reverse_margin_exact']}({v['reverse_margin_float']:+.2f}) [{v['dominance_regime']}] | 95%CI={v['task_bootstrap_95ci_D']} | rad={v['row_reversal_radius']}/{v['task_reversal_radius']} | HO200={ho['splits200_median_matched_f1_pp']:+.2f}pp({ho['splits200_frac_pos']*100:.1f}%+) | CV5={ho['cv5_mean_matched_f1_pp']:+.2f}pp({ho['cv5_folds_pos']}/5) | RethreshCheapF1={ho['cv5_rethresh_cheap_f1_pct']:.1f}% vs RawUpF1={ho['cv5_raw_upgraded_f1_pct']:.1f}%", flush=True)


def main() -> None:
    api_key = _load_key()
    wa_idx = json.loads(WA_INDEX.read_text())["trajectories"]
    process_benchmark(api_key, "icml2027_webarena_50_diagnostic_dec2026.json", "webarena", 24000, wa_idx)
    process_benchmark(api_key, "icml2027_workarena_472_factorial_dec2026.json", "workarena", 24000, wa_idx)
    process_benchmark(api_key, "icml2027_visualwebarena_300_factorial_dec2026.json", "visualwebarena", 22000, wa_idx)


if __name__ == "__main__":
    main()
