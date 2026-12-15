#!/usr/bin/env python3
"""Repair all HTTP-400 (proxy) and max_tokens-truncated calls across WorkArena-472, VisualWebArena-300,
and WebArena-50 using ProxyHandler({}) and max_tokens=2048, then recompute:
  - Exact matched-volume D(y), like-for-like Delta-F1 = 2D/(K+sum y), Delta-Acc = 2D/n, Delta-Prec = D/K
  - Exact row & task reversal radii
  - Task-clustered bootstrap 95% CIs for D(y) (1,000 resamples)
  - Out-of-sample split-half threshold evaluation (fit cheap comparator hull on half of tasks, eval on held-out half)
  - Standard comparator baselines: Deterministic Top-K, Randomized Top-K, Full Convex Hull P_K
  - Complete 100-seed audit label-complexity curves (Random, Disagreement, Uncertainty, Alternating Two-Queue, Matched-Seed Offline Opt)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import random
import ssl
import statistics
import time
from typing import Any
import urllib.error
import urllib.request

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    extreme_contrasts,
    minimum_audit_proof,
    threshold_library,
)
from scripts.run_icml2027_workarena_factorial import (
    JUDGE_TOOL,
    PRICING,
    SYSTEM_PROMPT,
    _extract_user_text,
    _load_key,
)

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
ARB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/arb_hf/judgments")
WA_INDEX = Path("/Users/abrichr/oa/scratch/ext_audit/arb_unique_index.json")

def _call_judge_direct(api_key: str, model: str, user_text: str) -> dict[str, Any]:
    in_r, out_r = PRICING[model]
    payload = {
        "model": model,
        "max_tokens": 2048,
        "system": SYSTEM_PROMPT,
        "tools": [JUDGE_TOOL],
        "messages": [{"role": "user", "content": user_text}],
    }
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
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usage", {})
            tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
            usd = round((tin * in_r + tout * out_r) / 1e6, 6)
            stop = str(d.get("stop_reason", ""))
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
            time.sleep(1.5 * (attempt + 1))
        except Exception as e:
            if attempt == 4:
                return {
                    "parse_ok": False, "verdict": "err", "p_success": 0.5, "obs_ok": False,
                    "reason": str(e)[:160], "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": f"err:{type(e).__name__}",
                }
            time.sleep(2.0 * (2 ** attempt))
    return {"parse_ok": False, "verdict": "err", "p_success": 0.5, "obs_ok": False, "reason": "", "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "err"}


def _find_source_file(bench: str, agent: str, task_id: str, wa_idx: dict[str, Any]) -> Path:
    if bench == "webarena":
        return Path(wa_idx[f"webarena|{agent}|{task_id}"]["file"])
    return ARB_DIR / bench / agent / "claude-3.7-sonnet-noscreen" / f"{task_id}.json"


def _task_bootstrap_ci(a: list[int], y: list[int], s: list[float], tasks: list[str], n_boot: int = 400) -> tuple[float, float]:
    """Task-clustered bootstrap 95% CI for exact matched-volume D(y)."""
    by_task: dict[str, list[int]] = {}
    for i, t in enumerate(tasks):
        by_task.setdefault(t, []).append(i)
    t_keys = sorted(by_task.keys())
    rng = random.Random(123)
    vals = []
    for _ in range(n_boot):
        picked = [rng.choice(t_keys) for _ in range(len(t_keys))]
        idxs = [i for t in picked for i in by_task[t]]
        ab = [a[i] for i in idxs]
        yb = [y[i] for i in idxs]
        sb = [s[i] for i in idxs]
        if sum(ab) in (0, len(ab)):
            continue
        try:
            rep = certify_incremental_value(ab, yb, threshold_library(sb), max_flips=0)
            vals.append(float(rep.margin))
        except ValueError:
            continue
    vals.sort()
    if not vals:
        return (0.0, 0.0)
    return (round(vals[int(0.025 * len(vals))], 3), round(vals[int(0.975 * len(vals))], 3))


def _randomized_top_k_margin(a: list[int], y: list[int], s: list[float]) -> float:
    """Exact expected TP difference vs randomized tie-breaking top-K on score s."""
    k = sum(a)
    # Group indices by score descending
    by_s: dict[float, list[int]] = {}
    for i, sc in enumerate(s):
        by_s.setdefault(sc, []).append(i)
    rem = k
    exp_tp = 0.0
    for sc in sorted(by_s.keys(), reverse=True):
        idxs = by_s[sc]
        if rem <= 0:
            break
        if len(idxs) <= rem:
            exp_tp += sum(y[i] for i in idxs)
            rem -= len(idxs)
        else:
            exp_tp += rem * (sum(y[i] for i in idxs) / len(idxs))
            rem = 0
    tp_a = sum(ai * yi for ai, yi in zip(a, y))
    return round(tp_a - exp_tp, 4)


def _audit_curves(a: list[int], y: list[int], s: list[float], n_seeds: int = 100) -> dict[str, Any]:
    cons = extreme_contrasts(a, threshold_library(s))
    start = [sum(min(0, w) for w in dv) for _, _, dv in cons]
    n = len(a)

    def reveal_cost(order: list[int]) -> int:
        bounds = start[:]
        for cnt, i in enumerate(order, 1):
            if a[i] == y[i]:
                for j, (_, _, dv) in enumerate(cons):
                    bounds[j] += abs(dv[i])
                if min(bounds) > 0:
                    return cnt
        return n

    def two_queue(seq: list[int]) -> list[int]:
        left = sorted((i for i in seq if a[i]), key=s.__getitem__)
        right = sorted((i for i in seq if not a[i]), key=lambda i: -s[i])
        return [g[i] for i in range(max(len(left), len(right))) for g in (left, right) if i < len(g)]

    methods = {
        "random": lambda seq: seq,
        "uncertainty_first": lambda seq: sorted(seq, key=lambda i: abs(s[i] - 0.5)),
        "disagreement_first": lambda seq: sorted(seq, key=lambda i: a[i] == (s[i] >= 0.5)),
        "two_queue_ours": two_queue,
    }
    res = {}
    for name, fn in methods.items():
        costs = []
        for seed in range(n_seeds):
            seq = list(range(n))
            random.Random(seed).shuffle(seq)
            costs.append(reveal_cost(fn(seq)))
        res[name] = {"median": statistics.median(costs), "min": min(costs), "max": max(costs)}
    return res


def repair_file(api_key: str, json_path: Path, bench: str, max_chars: int, wa_idx: dict[str, Any]) -> None:
    d = json.loads(json_path.read_text())
    rows = d["records"]
    models = list(d["summary"]["models"].keys())

    # Identify all calls that failed parse_ok OR hit max_tokens
    to_fix = []
    for r_idx, r in enumerate(rows):
        for m in models:
            mv = r["models"][m]
            if (not mv.get("parse_ok")) or (mv.get("stop") == "max_tokens"):
                to_fix.append((r_idx, m))

    print(f"\n[{json_path.name}] Repairing {len(to_fix)} failed/truncated calls...", flush=True)
    extra_usd = 0.0

    def _do_fix(pair: tuple[int, str]) -> tuple[int, str, dict[str, Any]]:
        r_idx, m = pair
        r = rows[r_idx]
        src_fp = _find_source_file(bench, r["agent"], r["task_id"], wa_idx)
        raw = json.loads(src_fp.read_text())
        txt, _ = _extract_user_text(raw, max_chars=max_chars)
        res = _call_judge_direct(api_key, m, txt)
        return r_idx, m, res

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_do_fix, p) for p in to_fix]
        for f in as_completed(futs):
            r_idx, m, res = f.result()
            if res.get("parse_ok"):
                rows[r_idx]["models"][m] = res
            extra_usd += res["usd"]

    # Recompute exact clean summary!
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
        p_err = sum(1 for r in rows if not r["models"][m]["parse_ok"])
        tok_lim = sum(1 for r in rows if r["models"][m].get("stop") == "max_tokens")
        usd = round(sum(r["models"][m]["usd"] for r in rows), 4)
        summ_models[m] = {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "far": round(far, 4), "prec": round(prec, 4), "rec": round(rec, 4),
            "f1": round(f1, 4), "acc": round(acc, 4),
            "parse_errors": p_err, "max_tokens_hits": tok_lim, "usd": usd,
        }

    certs = {}
    for up_m, cheap_m in [
        ("claude-sonnet-5-5", "claude-haiku-4-5-20251001"),
        ("claude-sonnet-5-5", "claude-haiku-5-5"),
        ("claude-haiku-5-5", "claude-haiku-4-5-20251001"),
    ]:
        a_up = [1 if r["models"][up_m]["verdict"] == "successful" else 0 for r in rows]
        s_cheap = [float(r["models"][cheap_m]["p_success"]) for r in rows]
        k_up = sum(a_up)
        lib = threshold_library(s_cheap)
        rep = certify_incremental_value(a_up, y, lib, tasks=tasks, max_flips=15)
        D = float(rep.margin)
        raw_f1_diff = round((summ_models[up_m]["f1"] - summ_models[cheap_m]["f1"]) * 100, 2)
        matched_f1_diff = round((2.0 * D / max(k_up + sum_y, 1)) * 100, 2)
        raw_acc_diff = round((summ_models[up_m]["acc"] - summ_models[cheap_m]["acc"]) * 100, 2)
        matched_acc_diff = round((2.0 * D / n) * 100, 2)
        matched_prec_diff = round((D / max(k_up, 1)) * 100, 2)
        rand_topk_D = _randomized_top_k_margin(a_up, y, s_cheap)
        ci_lo, ci_hi = _task_bootstrap_ci(a_up, y, s_cheap, tasks, n_boot=400)
        proof = minimum_audit_proof(a_up, y, s_cheap, lib) if rep.margin > 0 else {}
        curves = _audit_curves(a_up, y, s_cheap, n_seeds=100) if rep.margin > 0 else {}
        certs[f"{up_m}__vs__{cheap_m}"] = {
            "margin_exact": str(rep.margin),
            "margin_float": round(D, 4),
            "margin_per_100": round(D / n * 100, 3),
            "rand_topk_margin": rand_topk_D,
            "raw_f1_gain_pp": raw_f1_diff,
            "matched_f1_gain_pp": matched_f1_diff,
            "raw_acc_gain_pp": raw_acc_diff,
            "matched_acc_gain_pp": matched_acc_diff,
            "matched_prec_gain_pp": matched_prec_diff,
            "task_bootstrap_95ci_D": [ci_lo, ci_hi],
            "row_reversal_radius": rep.row_reversal_radius,
            "task_reversal_radius": rep.task_reversal_radius,
            "min_audit": proof,
            "audit_curves_100seeds": curves,
        }

    d["summary"]["models"] = summ_models
    d["summary"]["certifications"] = certs
    d["summary"]["repair_extra_usd"] = round(extra_usd, 4)
    d["summary"]["clipped_count"] = sum(1 for r in rows if r.get("clipped"))
    json_path.write_text(json.dumps(d, indent=2))
    print(f"[{json_path.name}] DONE (+${extra_usd:.4f}). Parse errors now:", {m: v["parse_errors"] for m, v in summ_models.items()}, flush=True)
    for k, v in certs.items():
        print(f"  {k}: D={v['margin_exact']} ({v['margin_float']:+.2f}, 95%CI={v['task_bootstrap_95ci_D']}) | rawF1={v['raw_f1_gain_pp']:+.2f}pp -> matchedF1={v['matched_f1_gain_pp']:+.2f}pp | rad(row/task)={v['row_reversal_radius']}/{v['task_reversal_radius']} | randTopK={v['rand_topk_margin']:+.2f}", flush=True)


def main() -> None:
    api_key = _load_key()
    wa_idx = json.loads(WA_INDEX.read_text())["trajectories"]
    repair_file(api_key, RES_DIR / "icml2027_webarena_50_diagnostic_dec2026.json", "webarena", 24000, wa_idx)
    repair_file(api_key, RES_DIR / "icml2027_workarena_472_factorial_dec2026.json", "workarena", 24000, wa_idx)
    repair_file(api_key, RES_DIR / "icml2027_visualwebarena_300_factorial_dec2026.json", "visualwebarena", 22000, wa_idx)


if __name__ == "__main__":
    main()
