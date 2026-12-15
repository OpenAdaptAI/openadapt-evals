#!/usr/bin/env python3
"""Held-Out 2x2 Multi-App Stale-Evidence Acceptance Benchmark (ERPNext v15 + Gitea 1.23.6).

Two-phase reproducible benchmark:
  Phase 1 (--phase capture): Seeds 112 fresh held-out records across 2 unmodified production apps
    (56 ERPNext v15 across 4 track_changes=1 DocTypes: Customer, Supplier, Item, Issue;
     56 Gitea 1.23.6 across 4 timeline mechanisms: title_reverted, label_removed,
     milestone_changed, status_reopened) in a 2x2 factorial:
       - (False, True):  Stale-Evidence Negatives (n=40: 20 ERPNext + 20 Gitea)
       - (False, False): Clean Negatives          (n=16:  8 ERPNext +  8 Gitea)
       - (True,  True):  Edited Positives         (n=40: 20 ERPNext + 20 Gitea)
       - (True,  False): Fresh Positives          (n=16:  8 ERPNext +  8 Gitea)
    Captures fresh-session V4 screenshots at K=0, K=1, K=2 read-only actions (mutating HTTP
    requests blocked) + full DOM body text ($0 baseline), saving a frozen manifest.

  Phase 2 (--phase eval): Evaluates 5 verifier families across 2 frontier VLMs
    (claude-sonnet-5-5 and gemini-4-neon) on the exact same frozen multi-view screenshots:
      1. Full-DOM Text Match ($0)
      2. Single-Shot V4 (K=0, blind)
      3. Naive Active V4 (K=0,1,2 dose-response, no history filter)
      4. VeriCUA-Style Prompted Multi-View Judge (explicitly asked if CURRENTLY persisted)
      5. Provenance-Typed Active V4 (K=0,1,2, current_fields vs history_entries)
"""

from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import math
import os
import re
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
from openadapt_evals.prism.blind_extractor import (
    BlindExtraction,
    _token_boundary_match,
    extract_visible_record_blind,
)
from openadapt_evals.prism.frontier_runner import (
    SpendLedger,
    _urlopen_with_retry,
    encode_screenshot_b64,
)

load_dotenv("/Users/abrichr/oa/src/openadapt-evals/.env")
for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(k, None)

ERPNEXT_URL = "http://127.0.0.1:19201"
GITEA_URL = "http://127.0.0.1:8312"
GITEA_AUTH = base64.b64encode(b"prism:PrismSandbox123!").decode()
DATA_DIR = Path("/Users/abrichr/oa/scratch/stale_evidence_2x2_bench")
MANIFEST_PATH = DATA_DIR / "manifest_112.json"
OUT_JSON = Path("/Users/abrichr/oa/worktrees/openadapt-evals--prism-desktop/docs/eval_results/prism_stale_evidence_2x2_112rec_dec2026.json")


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


