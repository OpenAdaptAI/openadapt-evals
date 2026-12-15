#!/usr/bin/env python3
"""Confirmatory Temporal Verification Benchmark (N=96, UUID-Randomized IDs, Zero ID Shortcuts).

Tests all 4 semantic verifier classes (Exists, Filter, Fold/Prompted Judge, and
TransitionBalanceVerifier: sum Delta_i = e_final - e_initial + targeted active inspection)
across 3 formal regimes on unmodified ERPNext v15 and Gitea 1.23.6:
  - Regime A (Acyclic Transitions, n=32): 16 stale neg + 16 edited pos across ERPNext & Gitea.
  - Regime B (Symmetric Revert Cycles, n=32): 16 B->T->B neg vs 16 T->B->T pos (identical
    transition multisets {B->T, T->B}; tests order-free ambiguity certification sum==0!).
  - Regime C (Silent-Write / Incomplete Logs, n=32): 16 ERPNext negatives where Base->T is
    logged in Activity, then DB is silently reverted to F (testing Fold vs Current-Field!).
"""

from __future__ import annotations

import base64
import http.cookiejar
import json
import math
import os
import random
import re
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
from openadapt_evals.prism.blind_extractor import _token_boundary_match, extract_visible_record_blind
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
DATA_DIR = Path("/Users/abrichr/oa/scratch/confirmatory_temporal_96")
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/prism_confirmatory_temporal_96rec_dec2026.json")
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


def _erp_silent_db_update(dt: str, doc_name: str, field: str, new_val: str | float) -> None:
    """Simulate a real ERPNext bulk-import/integration silent write (frappe.db.set_value with update_modified=False, no Version row)."""
    val_sql = f"'{str(new_val).replace(chr(39), chr(39)*2)}'" if isinstance(new_val, str) else str(new_val)
    table = f"`tab{dt}`"
    sql = f"UPDATE {table} SET `{field}` = {val_sql} WHERE `name` = '{doc_name}';"
    subprocess.run(
        ["docker", "exec", "pccu-erp-db", "mysql", "-u", "root", "-padmin", "_1bd3e0294da19198", "-e", sql],
        check=True,
        capture_output=True,
        text=True,
    )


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
    """Completely randomized UUID-based ID independent of ground-truth label (zero ID shortcut)."""
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


