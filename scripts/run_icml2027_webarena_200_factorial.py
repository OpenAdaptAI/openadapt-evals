#!/usr/bin/env python3
"""Run complete 3-model factorial (claude-haiku-4-5, claude-haiku-5-5, claude-sonnet-5-5)
across ALL 200 unique human-labeled AgentRewardBench WebArena trajectories (~$7-8),
reusing our 50 already-completed 0-error WebArena-50 records and evaluating the remaining 150!
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import ssl
import time
from typing import Any
import urllib.request

from scripts.run_icml2027_workarena_factorial import (
    JUDGE_TOOL,
    PRICING,
    SYSTEM_PROMPT,
    _extract_user_text,
    _load_key,
)

WA_INDEX = Path("/Users/abrichr/oa/scratch/ext_audit/arb_unique_index.json")
WA50_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/icml2027_webarena_50_diagnostic_dec2026.json"
)
OUT_JSON = Path(
    "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/"
    "docs/eval_results/icml2027_webarena_200_factorial_dec2026.json"
)


def _call_clean(api_key: str, model: str, user_text: str) -> dict[str, Any]:
    in_r, out_r = PRICING[model]
    payload = {
        "model": model,
        "max_tokens": 2048,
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
                payload["max_tokens"] = 3072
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
    return {"parse_ok": False, "verdict": "err", "p_success": 0.5, "obs_ok": False, "reason": "", "in_tok": 0, "out_tok": 0, "usd": 0.0, "stop": "err"}


def main() -> None:
    api_key = _load_key()
    models = ["claude-haiku-4-5-20251001", "claude-haiku-5-5", "claude-sonnet-5-5"]
    wa_idx = json.loads(WA_INDEX.read_text())["trajectories"]
    prev50 = {r["key"]: r for r in json.loads(WA50_JSON.read_text())["records"]}

    todo = [(k, v) for k, v in sorted(wa_idx.items()) if k not in prev50]
    print(f"WebArena-200 Factorial: reusing {len(prev50)} 0-error records, running {len(todo)} remaining x 3 models = {len(todo)*3} calls...", flush=True)
    t0 = time.time()

    def _run_one(k: str, v: dict[str, Any]) -> dict[str, Any]:
        raw = json.loads(Path(v["file"]).read_text())
        txt, clipped = _extract_user_text(raw, max_chars=24000)
        res_m = {m: _call_clean(api_key, m, txt) for m in models}
        return {
            "key": k,
            "task_id": k.split("|")[-1],
            "agent": k.split("|")[1],
            "human_ok": bool(v["human_ok"]),
            "clipped": clipped,
            "models": res_m,
        }

    new_rows = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_one, k, v) for k, v in todo]
        for i, f in enumerate(as_completed(futs), 1):
            new_rows.append(f.result())
            if i % 25 == 0 or i == len(todo):
                print(f"  [WebArena-200] {i}/{len(todo)} new done ({time.time()-t0:.1f}s)", flush=True)

    all_rows = sorted(list(prev50.values()) + new_rows, key=lambda r: r["key"])
    y = [int(r["human_ok"]) for r in all_rows]
    n = len(all_rows)
    summ_m = {}
    for m in models:
        a = [1 if r["models"][m]["verdict"] == "successful" else 0 for r in all_rows]
        tp = sum(yi * ai for yi, ai in zip(y, a))
        fp = sum((1 - yi) * ai for yi, ai in zip(y, a))
        fn = sum(yi * (1 - ai) for yi, ai in zip(y, a))
        tn = sum((1 - yi) * (1 - ai) for yi, ai in zip(y, a))
        prec = tp / max(tp + fp, 1)
        rec = tp / max(tp + fn, 1)
        f1 = 2 * prec * rec / max(prec + rec, 1e-9)
        summ_m[m] = {
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "far": round(fp / max(fp + tn, 1), 4),
            "prec": round(prec, 4), "rec": round(rec, 4),
            "f1": round(f1, 4), "acc": round((tp + tn) / n, 4),
            "parse_errors": sum(1 for r in all_rows if not r["models"][m]["parse_ok"]),
            "max_tokens_hits": sum(1 for r in all_rows if r["models"][m].get("stop") == "max_tokens"),
            "usd": round(sum(r["models"][m]["usd"] for r in all_rows), 4),
        }

    out = {
        "summary": {
            "name": "WebArena-200-FullFactorial",
            "n": n, "n_pos": sum(y), "n_neg": n - sum(y),
            "clipped_count": sum(1 for r in all_rows if r.get("clipped")),
            "wall_s": round(time.time() - t0, 1),
            "total_usd": round(sum(v["usd"] for v in summ_m.values()), 4),
            "models": summ_m,
        },
        "records": all_rows,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2))
    print("\n=== WEBARENA-200 COMPLETE ===", json.dumps(out["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