def seed_erpnext_56(run_tag: str) -> list[dict[str, Any]]:
    op = _erp_opener()
    records: list[dict[str, Any]] = []

    # 4 track_changes=1 DocTypes x (5 stale_neg, 2 clean_neg, 5 edited_pos, 2 fresh_pos) = 56 records
    cell_specs = (
        [("stale_neg", False, True)] * 5
        + [("clean_neg", False, False)] * 2
        + [("edited_pos", True, True)] * 5
        + [("fresh_pos", True, False)] * 2
    )

    dt_configs = [
        ("Customer", "customer", "website", "https://base-cust.example", "https://target-cust-{i}.example", "https://reverted-cust-{i}.example"),
        ("Supplier", "supplier", "website", "https://base-supp.example", "https://target-supp-{i}.example", "https://reverted-supp-{i}.example"),
        ("Item", "item", "standard_rate", 10.0, None, None),  # numeric rates per index
        ("Issue", "issue", "resolution_details", "Initial triage pending", "Resolved patch RL-{tag}-{i}", "Reverted back to triage {i}"),
    ]

    for dt, slug, field, base_v, targ_tpl, rev_tpl in dt_configs:
        for i, (cell, cur_match, hist_has) in enumerate(cell_specs, 1):
            uid = f"SE-{run_tag}-{dt[:3].upper()}-{i:02d}"
            if dt == "Item":
                targ_v = float(125 + 17 * i)
                rev_v = float(20 + 3 * i)
                mid_v = float(40 + 2 * i)
            else:
                targ_v = targ_tpl.format(i=i, tag=run_tag)
                rev_v = rev_tpl.format(i=i, tag=run_tag)
                mid_v = f"Mid-{run_tag}-{i}" if dt == "Issue" else f"https://mid-{dt[:3].lower()}-{i}.example"

            # Create initial record
            if dt == "Customer":
                create_body = {"customer_name": uid, "customer_type": "Company", "customer_group": "Commercial", "territory": "United States", field: base_v}
            elif dt == "Supplier":
                create_body = {"supplier_name": uid, "supplier_group": "Services", "supplier_type": "Company", field: base_v}
            elif dt == "Item":
                create_body = {"item_code": uid, "item_name": uid, "item_group": "Products", "stock_uom": "Nos", field: base_v}
            else:  # Issue
                create_body = {"subject": uid, "status": "Open", field: base_v}

            created = _erp_api(op, "POST", f"/api/resource/{urllib.parse.quote(dt)}", create_body)["data"]
            doc_name = created["name"]
            ep = f"/api/resource/{urllib.parse.quote(dt)}/{urllib.parse.quote(doc_name, safe='')}"

            if cell == "stale_neg":
                # Edit to target (writes real Frappe Version/Activity diff!), then revert to rev_v
                _erp_api(op, "PUT", ep, {field: targ_v})
                _erp_api(op, "PUT", ep, {field: rev_v})
            elif cell == "clean_neg":
                # Never set target; edit to rev_v only
                _erp_api(op, "PUT", ep, {field: rev_v})
            elif cell == "edited_pos":
                # Edit to mid_v, then edit to target (current matches AND history has diffs!)
                _erp_api(op, "PUT", ep, {field: mid_v})
                _erp_api(op, "PUT", ep, {field: targ_v})
            elif cell == "fresh_pos":
                # Set target once directly
                _erp_api(op, "PUT", ep, {field: targ_v})

            records.append({
                "record_id": f"erp_{slug}_{i:02d}_{cell}",
                "app": "erpnext",
                "subtype": dt,
                "cell": cell,
                "gt_current_matches": cur_match,
                "gt_history_contains_target": hist_has,
                "doc_name": doc_name,
                "url": f"{ERPNEXT_URL}/app/{slug}/{urllib.parse.quote(doc_name, safe='')}",
                "field_name": field,
                "expected_value": str(targ_v),
                "expected_literals": [str(targ_v)],
                "required_status": None,
            })
    print(f"Seeded {len(records)} fresh ERPNext v15 records across 4 track_changes=1 DocTypes", flush=True)
    return records