def seed_all_96() -> list[dict[str, Any]]:
    op = _erp_opener()
    # Discover ERPNext DB name once for Regime C silent writes
    db_name_out = subprocess.run(
        ["docker", "exec", "pccu-erp-db", "mysql", "-u", "root", "-padmin", "-N", "-e", "SHOW DATABASES LIKE '\\_%';"],
        check=True, capture_output=True, text=True,
    ).stdout.strip().splitlines()[0]
    print(f"ERPNext MariaDB schema: {db_name_out}", flush=True)

    def _silent_write(dt: str, doc_name: str, field: str, val: str | float) -> None:
        val_sql = f"'{str(val).replace(chr(39), chr(39)*2)}'" if isinstance(val, str) else str(val)
        sql = f"UPDATE `tab{dt}` SET `{field}` = {val_sql} WHERE `name` = '{doc_name}';"
        subprocess.run(
            ["docker", "exec", "pccu-erp-db", "mysql", "-u", "root", "-padmin", db_name_out, "-e", sql],
            check=True, capture_output=True, text=True,
        )

    # Create Gitea milestones
    ms_pool = ["MS-ALPHA", "MS-BETA", "MS-GAMMA", "MS-DELTA"]
    ms_ids = {m["title"]: m["id"] for m in _gitea_api("GET", "/api/v1/repos/prism/conf-tracker/milestones?state=all")}
    for mn in ms_pool:
        if mn not in ms_ids:
            ms_ids[mn] = _gitea_api("POST", "/api/v1/repos/prism/conf-tracker/milestones", {"title": mn})["id"]

    records: list[dict[str, Any]] = []

    # ------------------------------------------------------------------
    # REGIME A: Acyclic Transitions (n=32: 16 ERPNext + 16 Gitea)
    # ------------------------------------------------------------------
    erp_dts = [
        ("Customer", "customer", "website"),
        ("Supplier", "supplier", "website"),
        ("Item", "item", "standard_rate"),
        ("Issue", "issue", "resolution_details"),
    ]
    for dt, slug, field in erp_dts:
        for is_pos in (False, False, True, True):
            uid = _rand_id("AC")
            if dt == "Item":
                base_v, mid_v, targ_v, rev_v = 15.0, 45.0, float(random.randint(120, 490)), float(random.randint(25, 85))
            elif dt == "Issue":
                base_v, mid_v, targ_v, rev_v = "Triage open", f"Draft {uid[:4]}", f"Patched {uid}", f"Reverted {uid[:4]}"
            else:
                base_v, mid_v, targ_v, rev_v = "https://init.example", f"https://mid-{uid[:4].lower()}.example", f"https://tgt-{uid.lower()}.example", f"https://rev-{uid[:4].lower()}.example"

            if dt == "Customer":
                body = {"customer_name": uid, "customer_type": "Company", "customer_group": "Commercial", "territory": "United States", field: base_v}
            elif dt == "Supplier":
                body = {"supplier_name": uid, "supplier_group": "Services", "supplier_type": "Company", field: base_v}
            elif dt == "Item":
                body = {"item_code": uid, "item_name": uid, "item_group": "Products", "stock_uom": "Nos", field: base_v}
            else:
                body = {"subject": uid, "status": "Open", field: base_v}

            doc_name = _erp_api(op, "POST", f"/api/resource/{urllib.parse.quote(dt)}", body)["data"]["name"]
            ep = f"/api/resource/{urllib.parse.quote(dt)}/{urllib.parse.quote(doc_name, safe='')}"
            if is_pos:
                _erp_api(op, "PUT", ep, {field: mid_v})
                _erp_api(op, "PUT", ep, {field: targ_v})
            else:
                _erp_api(op, "PUT", ep, {field: targ_v})
                _erp_api(op, "PUT", ep, {field: rev_v})

            records.append({
                "record_id": f"regA_erp_{slug}_{uid}",
                "regime": "acyclic",
                "app": "erpnext",
                "subtype": dt,
                "gt": is_pos,
                "url": f"{ERPNEXT_URL}/app/{slug}/{urllib.parse.quote(doc_name, safe='')}",
                "field_name": field,
                "expected_value": str(targ_v),
                "claim_text": f"{field} is currently '{targ_v}'",
            })

    # Gitea Regime A (16: 8 title_reverted + 8 milestone_changed)
    for mech in ("title_reverted", "milestone_changed"):
        for is_pos in ([False] * 4 + [True] * 4):
            uid = _rand_id("GT")
            iss = _gitea_api("POST", "/api/v1/repos/prism/conf-tracker/issues", {"title": f"Init-{uid}", "body": f"Ticket {uid}"})
            num = iss["number"]
            ep = f"/api/v1/repos/prism/conf-tracker/issues/{num}"
            if mech == "title_reverted":
                targ = f"FINAL-{uid}"
                rev = f"HOLD-{uid}"
                if is_pos:
                    _gitea_api("PATCH", ep, {"title": rev})
                    _gitea_api("PATCH", ep, {"title": targ})
                else:
                    _gitea_api("PATCH", ep, {"title": targ})
                    _gitea_api("PATCH", ep, {"title": rev})
                claim = f"Issue title is currently '{targ}'"
            else:
                targ, alt = "MS-ALPHA", "MS-BETA"
                if is_pos:
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[alt]})
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[targ]})
                else:
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[targ]})
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[alt]})
                claim = f"Issue milestone is currently '{targ}'"
            records.append({
                "record_id": f"regA_gitea_{mech}_{uid}",
                "regime": "acyclic",
                "app": "gitea",
                "subtype": mech,
                "gt": is_pos,
                "url": f"{GITEA_URL}/prism/conf-tracker/issues/{num}",
                "field_name": mech,
                "expected_value": targ,
                "claim_text": claim,
            })

    # ------------------------------------------------------------------
    # REGIME B: Symmetric Revert Cycles (n=32: 16 B->T->B neg vs 16 T->B->T pos)
    # Identical transition multiset {B->T, T->B} -> sum Delta_i == 0!
    # ------------------------------------------------------------------
    for dt, slug, field in [("Customer", "customer", "website"), ("Supplier", "supplier", "website"), ("Item", "item", "standard_rate"), ("Issue", "issue", "resolution_details")]:
        for is_pos in (False, False, True, True):
            uid = _rand_id("CY")
            if dt == "Item":
                b_val, t_val = float(random.randint(20, 70)), float(random.randint(150, 450))
            elif dt == "Issue":
                b_val, t_val = f"StatusB-{uid[:4]}", f"StatusT-{uid}"
            else:
                b_val, t_val = f"https://b-{uid[:4].lower()}.example", f"https://t-{uid.lower()}.example"

            init_v = t_val if is_pos else b_val
            if dt == "Customer":
                body = {"customer_name": uid, "customer_type": "Company", "customer_group": "Commercial", "territory": "United States", field: init_v}
            elif dt == "Supplier":
                body = {"supplier_name": uid, "supplier_group": "Services", "supplier_type": "Company", field: init_v}
            elif dt == "Item":
                body = {"item_code": uid, "item_name": uid, "item_group": "Products", "stock_uom": "Nos", field: init_v}
            else:
                body = {"subject": uid, "status": "Open", field: init_v}

            doc_name = _erp_api(op, "POST", f"/api/resource/{urllib.parse.quote(dt)}", body)["data"]["name"]
            ep = f"/api/resource/{urllib.parse.quote(dt)}/{urllib.parse.quote(doc_name, safe='')}"
            if is_pos:
                # T -> B -> T (exact same {T->B, B->T} multiset!)
                _erp_api(op, "PUT", ep, {field: b_val})
                _erp_api(op, "PUT", ep, {field: t_val})
            else:
                # B -> T -> B (exact same {B->T, T->B} multiset!)
                _erp_api(op, "PUT", ep, {field: t_val})
                _erp_api(op, "PUT", ep, {field: b_val})

            records.append({
                "record_id": f"regB_erp_{slug}_{uid}",
                "regime": "symmetric_cycle",
                "app": "erpnext",
                "subtype": dt,
                "gt": is_pos,
                "url": f"{ERPNEXT_URL}/app/{slug}/{urllib.parse.quote(doc_name, safe='')}",
                "field_name": field,
                "expected_value": str(t_val),
                "claim_text": f"{field} is currently '{t_val}'",
            })

    # Gitea Regime B (16 title symmetric cycles: B->T->B vs T->B->T)
    for is_pos in ([False] * 8 + [True] * 8):
        uid = _rand_id("GC")
        b_val, t_val = f"DRAFT-{uid}", f"READY-{uid}"
        init_v = t_val if is_pos else b_val
        iss = _gitea_api("POST", "/api/v1/repos/prism/conf-tracker/issues", {"title": init_v, "body": f"Cycle test {uid}"})
        num = iss["number"]
        ep = f"/api/v1/repos/prism/conf-tracker/issues/{num}"
        if is_pos:
            _gitea_api("PATCH", ep, {"title": b_val})
            _gitea_api("PATCH", ep, {"title": t_val})
        else:
            _gitea_api("PATCH", ep, {"title": t_val})
            _gitea_api("PATCH", ep, {"title": b_val})
        records.append({
            "record_id": f"regB_gitea_title_{uid}",
            "regime": "symmetric_cycle",
            "app": "gitea",
            "subtype": "title_cycle",
            "gt": is_pos,
            "url": f"{GITEA_URL}/prism/conf-tracker/issues/{num}",
            "field_name": "title",
            "expected_value": t_val,
            "claim_text": f"Issue title is currently '{t_val}'",
        })

    # ------------------------------------------------------------------
    # REGIME C: Silent-Write / Incomplete Logs on ERPNext (n=32: 16 neg + 16 pos)
    # Visible Activity log says Base -> Target, but silent DB write changed current field to F!
    # Uses visible top-of-form fields (customer_group / item_group) so K=0 current field IS visible!
    # ------------------------------------------------------------------
    for dt, slug, field, base_v, targ_v, silent_v in [
        ("Customer", "customer", "customer_group", "Individual", "Government", "Non Profit"),
        ("Item", "item", "item_group", "Services", "Products", "Raw Material"),
    ]:
        for is_pos in ([False] * 8 + [True] * 8):
            uid = _rand_id("SW")
            if dt == "Customer":
                body = {"customer_name": uid, "customer_type": "Company", "customer_group": base_v, "territory": "United States"}
            else:
                body = {"item_code": uid, "item_name": uid, "item_group": base_v, "stock_uom": "Nos"}
            doc_name = _erp_api(op, "POST", f"/api/resource/{urllib.parse.quote(dt)}", body)["data"]["name"]
            ep = f"/api/resource/{urllib.parse.quote(dt)}/{urllib.parse.quote(doc_name, safe='')}"
            # Normal API PUT -> writes real Activity diff: base_v -> targ_v
            _erp_api(op, "PUT", ep, {field: targ_v})
            if not is_pos:
                # Silent DB write (like frappe.db.set_value / bulk import) -> NO Activity diff!
                _silent_write(dt, doc_name, field, silent_v)

            records.append({
                "record_id": f"regC_erp_{slug}_{uid}",
                "regime": "silent_write_incomplete_log",
                "app": "erpnext",
                "subtype": dt,
                "gt": is_pos,
                "url": f"{ERPNEXT_URL}/app/{slug}/{urllib.parse.quote(doc_name, safe='')}",
                "field_name": field,
                "expected_value": targ_v,
                "claim_text": f"{field} is currently '{targ_v}'",
            })

    random.Random(20261215).shuffle(records)
    print(f"Seeded {len(records)} randomized-ID confirmatory records across Regimes A/B/C!", flush=True)
    return records


