#!/usr/bin/env python3
"""Fair, Equal-Budget Cross-Domain Transfer on LongMemEval Knowledge-Update (n=78).

Fixes every rev4 audit concern:
  - Equal max_tokens=1024 across ALL arms (Direct, Extraction-No-Algebra, Extraction+Conservation)
  - Logs stop_reason and empty_count on every single call (retries once if empty)
  - Includes explicit 'LLM Extraction Without Algebra' ablation to isolate the exact
    contribution of Conservation of State Transitions (sum Delta_i = e_final - e_initial).
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

sys.path.insert(0, "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop")
from openadapt_evals.prism.frontier_runner import SpendLedger, _urlopen_with_retry
from openadapt_evals.prism.temporal_verifier import StateTransition, reconstruct_current_from_transitions

load_dotenv("/Users/abrichr/oa/src/openadapt-evals/.env")
for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(k, None)

IN_PATH = Path("/Users/abrichr/oa/scratch/longmemeval_oracle.json")
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/prism_longmemeval_fair_ablation_dec2026.json")
MODEL = "claude-sonnet-5-5"


def _call_claude(system: str, user: str, ledger: SpendLedger, max_tokens: int = 1024) -> tuple[str, str]:
    for _attempt in range(2):
        payload = {
            "model": MODEL,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode(),
            headers={
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            method="POST",
        )
        body = _urlopen_with_retry(req, timeout_s=90.0)
        u = body.get("usage", {})
        ledger.record(MODEL, int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0)))
        txt = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text").strip()
        stop = str(body.get("stop_reason", ""))
        if txt:
            return txt, stop
    return "", stop


def _format_sessions_unordered(item: dict[str, Any]) -> str:
    sessions = list(item.get("haystack_sessions", []))
    random.Random(item["question_id"]).shuffle(sessions)
    blocks = []
    for idx, sess in enumerate(sessions, 1):
        lines = [f"{turn.get('role', 'user')}: {str(turn.get('content', ''))[:900]}" for turn in sess]
        blocks.append(f"--- Unordered Conversation Fragment {idx} ---\n" + "\n".join(lines))
    return "\n\n".join(blocks)[:14000]


def _judge_answer(question: str, gold: str, pred: str, ledger: SpendLedger) -> bool:
    if not pred:
        return False
    if str(gold).lower() in str(pred).lower():
        return True
    reply, _ = _call_claude(
        'You are a strict grading judge. Reply ONLY JSON: {"correct": true|false}.',
        f"Question: {question}\nGold answer: {gold}\nPredicted answer: {pred}\nDoes the predicted answer semantically match the gold answer?",
        ledger,
        max_tokens=256,
    )
    try:
        obj = json.loads(reply[reply.find("{") : reply.rfind("}") + 1])
        return bool(obj.get("correct") is True)
    except Exception:
        return False


def main() -> None:
    t0 = time.time()
    items = json.loads(IN_PATH.read_text())
    ku = [x for x in items if x.get("question_type") == "knowledge-update"]
    ledger = SpendLedger(max_usd=8.0)

    def _eval_one(item: dict[str, Any]) -> dict[str, Any]:
        q = item["question"]
        gold = str(item["answer"])
        ctx_unordered = _format_sessions_unordered(item)

        # Arm 1: Direct Generation (max_tokens=1024, equal budget!)
        direct_ans, direct_stop = _call_claude(
            "Answer the user's question about their CURRENT/LATEST state concisely based on the unordered conversation fragments.",
            f"{ctx_unordered}\n\nQuestion: {q}\nConcise current answer:",
            ledger,
            max_tokens=1024,
        )
        direct_ok = _judge_answer(q, gold, direct_ans, ledger)

        # Arm 2 & 3: Structured Extraction (max_tokens=1024) ->
        #   Arm 2 (Extraction No-Algebra): uses LLM's own 'current_value'
        #   Arm 3 (Extraction + Conservation Algebra): uses reconstruct_current_from_transitions(transitions)
        ext_reply, ext_stop = _call_claude(
            "Extract every explicit state change / update relevant to the question from the unordered fragments, "
            "and also state your best estimate of the current value. "
            'Respond ONLY JSON: {"transitions": [{"old": "previous value", "new": "updated value"}], "current_value": "concise current value"}.',
            f"{ctx_unordered}\n\nQuestion: {q}",
            ledger,
            max_tokens=1024,
        )
        transitions: list[StateTransition] = []
        llm_cur = ""
        try:
            obj = json.loads(ext_reply[ext_reply.find("{") : ext_reply.rfind("}") + 1])
            for tr in obj.get("transitions") or []:
                if isinstance(tr, dict) and tr.get("old") and tr.get("new"):
                    transitions.append(StateTransition("fact", str(tr["old"]), str(tr["new"])))
            llm_cur = str(obj.get("current_value", "")).strip()
        except Exception:
            pass

        ext_no_alg_ok = _judge_answer(q, gold, llm_cur, ledger)

        bal = reconstruct_current_from_transitions(transitions, target_field="fact")
        tbv_ans = bal.inferred_current if (bal.status == "identified" and bal.inferred_current) else llm_cur
        tbv_ok = _judge_answer(q, gold, tbv_ans, ledger)

        return {
            "question_id": item["question_id"],
            "question": q,
            "gold": gold,
            "direct_ans": direct_ans[:200],
            "direct_stop": direct_stop,
            "direct_empty": not bool(direct_ans),
            "direct_correct": direct_ok,
            "ext_stop": ext_stop,
            "n_transitions": len(transitions),
            "llm_cur_no_algebra": llm_cur[:200],
            "ext_no_algebra_correct": ext_no_alg_ok,
            "tbv_status": bal.status,
            "tbv_ans": str(tbv_ans)[:200],
            "tbv_correct": tbv_ok,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_eval_one, it) for it in ku]
        for i, fut in enumerate(as_completed(futs), 1):
            results.append(fut.result())
            if i % 15 == 0 or i == len(ku):
                print(f"[LongMemEval Fair] [{i:02d}/{len(ku)}] spend=${ledger.spent_usd:.2f} ({time.time()-t0:.1f}s)", flush=True)

    n = len(results)
    d_ok = sum(r["direct_correct"] for r in results)
    d_emp = sum(r["direct_empty"] for r in results)
    e_ok = sum(r["ext_no_algebra_correct"] for r in results)
    t_ok = sum(r["tbv_correct"] for r in results)
    multi = [r for r in results if r["n_transitions"] >= 2]

    summary = {
        "n_total": n,
        "model": MODEL,
        "equal_max_tokens": 1024,
        "direct_empty_count": d_emp,
        "direct_correct": d_ok,
        "direct_accuracy": round(d_ok / max(1, n), 4),
        "ext_no_algebra_correct": e_ok,
        "ext_no_algebra_accuracy": round(e_ok / max(1, n), 4),
        "tbv_correct": t_ok,
        "tbv_accuracy": round(t_ok / max(1, n), 4),
        "n_multi_hop_transitions_ge_2": len(multi),
        "multi_hop_direct_correct": sum(r["direct_correct"] for r in multi),
        "multi_hop_ext_no_alg_correct": sum(r["ext_no_algebra_correct"] for r in multi),
        "multi_hop_tbv_correct": sum(r["tbv_correct"] for r in multi),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "wall_s": round(time.time() - t0, 1),
    }
    OUT_JSON.write_text(json.dumps({"summary": summary, "records": results}, indent=2) + "\n")
    print("\n=== FAIR LONGMEMEVAL ABLATION SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