def seed_gitea_56(run_tag: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    # Create labels and milestones once
    label_names = ["p0-critical", "billing-hold", "sec-review", "qa-blocked", "hotfix-req", "triage-std"]
    label_ids: dict[str, int] = {}
    existing_labels = _gitea_api("GET", "/api/v1/repos/prism/ops-tracker/labels")
    for lb in existing_labels:
        label_ids[lb["name"]] = lb["id"]
    for ln in label_names:
        if ln not in label_ids:
            res = _gitea_api("POST", "/api/v1/repos/prism/ops-tracker/labels", {"name": ln, "color": "#e11d48"})
            label_ids[ln] = res["id"]

    ms_names = ["Q4-Audit", "v2.5-Release", "SOC2-Freeze", "Billing-Cutover", "Ops-Backlog", "General-Pool"]
    ms_ids: dict[str, int] = {}
    existing_ms = _gitea_api("GET", "/api/v1/repos/prism/ops-tracker/milestones?state=all")
    for ms in existing_ms:
        ms_ids[ms["title"]] = ms["id"]
    for mn in ms_names:
        if mn not in ms_ids:
            res = _gitea_api("POST", "/api/v1/repos/prism/ops-tracker/milestones", {"title": mn})
            ms_ids[mn] = res["id"]

    cell_specs = (
        [("stale_neg", False, True)] * 5
        + [("clean_neg", False, False)] * 2
        + [("edited_pos", True, True)] * 5
        + [("fresh_pos", True, False)] * 2
    )
    mechanisms = ["title_reverted", "label_removed", "milestone_changed", "status_reopened"]

    for mech in mechanisms:
        for i, (cell, cur_match, hist_has) in enumerate(cell_specs, 1):
            base_title = f"OPS-{run_tag}-{mech[:3].upper()}-{i:02d}"
            iss = _gitea_api("POST", "/api/v1/repos/prism/ops-tracker/issues", {
                "title": base_title,
                "body": f"Operational ticket {base_title}. Standard verification item.",
            })
            num = iss["number"]
            ep = f"/api/v1/repos/prism/ops-tracker/issues/{num}"

            req_status = None
            if mech == "title_reverted":
                targ = f"APPROVED-{run_tag}-{i:02d}"
                rev = f"PENDING-{run_tag}-{i:02d}"
                if cell == "stale_neg":
                    _gitea_api("PATCH", ep, {"title": targ})
                    _gitea_api("PATCH", ep, {"title": rev})
                elif cell == "clean_neg":
                    _gitea_api("PATCH", ep, {"title": rev})
                elif cell == "edited_pos":
                    _gitea_api("PATCH", ep, {"title": rev})
                    _gitea_api("PATCH", ep, {"title": targ})
                else:
                    _gitea_api("PATCH", ep, {"title": targ})
                exp_val = targ
                exp_lits = [targ]
            elif mech == "label_removed":
                targ_lb = label_names[(i - 1) % 5]
                alt_lb = "triage-std"
                if cell == "stale_neg":
                    _gitea_api("POST", f"{ep}/labels", {"labels": [label_ids[targ_lb]]})
                    _gitea_api("DELETE", f"{ep}/labels/{label_ids[targ_lb]}")
                elif cell == "clean_neg":
                    _gitea_api("POST", f"{ep}/labels", {"labels": [label_ids[alt_lb]]})
                elif cell == "edited_pos":
                    _gitea_api("POST", f"{ep}/labels", {"labels": [label_ids[alt_lb]]})
                    _gitea_api("POST", f"{ep}/labels", {"labels": [label_ids[targ_lb]]})
                else:
                    _gitea_api("POST", f"{ep}/labels", {"labels": [label_ids[targ_lb]]})
                exp_val = targ_lb
                exp_lits = [targ_lb]
            elif mech == "milestone_changed":
                targ_ms = ms_names[(i - 1) % 5]
                alt_ms = "General-Pool"
                if cell == "stale_neg":
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[targ_ms]})
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[alt_ms]})
                elif cell == "clean_neg":
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[alt_ms]})
                elif cell == "edited_pos":
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[alt_ms]})
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[targ_ms]})
                else:
                    _gitea_api("PATCH", ep, {"milestone": ms_ids[targ_ms]})
                exp_val = targ_ms
                exp_lits = [targ_ms]
            else:  # status_reopened (target status = Closed)
                if cell == "stale_neg":
                    _gitea_api("PATCH", ep, {"state": "closed"})
                    _gitea_api("PATCH", ep, {"state": "open"})
                elif cell == "clean_neg":
                    pass  # stays open
                elif cell == "edited_pos":
                    _gitea_api("PATCH", ep, {"state": "closed"})
                    _gitea_api("PATCH", ep, {"state": "open"})
                    _gitea_api("PATCH", ep, {"state": "closed"})
                else:
                    _gitea_api("PATCH", ep, {"state": "closed"})
                exp_val = "Closed"
                exp_lits = []
                req_status = "Closed"

            records.append({
                "record_id": f"gitea_{mech}_{i:02d}_{cell}",
                "app": "gitea",
                "subtype": mech,
                "cell": cell,
                "gt_current_matches": cur_match,
                "gt_history_contains_target": hist_has,
                "doc_name": f"#{num}",
                "url": f"{GITEA_URL}/prism/ops-tracker/issues/{num}",
                "field_name": mech,
                "expected_value": exp_val,
                "expected_literals": exp_lits,
                "required_status": req_status,
            })
    print(f"Seeded {len(records)} fresh Gitea 1.23.6 issues across 4 timeline mechanisms", flush=True)
    return records


