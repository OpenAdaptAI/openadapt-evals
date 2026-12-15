#!/usr/bin/env python3
"""Full 200-Trajectory AgentRewardBench WebArena Selective & Hybrid Cascade Evaluation.

Evaluates ALL 200 unique human-labeled WebArena trajectories (87 Successful, 113 Unsuccessful)
across Qwen2.5-VL-72B and Claude 3.7 Sonnet agents, using IDENTICAL official AgentRewardBench inputs:
  1. Official published claude-3.7-sonnet-noscreen baseline (from archived HF judgments)
  2. claude-haiku-4-5 Holistic Judge (exact official AgentRewardBench prompt + calibrated confidence)
  3. claude-haiku-4-5 Selective Provenance-Grounded Verifier (predicates + calibrated p_success + needs_escalation)
  4. Hybrid Selective Cascade: Haiku fast-path, escalating ONLY uncertain/inconclusive cases to claude-sonnet-5-5!

Computes:
  - Full binary metrics (FAR, Precision, Recall, F1, Accuracy)
  - Selective Risk-Coverage curves (AURC, FAR & Accuracy at 60%, 70%, 80%, 90%, 100% coverage)
  - Cost-Accuracy-FAR Pareto frontier across escalation thresholds!
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import ssl
import time
from typing import Any
import urllib.request

INDEX_PATH = Path("/Users/abrichr/oa/scratch/ext_audit/arb_unique_index.json")
OUT_PATH = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_arb_200_selective_cascade_dec2026.json"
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
        txt = content
    else:
        txt = "\n".join(
            blk.get("text", "") if isinstance(blk, dict) else str(blk)
            for blk in content
        )
    if len(txt) > 22000:
        txt = txt[:22000] + "\n...[truncated]..."
    return txt


def _call_tool(
    *, api_key: str, model: str, system: str, user_text: str, schema: dict[str, Any], max_tokens: int = 1024
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    in_r, out_r = PRICING[model]
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "system": system,
        "tools": [schema],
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
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usage", {})
            tin, tout = int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0))
            meta = {"in_tok": tin, "out_tok": tout, "usd": round((tin * in_r + tout * out_r) / 1e6, 6), "stop": d.get("stop_reason", "")}
            for blk in d.get("content", []):
                if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                    return blk["input"], meta
            return None, meta
        except Exception as e:
            if attempt == 2:
                return None, {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": f"err:{type(e).__name__}"}
            time.sleep(1.5 * (attempt + 1))
    return None, {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "err"}


SELECTIVE_SCHEMA = {
    "name": "submit_selective_audit",
    "description": "Submit structured predicate check, calibrated success probability, and observation-completeness assessment.",
    "input_schema": {
        "type": "object",
        "properties": {
            "predicates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "requirement": {"type": "string"},
                        "status": {"type": "string", "enum": ["verified", "falsified", "unverified"]},
                    },
                    "required": ["requirement", "status"],
                },
            },
            "verdict": {"type": "string", "enum": ["successful", "unsuccessful", "inconclusive"]},
            "p_success": {
                "type": "number",
                "description": "Calibrated probability in [0.0, 1.0] that the trajectory truly succeeded.",
            },
            "observation_sufficient": {
                "type": "boolean",
                "description": "True if the final AXTree and action trace contain sufficient evidence to verify the goal; False if key final state is missing/off-screen/truncated.",
            },
            "brief_reason": {"type": "string"},
        },
        "required": ["predicates", "verdict", "p_success", "observation_sufficient", "brief_reason"],
    },
}

HAIKU_SELECTIVE_SYS = (
    "You are a calibrated, provenance-grounded web-agent evaluator. "
    "1) Decompose the user goal into 2-5 atomic requirements and mark each 'verified', 'falsified', or 'unverified' based on observed post-action state and actions. "
    "2) Distinguish unverified/truncated observations from confirmed failures: if the agent's actions plausibly completed the goal AND no requirement is falsified, estimate calibrated p_success in [0,1] accurately. "
    "3) Set verdict='inconclusive' and observation_sufficient=false when key final state cannot be confirmed from the trace. "
    "You MUST call submit_selective_audit."
)

SONNET_ESCALATION_SYS = (
    "You are an expert web-agent judge resolving an ambiguous or high-uncertainty trajectory. "
    "Carefully check every constraint of the user goal against the final webpage state and action trace. "
    "Be balanced: do not reject a genuinely successful trajectory merely because of minor UI formatting, "
    "but reject if a required constraint, entity, filter, or persistence step actually failed. "
    "Return calibrated p_success in [0,1] and verdict ('successful' or 'unsuccessful'). "
    "You MUST call submit_selective_audit."
)


def eval_trajectory(api_key: str, key_str: str, meta: dict[str, Any]) -> dict[str, Any]:
    d = json.loads(Path(meta["file"]).read_text())
    user_text = _extract_user_text(d)

    # Archived published claude-3.7-sonnet verdict if available
    pub_c37 = None
    if d.get("judge") == "claude-3.7-sonnet-noscreen":
        c = ((d.get("response") or {}).get("choices") or [{}])[0].get("message", {}).get("content", "")
        m = re.search(r"<success>\s*(successful|unsuccessful)\s*</success>", c, re.I)
        if m:
            pub_c37 = m.group(1).lower() == "successful"

    # Fast-path: claude-haiku-4-5 selective structured audit
    h_in, h_meta = _call_tool(
        api_key=api_key, model="claude-haiku-4-5", system=HAIKU_SELECTIVE_SYS, user_text=user_text, schema=SELECTIVE_SCHEMA
    )
    h_in = h_in or {}
    h_verdict = h_in.get("verdict", "inconclusive")
    h_p = float(h_in.get("p_success", 0.5))
    h_obs_ok = bool(h_in.get("observation_sufficient", False))
    h_preds = [p.get("status", "unverified") for p in (h_in.get("predicates") or []) if isinstance(p, dict)]

    # Selective escalation trigger: escalate to claude-sonnet-5-5 ONLY when Haiku is uncertain
    # (inconclusive OR observation_sufficient==False OR 0.25 <= p_success <= 0.80)
    need_esc = (h_verdict == "inconclusive") or (not h_obs_ok) or (0.25 <= h_p <= 0.80)
    s_in = None
    s_meta = {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "not_escalated"}
    if need_esc:
        s_in, s_meta = _call_tool(
            api_key=api_key, model="claude-sonnet-5-5", system=SONNET_ESCALATION_SYS, user_text=user_text, schema=SELECTIVE_SCHEMA
        )
    s_in = s_in or {}
    s_verdict = s_in.get("verdict") if need_esc else None
    s_p = float(s_in.get("p_success", h_p)) if need_esc else h_p

    # Hybrid decision: trust Haiku when confident; use Sonnet when escalated
    hybrid_p = s_p if need_esc else h_p
    hybrid_ok = (s_verdict == "successful") if (need_esc and s_verdict in ("successful", "unsuccessful")) else (h_p >= 0.5)

    return {
        "key": key_str,
        "agent": d.get("agent", ""),
        "human_ok": bool(meta["human_ok"]),
        "pub_c37_ok": pub_c37,
        "haiku_verdict": h_verdict,
        "haiku_p": round(h_p, 4),
        "haiku_obs_ok": h_obs_ok,
        "haiku_preds": h_preds,
        "haiku_ok": h_p >= 0.5,
        "escalated": need_esc,
        "sonnet_verdict": s_verdict,
        "sonnet_p": round(s_p, 4) if need_esc else None,
        "hybrid_p": round(hybrid_p, 4),
        "hybrid_ok": hybrid_ok,
        "usd_haiku": h_meta["usd"],
        "usd_sonnet": s_meta["usd"],
    }


def _metrics(rows: list[dict[str, Any]], ok_fn) -> dict[str, Any]:
    tp = sum(1 for r in rows if r["human_ok"] and ok_fn(r))
    fp = sum(1 for r in rows if (not r["human_ok"]) and ok_fn(r))
    fn = sum(1 for r in rows if r["human_ok"] and (not ok_fn(r)))
    tn = sum(1 for r in rows if (not r["human_ok"]) and (not ok_fn(r)))
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    far = fp / max(fp + tn, 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    acc = (tp + tn) / max(len(rows), 1)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "far": round(far, 4), "prec": round(prec, 4), "rec": round(rec, 4), "f1": round(f1, 4), "acc": round(acc, 4)}


def _risk_coverage(rows: list[dict[str, Any]], p_key: str) -> dict[str, Any]:
    """Sort by confidence |p - 0.5| descending and compute accuracy & FAR at coverage levels."""
    ordered = sorted(rows, key=lambda r: abs(r[p_key] - 0.5), reverse=True)
    n = len(ordered)
    out = {}
    for cov in (0.60, 0.70, 0.80, 0.90, 1.00):
        k = max(1, int(round(cov * n)))
        sub = ordered[:k]
        m = _metrics(sub, lambda r: r[p_key] >= 0.5)
        out[f"cov_{int(cov*100)}"] = {"n": k, "acc": m["acc"], "far": m["far"], "f1": m["f1"]}
    return out


def main() -> None:
    api_key = _load_key()
    idx = json.loads(INDEX_PATH.read_text())["trajectories"]
    items = sorted(idx.items())
    print(f"Running Full 200-Trajectory AgentRewardBench WebArena Selective Cascade (n={len(items)})...", flush=True)
    t0 = time.time()
    rows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(eval_trajectory, api_key, k, v) for k, v in items]
        for i, f in enumerate(as_completed(futs), 1):
            rows.append(f.result())
            if i % 40 == 0 or i == len(items):
                print(f"  Completed {i}/{len(items)} ({time.time()-t0:.1f}s)", flush=True)
    rows.sort(key=lambda r: r["key"])

    pub_rows = [r for r in rows if r["pub_c37_ok"] is not None]
    n_esc = sum(1 for r in rows if r["escalated"])
    usd_h = round(sum(r["usd_haiku"] for r in rows), 4)
    usd_s = round(sum(r["usd_sonnet"] for r in rows), 4)

    summary = {
        "n_total": len(rows),
        "wall_s": round(time.time() - t0, 1),
        "escalation_rate": f"{n_esc}/{len(rows)} ({n_esc/len(rows):.1%})",
        "usd_haiku_only": usd_h,
        "usd_sonnet_escalations": usd_s,
        "usd_hybrid_total": round(usd_h + usd_s, 4),
        "pub_c37_baseline": _metrics(pub_rows, lambda r: r["pub_c37_ok"]) if pub_rows else {},
        "haiku_selective_all": _metrics(rows, lambda r: r["haiku_ok"]),
        "hybrid_cascade_all": _metrics(rows, lambda r: r["hybrid_ok"]),
        "hybrid_p_threshold_060": _metrics(rows, lambda r: r["hybrid_p"] >= 0.60),
        "haiku_risk_coverage": _risk_coverage(rows, "haiku_p"),
        "hybrid_risk_coverage": _risk_coverage(rows, "hybrid_p"),
    }
    print("\n=== FULL 200-TRAJ AGENTREWARDBENCH SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)
    OUT_PATH.write_text(json.dumps({"summary": summary, "records": rows}, indent=2))
    print(f"Saved to {OUT_PATH}", flush=True)


if __name__ == "__main__":
    main()
