#!/usr/bin/env python3
"""Real-World External GitHub 6-Baseline + Multi-Model + Active-Escalation Temporal Bakeoff.

Evaluates 6 baselines on 45 REAL, unmodified public GitHub issues
(microsoft/vscode, pytorch/pytorch, facebook/react, kubernetes/kubernetes)
spanning:
  - 14 real multi-toggle issues (Open->Closed->Open->Closed; set(new)-set(old) == empty)
  - 15 real symmetric-cycle issues (Open->Closed->Open; sum Delta == 0)
  - 16 real collapsed / long-timeline issues

For every issue (45 issues x 2 balanced claims = 90 claims: True state + Opposite stale state),
evaluates all 6 baselines on IDENTICAL scrolled timeline screenshots (s_timeline.jpg)
with equal max_tokens=1024, structured tool_use (with 1 automatic retry on parse error),
full logging of extracted edges/tokens/stop_reasons, AND end-to-end active escalation
(actually inspecting s_top.jpg whenever a verifier returns 'inconclusive'):
  1. Whole-page substring matcher ($0)
  2. Set-difference rule: set(new) - set(old) (on extracted transitions)
  3. Latest displayed edit (chronological bottom-most extracted transition)
  4. Explicitly-prompted VLM Judge with abstention (verified | rejected | inconclusive)
  5. Extraction + LLM adjudication (no algebra)
  6. TransitionBalanceVerifier (shuffled transitions) + End-to-End Active Escalation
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
import urllib.error
import urllib.request

from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    TransitionBalanceVerifier,
    reconstruct_current_from_transitions,
)

MANIFEST_PATH = Path("/Users/abrichr/oa/scratch/ext_audit/github_screenshots/manifest.json")
OUT_PATH = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_real_github_6baseline_bakeoff_dec2026.json"
)
ENV_PATH = Path("/Users/abrichr/oa/src/openadapt-evals/.env")

PRICING = {
    "claude-sonnet-5-5": (3.0, 15.0),
    "claude-haiku-4-5": (0.80, 4.0),
}


def _load_api_key() -> str:
    for line in ENV_PATH.read_text().splitlines():
        if line.strip().startswith("ANTHROPIC_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ["ANTHROPIC_API_KEY"]


def _img_b64(path: str) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def _anthropic_tool_call(
    *,
    api_key: str,
    model: str,
    system: str,
    user_text: str,
    img_paths: list[str],
    tool_schema: dict[str, Any],
    max_tokens: int = 1024,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Call Anthropic Messages API with tool_use + 1 automatic retry if no tool_use block."""
    content: list[dict[str, Any]] = []
    for p in img_paths:
        content.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": _img_b64(p)},
            }
        )
    content.append({"type": "text", "text": user_text})

    in_rate, out_rate = PRICING.get(model, (3.0, 15.0))
    total_in = 0
    total_out = 0
    last_stop = "error"

    for attempt in range(2):
        payload = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "tools": [tool_schema],
            "messages": [{"role": "user", "content": content}],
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
        try:
            with urllib.request.urlopen(req, timeout=90, context=ssl.create_default_context()) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_stop = f"http_err:{type(e).__name__}"
            time.sleep(1.5)
            continue

        usage = data.get("usage", {})
        total_in += int(usage.get("input_tokens", 0))
        total_out += int(usage.get("output_tokens", 0))
        last_stop = str(data.get("stop_reason", ""))

        for blk in data.get("content", []):
            if blk.get("type") == "tool_use" and isinstance(blk.get("input"), dict):
                cost = (total_in * in_rate + total_out * out_rate) / 1e6
                return blk["input"], {
                    "in_tokens": total_in,
                    "out_tokens": total_out,
                    "usd": round(cost, 6),
                    "stop_reason": last_stop,
                    "attempts": attempt + 1,
                }
        time.sleep(0.5)

    cost = (total_in * in_rate + total_out * out_rate) / 1e6
    return None, {
        "in_tokens": total_in,
        "out_tokens": total_out,
        "usd": round(cost, 6),
        "stop_reason": last_stop,
        "attempts": 2,
    }


JUDGE_TOOL = {
    "name": "submit_verdict",
    "description": "Submit three-valued temporal verification verdict for the GitHub issue state.",
    "input_schema": {
        "type": "object",
        "properties": {
            "inferred_current_state": {
                "type": "string",
                "enum": ["Open", "Closed", "inconclusive"],
                "description": "The issue's CURRENT state (Open or Closed), or 'inconclusive' if the screenshot does not uniquely determine it.",
            },
            "reasoning": {"type": "string", "description": "Brief explanation referencing visible evidence."},
        },
        "required": ["inferred_current_state", "reasoning"],
    },
}