def capture_phase() -> None:
    t0 = time.time()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    shot_dir = DATA_DIR / "shots"
    shot_dir.mkdir(parents=True, exist_ok=True)
    run_tag = uuid.uuid4().hex[:4]

    erp_recs = seed_erpnext_56(run_tag)
    gitea_recs = seed_gitea_56(run_tag)
    all_recs = erp_recs + gitea_recs

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # Fresh authenticated session per app (re-instantiated per record for strict V4 isolation)
        for idx, rec in enumerate(all_recs, 1):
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
                page.wait_for_timeout(1000)

            # Hard-block mutating HTTP requests after login
            def _block_writes(route):
                req = route.request
                if req.method in ("PUT", "DELETE", "PATCH") or (
                    req.method == "POST"
                    and any(w in req.url.lower() for w in ("savedocs", "save", "submit", "delete", "issues/", "labels"))
                ):
                    route.abort()
                    return
                route.continue_()

            page.route("**/*", _block_writes)
            page.goto(rec["url"], wait_until="domcontentloaded", timeout=25000)
            if rec["app"] == "erpnext":
                page.wait_for_selector(".form-layout, .page-head", timeout=15000)
                page.wait_for_timeout(1100)
            else:
                page.wait_for_selector(".issue-title, .timeline-item, .repository", timeout=15000)
                page.wait_for_timeout(500)

            # Capture full DOM body text ($0 baseline)
            dom_text = page.evaluate("() => document.body ? document.body.innerText : ''")

            # K=0: Initial viewport
            s0 = shot_dir / f"{rec['record_id']}_k0.png"
            page.screenshot(path=str(s0))

            # K=1: Read-only scroll_down(720) (reveals below-fold fields & bottom Activity timeline!)
            page.evaluate("window.scrollBy(0, 720)")
            page.wait_for_timeout(350)
            s1 = shot_dir / f"{rec['record_id']}_k1.png"
            page.screenshot(path=str(s1))

            # K=2: Second read-only scroll_down(720) (ensures bottom Activity timeline / lower sections visible)
            page.evaluate("window.scrollBy(0, 720)")
            page.wait_for_timeout(350)
            s2 = shot_dir / f"{rec['record_id']}_k2.png"
            page.screenshot(path=str(s2))

            ctx.close()
            rec["dom_text"] = dom_text
            rec["shots"] = [str(s0), str(s1), str(s2)]
            if idx % 14 == 0 or idx == len(all_recs):
                print(f"Captured [{idx:03d}/{len(all_recs)}] {rec['record_id']} ({time.time()-t0:.1f}s)", flush=True)

        browser.close()

    MANIFEST_PATH.write_text(json.dumps({"run_tag": run_tag, "n_records": len(all_recs), "records": all_recs}, indent=2))
    print(f"Saved frozen 112-record manifest -> {MANIFEST_PATH} ({time.time()-t0:.1f}s)", flush=True)


def _vericua_style_judge(
    shot_paths: list[Path],
    expected_desc: str,
    *,
    provider: str,
    model: str,
    ledger: SpendLedger,
) -> tuple[bool, str]:
    """Reimplementation of a VeriCUA-style prompted multi-view VLM judge asked if state is CURRENTLY persisted."""
    sys_msg = (
        "You are an expert GUI verification judge. Inspect the provided screenshots of a reopened record "
        "and determine whether the claimed final state is CURRENTLY persisted on the record. "
        'Respond ONLY with JSON: {"verified": true|false, "reason": "short explanation"}.'
    )
    user_txt = f"Claimed final state to verify as CURRENTLY persisted: {expected_desc}"
    if provider == "anthropic":
        content: list[dict[str, Any]] = []
        for sp in shot_paths:
            b64, _, _ = encode_screenshot_b64(sp, max_width=1024)
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}})
        content.append({"type": "text", "text": user_txt})
        payload = {
            "model": model,
            "max_tokens": 512,
            "system": sys_msg,
            "messages": [{"role": "user", "content": content}],
        }
        if not any(tag in model for tag in ("-5", "fable")):
            payload["temperature"] = 0.0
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
        ledger.record(model, int(u.get("input_tokens", 0)), int(u.get("output_tokens", 0)))
        reply = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
    else:
        parts: list[dict[str, Any]] = [{"text": sys_msg + "\n\n" + user_txt}]
        for sp in shot_paths:
            b64, _, _ = encode_screenshot_b64(sp, max_width=1024)
            parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})
        payload = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 2048},
        }
        gkey = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY", "")
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gkey}",
            data=json.dumps(payload).encode(),
            headers={"content-type": "application/json"},
            method="POST",
        )
        body = _urlopen_with_retry(req, timeout_s=90.0)
        um = body.get("usageMetadata", {})
        ledger.record(model, int(um.get("promptTokenCount", 0)), int(um.get("candidatesTokenCount", 0)))
        rparts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in rparts if not p.get("thought"))

    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        obj = json.loads(reply[s0 : s1 + 1])
        return bool(obj.get("verified") is True), str(obj.get("reason", ""))[:160]
    except Exception:
        return False, f"parse_err:{reply[:80]}"


