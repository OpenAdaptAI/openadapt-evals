#!/usr/bin/env python3
"""AgentRewardBench WebArena Pilot: Structured Provenance-Grounded Verification (ReqVerify) vs. Holistic Judge.

Uses the EXACT official AgentRewardBench trajectory inputs (chat_messages['regular'][1]['content'])
and official human ground-truth labels (annotations.csv) on a stratified 50-trajectory pilot
(25 Successful + 25 Unsuccessful, random seed 42) across BOTH claude-haiku-4-5 and claude-sonnet-5-5.

Compares on IDENTICAL inputs and equal max_tokens=1024:
  1. Official published AgentRewardBench claude-3.7-sonnet-noscreen baseline
  2. Same-model Holistic Judge (exact official AgentRewardBench system prompt)
  3. Structured Provenance-Grounded Verifier (ReqVerify, Ours):
     - Decomposes goal into atomic state predicates
     - Grounds each predicate in observed final AXTree/action evidence -> verified | falsified | unverified
     - Deterministic conjunctive 3-valued rule:
         * Verified     iff ALL predicates == 'verified'
         * Rejected     iff ANY predicate == 'falsified'
         * Inconclusive iff no 'falsified' and >=1 'unverified' (binary-scored as conservative Reject, plus selective risk-coverage)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import random
import re
import ssl
import time
from typing import Any
import urllib.request

INDEX_PATH = Path("/Users/abrichr/oa/scratch/ext_audit/arb_unique_index.json")
OUT_PATH = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_arb_reqverify_50pilot_dec2026.json"
)
ENV_PATH = Path("/Users/abrichr/oa/src/openadapt-evals/.env")

PRICING = {
    "claude-sonnet-5-5": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),
}


def _load_key() -> str:
    for line in ENV_PATH.read_text().splitlines():
        if line.strip().startswith("ANTHROPIC_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ["ANTHROPIC_API_KEY"]


def _extract_user_text(d: dict[str, Any]) -> str:
    content = d["chat_messages"]["regular"][1]["content"]
    if isinstance(content, str):
        return content
    parts = []
    for blk in content:
        if isinstance(blk, dict) and blk.get("type") == "text":
            parts.append(blk.get("text", ""))
        elif isinstance(blk, str):
            parts.append(blk)
    return "\n".join(parts)


def _anthropic_call(
    *,
    api_key: str,
    model: str,
    system: str,
    user_text: str,
    tool_schema: dict[str, Any] | None = None,
    max_tokens: int = 1024,
) -> tuple[Any, dict[str, Any]]:
    in_r, out_r = PRICING[model]
    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user_text}],
    }
    if tool_schema:
        payload["tools"] = [tool_schema]
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usage", {})
            tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
            meta = {"in_tok": tin, "out_tok": tout, "usd": round((tin * in_r + tout * out_r) / 1e6, 6), "stop": d.get("stop_reason", "")}
            if tool_schema:
                for blk in d.get("content", []):
                    if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                        return blk["input"], meta
                return None, meta
            txt = "".join(blk.get("text", "") for blk in d.get("content", []) if blk.get("type") == "text")
            return txt, meta
        except Exception as e:
            if attempt == 2:
                return None, {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": f"err:{type(e).__name__}"}
            time.sleep(1.5 * (attempt + 1))
    return None, {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "err"}


REQVERIFY_SCHEMA = {
    "name": "submit_predicate_audit",
    "description": "Decompose the task goal into atomic verifiable predicates and ground each strictly in observed final state/actions.",
    "input_schema": {
        "type": "object",
        "properties": {
            "predicates": {
                "type": "array",
                "description": "2 to 5 concrete atomic requirements from the user goal (entity/target, required fields/filters/sorting, persistence/confirmation, completeness).",
                "items": {
                    "type": "object",
                    "properties": {
                        "requirement": {"type": "string"},
                        "observed_evidence": {"type": "string", "description": "Exact evidence from final AXTree/URL/action outputs (do NOT trust agent self-report alone)."},
                        "status": {
                            "type": "string",
                            "enum": ["verified", "falsified", "unverified"],
                            "description": "'verified' ONLY if post-action state confirms it; 'falsified' if contradicted or wrong entity/filter/missing action; 'unverified' if observation is cut off, unconfirmed, or ambiguous.",
                        },
                    },
                    "required": ["requirement", "observed_evidence", "status"],
                },
            },
        },
        "required": ["predicates"],
    },
}

REQVERIFY_SYSTEM = (
    "You are a strict, provenance-grounded web-agent auditor. "
    "Decompose the task goal into concrete atomic requirements (exact target entity/scope, required filters/sorting/values, "
    "completeness across all matching items, and confirmed post-action state). "
    "For EACH requirement, check the final webpage state (URL + accessibility tree) and action history: "
    "- Mark 'verified' ONLY when observed post-action state directly confirms the requirement holds NOW (not merely in an earlier step or in the agent's unverified final message). "
    "- Mark 'falsified' if the agent acted on the wrong entity/scope, missed a constraint/filter/item, gave a wrong answer, or the final state contradicts the requirement. "
    "- Mark 'unverified' if the final observation does not show whether the requirement succeeded (e.g., submitted without confirmation or off-screen). "
    "You MUST call submit_predicate_audit."
)


def eval_one(api_key: str, model: str, key_str: str, meta: dict[str, Any]) -> dict[str, Any]:
    d = json.loads(Path(meta["file"]).read_text())
    orig_sys = d["chat_messages"]["regular"][0]["content"]
    user_text = _extract_user_text(d)
    # Truncate extremely long AXTree prompts safely to ~24k chars (~6k tokens) identically for BOTH arms
    if len(user_text) > 24000:
        user_text = user_text[:24000] + "\n...[truncated]..."

    # Official archived claude-3.7-sonnet verdict if this file is claude-3.7-sonnet-noscreen
    pub_ok = None
    if d.get("judge") == "claude-3.7-sonnet-noscreen":
        c = ((d.get("response") or {}).get("choices") or [{}])[0].get("message", {}).get("content", "")
        m = re.search(r"<success>\s*(successful|unsuccessful)\s*</success>", c, re.I)
        if m:
            pub_ok = m.group(1).lower() == "successful"

    # Arm 1: Same-model Holistic Judge (exact official AgentRewardBench system prompt!)
    h_txt, h_meta = _anthropic_call(api_key=api_key, model=model, system=orig_sys, user_text=user_text, max_tokens=1024)
    h_ok = False
    if isinstance(h_txt, str):
        m = re.search(r"<success>\s*(successful|unsuccessful)\s*</success>", h_txt, re.I)
        if m:
            h_ok = m.group(1).lower() == "successful"

    # Arm 2: Structured Provenance-Grounded Verifier (ReqVerify, Ours)
    r_in, r_meta = _anthropic_call(
        api_key=api_key, model=model, system=REQVERIFY_SYSTEM, user_text=user_text, tool_schema=REQVERIFY_SCHEMA, max_tokens=1024
    )
    preds = (r_in or {}).get("predicates") or []
    statuses = [p.get("status", "unverified") for p in preds if isinstance(p, dict)]
    if not statuses:
        req_verdict = "inconclusive"
    elif any(s == "falsified" for s in statuses):
        req_verdict = "rejected"
    elif all(s == "verified" for s in statuses):
        req_verdict = "verified"
    else:
        req_verdict = "inconclusive"

    return {
        "key": key_str,
        "goal": (d.get("goal") or "")[:120],
        "human_ok": bool(meta["human_ok"]),
        "pub_c37_ok": pub_ok,
        "holistic_ok": h_ok,
        "reqverify_verdict": req_verdict,
        "reqverify_binary_ok": req_verdict == "verified",
        "n_predicates": len(statuses),
        "pred_statuses": statuses,
        "usd_holistic": h_meta["usd"],
        "usd_reqverify": r_meta["usd"],
    }


def metrics(rows: list[dict[str, Any]], pred_key: str) -> dict[str, Any]:
    tp = sum(1 for r in rows if r["human_ok"] and r[pred_key])
    fp = sum(1 for r in rows if (not r["human_ok"]) and r[pred_key])
    fn = sum(1 for r in rows if r["human_ok"] and (not r[pred_key]))
    tn = sum(1 for r in rows if (not r["human_ok"]) and (not r[pred_key]))
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    far = fp / max(fp + tn, 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    acc = (tp + tn) / max(len(rows), 1)
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "far": f"{fp}/{fp+tn} ({far:.1%})",
        "prec": f"{prec:.1%}",
        "rec": f"{tp}/{tp+fn} ({rec:.1%})",
        "f1": f"{f1:.1%}",
        "acc": f"{acc:.1%}",
    }


def main() -> None:
    api_key = _load_key()
    idx = json.loads(INDEX_PATH.read_text())["trajectories"]
    pos = sorted([(k, v) for k, v in idx.items() if v["human_ok"]])
    neg = sorted([(k, v) for k, v in idx.items() if not v["human_ok"]])
    rng = random.Random(42)
    sample = rng.sample(pos, 25) + rng.sample(neg, 25)
    print(f"Running 50-trajectory stratified AgentRewardBench WebArena pilot (25 Pos + 25 Neg)...", flush=True)

    out: dict[str, Any] = {"n_pilot": len(sample), "models": {}}
    t0 = time.time()
    for model in ("claude-haiku-4-5", "claude-sonnet-5-5"):
        rows = []
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(eval_one, api_key, model, k, v) for k, v in sample]
            for f in as_completed(futs):
                rows.append(f.result())
        rows.sort(key=lambda r: r["key"])
        m_hol = metrics(rows, "holistic_ok")
        m_req = metrics(rows, "reqverify_binary_ok")
        n_inc = sum(1 for r in rows if r["reqverify_verdict"] == "inconclusive")
        # Selective accuracy on decided subset (non-inconclusive)
        decided = [r for r in rows if r["reqverify_verdict"] != "inconclusive"]
        sel_far_n = sum(1 for r in decided if (not r["human_ok"]) and r["reqverify_binary_ok"])
        sel_neg = sum(1 for r in decided if not r["human_ok"])
        sel_acc = sum(1 for r in decided if r["human_ok"] == r["reqverify_binary_ok"]) / max(len(decided), 1)
        usd = round(sum(r["usd_holistic"] + r["usd_reqverify"] for r in rows), 4)
        summ = {
            "api_usd": usd,
            "holistic_same_model": m_hol,
            "reqverify_ours": m_req,
            "reqverify_inconclusive": f"{n_inc}/{len(rows)} ({n_inc/len(rows):.1%})",
            "reqverify_selective_acc": f"{sel_acc:.1%} (n={len(decided)}, FAR={sel_far_n}/{sel_neg})",
        }
        out["models"][model] = {"summary": summ, "records": rows}
        print(f"\n=== {model} (${usd}) ===", flush=True)
        print(json.dumps(summ, indent=2), flush=True)

    out["wall_s"] = round(time.time() - t0, 1)
    OUT_PATH.write_text(json.dumps(out, indent=2))
    print(f"\nSaved to {OUT_PATH} ({out['wall_s']}s)", flush=True)


if __name__ == "__main__":
    main()