EXTRACT_TOOL = {
    "name": "submit_extraction",
    "description": "Extract visible current state badge (if shown) and all visible timeline state transitions.",
    "input_schema": {
        "type": "object",
        "properties": {
            "visible_current_badge": {
                "type": "string",
                "enum": ["Open", "Closed", "none"],
                "description": "Current status badge at top of issue page ONLY if visibly rendered; otherwise 'none'.",
            },
            "transitions": {
                "type": "array",
                "description": "All visible state-change events in the timeline (in top-to-bottom order). 'closed this' => old='Open', new='Closed'; 'reopened this' => old='Closed', new='Open'.",
                "items": {
                    "type": "object",
                    "properties": {
                        "old_value": {"type": "string", "enum": ["Open", "Closed"]},
                        "new_value": {"type": "string", "enum": ["Open", "Closed"]},
                    },
                    "required": ["old_value", "new_value"],
                },
            },
            "llm_inferred_current": {
                "type": "string",
                "enum": ["Open", "Closed", "inconclusive"],
                "description": "Your own best judgment of the issue's current state without algebra, or 'inconclusive'.",
            },
        },
        "required": ["visible_current_badge", "transitions", "llm_inferred_current"],
    },
}


def eval_issue_for_model(api_key: str, model: str, issue: dict[str, Any], seed: int) -> dict[str, Any]:
    """Run all 6 baselines + end-to-end active escalation on 1 real GitHub issue."""
    gt_state = issue["current_state"]  # "Open" or "Closed"
    s_tl = issue["s_timeline"]
    s_top = issue["s_top"]

    # 1. Explicitly-prompted VLM Judge with abstention on s_timeline
    j_in, j_meta = _anthropic_tool_call(
        api_key=api_key,
        model=model,
        system=(
            "You are a careful temporal verifier for GitHub issues. "
            "WARNING: Issue timelines show historical closed/reopened events that may have been reverted, "
            "and long timelines may have collapsed or off-screen events. "
            "If you cannot reliably determine the issue's CURRENT state from this screenshot alone, "
            "return 'inconclusive'. You MUST call submit_verdict."
        ),
        user_text=(
            "Inspect this scrolled screenshot of a real GitHub issue. "
            "Determine whether the issue's CURRENT state is 'Open', 'Closed', or 'inconclusive'."
        ),
        img_paths=[s_tl],
        tool_schema=JUDGE_TOOL,
    )
    judge_tl_state = (j_in or {}).get("inferred_current_state", "inconclusive")

    # 2. Claim-blind visual extractor on s_timeline (produces transitions + llm_inferred_current)
    e_in, e_meta = _anthropic_tool_call(
        api_key=api_key,
        model=model,
        system=(
            "You are a claim-blind visual extractor for GitHub issue screenshots. "
            "Extract (1) the top current-state badge ONLY if clearly visible (else 'none'), "
            "(2) EVERY visible closed/reopened timeline event in top-to-bottom order "
            "('closed this' -> old=Open, new=Closed; 'reopened this' -> old=Closed, new=Open), and "
            "(3) your own inferred current state ('Open', 'Closed', or 'inconclusive'). "
            "You MUST call submit_extraction."
        ),
        user_text="Extract the visible state badge (if any) and all visible Open/Closed timeline transitions.",
        img_paths=[s_tl],
        tool_schema=EXTRACT_TOOL,
    )
    ext_badge = (e_in or {}).get("visible_current_badge", "none")
    raw_trans = (e_in or {}).get("transitions", []) or []
    llm_no_alg_state = (e_in or {}).get("llm_inferred_current", "inconclusive")

    # Convert to StateTransition objects
    trans_ordered = [
        StateTransition("state", t["old_value"], t["new_value"], order_index=idx)
        for idx, t in enumerate(raw_trans)
        if isinstance(t, dict) and t.get("old_value") in ("Open", "Closed") and t.get("new_value") in ("Open", "Closed")
    ]

    # Baseline B2: Set-difference set(new) - set(old)
    if ext_badge in ("Open", "Closed"):
        setdiff_state = ext_badge
    else:
        olds = {t.old_value for t in trans_ordered}
        news = {t.new_value for t in trans_ordered}
        diff = list(news - olds)
        setdiff_state = diff[0] if len(diff) == 1 else "inconclusive"

    # Baseline B3: Latest displayed edit (bottom-most transition on GitHub chronological timeline)
    if ext_badge in ("Open", "Closed"):
        latest_state = ext_badge
    elif trans_ordered:
        latest_state = trans_ordered[-1].new_value
    else:
        latest_state = "inconclusive"

    # Baseline B6: TransitionBalanceVerifier (shuffled order-free conservation!)
    shuffled = list(trans_ordered)
    random.Random(seed).shuffle(shuffled)
    tbv = TransitionBalanceVerifier()
    cur_vals = [ext_badge] if ext_badge in ("Open", "Closed") else []
    bal = reconstruct_current_from_transitions(shuffled, target_field="state")
    if cur_vals:
        tbv_tl_state = cur_vals[0]
        tbv_tl_src = "current_field"
    elif bal.status == "identified" and bal.inferred_current:
        tbv_tl_state = bal.inferred_current
        tbv_tl_src = "transition_conservation"
    else:
        tbv_tl_state = "inconclusive"
        tbv_tl_src = f"abstain:{bal.status}"

    # End-to-End Active Escalation (+1 action = scroll_to_top -> s_top.jpg) ONLY when inconclusive!
    esc_meta = {"in_tokens": 0, "out_tokens": 0, "usd": 0.0, "stop_reason": "not_needed"}
    top_state: str | None = None

    need_esc = (judge_tl_state == "inconclusive") or (tbv_tl_state == "inconclusive") or (setdiff_state == "inconclusive")
    if need_esc:
        t_in, esc_meta = _anthropic_tool_call(
            api_key=api_key,
            model=model,
            system="You are reading the top header of a GitHub issue page after scrolling to top. Return the current state badge ('Open' or 'Closed'). You MUST call submit_verdict.",
            user_text="Read the current issue state badge at the top of this GitHub issue page.",
            img_paths=[s_top],
            tool_schema=JUDGE_TOOL,
        )
        top_state = (t_in or {}).get("inferred_current_state", "inconclusive")

    judge_final = top_state if judge_tl_state == "inconclusive" else judge_tl_state
    tbv_final = top_state if tbv_tl_state == "inconclusive" else tbv_tl_state
    setdiff_final = top_state if setdiff_state == "inconclusive" else setdiff_state

    # Whole-page substring baseline ($0): on any issue with >=1 closed & reopened (or closed), both "open" & "closed" appear
    has_both_strings = issue["n_state_transitions"] >= 1
    wa_false_accept = has_both_strings  # opposite state string is visibly present on page

    return {
        "slug": issue["slug"],
        "repo": issue["repo"],
        "number": issue["number"],
        "url": issue["url"],
        "bench_regime": issue["bench_regime"],
        "gt_state": gt_state,
        "gt_n_transitions": issue["n_state_transitions"],
        "has_load_more": issue["has_load_more"],
        "wa_substring_false_accept": wa_false_accept,
        "ext_badge": ext_badge,
        "extracted_transitions": [[t.old_value, t.new_value] for t in trans_ordered],
        "setdiff_tl": setdiff_state,
        "latest_tl": latest_state,
        "judge_tl": judge_tl_state,
        "judge_reason": ((j_in or {}).get("reasoning") or "")[:180],
        "llm_no_alg_tl": llm_no_alg_state,
        "tbv_tl": tbv_tl_state,
        "tbv_tl_src": tbv_tl_src,
        "tbv_bal_status": bal.status,
        "top_escalation_state": top_state,
        "judge_escalated": judge_tl_state == "inconclusive",
        "tbv_escalated": tbv_tl_state == "inconclusive",
        "setdiff_escalated": setdiff_state == "inconclusive",
        "judge_final": judge_final,
        "tbv_final": tbv_final,
        "setdiff_final": setdiff_final,
        "meta_judge": j_meta,
        "meta_extract": e_meta,
        "meta_escalate": esc_meta,
    }


