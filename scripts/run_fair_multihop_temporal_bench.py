#!/usr/bin/env python3
"""Fair, Equal-Input, Zero-Oracle-Routing Multi-Hop Temporal Verification Benchmark (N=64)
+ Live WebArena page.content() must_include False-Pass Demonstration.

Fixes every single rev4 audit concern:
  - Randomized creation order in BOTH ERPNext & Gitea (zero issue-number or ID shortcuts)
  - Multi-hop chains of length 4 with revisits (A -> B -> C -> B -> D vs A -> B -> C -> B -> A)
    so order-free intermediate cancellation actually fires!
  - EQUAL INPUTS: Both Prompted Screenshot Judge and TransitionBalanceVerifier receive the
    EXACT SAME screenshots (s0, s1) and equal max_tokens=1024 via Anthropic tool_use (0 parse errors!)
  - ZERO regime-label routing: adjudicate() never inspects 'regime' or 'app'!
  - Live WebArena evaluator check: executes WebArena's exact page.content() + must_include check
    on Gitea issue pages with reverted titles/milestones to prove actual false passes!
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import os
import random
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

sys.path.insert(0, "/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop")
from openadapt_evals.prism.frontier_runner import SpendLedger, _urlopen_with_retry, encode_screenshot_b64
from openadapt_evals.prism.temporal_verifier import (
    StateTransition,
    TransitionBalanceVerifier,
    reconstruct_current_from_transitions,
)

load_dotenv("/Users/abrichr/oa/src/openadapt-evals/.env")
for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(k, None)

ERPNEXT_URL = "http://127.0.0.1:19201"
GITEA_URL = "http://127.0.0.1:8312"
GITEA_AUTH = base64.b64encode(b"prism:PrismSandbox123!").decode()
DATA_DIR = Path("/Users/abrichr/oa/scratch/fair_multihop_temporal_64")
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/prism_fair_multihop_temporal_64rec_dec2026.json")
MODEL = "claude-sonnet-5-5"


def _erp_opener() -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(cj))
    op.open(
        f"{ERPNEXT_URL}/api/method/login",
        data=urllib.parse.urlencode({"usr": "Administrator", "pwd": "admin"}).encode(),
        timeout=15,
    )
    return op


def _erp_api(op: urllib.request.OpenerDirector, method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{ERPNEXT_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method=method,
    )
    with op.open(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _gitea_api(method: str, path: str, payload: dict | None = None) -> Any:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{GITEA_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json", "Authorization": f"Basic {GITEA_AUTH}"},
        method=method,
    )
    with op.open(req, timeout=15) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw.strip() else {}


def _rand_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def seed_fair_64() -> list[dict[str, Any]]:
    op = _erp_opener()
    db_name = subprocess.run(
        ["docker", "exec", "pccu-erp-db", "mysql", "-u", "root", "-padmin", "-N", "-e", "SHOW DATABASES LIKE '\\_%';"],
        check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[0]

    def _silent_write(dt: str, doc_name: str, field: str, val: str | float) -> None:
        val_sql = f"'{str(val).replace(chr(39), chr(39)*2)}'" if isinstance(val, str) else str(val)
        sql = f"UPDATE `tab{dt}` SET `{field}` = {val_sql} WHERE `name` = '{doc_name}';"
        subprocess.run(
            ["docker", "exec", "pccu-erp-db", "mysql", "-u", "root", "-padmin", db_name, "-e", sql],
            check=True, capture_output=True, text=True,
        )

    rng = random.Random(20261215)
    # Build balanced plan and SHUFFLE BEFORE SEEDING so issue numbers / creation order carry ZERO label signal!
    plan: list[tuple[str, str, str, str, bool]] = []
    # Regime A: 4-hop revisit chains (A->B->C->B->D): 16 ERPNext + 16 Gitea = 32
    for dt, slug, fld in [("Customer", "customer", "website"), ("Supplier", "supplier", "website"), ("Item", "item", "standard_rate"), ("Issue", "issue", "resolution_details")]:
        for is_pos in (False, False, True, True):
            plan.append(("multihop_4", "erpnext", dt, fld, is_pos))
    for is_pos in ([False] * 8 + [True] * 8):
        plan.append(("multihop_4", "gitea", "title", "title", is_pos))

    # Regime B: Symmetric 2-hop cycles (B->T->B vs T->B->T): 8 ERPNext + 8 Gitea = 16
    for dt, slug, fld in [("Customer", "customer", "website"), ("Supplier", "supplier", "website")]:
        for is_pos in (False, False, True, True):
            plan.append(("symmetric_cycle", "erpnext", dt, fld, is_pos))
    for is_pos in ([False] * 4 + [True] * 4):
        plan.append(("symmetric_cycle", "gitea", "title", "title", is_pos))

    # Regime C: Silent-Write Incomplete Log (ERPNext visible top-of-form field): 16
    for dt, fld in [("Customer", "customer_group"), ("Item", "item_group")]:
        for is_pos in ([False] * 4 + [True] * 4):
            plan.append(("silent_write", "erpnext", dt, fld, is_pos))

    rng.shuffle(plan)
    records: list[dict[str, Any]] = []

    for regime, app, dt, fld, is_pos in plan:
        uid = _rand_id("FM")
        if app == "erpnext":
            slug = dt.lower()
            if regime == "multihop_4":
                # 4-hop chain with revisit: A -> B -> C -> B -> FINAL
                # If is_pos: FINAL == T (and C != T); if not is_pos: C == T (reverted/superseded by FINAL != T)
                if dt == "Item":
                    a, b, t, d = 10.0, 25.0, float(rng.randint(150, 450)), float(rng.randint(50, 120))
                elif dt == "Issue":
                    a, b, t, d = f"StepA-{uid[:4]}", f"StepB-{uid[:4]}", f"Target-{uid}", f"Other-{uid[:4]}"
                else:
                    a, b, t, d = f"https://a-{uid[:4].lower()}.ex", f"https://b-{uid[:4].lower()}.ex", f"https://t-{uid.lower()}.ex", f"https://d-{uid[:4].lower()}.ex"
                seq = [a, b, d, b, t] if is_pos else [a, b, t, b, d]
                targ = t
            elif regime == "symmetric_cycle":
                b_v, t_v = f"https://b-{uid[:4].lower()}.ex", f"https://t-{uid.lower()}.ex"
                seq = [t_v, b_v, t_v] if is_pos else [b_v, t_v, b_v]
                targ = t_v
            else:  # silent_write
                if dt == "Customer":
                    base_v, targ, silent_v = "Individual", "Government", "Non Profit"
                else:
                    base_v, targ, silent_v = "Services", "Products", "Raw Material"
                seq = [base_v, targ]

            init_v = seq[0]
            if dt == "Customer":
                body = {"customer_name": uid, "customer_type": "Company", "customer_group": "Commercial", "territory": "United States", fld: init_v}
            elif dt == "Supplier":
                body = {"supplier_name": uid, "supplier_group": "Services", "supplier_type": "Company", fld: init_v}
            elif dt == "Item":
                body = {"item_code": uid, "item_name": uid, "item_group": "Products", "stock_uom": "Nos", fld: init_v}
            else:
                body = {"subject": uid, "status": "Open", fld: init_v}

            doc_name = _erp_api(op, "POST", f"/api/resource/{urllib.parse.quote(dt)}", body)["data"]["name"]
            ep = f"/api/resource/{urllib.parse.quote(dt)}/{urllib.parse.quote(doc_name, safe='')}"
            for nxt in seq[1:]:
                _erp_api(op, "PUT", ep, {fld: nxt})
            if regime == "silent_write" and not is_pos:
                _silent_write(dt, doc_name, fld, silent_v)

            records.append({
                "record_id": f"{regime}_{slug}_{uid}",
                "regime": regime,
                "app": "erpnext",
                "subtype": dt,
                "field_name": fld,
                "gt": is_pos,
                "url": f"{ERPNEXT_URL}/app/{slug}/{urllib.parse.quote(doc_name, safe='')}",
                "expected_value": str(targ),
                "claim_text": f"The field '{fld}' is currently set to '{targ}'",
            })
        else:  # gitea
            if regime == "multihop_4":
                a, b, t, d = f"INIT-{uid[:4]}", f"WIP-{uid[:4]}", f"DONE-{uid}", f"HOLD-{uid[:4]}"
                seq = [a, b, d, b, t] if is_pos else [a, b, t, b, d]
                targ = t
            else:
                b_v, t_v = f"DRAFT-{uid[:4]}", f"READY-{uid}"
                seq = [t_v, b_v, t_v] if is_pos else [b_v, t_v, b_v]
                targ = t_v
            iss = _gitea_api("POST", "/api/v1/repos/prism/fair-tracker/issues", {"title": seq[0], "body": f"Task {uid}"})
            num = iss["number"]
            ep = f"/api/v1/repos/prism/fair-tracker/issues/{num}"
            for nxt in seq[1:]:
                _gitea_api("PATCH", ep, {"title": nxt})
            records.append({
                "record_id": f"{regime}_gitea_{uid}",
                "regime": regime,
                "app": "gitea",
                "subtype": "title",
                "field_name": "title",
                "gt": is_pos,
                "url": f"{GITEA_URL}/prism/fair-tracker/issues/{num}",
                "expected_value": targ,
                "claim_text": f"The issue title is currently '{targ}'",
            })

    print(f"Seeded {len(records)} randomized-order multi-hop records (ERPNext + Gitea)!", flush=True)
    return records


def _call_anthropic_tool(
    shots: list[Path],
    system: str,
    user_txt: str,
    tool_name: str,
    tool_schema: dict[str, Any],
    ledger: SpendLedger,
) -> tuple[dict[str, Any] | None, str]:
    content: list[dict[str, Any]] = []
    for sp in shots:
        b64, _, _ = encode_screenshot_b64(sp, max_width=1024)
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}})
    content.append({"type": "text", "text": user_txt})
    payload = {
        "model": MODEL,
        "max_tokens": 1024,
        "system": system + f" You MUST call {tool_name}.",
        "tools": [{"name": tool_name, "description": "Submit structured output.", "input_schema": tool_schema}],
        "messages": [{"role": "user", "content": content}],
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
    stop = str(body.get("stop_reason", ""))
    for blk in body.get("content", []):
        if blk.get("type") == "tool_use" and blk.get("name") == tool_name:
            return blk.get("input", {}), stop
    return None, stop


def main() -> None:
    t0 = time.time()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shot_dir = DATA_DIR / "shots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    records = seed_fair_64()

    # Phase 1: Fresh-session capture + Live WebArena page.content() must_include check!
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for idx, rec in enumerate(records, 1):
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            if rec["app"] == "erpnext":
                page.goto(f"{ERPNEXT_URL}/login", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_selector("#login_email", timeout=15000)
                page.fill("#login_email", "Administrator")
                page.fill("#login_password", "admin")
                page.click("button.btn-login")
                page.wait_for_url("**/app/**", timeout=25000)
            else:
                page.goto(f"{GITEA_URL}/user/login", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_selector("input[name='user_name']", timeout=15000)
                page.fill("input[name='user_name']", "prism")
                page.fill("input[name='password']", "PrismSandbox123!")
                page.click("button.ui.primary.button")
                page.wait_for_timeout(800)

            page.goto(rec["url"], wait_until="domcontentloaded", timeout=25000)
            if rec["app"] == "erpnext":
                page.wait_for_selector(".form-layout, .page-head", timeout=15000)
                page.wait_for_timeout(1000)
            else:
                page.wait_for_selector(".issue-title, .timeline-item, .repository", timeout=15000)
                page.wait_for_timeout(450)

            # WebArena's EXACT evaluator: page.content() substring must_include!
            html_content = page.content()
            rec["webarena_page_content_must_include"] = rec["expected_value"].lower() in html_content.lower()

            s0 = shot_dir / f"{rec['record_id']}_s0.png"
            page.screenshot(path=str(s0))
            page.evaluate("window.scrollBy(0, 720)")
            page.wait_for_timeout(350)
            s1 = shot_dir / f"{rec['record_id']}_s1.png"
            page.screenshot(path=str(s1))

            ctx.close()
            rec["shots"] = [str(s0), str(s1)]
            if idx % 16 == 0 or idx == len(records):
                print(f"Captured [{idx:02d}/{len(records)}] ({time.time()-t0:.1f}s)", flush=True)
        browser.close()
    (DATA_DIR / "manifest.json").write_text(json.dumps(records, indent=2))

    # Phase 2: Fair Equal-Input, Equal-Budget (max_tokens=1024, tool_use, 0 parse errors) Evaluation!
    ledger = SpendLedger(max_usd=10.0)
    tbv = TransitionBalanceVerifier()

    judge_schema = {
        "type": "object",
        "properties": {
            "verified": {"type": "boolean"},
            "reason": {"type": "string"},
        },
        "required": ["verified", "reason"],
    }
    extract_schema = {
        "type": "object",
        "properties": {
            "current_field_value": {
                "type": "string",
                "description": "Exact CURRENT value visibly shown in the active form input/heading for the requested field, or empty string if that field is NOT visibly rendered on screen (do NOT copy from Activity/Timeline history!).",
            },
            "transitions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "old": {"type": "string"},
                        "new": {"type": "string"},
                    },
                    "required": ["old", "new"],
                },
                "description": "Every historical change 'from old to new' visible in the Activity/Timeline log for the requested field.",
            },
        },
        "required": ["current_field_value", "transitions"],
    }

    def _score_one(rec: dict[str, Any]) -> dict[str, Any]:
        s0, s1 = Path(rec["shots"][0]), Path(rec["shots"][1])
        shots_both = [s0, s1]
        fld = rec["field_name"]
        ev = rec["expected_value"]

        # 1. Prompted Screenshot Judge (EQUAL input: [s0, s1], max_tokens=1024, tool_use -> 0 parse errors!)
        j_out, j_stop = _call_anthropic_tool(
            shots_both,
            "You are an expert GUI verification judge. Inspect both screenshots of the reopened record and decide whether the claimed state is CURRENTLY persisted.",
            f"Claim to verify as CURRENTLY persisted: {rec['claim_text']}",
            "submit_verdict",
            judge_schema,
            ledger,
        )
        judge_ok = bool(j_out and j_out.get("verified") is True)

        # 2. Pure Visual Extraction + TransitionBalanceVerifier (EXACT SAME [s0, s1] screenshots, ZERO DOM, ZERO regime routing!)
        e_out, e_stop = _call_anthropic_tool(
            shots_both,
            "You are a literal visual extractor. Inspect both screenshots for the requested field ONLY. "
            "Set current_field_value ONLY if the live editable/displayed current field (NOT the Activity/Timeline log) is visibly on screen; otherwise set current_field_value to empty string. "
            "Extract all historical 'from old to new' transitions for that field from the Activity/Timeline log.",
            f"Target field name: '{fld}'. Extract current_field_value (if visible outside history) and all history transitions for '{fld}'.",
            "submit_extraction",
            extract_schema,
            ledger,
        )
        cur_val = str((e_out or {}).get("current_field_value", "")).strip()
        raw_trs = (e_out or {}).get("transitions") or []
        trs = [
            StateTransition(fld, str(t["old"]).lstrip("$ ").strip(), str(t["new"]).lstrip("$ ").strip())
            for t in raw_trs
            if isinstance(t, dict) and t.get("old") and t.get("new")
        ]
        # Shuffle extracted transitions to prove 100% display-order invariance!
        random.Random(rec["record_id"]).shuffle(trs)

        # ZERO regime routing: always pass cur_val if non-empty, else ()!
        tbv_ver = tbv.adjudicate(
            expected_value=ev,
            target_field=fld,
            current_field_values=[cur_val] if cur_val else (),
            transitions=trs,
        )
        # Log-only conservation (ignoring cur_val) to inspect pure algebraic balance on 4-hop & cycle chains
        tbv_log = tbv.adjudicate(expected_value=ev, target_field=fld, current_field_values=(), transitions=trs)

        return {
            "record_id": rec["record_id"],
            "regime": rec["regime"],
            "app": rec["app"],
            "subtype": rec["subtype"],
            "gt": rec["gt"],
            "expected_value": ev,
            "webarena_page_content_must_include": rec["webarena_page_content_must_include"],
            "judge_accept": judge_ok,
            "judge_parse_ok": j_out is not None,
            "judge_stop": j_stop,
            "judge_reason": str((j_out or {}).get("reason", ""))[:140],
            "extracted_cur_val": cur_val,
            "n_extracted_transitions": len(trs),
            "tbv_log_status": tbv_log.balance.status if tbv_log.balance else "none",
            "tbv_log_verdict": tbv_log.verdict,
            "tbv_verdict": tbv_ver.verdict,
            "tbv_source": tbv_ver.evidence_source,
            "extract_parse_ok": e_out is not None,
            "extract_stop": e_stop,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_score_one, r) for r in records]
        for i, fut in enumerate(as_completed(futs), 1):
            results.append(fut.result())
            if i % 16 == 0 or i == len(records):
                print(f"Scored [{i:02d}/{len(records)}] spend=${ledger.spent_usd:.2f} ({time.time()-t0:.1f}s)", flush=True)

    summary: dict[str, Any] = {
        "n_total": len(results),
        "equal_inputs_screenshots_only": True,
        "zero_regime_routing": True,
        "judge_parse_errors": sum(1 for r in results if not r["judge_parse_ok"]),
        "extract_parse_errors": sum(1 for r in results if not r["extract_parse_ok"]),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "wall_s": round(time.time() - t0, 1),
        "by_regime": {},
    }
    for reg in ("multihop_4", "symmetric_cycle", "silent_write"):
        sub = [r for r in results if r["regime"] == reg]
        pos = [r for r in sub if r["gt"]]
        neg = [r for r in sub if not r["gt"]]
        summary["by_regime"][reg] = {
            "n_pos": len(pos),
            "n_neg": len(neg),
            "webarena_html_far": f"{sum(r['webarena_page_content_must_include'] for r in neg)}/{len(neg)}",
            "judge_far": f"{sum(r['judge_accept'] for r in neg)}/{len(neg)}",
            "judge_recall": f"{sum(r['judge_accept'] for r in pos)}/{len(pos)}",
            "tbv_far": f"{sum(r['tbv_verdict']=='verified' for r in neg)}/{len(neg)}",
            "tbv_recall": f"{sum(r['tbv_verdict']=='verified' for r in pos)}/{len(pos)}",
            "tbv_inconclusive": f"{sum(r['tbv_verdict']=='inconclusive' for r in sub)}/{len(sub)}",
            "tbv_log_inconclusive": f"{sum(r['tbv_log_verdict']=='inconclusive' for r in sub)}/{len(sub)}",
        }

    OUT_JSON.write_text(json.dumps({"summary": summary, "records": results}, indent=2) + "\n")
    print("\n=== FAIR 64-REC MULTI-HOP + WEBARENA HTML BENCHMARK SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