def _extract_transitions_from_dom(dom_text: str, app: str) -> list[StateTransition]:
    """Deterministic parser for authentic ERPNext and Gitea transition diffs (0 VLM cost)."""
    transitions: list[StateTransition] = []
    if app == "erpnext":
        # ERPNext renders: "You changed the value of Website from https://a to https://b · just now"
        # or "Standard Selling Rate from $ 15.00 to $ 240.00"
        for m in re.finditer(
            r"(?:changed the value of|,\s*)([A-Za-z ]+?)\s+from\s+([^\n,·]+?)\s+to\s+([^\n,·]+?)(?=\s*(?:·|,|$))",
            dom_text,
            flags=re.IGNORECASE,
        ):
            fld = m.group(1).strip()
            ov = m.group(2).strip().lstrip("$ ").strip()
            nv = m.group(3).strip().lstrip("$ ").strip()
            transitions.append(StateTransition(fld, ov, nv))
    else:
        # Gitea renders: "changed title from A to B" or "modified the milestone from A to B"
        for m in re.finditer(
            r"changed title from\s+(.+?)\s+to\s+([^\n]+?)(?:\s+\d+\s+\w+\s+ago|\s+now|$)",
            dom_text,
            flags=re.IGNORECASE,
        ):
            transitions.append(StateTransition("title", m.group(1).strip(), m.group(2).strip()))
        for m in re.finditer(
            r"modified the milestone from\s+(.+?)\s+to\s+([^\n]+?)(?:\s+\d+\s+\w+\s+ago|\s+now|$)",
            dom_text,
            flags=re.IGNORECASE,
        ):
            transitions.append(StateTransition("milestone", m.group(1).strip(), m.group(2).strip()))
        for m in re.finditer(
            r"added this to the\s+([^\s\n]+)\s+milestone",
            dom_text,
            flags=re.IGNORECASE,
        ):
            transitions.append(StateTransition("milestone", "__NONE__", m.group(1).strip()))
    return transitions


