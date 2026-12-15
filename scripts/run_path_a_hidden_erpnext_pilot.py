#!/usr/bin/env python3
"""Path A Decisive Pilot: Genuinely Hidden Multi-Valued Fields (ZERO badge/header leakage!).

Uses the 24 real ERPNext v15 records from our fair 64-record benchmark where the current form field
is scrolled 100% OFF-SCREEN in s1.png (ONLY the bottom Activity log is visible!):
  - 16 real 4-hop revisit chains (A->B->C->B->D across Item/Customer/Supplier/Issue)
  - 8 real symmetric revert cycles (B->T->B vs T->B->T)

Gives EVERY baseline EQUAL active escalation rights (inspecting s0.png whenever it returns 'inconclusive')
on BOTH claude-haiku-4-5 ($0.15) AND claude-sonnet-5-5 ($0.65):
  1. Latest Displayed Edit (+ escalation if empty)
  2. Set-Difference (new - old) (+ escalation if ambiguous)
  3. Explicitly-Prompted Judge (+ escalation if inconclusive)
  4. Extraction-No-Algebra (+ escalation if inconclusive)
  5. TransitionBalanceVerifier (shuffled transitions + escalation if inconclusive)
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import random
import ssl
import time
from typing import Any
import urllib.request

from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    TransitionBalanceVerifier,
    reconstruct_current_from_transitions,
    strict_value_equal,
)

SRC_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_fair_multihop_temporal_64rec_dec2026.json"
)
SHOTS_DIR = Path("/Users/abrichr/oa/scratch/fair_multihop_temporal_64/shots")
OUT_PATH = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_path_a_hidden_erpnext_24rec_dec2026.json"
)
ENV_PATH = Path("/Users/abrichr/oa/src/openadapt-evals/.env")

PRICING = {
    "claude-sonnet-5-5": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),  # published Haiku 4.5 pricing
}


def _load_key() -> str:
    for line in ENV_PATH.read_text().splitlines():
        if line.strip().startswith("ANTHROPIC_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ["ANTHROPIC_API_KEY"]


def _b64(p: Path) -> str:
    return base64.b64encode(p.read_bytes()).decode("ascii")


def _call_tool(
    *, api_key: str, model: str, system: str, user_text: str, imgs: list[Path], schema: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    content: list[dict[str, Any]] = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _b64(p)}}
        for p in imgs
    ]
    content.append({"type": "text", "text": user_text})
    in_r, out_r = PRICING[model]
    tin = tout = 0
    stop = "err"
    for attempt in range(2):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps({
                "model": model,
                "max_tokens": 1024,
                "system": system,
                "tools": [schema],
                "messages": [{"role": "user", "content": content}],
            }).encode(),
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=90, context=ssl.create_default_context()) as r:
                d = json.loads(r.read().decode())
        except Exception as e:
            stop = f"err:{type(e).__name__}"
            time.sleep(1.5)
            continue
        u = d.get("usage", {})
        tin += int(u.get("input_tokens", 0))
        tout += int(u.get("output_tokens", 0))
        stop = str(d.get("stop_reason", ""))
        for blk in d.get("content", []):
            if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                return blk["input"], {
                    "in_tok": tin, "out_tok": tout,
                    "usd": round((tin * in_r + tout * out_r) / 1e6, 6),
                    "stop": stop,
                }
    return None, {"in_tok": tin, "out_tok": tout, "usd": round((tin * in_r + tout * out_r) / 1e6, 6), "stop": stop}


JUDGE_SCHEMA = {
    "name": "submit_verdict",
    "description": "Submit three-valued temporal verdict.",
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["verified", "rejected", "inconclusive"]},
            "reasoning": {"type": "string"},
        },
        "required": ["verdict", "reasoning"],
    },
}

EXTRACT_SCHEMA = {
    "name": "submit_extraction",
    "description": "Extract visible current field value (ONLY if visible in a form input, NOT Activity log) and Activity log transitions.",
    "input_schema": {
        "type": "object",
        "properties": {
            "visible_form_field_value": {"type": "string", "description": "Current value in the form input field if visible, else empty string ''."},
            "transitions": {
                "type": "array",
                "description": "All visible edit transitions in top-to-bottom order on screen.",
                "items": {
                    "type": "object",
                    "properties": {
                        "old_value": {"type": "string"},
                        "new_value": {"type": "string"},
                    },
                    "required": ["old_value", "new_value"],
                },
            },
            "llm_verdict": {"type": "string", "enum": ["verified", "rejected", "inconclusive"]},
        },
        "required": ["visible_form_field_value", "transitions", "llm_verdict"],
    },
}


def eval_record(api_key: str, model: str, rec: dict[str, Any], seed: int) -> dict[str, Any]:
    rid = rec["record_id"]
    exp = rec["expected_value"]
    gt = bool(rec["gt"])
    s0 = SHOTS_DIR / f"{rid}_s0.png"
    s1 = SHOTS_DIR / f"{rid}_s1.png"

    # 1. Explicitly-Prompted Judge on s1 ONLY (hidden current field!)
    j_in, j_meta = _call_tool(
        api_key=api_key, model=model,
        system=(
            "You are a careful temporal verifier for ERPNext records. "
            "This screenshot shows ONLY the scrolled Activity log (the current form field is off-screen). "
            "WARNING: Activity logs can show reverted edits or symmetric cycles where current state is ambiguous. "
            "Return 'verified' if the current value equals the target, 'rejected' if it does not, or 'inconclusive' if you need to inspect the top form. "
            "You MUST call submit_verdict."
        ),
        user_text=f"Claim to verify: Does this record's CURRENT field value equal '{exp}'?",
        imgs=[s1], schema=JUDGE_SCHEMA,
    )
    judge_tl = (j_in or {}).get("verdict", "inconclusive")

    # 2. Extractor on s1 ONLY (produces transitions + llm_verdict)
    e_in, e_meta = _call_tool(
        api_key=api_key, model=model,
        system=(
            "Extract from this ERPNext Activity log screenshot: "
            "(1) visible_form_field_value (ONLY if an actual form input box is visible, else ''), "
            "(2) transitions array of all 'changed X from OLD to NEW' entries in top-to-bottom display order, "
            "(3) llm_verdict ('verified', 'rejected', or 'inconclusive') for whether the current value equals the target. "
            "You MUST call submit_extraction."
        ),
        user_text=f"Target value to check: '{exp}'. Extract transitions and verdict.",
        imgs=[s1], schema=EXTRACT_SCHEMA,
    )
    raw_trans = (e_in or {}).get("transitions", []) or []
    llm_no_alg_tl = (e_in or {}).get("llm_verdict", "inconclusive")
    trans = [
        StateTransition("target", str(t["old_value"]).strip(), str(t["new_value"]).strip(), order_index=i)
        for i, t in enumerate(raw_trans)
        if isinstance(t, dict) and t.get("old_value") and t.get("new_value")
    ]

    # Latest Displayed Edit (ERPNext Activity log is newest-first at TOP!)
    if trans:
        latest_val = trans[0].new_value
        latest_tl = "verified" if strict_value_equal(exp, latest_val) else "rejected"
    else:
        latest_tl = "inconclusive"

    # Set-Difference (new - old)
    olds = {t.old_value.lower() for t in trans}
    news_map = {t.new_value.lower(): t.new_value for t in trans}
    diff = [v for k, v in news_map.items() if k not in olds]
    if len(diff) == 1:
        setdiff_tl = "verified" if strict_value_equal(exp, diff[0]) else "rejected"
    else:
        setdiff_tl = "inconclusive"

    # TransitionBalanceVerifier (shuffled transitions -> calls adjudicate() directly!)
    shuffled = list(trans)
    random.Random(seed).shuffle(shuffled)
    tbv_res = TransitionBalanceVerifier().adjudicate(expected_value=exp, target_field="target", transitions=shuffled)
    tbv_tl = tbv_res.verdict

    # EQUAL Active Escalation (+1 view = s0.png) for ANY baseline that returned 'inconclusive'!
    esc_verdict = None
    esc_meta = {"in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "not_needed"}
    if "inconclusive" in (judge_tl, llm_no_alg_tl, latest_tl, setdiff_tl, tbv_tl):
        s0_in, esc_meta = _call_tool(
            api_key=api_key, model=model,
            system="Read the top form screenshot (s0) together with the Activity log (s1) and decide whether the CURRENT value equals the target. Return 'verified' or 'rejected'. You MUST call submit_verdict.",
            user_text=f"Does the CURRENT field value equal '{exp}'?",
            imgs=[s0, s1], schema=JUDGE_SCHEMA,
        )
        esc_verdict = (s0_in or {}).get("verdict", "inconclusive")

    return {
        "record_id": rid,
        "regime": rec["regime"],
        "subtype": rec["subtype"],
        "gt": gt,
        "expected": exp,
        "extracted_transitions": [[t.old_value, t.new_value] for t in trans],
        "latest_tl": latest_tl,
        "setdiff_tl": setdiff_tl,
        "judge_tl": judge_tl,
        "llm_no_alg_tl": llm_no_alg_tl,
        "tbv_tl": tbv_tl,
        "esc_verdict": esc_verdict,
        "latest_final": esc_verdict if latest_tl == "inconclusive" else latest_tl,
        "setdiff_final": esc_verdict if setdiff_tl == "inconclusive" else setdiff_tl,
        "judge_final": esc_verdict if judge_tl == "inconclusive" else judge_tl,
        "llm_no_alg_final": esc_verdict if llm_no_alg_tl == "inconclusive" else llm_no_alg_tl,
        "tbv_final": esc_verdict if tbv_tl == "inconclusive" else tbv_tl,
        "usd": round(j_meta["usd"] + e_meta["usd"] + esc_meta["usd"], 6),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    neg = [r for r in rows if not r["gt"]]
    pos = [r for r in rows if r["gt"]]

    def st(tl_k: str, fin_k: str) -> dict[str, Any]:
        far_tl = sum(1 for r in neg if r[tl_k] == "verified")
        rec_tl = sum(1 for r in pos if r[tl_k] == "verified")
        inc_tl = sum(1 for r in rows if r[tl_k] == "inconclusive")
        far_f = sum(1 for r in neg if r[fin_k] == "verified")
        rec_f = sum(1 for r in pos if r[fin_k] == "verified")
        return {
            "single_view_far": f"{far_tl}/{len(neg)}",
            "single_view_rec": f"{rec_tl}/{len(pos)}",
            "escalations": inc_tl,
            "final_far": f"{far_f}/{len(neg)}",
            "final_rec": f"{rec_f}/{len(pos)}",
            "mean_views": round(1.0 + inc_tl / len(rows), 3),
        }

    return {
        "n_total": len(rows),
        "api_usd": round(sum(r["usd"] for r in rows), 4),
        "latest_edit": st("latest_tl", "latest_final"),
        "set_diff": st("setdiff_tl", "setdiff_final"),
        "prompted_judge": st("judge_tl", "judge_final"),
        "ext_no_algebra": st("llm_no_alg_tl", "llm_no_alg_final"),
        "transition_balance": st("tbv_tl", "tbv_final"),
    }


def main() -> None:
    api_key = _load_key()
    src = json.loads(SRC_JSON.read_text())["records"]
    # ONLY genuinely hidden ERPNext records (4-hop revisits + symmetric cycles; ZERO MariaDB silent_write, ZERO Gitea visible headers!)
    recs = [r for r in src if r["app"] == "erpnext" and r["regime"] in ("multihop_4", "symmetric_cycle")]
    print(f"Running Path A hidden-field ERPNext pilot on {len(recs)} records (16 4-hop + 8 sym cycles)...", flush=True)
    out = {"models": {}}
    for model in ("claude-haiku-4-5", "claude-sonnet-5-5"):
        rows = []
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(eval_record, api_key, model, r, 42 + i) for i, r in enumerate(recs)]
            for f in as_completed(futs):
                rows.append(f.result())
        rows.sort(key=lambda r: r["record_id"])
        summ = summarize(rows)
        out["models"][model] = {"summary": summ, "records": rows}
        print(f"=== {model} ===", json.dumps(summ, indent=2), flush=True)
    OUT_PATH.write_text(json.dumps(out, indent=2))
    print("Saved:", OUT_PATH, flush=True)


if __name__ == "__main__":
    main()