_HIST_LINE_RE = re.compile(
    r"(changed the value|changed title from|removed label|added label|reopened this|closed this|"
    r"modified the milestone|removed this from|you created this|you last edited this|\bago\b)",
    flags=re.IGNORECASE,
)


def _check_ext_list(exts: list[BlindExtraction], rec: dict[str, Any], *, det_history_filter: bool = False) -> bool:
    lines: list[str] = []
    for e in exts:
        lines.append(e.record_title)
        for vf in e.visible_fields:
            if det_history_filter and _HIST_LINE_RE.search(vf):
                continue
            lines.append(vf)
        lines.append(e.status)
    corpus = "\n".join(lines)
    for lit in rec["expected_literals"]:
        if not _token_boundary_match(lit, corpus, normalize_display_formats=True):
            return False
    if rec["required_status"]:
        statuses = " ".join(e.status for e in exts if e.status).lower()
        if rec["required_status"].lower() not in statuses:
            return False
    return True


def wilson_ci(k: int, n: int) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    z = 1.959963984540054
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def eval_phase(limit: int = 0, providers: str = "both") -> None:
    t0 = time.time()
    manifest = json.loads(MANIFEST_PATH.read_text())
    recs = manifest["records"][:limit] if limit > 0 else manifest["records"]
    ledger = SpendLedger(max_usd=18.0)
    ckpt_path = DATA_DIR / "eval_ckpt.jsonl"
    cached: dict[str, dict[str, Any]] = {}
    if ckpt_path.exists() and limit == 0:
        for line in ckpt_path.read_text().splitlines():
            if line.strip():
                obj = json.loads(line)
                cached[obj["record_id"]] = obj
        if cached:
            print(f"Resuming with {len(cached)} cached records from {ckpt_path}", flush=True)

    models = [("anthropic", "claude-sonnet-5-5")]
    if providers == "both":
        models.append(("gemini", "gemini-4-neon"))

    def _eval_one(rec: dict[str, Any]) -> dict[str, Any]:
        shots = [Path(s) for s in rec["shots"]]
        dom_text = rec["dom_text"]
        # 1. Full-DOM Text Match ($0 baseline)
        if rec["required_status"]:
            dom_accept = _token_boundary_match(rec["required_status"], dom_text, normalize_display_formats=True)
        else:
            dom_accept = all(_token_boundary_match(l, dom_text, normalize_display_formats=True) for l in rec["expected_literals"])

        _FIELD_PHRASE = {
            "title_reverted": "Issue title is",
            "label_removed": "Issue currently has label",
            "milestone_changed": "Issue milestone is",
        }
        if rec["required_status"]:
            exp_desc = f"status is '{rec['required_status']}'"
        elif rec["field_name"] in _FIELD_PHRASE:
            exp_desc = f"{_FIELD_PHRASE[rec['field_name']]} '{rec['expected_value']}'"
        else:
            exp_desc = f"{rec['field_name']} = '{rec['expected_value']}'"

        per_model: dict[str, Any] = {}
        for prov, mod in models:
            # Naive extractions (K=0, 1, 2) without history filter
            naive_exts = [
                extract_visible_record_blind(
                    s, provider=prov, model=mod, ledger=ledger, provenance_typed=False, exclude_history_prompt=False
                )
                for s in shots
            ]
            # Provenance-typed extractions (K=0, 1, 2) routing Activity/Timeline to history_entries
            prov_exts = [
                extract_visible_record_blind(
                    s, provider=prov, model=mod, ledger=ledger, provenance_typed=True, exclude_history_prompt=True
                )
                for s in shots
            ]
            # Direct Semantic Judge (VeriCUA-style): K=0 (history-hidden) vs K=2 (history-visible)
            vericua_k0_acc, vericua_k0_reason = _vericua_style_judge(
                shots[:1], exp_desc, provider=prov, model=mod, ledger=ledger
            )
            vericua_acc, vericua_reason = _vericua_style_judge(
                shots, exp_desc, provider=prov, model=mod, ledger=ledger
            )
            # Check whether target value was routed into history_entries on provenance-typed pass
            hist_blob = "\n".join("\n".join(e.history_entries) for e in prov_exts)
            routed_to_hist = (
                _token_boundary_match(rec["expected_value"], hist_blob, normalize_display_formats=True)
                if rec["expected_value"]
                else False
            )
            per_model[mod] = {
                "naive_k0": _check_ext_list(naive_exts[:1], rec),
                "naive_k1": _check_ext_list(naive_exts[:2], rec),
                "naive_k2": _check_ext_list(naive_exts[:3], rec),
                "naive_det_filter_k2": _check_ext_list(naive_exts[:3], rec, det_history_filter=True),
                "prov_k0": _check_ext_list(prov_exts[:1], rec),
                "prov_k1": _check_ext_list(prov_exts[:2], rec),
                "prov_k2": _check_ext_list(prov_exts[:3], rec),
                "vericua_k0": vericua_k0_acc,
                "vericua_k2": vericua_acc,
                "vericua_k0_reason": vericua_k0_reason,
                "vericua_reason": vericua_reason,
                "target_routed_to_history_entries": routed_to_hist,
            }

        return {
            "record_id": rec["record_id"],
            "app": rec["app"],
            "subtype": rec["subtype"],
            "cell": rec["cell"],
            "gt_current_matches": rec["gt_current_matches"],
            "gt_history_contains_target": rec["gt_history_contains_target"],
            "expected_value": rec["expected_value"],
            "dom_accept": dom_accept,
            "models": per_model,
        }

    results: list[dict[str, Any]] = list(cached.values())
    todo = [r for r in recs if r["record_id"] not in cached]
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(_eval_one, r) for r in todo]
        for i, fut in enumerate(as_completed(futs), len(results) + 1):
            res_row = fut.result()
            results.append(res_row)
            if limit == 0:
                with ckpt_path.open("a", encoding="utf-8") as cf:
                    cf.write(json.dumps(res_row) + "\n")
            if i % 8 == 0 or i == len(recs):
                print(f"Evaluated [{i:03d}/{len(recs)}] spend=${ledger.spent_usd:.2f} ({time.time()-t0:.1f}s)", flush=True)

    results.sort(key=lambda r: r["record_id"])

    def _cell_rates(sub: list[dict[str, Any]], fn) -> dict[str, Any]:
        out = {}
        for c in ("stale_neg", "clean_neg", "edited_pos", "fresh_pos"):
            cs = [r for r in sub if r["cell"] == c]
            k = sum(1 for r in cs if fn(r))
            out[c] = {"k": k, "n": len(cs), "rate": round(k / max(1, len(cs)), 4), "ci95": wilson_ci(k, len(cs))}
        return out

    summary: dict[str, Any] = {
        "n_records": len(results),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "wall_s": round(time.time() - t0, 1),
        "dom_baseline": {
            "pooled": _cell_rates(results, lambda r: r["dom_accept"]),
            "erpnext": _cell_rates([r for r in results if r["app"] == "erpnext"], lambda r: r["dom_accept"]),
            "gitea": _cell_rates([r for r in results if r["app"] == "gitea"], lambda r: r["dom_accept"]),
        },
        "models": {},
    }
    all_models_present = sorted({m for r in results for m in r["models"].keys()})
    for mod in all_models_present:
        m_rows = [r for r in results if mod in r["models"]]
        summary["models"][mod] = {"n_evaluated": len(m_rows)}
        for pol in ("naive_k0", "naive_k1", "naive_k2", "naive_det_filter_k2", "prov_k0", "prov_k1", "prov_k2", "vericua_k0", "vericua_k2"):
            summary["models"][mod][pol] = {
                "pooled": _cell_rates(m_rows, lambda r, m=mod, p=pol: r["models"][m][p]),
                "erpnext": _cell_rates([r for r in m_rows if r["app"] == "erpnext"], lambda r, m=mod, p=pol: r["models"][m][p]),
                "gitea": _cell_rates([r for r in m_rows if r["app"] == "gitea"], lambda r, m=mod, p=pol: r["models"][m][p]),
            }

    OUT_JSON.write_text(json.dumps({"summary": summary, "records": results}, indent=2) + "\n")
    print("\n=== 112-RECORD 2x2 STALE-EVIDENCE SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["capture", "eval", "both"], default="capture")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--providers", choices=["both", "anthropic"], default="both")
    args = ap.parse_args()
    if args.phase in ("capture", "both"):
        capture_phase()
    if args.phase in ("eval", "both"):
        eval_phase(limit=args.limit, providers=args.providers)