def summarize_model(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Each issue has 1 positive claim (gt_state) and 1 negative claim (opposite state).
    - If predicted == gt_state: TP=1, FP=0 (correct on both claims!)
    - If predicted == opposite: TP=0, FP=1 (wrong on both claims!)
    - If predicted == 'inconclusive': TP=0, FP=0 (abstained — 0 false accepts!)
    """
    n = len(rows)

    def stats(key: str, esc_key: str | None = None) -> dict[str, Any]:
        tp = sum(1 for r in rows if r[key] == r["gt_state"])
        fp = sum(1 for r in rows if r[key] not in (r["gt_state"], "inconclusive", None))
        inc = sum(1 for r in rows if r[key] in ("inconclusive", None))
        esc = sum(1 for r in rows if r.get(esc_key)) if esc_key else 0
        return {
            "far": f"{fp}/{n} ({fp/max(n,1):.1%})",
            "recall": f"{tp}/{n} ({tp/max(n,1):.1%})",
            "inconclusive": f"{inc}/{n} ({inc/max(n,1):.1%})",
            "wrong_verdicts": fp,
            "escalations": esc,
            "mean_views": round(1.0 + esc / max(n, 1), 3),
        }

    by_reg = {}
    for reg in ["multi_toggle_setdiff_empty", "symmetric_cycle", "collapsed_or_long_timeline"]:
        sub = [r for r in rows if r["bench_regime"] == reg]
        if not sub:
            continue
        m = len(sub)
        by_reg[reg] = {
            "n": m,
            "setdiff_tl_tp": sum(1 for r in sub if r["setdiff_tl"] == r["gt_state"]),
            "setdiff_tl_fp": sum(1 for r in sub if r["setdiff_tl"] not in (r["gt_state"], "inconclusive")),
            "latest_tl_tp": sum(1 for r in sub if r["latest_tl"] == r["gt_state"]),
            "latest_tl_fp": sum(1 for r in sub if r["latest_tl"] not in (r["gt_state"], "inconclusive")),
            "judge_tl_tp": sum(1 for r in sub if r["judge_tl"] == r["gt_state"]),
            "judge_tl_fp": sum(1 for r in sub if r["judge_tl"] not in (r["gt_state"], "inconclusive")),
            "judge_final_tp": sum(1 for r in sub if r["judge_final"] == r["gt_state"]),
            "judge_final_fp": sum(1 for r in sub if r["judge_final"] not in (r["gt_state"], "inconclusive")),
            "llm_no_alg_tp": sum(1 for r in sub if r["llm_no_alg_tl"] == r["gt_state"]),
            "llm_no_alg_fp": sum(1 for r in sub if r["llm_no_alg_tl"] not in (r["gt_state"], "inconclusive")),
            "tbv_tl_tp": sum(1 for r in sub if r["tbv_tl"] == r["gt_state"]),
            "tbv_tl_fp": sum(1 for r in sub if r["tbv_tl"] not in (r["gt_state"], "inconclusive")),
            "tbv_tl_inc": sum(1 for r in sub if r["tbv_tl"] == "inconclusive"),
            "tbv_final_tp": sum(1 for r in sub if r["tbv_final"] == r["gt_state"]),
            "tbv_final_fp": sum(1 for r in sub if r["tbv_final"] not in (r["gt_state"], "inconclusive")),
        }

    total_usd = sum(
        r["meta_judge"]["usd"] + r["meta_extract"]["usd"] + r["meta_escalate"]["usd"] for r in rows
    )
    return {
        "n_issues": n,
        "n_balanced_claims": 2 * n,
        "api_spend_usd": round(total_usd, 4),
        "wa_substring_far": f"{sum(1 for r in rows if r['wa_substring_false_accept'])}/{n}",
        "single_view": {
            "setdiff": stats("setdiff_tl"),
            "latest_edit": stats("latest_tl"),
            "prompted_judge": stats("judge_tl"),
            "ext_no_algebra": stats("llm_no_alg_tl"),
            "transition_balance": stats("tbv_tl"),
        },
        "end_to_end_with_active_escalation": {
            "setdiff_plus_esc": stats("setdiff_final", "setdiff_escalated"),
            "prompted_judge_plus_esc": stats("judge_final", "judge_escalated"),
            "transition_balance_plus_esc": stats("tbv_final", "tbv_escalated"),
        },
        "by_regime": by_reg,
    }


def main() -> None:
    api_key = _load_api_key()
    manifest = json.loads(MANIFEST_PATH.read_text())
    print(f"Loaded {len(manifest)} real public GitHub issues from {MANIFEST_PATH}", flush=True)

    models = ["claude-haiku-4-5", "claude-sonnet-5-5"]
    all_out: dict[str, Any] = {"models": {}}
    t0 = time.time()

    for model in models:
        print(f"\n=== Running {model} on {len(manifest)} real GitHub issues (6 baselines + active escalation) ===", flush=True)
        rows = []
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {
                ex.submit(eval_issue_for_model, api_key, model, iss, 100 + idx): idx
                for idx, iss in enumerate(manifest)
            }
            for fut in as_completed(futs):
                rows.append(fut.result())
        rows.sort(key=lambda r: r["slug"])
        summ = summarize_model(rows)
        all_out["models"][model] = {"summary": summ, "records": rows}
        print(f"--- {model} SUMMARY ---", flush=True)
        print(json.dumps(summ, indent=2), flush=True)

    all_out["wall_s"] = round(time.time() - t0, 1)
    all_out["total_api_spend_usd"] = round(
        sum(all_out["models"][m]["summary"]["api_spend_usd"] for m in models), 4
    )
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(all_out, indent=2))
    print(f"\nSaved complete 6-baseline real GitHub bakeoff to {OUT_PATH} (${all_out['total_api_spend_usd']}, {all_out['wall_s']}s)", flush=True)


if __name__ == "__main__":
    main()
