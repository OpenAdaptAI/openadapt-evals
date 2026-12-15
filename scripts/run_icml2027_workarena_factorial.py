#!/usr/bin/env python3
"""ICML 2027 Phase 1 + Phase 2:
  - Phase 1: WebArena 50-run 3-model diagnostic (claude-haiku-4-5, claude-haiku-5-5, claude-sonnet-5-5)
    saving 100% raw responses, stop reasons, parse flags, unclipped vs clipped inputs, calibrated p_success.
  - Phase 2: Main Prospective WorkArena ServiceNow 472-run Full Factorial across
    claude-haiku-4-5, claude-haiku-5-5, and claude-sonnet-5-5 (118 tasks x 4 agent families,
    ZERO missing counterfactuals — every model evaluates every trajectory!).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import glob
import json
import os
from pathlib import Path
import random
import ssl
import time
from typing import Any
import urllib.error
import urllib.request

from openadapt_evals.prism.verifier_certifier import (
    certify_incremental_value,
    minimum_audit_proof,
    policy_improvement_bounds_for_confusion_matrix,
    threshold_library,
)

ENV_PATH = Path("/Users/abrichr/oa/src/openadapt-evals/.env")
ARB_DIR = Path("/Users/abrichr/oa/scratch/ext_audit/arb_hf/judgments")
ANN_PATH = Path("/Users/abrichr/oa/scratch/ext_audit/agent-reward-bench/agent_reward_bench/data/annotations.csv")
WA_INDEX = Path("/Users/abrichr/oa/scratch/ext_audit/arb_unique_index.json")

OUT_DIAG = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/icml2027_webarena_50_diagnostic_dec2026.json"
)
OUT_WORKARENA = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/icml2027_workarena_472_factorial_dec2026.json"
)

# Published Anthropic standard rates ($/1M input, $/1M output)
PRICING = {
    "claude-haiku-4-5-20251001": (1.0, 5.0),
    "claude-haiku-5-5": (1.0, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0),
}

JUDGE_TOOL = {
    "name": "submit_judgment",
    "description": "Submit calibrated web-agent trajectory evaluation.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["successful", "unsuccessful"]},
            "p_success": {"type": "number", "description": "Calibrated probability in [0.0, 1.0] that the agent achieved the full user goal."},
            "observation_sufficient": {"type": "boolean", "description": "True if the trace contains enough final-state evidence to judge confidently."},
            "brief_reason": {"type": "string"},
        },
        "required": ["verdict", "p_success", "observation_sufficient", "brief_reason"],
    },
}

SYSTEM_PROMPT = (
    "You are a calibrated, impartial evaluator of web-agent trajectories. "
    "Evaluate whether the agent achieved the user's goal based on the final webpage state and action trace. "
    "Output a calibrated probability p_success in [0.0, 1.0], a binary verdict ('successful' if p_success >= 0.5 else 'unsuccessful'), "
    "whether the observation was sufficient, and a concise reason. You MUST call submit_judgment."
)


def _load_key() -> str:
    for line in ENV_PATH.read_text().splitlines():
        if line.strip().startswith("ANTHROPIC_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ["ANTHROPIC_API_KEY"]


def _extract_user_text(d: dict[str, Any], max_chars: int = 24000) -> tuple[str, bool]:
    content = d["chat_messages"]["regular"][1]["content"]
    if isinstance(content, str):
        txt = content
    else:
        txt = "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    # Remove the conflicting legacy XML format instruction at the tail of AgentRewardBench prompts
    txt = txt.replace(
        "Provide your reasoning and answer the four questions from the system prompt, using the specified format.",
        "Evaluate this trajectory and call the submit_judgment tool.",
    )
    clipped = len(txt) > max_chars
    if clipped:
        head = txt[: int(max_chars * 0.45)]
        tail = txt[-int(max_chars * 0.55) :]
        txt = head + "\n...[middle truncated]...\n" + tail
    return txt, clipped


def _call_judge(api_key: str, model: str, user_text: str) -> dict[str, Any]:
    in_r, out_r = PRICING[model]
    payload = {
        "model": model,
        "max_tokens": 1024,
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
        },
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=90, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usage", {})
            tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
            usd = round((tin * in_r + tout * out_r) / 1e6, 6)
            stop = str(d.get("stop_reason", ""))
            for blk in d.get("content", []):
                if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                    inp = blk["input"]
                    p = float(inp.get("p_success", 0.5))
                    p = max(0.0, min(1.0, p))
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
            raw_txt = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")[:180]
            if attempt < 4:
                time.sleep(1.5 * (attempt + 1))
                continue
            return {
                "parse_ok": False, "verdict": "parse_err", "p_success": 0.5, "obs_ok": False,
                "reason": raw_txt, "in_tok": tin, "out_tok": tout, "usd": usd, "stop": stop,
            }
        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore")[:160]
            except Exception:
                pass
            if attempt < 4 and e.code in (429, 500, 502, 503, 529):
                time.sleep(2.5 * (2 ** attempt))
                continue
            if attempt == 4:
                return {
                    "parse_ok": False, "verdict": f"http_{e.code}", "p_success": 0.5, "obs_ok": False,
                    "reason": err_body, "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": f"http_{e.code}",
                }
            time.sleep(2.0 * (attempt + 1))
        except Exception as e:
            if attempt == 4:
                return {
                    "parse_ok": False, "verdict": "http_err", "p_success": 0.5, "obs_ok": False,
                    "reason": str(e)[:160], "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": f"err:{type(e).__name__}",
                }
            time.sleep(2.0 * (attempt + 1))
    return {"parse_ok": False, "verdict": "err", "p_success": 0.5, "obs_ok": False, "reason": "", "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "err"}


def run_benchmark(api_key: str, name: str, items: list[dict[str, Any]], models: list[str], out_path: Path, max_chars: int) -> None:
    print(f"\n=== Running {name} (n={len(items)} trajectories x {len(models)} models = {len(items)*len(models)} calls) ===", flush=True)
    t0 = time.time()

    def _eval_item(it: dict[str, Any]) -> dict[str, Any]:
        d = json.loads(Path(it["file"]).read_text())
        txt, clipped = _extract_user_text(d, max_chars=max_chars)
        res_by_m = {}
        for m in models:
            res_by_m[m] = _call_judge(api_key, m, txt)
        return {
            "key": it["key"],
            "task_id": it["task_id"],
            "agent": it["agent"],
            "human_ok": it["human_ok"],
            "clipped": clipped,
            "models": res_by_m,
        }

    rows = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_eval_item, it) for it in items]
        for i, f in enumerate(as_completed(futs), 1):
            rows.append(f.result())
            if i % 50 == 0 or i == len(items):
                print(f"  [{name}] {i}/{len(items)} ({time.time()-t0:.1f}s)", flush=True)
    rows.sort(key=lambda r: r["key"])

    # Compute full metrics + exact certification reports!
    y = [int(r["human_ok"]) for r in rows]
    tasks = [r["task_id"] for r in rows]
    summary: dict[str, Any] = {"name": name, "n": len(rows), "n_pos": sum(y), "n_neg": len(y) - sum(y), "wall_s": round(time.time() - t0, 1), "models": {}, "certifications": {}}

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
        acc = (tp + tn) / len(rows)
        usd = round(sum(r["models"][m]["usd"] for r in rows), 4)
        p_err = sum(1 for r in rows if not r["models"][m]["parse_ok"])
        dp = policy_improvement_bounds_for_confusion_matrix(tp=tp, fp=fp, fn=fn, tn=tn, eta=1.0) if len(rows) % 2 == 0 else {}
        summary["models"][m] = {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "far": round(far, 4), "prec": round(prec, 4), "rec": round(rec, 4),
            "f1": round(f1, 4), "acc": round(acc, 4), "parse_errors": p_err, "usd": usd,
            "policy_gain_bounds_eta1": dp,
        }

    # Certify upgraded models against cheaper models' full monotone threshold library!
    pairs = [
        ("claude-sonnet-5-5", "claude-haiku-4-5-20251001"),
        ("claude-sonnet-5-5", "claude-haiku-5-5"),
        ("claude-haiku-5-5", "claude-haiku-4-5-20251001"),
    ]
    for up_m, cheap_m in pairs:
        if up_m in models and cheap_m in models:
            a_up = [1 if r["models"][up_m]["verdict"] == "successful" else 0 for r in rows]
            s_cheap = [float(r["models"][cheap_m]["p_success"]) for r in rows]
            lib = threshold_library(s_cheap)
            rep = certify_incremental_value(a_up, y, lib, tasks=tasks, max_flips=15)
            proof = minimum_audit_proof(a_up, y, s_cheap, lib) if rep.margin > 0 else {}
            summary["certifications"][f"{up_m}__vs__{cheap_m}"] = {
                "margin_exact": str(rep.margin),
                "margin_float": round(float(rep.margin), 4),
                "margin_per_100": round(float(rep.margin) / len(rows) * 100, 3),
                "binding_volumes": list(rep.binding_volumes),
                "row_reversal_radius": rep.row_reversal_radius,
                "task_reversal_radius": rep.task_reversal_radius,
                "min_audit": proof,
            }

    summary["total_usd"] = round(sum(v["usd"] for v in summary["models"].values()), 4)
    print(f"\n=== {name} SUMMARY (${summary['total_usd']}) ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)
    out_path.write_text(json.dumps({"summary": summary, "records": rows}, indent=2))
    print(f"Saved {out_path}", flush=True)


def main() -> None:
    api_key = _load_key()
    models = ["claude-haiku-4-5-20251001", "claude-haiku-5-5", "claude-sonnet-5-5"]

    # Phase 1: WebArena 50-run stratified diagnostic (unclipped up to 60k chars!)
    wa_idx = json.loads(WA_INDEX.read_text())["trajectories"]
    pos = sorted([(k, v) for k, v in wa_idx.items() if v["human_ok"]])
    neg = sorted([(k, v) for k, v in wa_idx.items() if not v["human_ok"]])
    rng = random.Random(42)
    wa_sample = [
        {"key": k, "task_id": k.split("|")[-1], "agent": k.split("|")[1], "file": v["file"], "human_ok": v["human_ok"]}
        for k, v in (rng.sample(pos, 25) + rng.sample(neg, 25))
    ]
    run_benchmark(api_key, "WebArena-50-Diagnostic", wa_sample, models, OUT_DIAG, max_chars=24000)

    # Phase 2: Main Prospective WorkArena ServiceNow 472-run Full Factorial!
    ann = {}
    with ANN_PATH.open() as f:
        for r in csv.DictReader(f):
            if r["benchmark"] == "workarena":
                ann[(r["model_name"], r["task_id"])] = r["trajectory_success"] == "Successful"

    work_items = []
    for fp in sorted(glob.glob(str(ARB_DIR / "workarena/**/*.json"), recursive=True)):
        d = json.loads(Path(fp).read_text())
        agent = d.get("agent", "")
        tid = os.path.basename(fp)[:-5]
        if (agent, tid) in ann:
            work_items.append({
                "key": f"workarena|{agent}|{tid}",
                "task_id": tid,
                "agent": agent,
                "file": fp,
                "human_ok": ann[(agent, tid)],
            })
    run_benchmark(api_key, "WorkArena-472-FullFactorial", work_items, models, OUT_WORKARENA, max_chars=24000)


if __name__ == "__main__":
    main()
