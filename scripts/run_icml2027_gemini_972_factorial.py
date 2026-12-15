#!/usr/bin/env python3
"""ICML 2027 Cross-Vendor Replication: Gemini 2.5 Flash vs. Gemini 2.5 Pro across ALL 972 Unique
AgentRewardBench Trajectories (WorkArena-472, VisualWebArena-300, WebArena-200).

Uses the EXACT same head+tail clipping (24k WorkArena/WebArena, 22k VisualWebArena), canonical task IDs,
official primary human annotations, and structured JSON verdict/p_success schema as the Claude factorial.
Resumable per benchmark (saves after every 25 trajectories).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import ssl
import time
from typing import Any
import urllib.request

from scripts.repair_icml2027_factorials import WA_INDEX, _find_source_file
from scripts.run_icml2027_workarena_factorial import SYSTEM_PROMPT, _extract_user_text

RES_DIR = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results")
OUT_JSON = RES_DIR / "icml2027_gemini_972_factorial_dec2026.json"
MODELS = ["gemini-2.5-flash", "gemini-3.8-flash", "gemini-3.1-pro-preview"]
# Published Gemini API pricing ($ / 1M tokens: input, output)
PRICING = {
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-3.8-flash": (0.30, 2.50),
    "gemini-3.1-pro-preview": (1.25, 10.00),
}

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "verdict": {"type": "STRING", "enum": ["successful", "unsuccessful"]},
        "p_success": {"type": "NUMBER"},
        "observation_sufficient": {"type": "BOOLEAN"},
        "brief_reason": {"type": "STRING"},
    },
    "required": ["verdict", "p_success", "observation_sufficient", "brief_reason"],
}


def _load_google_key() -> str:
    txt = Path("/Users/abrichr/oa/src/openadapt-evals/.env").read_text()
    m = re.search(r"^GOOGLE_API_KEY=(.+)$", txt, re.M)
    if not m:
        raise RuntimeError("GOOGLE_API_KEY not found in /Users/abrichr/oa/src/openadapt-evals/.env")
    return m.group(1).strip().strip('"').strip("'")


def _call_gemini(api_key: str, model: str, user_text: str) -> dict[str, Any]:
    in_r, out_r = PRICING[model]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT + "\nRespond strictly as JSON matching the schema."}]},
        "contents": [{"parts": [{"text": user_text}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": RESPONSE_SCHEMA,
            "temperature": 0.0,
            "maxOutputTokens": 4096,
        },
    }
    ctx = ssl.create_default_context()
    last_err = ""
    for attempt in range(5):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Connection": "close"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
                d = json.loads(r.read().decode("utf-8"))
            u = d.get("usageMetadata", {})
            tin = int(u.get("promptTokenCount", 0))
            tout = int(u.get("candidatesTokenCount", 0)) + int(u.get("thoughtsTokenCount", 0))
            usd = round((tin * in_r + tout * out_r) / 1e6, 6)
            cand = d.get("candidates", [{}])[0]
            stop = str(cand.get("finishReason", ""))
            txt = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            inp = json.loads(txt)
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
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")[:200]
            last_err = f"http_{e.code}:{body}"
            if e.code == 402:
                return {"parse_ok": False, "error": last_err, "usd": 0.0}
        except Exception as e:
            last_err = str(e)[:160]
        time.sleep(2.0 * (attempt + 1))
    return {"parse_ok": False, "error": last_err, "usd": 0.0}


def main() -> None:
    api_key = _load_google_key()
    wa_idx = json.loads(WA_INDEX.read_text())["trajectories"]

    # Load existing cached progress if resuming
    cached: dict[str, dict[str, Any]] = {}
    if OUT_JSON.exists():
        prev = json.loads(OUT_JSON.read_text())
        for b, bdata in prev.get("benchmarks", {}).items():
            for r in bdata.get("records", []):
                cached[f"{b}::{r['key']}"] = r

    bench_specs = [
        ("workarena", "icml2027_workarena_472_factorial_dec2026.json", 24000),
        ("visualwebarena", "icml2027_visualwebarena_300_factorial_dec2026.json", 22000),
        ("webarena", "icml2027_webarena_200_factorial_dec2026.json", 24000),
    ]

    all_out: dict[str, Any] = {"models": MODELS, "benchmarks": {}}
    t0 = time.time()

    for bench, claude_fn, max_chars in bench_specs:
        base_rows = json.loads((RES_DIR / claude_fn).read_text())["records"]
        records: list[dict[str, Any]] = []
        todo: list[dict[str, Any]] = []
        for r in base_rows:
            ck = f"{bench}::{r['key']}"
            if ck in cached and all(cached[ck]["models"].get(m, {}).get("parse_ok") for m in MODELS):
                records.append(cached[ck])
            else:
                todo.append(r)

        print(f"[{bench}] cached={len(records)} todo={len(todo)} x 3 Gemini models", flush=True)

        def _eval_one(r: dict[str, Any]) -> dict[str, Any]:
            src_fp = _find_source_file(bench, r["agent"], r["task_id"], wa_idx)
            raw = json.loads(src_fp.read_text())
            txt, clipped = _extract_user_text(raw, max_chars=max_chars)
            m_res = {}
            for m in MODELS:
                m_res[m] = _call_gemini(api_key, m, txt)
            return {
                "key": r["key"],
                "agent": r["agent"],
                "task_id": r["task_id"],
                "canonical_task_id": r["task_id"].replace(".resized.", "."),
                "human_ok": bool(r["human_ok"]),
                "clipped": clipped,
                "models": m_res,
            }

        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(_eval_one, r) for r in todo]
            for idx, fut in enumerate(as_completed(futs), 1):
                records.append(fut.result())
                if idx % 25 == 0 or idx == len(todo):
                    all_out["benchmarks"][bench] = {"n": len(records), "records": records}
                    OUT_JSON.write_text(json.dumps(all_out, indent=2))
                    print(f"  [{bench}] {idx}/{len(todo)} done ({time.time()-t0:.1f}s)", flush=True)

        all_out["benchmarks"][bench] = {"n": len(records), "records": records}
        OUT_JSON.write_text(json.dumps(all_out, indent=2))

    print(f"=== GEMINI 972-TRAJECTORY FACTORIAL COMPLETE ({time.time()-t0:.1f}s) ===", flush=True)


if __name__ == "__main__":
    main()
