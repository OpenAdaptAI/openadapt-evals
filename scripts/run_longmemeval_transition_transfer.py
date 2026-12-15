#!/usr/bin/env python3
"""Cross-Domain Transfer: Conservation of State Transitions on LongMemEval Knowledge-Update (n=78).

Tests whether the exact same algebraic TransitionBalanceVerifier (sum Delta_i = e_final - e_initial)
transfers zero-shot from enterprise GUIs to long-term conversational agent memory when
session order is shuffled (no timestamps / unordered retrieval), comparing:
  1. Direct Generation (claude-sonnet-5-5 answering from shuffled sessions)
  2. Structured Transition Extraction + Order-Free Conservation of Changes (TransitionBalanceVerifier)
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
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/prism_longmemeval_transition_transfer_dec2026.json")
MODEL = "claude-sonnet-5-5"


def _call_claude(system: str, user: str, ledger: SpendLedger, max_tokens: int = 384) -> str:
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
    return "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")


def _format_sessions_unordered(item: dict[str, Any]) -> str:
    """Format haystack sessions in SHUFFLED order with dates stripped (testing order-free reasoning!)."""
    sessions = list(item.get("haystack_sessions", []))
    random.Random(item["question_id"]).shuffle(sessions)
    blocks = []
    for idx, sess in enumerate(sessions, 1):
        lines = []
        for turn in sess:
            role = turn.get("role", "user")
            txt = str(turn.get("content", ""))[:900]
            lines.append(f"{role}: {txt}")
        blocks.append(f"--- Unordered Conversation Fragment {idx} ---\n" + "\n".join(lines))
    return "\n\n".join(blocks)[:14000]


def _judge_answer(question: str, gold: str, pred: str, ledger: SpendLedger) -> bool:
    if not pred:
        return False
    if str(gold).lower() in str(pred).lower():
        return True
    reply = _call_claude(
        'You are a strict grading judge. Reply ONLY JSON: {"correct": true|false}.',
        f"Question: {question}\nGold answer: {gold}\nPredicted answer: {pred}\nDoes the predicted answer match the gold answer semantically?",
        ledger,
        max_tokens=64,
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
    ledger = SpendLedger(max_usd=6.0)

    def _eval_one(item: dict[str, Any]) -> dict[str, Any]:
        q = item["question"]
        gold = str(item["answer"])
        ctx_unordered = _format_sessions_unordered(item)

        # 1. Direct Generation on unordered fragments (no timestamps)
        direct_ans = _call_claude(
            "Answer the user's question about their CURRENT/LATEST state concisely based on the unordered conversation fragments.",
            f"{ctx_unordered}\n\nQuestion: {q}\nConcise current answer:",
            ledger,
            max_tokens=128,
        ).strip()
        direct_ok = _judge_answer(q, gold, direct_ans, ledger)

        # 2. Extract explicit state transitions (old_value -> new_value) + Conservation of Changes!
        ext_reply = _call_claude(
            "Extract every explicit state change / update relevant to the question from the unordered fragments. "
            'Respond ONLY JSON: {"transitions": [{"old": "previous value", "new": "updated value"}], "direct_fallback": "best single current value if no explicit old->new transition"}.',
            f"{ctx_unordered}\n\nQuestion: {q}",
            ledger,
            max_tokens=384,
        )
        transitions: list[StateTransition] = []
        fallback = ""
        try:
            obj = json.loads(ext_reply[ext_reply.find("{") : ext_reply.rfind("}") + 1])
            for tr in obj.get("transitions") or []:
                if isinstance(tr, dict) and tr.get("old") and tr.get("new"):
                    transitions.append(StateTransition("fact", str(tr["old"]), str(tr["new"])))
            fallback = str(obj.get("direct_fallback", "")).strip()
        except Exception:
            pass

        bal = reconstruct_current_from_transitions(transitions)
        tbv_ans = bal.inferred_current if (bal.status == "identified" and bal.inferred_current) else fallback
        tbv_ok = _judge_answer(q, gold, tbv_ans, ledger)

        return {
            "question_id": item["question_id"],
            "question": q,
            "gold": gold,
            "direct_ans": direct_ans[:140],
            "direct_correct": direct_ok,
            "n_transitions": len(transitions),
            "tbv_status": bal.status,
            "tbv_ans": str(tbv_ans)[:140],
            "tbv_correct": tbv_ok,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_eval_one, it) for it in ku]
        for i, fut in enumerate(as_completed(futs), 1):
            results.append(fut.result())
            if i % 15 == 0 or i == len(ku):
                print(f"[LongMemEval] [{i:02d}/{len(ku)}] spend=${ledger.spent_usd:.2f} ({time.time()-t0:.1f}s)", flush=True)

    d_ok = sum(r["direct_correct"] for r in results)
    t_ok = sum(r["tbv_correct"] for r in results)
    id_rows = [r for r in results if r["tbv_status"] == "identified"]
    id_ok = sum(r["tbv_correct"] for r in id_rows)
    id_direct_ok = sum(r["direct_correct"] for r in id_rows)

    summary = {
        "n_total": len(results),
        "model": MODEL,
        "sessions_shuffled_no_timestamps": True,
        "direct_accuracy": round(d_ok / max(1, len(results)), 4),
        "direct_correct": d_ok,
        "tbv_accuracy": round(t_ok / max(1, len(results)), 4),
        "tbv_correct": t_ok,
        "n_algebraically_identified": len(id_rows),
        "identified_subset_tbv_accuracy": round(id_ok / max(1, len(id_rows)), 4),
        "identified_subset_direct_accuracy": round(id_direct_ok / max(1, len(id_rows)), 4),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "wall_s": round(time.time() - t0, 1),
    }
    OUT_JSON.write_text(json.dumps({"summary": summary, "records": results}, indent=2) + "\n")
    print("\n=== LONGMEMEVAL KNOWLEDGE-UPDATE TRANSFER SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
