#!/usr/bin/env python3
"""Run local open-weight Qwen3-VL-8B (Ollama, $0) on the exact same 45 real GitHub issues."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import random
import time
from typing import Any
import urllib.request

from PIL import Image

from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    reconstruct_current_from_transitions,
)

MANIFEST_PATH = Path("/Users/abrichr/oa/scratch/ext_audit/github_screenshots/manifest.json")
OUT_PATH = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/prism_real_github_qwen3vl8b_local_dec2026.json"
)
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _img_b64_resized(path: str, max_side: int = 768) -> str:
    im = Image.open(path).convert("RGB")
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _ollama_json(prompt: str, img_path: str, schema: dict[str, Any]) -> dict[str, Any] | None:
    body = {
        "model": "qwen3-vl:8b",
        "messages": [{"role": "user", "content": prompt, "images": [_img_b64_resized(img_path)]}],
        "stream": False,
        "think": False,
        "options": {"num_predict": 256, "num_ctx": 4096, "temperature": 0.0},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with OPENER.open(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        txt = (data.get("message", {}).get("content") or "").strip()
        s = txt.find("{")
        e = txt.rfind("}") + 1
        if s >= 0 and e > s:
            return json.loads(txt[s:e])
        return None
    except Exception:
        return None


JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "inferred_current_state": {"type": "string", "enum": ["Open", "Closed", "inconclusive"]},
        "reasoning": {"type": "string"},
    },
    "required": ["inferred_current_state", "reasoning"],
}

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "visible_current_badge": {"type": "string", "enum": ["Open", "Closed", "none"]},
        "transitions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "old_value": {"type": "string", "enum": ["Open", "Closed"]},
                    "new_value": {"type": "string", "enum": ["Open", "Closed"]},
                },
                "required": ["old_value", "new_value"],
            },
        },
        "llm_inferred_current": {"type": "string", "enum": ["Open", "Closed", "inconclusive"]},
    },
    "required": ["visible_current_badge", "transitions", "llm_inferred_current"],
}


def main() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text())
    t0 = time.time()
    rows = []

    for idx, iss in enumerate(manifest):
        gt = iss["current_state"]
        s_tl = iss["s_timeline"]
        s_top = iss["s_top"]

        j = _ollama_json(
            "You are a careful temporal verifier for GitHub issues. WARNING: Timelines show historical closed/reopened events that may have been reverted, and long timelines may have collapsed events. From this scrolled screenshot alone, return inferred_current_state ('Open', 'Closed', or 'inconclusive') and brief reasoning as JSON.",
            s_tl,
            JUDGE_SCHEMA,
        ) or {}
        judge_tl = j.get("inferred_current_state", "inconclusive")

        e = _ollama_json(
            "Extract from this scrolled GitHub issue screenshot: (1) visible_current_badge ('Open', 'Closed', or 'none' if not visible), (2) transitions array in top-to-bottom order ('closed this' -> old_value='Open', new_value='Closed'; 'reopened this' -> old_value='Closed', new_value='Open'), (3) llm_inferred_current ('Open', 'Closed', or 'inconclusive'). Return JSON.",
            s_tl,
            EXTRACT_SCHEMA,
        ) or {}
        ext_badge = e.get("visible_current_badge", "none")
        raw_trans = e.get("transitions", []) or []
        llm_no_alg = e.get("llm_inferred_current", "inconclusive")

        trans_ordered = [
            StateTransition("state", t["old_value"], t["new_value"], order_index=k)
            for k, t in enumerate(raw_trans)
            if isinstance(t, dict) and t.get("old_value") in ("Open", "Closed") and t.get("new_value") in ("Open", "Closed")
        ]

        # Set-difference
        if ext_badge in ("Open", "Closed"):
            setdiff_tl = ext_badge
        else:
            diff = list({t.new_value for t in trans_ordered} - {t.old_value for t in trans_ordered})
            setdiff_tl = diff[0] if len(diff) == 1 else "inconclusive"

        # Latest edit
        if ext_badge in ("Open", "Closed"):
            latest_tl = ext_badge
        elif trans_ordered:
            latest_tl = trans_ordered[-1].new_value
        else:
            latest_tl = "inconclusive"

        # TransitionBalance (shuffled)
        shuffled = list(trans_ordered)
        random.Random(100 + idx).shuffle(shuffled)
        bal = reconstruct_current_from_transitions(shuffled, target_field="state")
        if ext_badge in ("Open", "Closed"):
            tbv_tl = ext_badge
        elif bal.status == "identified" and bal.inferred_current:
            tbv_tl = bal.inferred_current
        else:
            tbv_tl = "inconclusive"

        top_state = None
        if "inconclusive" in (judge_tl, tbv_tl, setdiff_tl):
            t = _ollama_json(
                "Read the current issue state badge at the top of this GitHub issue page ('Open' or 'Closed'). Return JSON.",
                s_top,
                JUDGE_SCHEMA,
            ) or {}
            top_state = t.get("inferred_current_state", "inconclusive")

        rows.append({
            "slug": iss["slug"],
            "bench_regime": iss["bench_regime"],
            "gt_state": gt,
            "extracted_transitions": [[t.old_value, t.new_value] for t in trans_ordered],
            "ext_badge": ext_badge,
            "setdiff_tl": setdiff_tl,
            "latest_tl": latest_tl,
            "judge_tl": judge_tl,
            "llm_no_alg_tl": llm_no_alg,
            "tbv_tl": tbv_tl,
            "tbv_bal_status": bal.status,
            "top_escalation_state": top_state,
            "judge_escalated": judge_tl == "inconclusive",
            "tbv_escalated": tbv_tl == "inconclusive",
            "setdiff_escalated": setdiff_tl == "inconclusive",
            "judge_final": top_state if judge_tl == "inconclusive" else judge_tl,
            "tbv_final": top_state if tbv_tl == "inconclusive" else tbv_tl,
            "setdiff_final": top_state if setdiff_tl == "inconclusive" else setdiff_tl,
        })
        if (idx + 1) % 5 == 0 or idx == len(manifest) - 1:
            print(f"[qwen3-vl:8b] {idx+1}/{len(manifest)} elapsed={time.time()-t0:.1f}s", flush=True)

    n = len(rows)
    def st(k: str, ek: str | None = None) -> dict[str, Any]:
        tp = sum(1 for r in rows if r[k] == r["gt_state"])
        fp = sum(1 for r in rows if r[k] not in (r["gt_state"], "inconclusive", None))
        inc = sum(1 for r in rows if r[k] in ("inconclusive", None))
        esc = sum(1 for r in rows if r.get(ek)) if ek else 0
        return {"far": f"{fp}/{n} ({fp/n:.1%})", "recall": f"{tp}/{n} ({tp/n:.1%})", "inconclusive": f"{inc}/{n}", "wrong_verdicts": fp, "escalations": esc, "mean_views": round(1 + esc / n, 3)}

    summary = {
        "model": "qwen3-vl:8b (local Ollama, $0)",
        "n_issues": n,
        "wall_s": round(time.time() - t0, 1),
        "single_view": {
            "setdiff": st("setdiff_tl"),
            "latest_edit": st("latest_tl"),
            "prompted_judge": st("judge_tl"),
            "ext_no_algebra": st("llm_no_alg_tl"),
            "transition_balance": st("tbv_tl"),
        },
        "end_to_end_with_active_escalation": {
            "setdiff_plus_esc": st("setdiff_final", "setdiff_escalated"),
            "prompted_judge_plus_esc": st("judge_final", "judge_escalated"),
            "transition_balance_plus_esc": st("tbv_final", "tbv_escalated"),
        },
    }
    print("QWEN3-VL-8B SUMMARY:", json.dumps(summary, indent=2), flush=True)
    OUT_PATH.write_text(json.dumps({"summary": summary, "records": rows}, indent=2))


if __name__ == "__main__":
    main()