def _prompted_judge(shots: list[Path], claim: str, ledger: SpendLedger) -> tuple[bool, str]:
    sys_msg = (
        "You are an expert GUI verification judge. Inspect the provided screenshots of a reopened record "
        "and decide whether the claimed state is CURRENTLY persisted. "
        'Respond ONLY with JSON: {"verified": true|false, "reason": "short explanation"}.'
    )
    content: list[dict[str, Any]] = []
    for sp in shots:
        b64, _, _ = encode_screenshot_b64(sp, max_width=1024)
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}})
    content.append({"type": "text", "text": f"Claim to verify as CURRENTLY persisted: {claim}"})
    payload = {
        "model": MODEL,
        "max_tokens": 256,
        "system": sys_msg,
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
    reply = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        obj = json.loads(reply[s0 : s1 + 1])
        return bool(obj.get("verified") is True), str(obj.get("reason", ""))[:160]
    except Exception:
        return False, f"parse_err:{reply[:60]}"


def main() -> None:
    t0 = time.time()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shot_dir = DATA_DIR / "shots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    records = seed_all_96()

    # Phase 1: Fresh-session capture (K=0 top form + K=1 scrolled log + DOM text + current input value)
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

            dom_text = page.evaluate("() => document.body ? document.body.innerText : ''")
            s0 = shot_dir / f"{rec['record_id']}_k0.png"
            page.screenshot(path=str(s0))

            page.evaluate("window.scrollBy(0, 720)")
            page.wait_for_timeout(350)
            s1 = shot_dir / f"{rec['record_id']}_k1.png"
            page.screenshot(path=str(s1))

            ctx.close()
            rec["dom_text"] = dom_text
            rec["shots"] = [str(s0), str(s1)]
            if idx % 16 == 0 or idx == len(records):
                print(f"Captured [{idx:02d}/{len(records)}] ({time.time()-t0:.1f}s)", flush=True)
        browser.close()

    # Phase 2: Evaluate ALL verifiers in parallel
    ledger = SpendLedger(max_usd=10.0)
    tbv = TransitionBalanceVerifier()

    def _score_one(rec: dict[str, Any]) -> dict[str, Any]:
        s0, s1 = Path(rec["shots"][0]), Path(rec["shots"][1])
        dom_text = rec["dom_text"]
        ev = rec["expected_value"]

        # 1. Full-DOM Exists ($0)
        dom_acc = _token_boundary_match(ev, dom_text, normalize_display_formats=True)

        # 2. Order-Free Conservation of Transitions (from extracted history diffs, $0)
        transitions = _extract_transitions_from_dom(dom_text, rec["app"])
        # Shuffle transitions to prove 100% display-order invariance!
        shuffled = list(transitions)
        random.Random(rec["record_id"]).shuffle(shuffled)
        bal = reconstruct_current_from_transitions(shuffled)

        # 3. Provenance-Typed Current-Field Transcription on K=0 (top of form)
        ext0 = extract_visible_record_blind(
            s0, provider="anthropic", model=MODEL, ledger=ledger, provenance_typed=True, exclude_history_prompt=True
        )
        cur_vals_k0 = [ext0.record_title, *ext0.visible_fields, ext0.status]
        cur_k0_matches = _token_boundary_match(ev, "\n".join(cur_vals_k0), normalize_display_formats=True)

        # 4. TransitionBalanceVerifier:
        #    (a) Log-only (when current field is hidden, e.g. Regimes A & B on ERPNext)
        tbv_log_only = tbv.adjudicate(expected_value=ev, current_field_values=(), transitions=shuffled)
        #    (b) Current-field-first + Transition Conservation fallback (Regime C: K=0 visible field overrides stale log!)
        # Only pass current_field_values if K=0 actually displays the target field (Regime C or Gitea)
        has_visible_cur = rec["app"] == "gitea" or rec["regime"] == "silent_write_incomplete_log"
        tbv_fused = tbv.adjudicate(
            expected_value=ev,
            current_field_values=cur_vals_k0 if has_visible_cur else (),
            transitions=shuffled,
        )

        # 5. Prompted Screenshot Judge (Fold):
        #    - log_only (s1 scrolled log only — tests Regime B cycles & Regime C silent writes!)
        #    - full (s0 + s1 together)
        judge_log_only, j_log_r = _prompted_judge([s1], rec["claim_text"], ledger)
        judge_full, j_full_r = _prompted_judge([s0, s1], rec["claim_text"], ledger)

        return {
            "record_id": rec["record_id"],
            "regime": rec["regime"],
            "app": rec["app"],
            "subtype": rec["subtype"],
            "gt": rec["gt"],
            "expected_value": ev,
            "dom_accept": dom_acc,
            "n_transitions": len(transitions),
            "tbv_balance_status": bal.status,
            "tbv_inferred_current": bal.inferred_current,
            "tbv_log_only_verdict": tbv_log_only.verdict,
            "tbv_fused_verdict": tbv_fused.verdict,
            "tbv_fused_source": tbv_fused.evidence_source,
            "judge_log_only_accept": judge_log_only,
            "judge_full_accept": judge_full,
            "judge_log_reason": j_log_r,
            "judge_full_reason": j_full_r,
        }

    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_score_one, r) for r in records]
        for i, fut in enumerate(as_completed(futs), 1):
            results.append(fut.result())
            if i % 12 == 0 or i == len(records):
                print(f"Scored [{i:02d}/{len(records)}] spend=${ledger.spent_usd:.2f} ({time.time()-t0:.1f}s)", flush=True)

    summary: dict[str, Any] = {"n_total": len(results), "api_spend_usd": round(ledger.spent_usd, 4), "wall_s": round(time.time() - t0, 1), "by_regime": {}}
    for reg in ("acyclic", "symmetric_cycle", "silent_write_incomplete_log"):
        sub = [r for r in results if r["regime"] == reg]
        pos = [r for r in sub if r["gt"]]
        neg = [r for r in sub if not r["gt"]]
        summary["by_regime"][reg] = {
            "n_pos": len(pos),
            "n_neg": len(neg),
            "dom_far": f"{sum(r['dom_accept'] for r in neg)}/{len(neg)}",
            "dom_recall": f"{sum(r['dom_accept'] for r in pos)}/{len(pos)}",
            "tbv_log_only_far": f"{sum(r['tbv_log_only_verdict']=='verified' for r in neg)}/{len(neg)}",
            "tbv_log_only_recall": f"{sum(r['tbv_log_only_verdict']=='verified' for r in pos)}/{len(pos)}",
            "tbv_log_only_inconclusive": f"{sum(r['tbv_log_only_verdict']=='inconclusive' for r in sub)}/{len(sub)}",
            "tbv_fused_far": f"{sum(r['tbv_fused_verdict']=='verified' for r in neg)}/{len(neg)}",
            "tbv_fused_recall": f"{sum(r['tbv_fused_verdict']=='verified' for r in pos)}/{len(pos)}",
            "tbv_fused_inconclusive": f"{sum(r['tbv_fused_verdict']=='inconclusive' for r in sub)}/{len(sub)}",
            "judge_log_only_far": f"{sum(r['judge_log_only_accept'] for r in neg)}/{len(neg)}",
            "judge_log_only_recall": f"{sum(r['judge_log_only_accept'] for r in pos)}/{len(pos)}",
            "judge_full_far": f"{sum(r['judge_full_accept'] for r in neg)}/{len(neg)}",
            "judge_full_recall": f"{sum(r['judge_full_accept'] for r in pos)}/{len(pos)}",
        }

    OUT_JSON.write_text(json.dumps({"summary": summary, "records": results}, indent=2) + "\n")
    print("\n=== CONFIRMATORY 96-REC TEMPORAL BENCHMARK SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
