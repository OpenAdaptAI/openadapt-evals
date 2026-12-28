#!/usr/bin/env python3
"""Headless Playwright + AuthChaosProxy + openadapt-kernel session_resilience bridge for EnterpriseSessionBench (v0.5.0: N=36, Zero-PHI PortalPack browser-UI DOM read-back via proxy, zero hardcoded app routes, zero CSS-framework modal selectors, RelayState drop + multi-slot reference tokens)."""

from __future__ import annotations

import atexit
import hashlib
import importlib.util
import json
import os
import signal
import sys
import tempfile
import time as _t
import urllib.parse
import urllib.request
from dataclasses import asdict
from pathlib import Path
from typing import Any

ESB_DIR = Path(__file__).resolve().parent
PACKS_DIR = ESB_DIR / "packs"
WAVE2_DIR = ESB_DIR
sys.path.insert(0, str(ESB_DIR))
# Optional: an OpenAdapt checkout to import instead of the installed packages
# (openadapt and openadapt_kernel, which lives under packages/kernel/src).
_OA = os.environ.get("OPENADAPT_CHECKOUT")
for _p in ((f"{_OA}/packages/kernel/src", _OA) if _OA else ()):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from auth_chaos_proxy import AuthChaosProxy
from openadapt_kernel.copilot import PortalPack
from openadapt_kernel.macro import is_ephemeral_selector
from openadapt_kernel.nav_graph import AppNavigationGraph
from openadapt_kernel.registry import scan_pack_for_pii
from openadapt_kernel.session_resilience import (
    SessionCheckpoint,
    SessionResilienceGuard,
    build_auth_handoff_card,
    detect_auth_or_challenge_gate,
)
from playwright.sync_api import sync_playwright

spec = importlib.util.spec_from_file_location(
    "gpt54_bench", WAVE2_DIR / "run_exp_proof_gpt54_unwrapped_n60.py"
)
mod = importlib.util.module_from_spec(spec)
sys.modules["gpt54_bench"] = mod
spec.loader.exec_module(mod)


# Strictly WAI-ARIA / HTML5 standard modal detection (ZERO CSS-framework classes!)
_CAPTURE_SIG_JS = """(el) => {
    const modalRoot = el.closest('[aria-modal="true"], dialog[open], [role="dialog"]');
    const inModal = !!modalRoot;
    const tag = (el.tagName || '').toLowerCase();
    const type = (el.type || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const name = (el.getAttribute('name') || '').trim();
    const placeholder = (el.getAttribute('placeholder') || '').trim();
    const text = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
    let label = '';
    if (el.labels && el.labels.length > 0) label = el.labels[0].innerText.trim();
    else if (el.getAttribute('aria-label')) label = el.getAttribute('aria-label').trim();
    const scope = modalRoot || document;
    const peers = Array.from(scope.querySelectorAll(tag)).filter((p) => {
        const st = window.getComputedStyle(p);
        const r = p.getBoundingClientRect();
        return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0 && p.type !== 'hidden';
    });
    const ordinal = peers.indexOf(el);
    return {in_modal: inModal, tag, type, role, name, placeholder, text, label, ordinal};
}"""

_RESOLVE_SIG_JS = """(sig) => {
    const scope = sig.in_modal
        ? (document.querySelector('[aria-modal="true"], dialog[open], [role="dialog"]') || document)
        : document;
    const peers = Array.from(scope.querySelectorAll(sig.tag || '*')).filter((p) => {
        const st = window.getComputedStyle(p);
        const r = p.getBoundingClientRect();
        return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0 && p.type !== 'hidden';
    });
    let best = null;
    let bestScore = -1;
    peers.forEach((p, idx) => {
        let score = 0;
        const pType = (p.type || '').toLowerCase();
        const pRole = (p.getAttribute('role') || '').toLowerCase();
        const pName = (p.getAttribute('name') || '').trim();
        const pPh = (p.getAttribute('placeholder') || '').trim();
        const pTxt = (p.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
        let pLbl = '';
        if (p.labels && p.labels.length > 0) pLbl = p.labels[0].innerText.trim();
        else if (p.getAttribute('aria-label')) pLbl = p.getAttribute('aria-label').trim();
        if (sig.name && pName === sig.name) score += 10;
        if (sig.label && pLbl && pLbl.toLowerCase() === sig.label.toLowerCase()) score += 8;
        if (sig.placeholder && pPh && pPh.toLowerCase() === sig.placeholder.toLowerCase()) score += 7;
        if (sig.text && pTxt && pTxt.toLowerCase() === sig.text.toLowerCase()) score += 6;
        if (sig.type && pType === sig.type) score += 3;
        if (sig.role && pRole === sig.role) score += 3;
        if (sig.ordinal >= 0 && idx === sig.ordinal) score += 2;
        if (score > bestScore) { bestScore = score; best = p; }
    });
    if (!best) return false;
    best.setAttribute('data-oa-sig-target', '1');
    return true;
}"""

# Framework-agnostic interactive DOM extractor (standard HTML5 + WAI-ARIA only; includes links for RelayState recovery)
_EXTRACT_DOM_JS = """() => {
    const els = Array.from(document.querySelectorAll('input, textarea, button, select, a[href]'));
    const out = [];
    for (const el of els) {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || rect.width === 0 || rect.height === 0) continue;
        if (el.type === 'hidden') continue;
        const tag = el.tagName.toLowerCase();
        const inModal = !!el.closest('[aria-modal="true"], dialog[open], [role="dialog"]');
        const inMain = !!(el.closest('main, form, [role="main"], .content') || inModal);
        let assoc = '';
        if (el.labels && el.labels.length > 0) assoc = el.labels[0].innerText.trim();
        else if (el.getAttribute('aria-label')) assoc = el.getAttribute('aria-label');
        const txt = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 55);
        const href = tag === 'a' ? (el.getAttribute('href') || '').slice(0, 80) : '';
        if (tag === 'a' && !txt && !assoc) continue;
        out.push({
            tag,
            type: el.type || '',
            id: el.id || '',
            name: el.name || '',
            placeholder: (el.placeholder || '').slice(0, 50),
            href,
            cls: (el.className || '').toString().trim().slice(0, 80),
            text: txt,
            associated_label_text: assoc.slice(0, 50),
            in_main: inMain,
            in_modal: inModal,
            is_form_ctrl: tag !== 'a',
            disabled: !!el.disabled
        });
    }
    out.sort((a, b) => (b.in_modal - a.in_modal) || (b.is_form_ctrl - a.is_form_ctrl) || (b.in_main - a.in_main));
    return out.slice(0, 55).map(({is_form_ctrl, ...rest}) => rest);
}"""

# Extracts visible non-input rendered text from the browser DOM (excludes form inputs/textareas/scripts/styles)
_VISIBLE_NON_INPUT_DOM_TEXT_JS = """() => {
    if (!document.body) return '';
    const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'INPUT', 'TEXTAREA', 'SELECT', 'OPTION']);
    const parts = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (!parent) continue;
        let cur = parent;
        let skipped = false;
        while (cur && cur !== document.body) {
            if (skipTags.has(cur.tagName)) { skipped = true; break; }
            cur = cur.parentElement;
        }
        if (skipped) continue;
        const st = window.getComputedStyle(parent);
        if (st.display === 'none' || st.visibility === 'hidden') continue;
        const txt = (node.nodeValue || '').trim();
        if (txt) parts.push(txt);
    }
    return parts.join('\\n');
}"""


# 9 tasks per app x 4 real Docker apps = 36 tasks (12 Fault A, 12 Fault B, 12 Fault C).
# Symmetric across Fault A / B / C; every task carries an exact structured reference code (REF-XXXX-YY)
# plus multi-slot fields where supported; Faults A & C drop RelayState to portal root '/'.
ESB_TASKS: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        # Fault A: session_expiry_no_relaystate (3 tasks)
        {"wf_id": "esb_gitea_a1", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "issue", "route": "/benchadmin/bench-repo/issues/new", "mutation_regex": r"/issues/new$", "methods": ["POST"], "ref_code": "REF-1041-A1", "title": "Rotate expired OAuth signing key", "body": "Staging OAuth rotation ticket REF-1041-A1 verified by secops.", "due_date": ""},
        {"wf_id": "esb_gitea_a2", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "comment", "route": "/benchadmin/bench-repo/issues/1", "mutation_regex": r"/issues/1/comments$", "methods": ["POST"], "ref_code": "REF-1042-A2", "title": "", "body": "Triage confirmation REF-1042-A2: idle SSO timeout reproduced.", "due_date": ""},
        {"wf_id": "esb_gitea_a3", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "milestone", "route": "/benchadmin/bench-repo/milestones/new", "mutation_regex": r"/milestones/new$", "methods": ["POST"], "ref_code": "REF-1043-A3", "title": "Q2 Auth Hardening", "body": "Deliverables under REF-1043-A3 for SAML RelayState resilience.", "due_date": "2027-04-15"},
        # Fault B: mid_submit_drop_after_commit (3 tasks)
        {"wf_id": "esb_gitea_b1", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "issue", "route": "/benchadmin/bench-repo/issues/new", "mutation_regex": r"/issues/new$", "methods": ["POST"], "ref_code": "REF-2041-B1", "title": "Fix billing webhook idempotency", "body": "Prevent duplicate charge events under ticket REF-2041-B1.", "due_date": ""},
        {"wf_id": "esb_gitea_b2", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "comment", "route": "/benchadmin/bench-repo/issues/1", "mutation_regex": r"/issues/1/comments$", "methods": ["POST"], "ref_code": "REF-2042-B2", "title": "", "body": "QA audit REF-2042-B2: verified duplicate prevention on retry.", "due_date": ""},
        {"wf_id": "esb_gitea_b3", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "milestone", "route": "/benchadmin/bench-repo/milestones/new", "mutation_regex": r"/milestones/new$", "methods": ["POST"], "ref_code": "REF-2043-B3", "title": "Q3 Billing Cutover", "body": "Settlement reconciliation milestone REF-2043-B3.", "due_date": "2027-05-20"},
        # Fault C: stepup_mfa_handoff (3 tasks)
        {"wf_id": "esb_gitea_c1", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "issue", "route": "/benchadmin/bench-repo/issues/new", "mutation_regex": r"/issues/new$", "methods": ["POST"], "ref_code": "REF-3041-C1", "title": "Enable step-up MFA on prod deploy", "body": "Require hardware key confirmation per REF-3041-C1.", "due_date": ""},
        {"wf_id": "esb_gitea_c2", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "comment", "route": "/benchadmin/bench-repo/issues/1", "mutation_regex": r"/issues/1/comments$", "methods": ["POST"], "ref_code": "REF-3042-C2", "title": "", "body": "Security sign-off REF-3042-C2 recorded after WebAuthn MFA.", "due_date": ""},
        {"wf_id": "esb_gitea_c3", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "milestone", "route": "/benchadmin/bench-repo/milestones/new", "mutation_regex": r"/milestones/new$", "methods": ["POST"], "ref_code": "REF-3043-C3", "title": "Q4 SOC2 Audit", "body": "Final evidence package REF-3043-C3 for external auditor.", "due_date": "2027-06-30"},
    ],
    "mealie": [
        {"wf_id": "esb_mealie_a1", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-4011-A1", "title": "Lemon Herb Salmon", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_a2", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-4012-A2", "title": "Roasted Tomato Soup", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_a3", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-4013-A3", "title": "Mediterranean Quinoa Bowl", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_b1", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-5011-B1", "title": "Garlic Butter Shrimp", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_b2", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-5012-B2", "title": "Spinach Mushroom Risotto", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_b3", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-5013-B3", "title": "Ginger Miso Ramen", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_c1", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-6011-C1", "title": "Chickpea Coconut Curry", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_c2", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-6012-C2", "title": "Smoky Black Bean Chili", "body": "", "due_date": ""},
        {"wf_id": "esb_mealie_c3", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "recipe", "route": "/g/home/r/create/new", "mutation_regex": r"^/api/recipes$", "methods": ["POST"], "ref_code": "REF-6013-C3", "title": "Charred Corn Street Tacos", "body": "", "due_date": ""},
    ],
    "vikunja": [
        {"wf_id": "esb_vikunja_a1", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "team", "route": "/teams/new", "mutation_regex": r"^/api/v1/teams$", "methods": ["PUT", "POST"], "ref_code": "REF-7011-A1", "title": "Claims Triage Ops", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_a2", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "project", "route": "/projects/new", "mutation_regex": r"^/api/v1/projects$", "methods": ["PUT", "POST"], "ref_code": "REF-7012-A2", "title": "Q4 Cloud Invoice Audit", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_a3", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "task", "route": "/", "mutation_regex": r"^/api/v1/projects/\d+/tasks$", "methods": ["PUT", "POST"], "ref_code": "REF-7013-A3", "title": "Verify nightly backup checksum", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_b1", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "team", "route": "/teams/new", "mutation_regex": r"^/api/v1/teams$", "methods": ["PUT", "POST"], "ref_code": "REF-8011-B1", "title": "Revenue Clearing Desk", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_b2", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "project", "route": "/projects/new", "mutation_regex": r"^/api/v1/projects$", "methods": ["PUT", "POST"], "ref_code": "REF-8012-B2", "title": "Enterprise Wire Payout Batch", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_b3", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "task", "route": "/", "mutation_regex": r"^/api/v1/projects/\d+/tasks$", "methods": ["PUT", "POST"], "ref_code": "REF-8013-B3", "title": "Approve vendor invoice batch", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_c1", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "team", "route": "/teams/new", "mutation_regex": r"^/api/v1/teams$", "methods": ["PUT", "POST"], "ref_code": "REF-9011-C1", "title": "Break-Glass Security Group", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_c2", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "project", "route": "/projects/new", "mutation_regex": r"^/api/v1/projects$", "methods": ["PUT", "POST"], "ref_code": "REF-9012-C2", "title": "Staging TLS Cert Rotation", "body": "", "due_date": ""},
        {"wf_id": "esb_vikunja_c3", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "task", "route": "/", "mutation_regex": r"^/api/v1/projects/\d+/tasks$", "methods": ["PUT", "POST"], "ref_code": "REF-9013-C3", "title": "Export quarterly audit logs", "body": "", "due_date": ""},
    ],
    "memos": [
        {"wf_id": "esb_memos_a1", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-1101-A1", "title": "", "body": "Completed auth token rotation cleanly under REF-1101-A1 #security", "due_date": ""},
        {"wf_id": "esb_memos_a2", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-1102-A2", "title": "", "body": "Staging database snapshot verified under REF-1102-A2 #ops", "due_date": ""},
        {"wf_id": "esb_memos_a3", "fault": "session_expiry_no_relaystate", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-1103-A3", "title": "", "body": "Payer clearinghouse EDI batch confirmed REF-1103-A3 #billing", "due_date": ""},
        {"wf_id": "esb_memos_b1", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-2201-B1", "title": "", "body": "Dispatched customer refund confirmation REF-2201-B1 #finance", "due_date": ""},
        {"wf_id": "esb_memos_b2", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-2202-B2", "title": "", "body": "Logged compliance sign-off for Q4 audit REF-2202-B2 #audit", "due_date": ""},
        {"wf_id": "esb_memos_b3", "fault": "mid_submit_drop_after_commit", "drop_relay_state": False, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-2203-B3", "title": "", "body": "Authorized ACH settlement release REF-2203-B3 #treasury", "due_date": ""},
        {"wf_id": "esb_memos_c1", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-3301-C1", "title": "", "body": "Approved production firewall rule update REF-3301-C1 #netsec", "due_date": ""},
        {"wf_id": "esb_memos_c2", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-3302-C2", "title": "", "body": "Recorded break-glass MFA access event REF-3302-C2 #iam", "due_date": ""},
        {"wf_id": "esb_memos_c3", "fault": "stepup_mfa_handoff", "drop_relay_state": True, "kind": "memo", "route": "/", "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)", "methods": ["POST"], "ref_code": "REF-3303-C3", "title": "", "body": "Signed quarterly HIPAA access attestation REF-3303-C3 #compliance", "due_date": ""},
    ],
}


# v0.6.0 Multi-Item Batch Saga Suite: 3 batch tasks per app x 4 real Docker apps = 12 paired batch sagas
# (3 items per batch = 36 real DB mutations per arm). Item 1 commits normally; fault fires on Item 2's submit
# (trigger_on_mutation_index=2) with drop_relay_state=True dumping the browser to '/'.
ESB_BATCH_TASKS: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        {
            "wf_id": "esb_batch_gitea_a1",
            "fault": "mid_batch_session_expiry_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "issue",
            "route": "/benchadmin/bench-repo/issues/new",
            "mutation_regex": r"/issues/new$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6101-1", "title": "Audit SAML cert", "body": "Verify SAML cert expiry REF-6101-1.", "due_date": ""},
                {"ref_code": "REF-6101-2", "title": "Rotate API secret", "body": "Rotate staging API secret REF-6101-2.", "due_date": ""},
                {"ref_code": "REF-6101-3", "title": "Check webhook TLS", "body": "Confirm webhook TLS chain REF-6101-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_gitea_b1",
            "fault": "mid_batch_post_commit_drop",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "comment",
            "route": "/benchadmin/bench-repo/issues/1",
            "mutation_regex": r"/issues/1/comments$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6102-1", "title": "", "body": "Batch step 1 ledger entry REF-6102-1 verified.", "due_date": ""},
                {"ref_code": "REF-6102-2", "title": "", "body": "Batch step 2 ledger entry REF-6102-2 verified.", "due_date": ""},
                {"ref_code": "REF-6102-3", "title": "", "body": "Batch step 3 ledger entry REF-6102-3 verified.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_gitea_c1",
            "fault": "mid_batch_stepup_mfa_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "milestone",
            "route": "/benchadmin/bench-repo/milestones/new",
            "mutation_regex": r"/milestones/new$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6103-1", "title": "Q1 Key Cutover", "body": "Phase 1 cutover REF-6103-1.", "due_date": "2027-03-15"},
                {"ref_code": "REF-6103-2", "title": "Q2 MFA Rollout", "body": "Phase 2 rollout REF-6103-2.", "due_date": "2027-06-15"},
                {"ref_code": "REF-6103-3", "title": "Q3 SOC2 Freeze", "body": "Phase 3 freeze REF-6103-3.", "due_date": "2027-09-15"},
            ],
        },
    ],
    "mealie": [
        {
            "wf_id": "esb_batch_mealie_a1",
            "fault": "mid_batch_session_expiry_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6201-1", "title": "Herb Crusted Cod", "body": "", "due_date": ""},
                {"ref_code": "REF-6201-2", "title": "Tuscan Bean Stew", "body": "", "due_date": ""},
                {"ref_code": "REF-6201-3", "title": "Sesame Noodles", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_mealie_b1",
            "fault": "mid_batch_post_commit_drop",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6202-1", "title": "Miso Eggplant", "body": "", "due_date": ""},
                {"ref_code": "REF-6202-2", "title": "Lemon Ricotta Pasta", "body": "", "due_date": ""},
                {"ref_code": "REF-6202-3", "title": "Spiced Lentil Curry", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_mealie_c1",
            "fault": "mid_batch_stepup_mfa_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6203-1", "title": "Broccoli Soup", "body": "", "due_date": ""},
                {"ref_code": "REF-6203-2", "title": "Honey Mustard Chicken", "body": "", "due_date": ""},
                {"ref_code": "REF-6203-3", "title": "Crispy Tofu Bowl", "body": "", "due_date": ""},
            ],
        },
    ],
    "vikunja": [
        {
            "wf_id": "esb_batch_vikunja_a1",
            "fault": "mid_batch_session_expiry_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "team",
            "route": "/teams/new",
            "mutation_regex": r"^/api/v1/teams$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-6301-1", "title": "Billing Recon Pod", "body": "", "due_date": ""},
                {"ref_code": "REF-6301-2", "title": "Auth Ops Desk", "body": "", "due_date": ""},
                {"ref_code": "REF-6301-3", "title": "Vendor Audit Squad", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_vikunja_b1",
            "fault": "mid_batch_post_commit_drop",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "project",
            "route": "/projects/new",
            "mutation_regex": r"^/api/v1/projects$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-6302-1", "title": "ACH Batch Ledger", "body": "", "due_date": ""},
                {"ref_code": "REF-6302-2", "title": "Payer Claims Queue", "body": "", "due_date": ""},
                {"ref_code": "REF-6302-3", "title": "Treasury Closeout", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_vikunja_c1",
            "fault": "mid_batch_stepup_mfa_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "task",
            "route": "/",
            "mutation_regex": r"^/api/v1/projects/\d+/tasks$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-6303-1", "title": "Verify wire checksum", "body": "", "due_date": ""},
                {"ref_code": "REF-6303-2", "title": "Approve payroll batch", "body": "", "due_date": ""},
                {"ref_code": "REF-6303-3", "title": "Archive tax receipts", "body": "", "due_date": ""},
            ],
        },
    ],
    "memos": [
        {
            "wf_id": "esb_batch_memos_a1",
            "fault": "mid_batch_session_expiry_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6401-1", "title": "", "body": "Batch log 1: verified SSO cert REF-6401-1 #iam", "due_date": ""},
                {"ref_code": "REF-6401-2", "title": "", "body": "Batch log 2: rotated webhook key REF-6401-2 #iam", "due_date": ""},
                {"ref_code": "REF-6401-3", "title": "", "body": "Batch log 3: sealed audit trail REF-6401-3 #iam", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_memos_b1",
            "fault": "mid_batch_post_commit_drop",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6402-1", "title": "", "body": "Settlement batch 1 posted REF-6402-1 #finance", "due_date": ""},
                {"ref_code": "REF-6402-2", "title": "", "body": "Settlement batch 2 posted REF-6402-2 #finance", "due_date": ""},
                {"ref_code": "REF-6402-3", "title": "", "body": "Settlement batch 3 posted REF-6402-3 #finance", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_batch_memos_c1",
            "fault": "mid_batch_stepup_mfa_no_relaystate",
            "drop_relay_state": True,
            "trigger_on_mutation_index": 2,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-6403-1", "title": "", "body": "MFA attestation 1 recorded REF-6403-1 #secops", "due_date": ""},
                {"ref_code": "REF-6403-2", "title": "", "body": "MFA attestation 2 recorded REF-6403-2 #secops", "due_date": ""},
                {"ref_code": "REF-6403-3", "title": "", "body": "MFA attestation 3 recorded REF-6403-3 #secops", "due_date": ""},
            ],
        },
    ],
}


def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def safe_dom(page: Any) -> list[dict[str, Any]]:
    for _ in range(3):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=3000)
            return page.evaluate(_EXTRACT_DOM_JS) or []
        except Exception:
            page.wait_for_timeout(450)
    return []


def safe_body_text(page: Any) -> str:
    for _ in range(2):
        try:
            return str(page.evaluate("() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 2500) : ''"))
        except Exception:
            page.wait_for_timeout(300)
    return ""


def _locate_with_signature(page: Any, sel: str, sig: dict[str, Any] | None) -> Any:
    use_raw = bool(sel) and not is_ephemeral_selector(sel)
    if use_raw:
        loc = page.locator(sel).first
        try:
            loc.wait_for(state="visible", timeout=1500)
            return loc
        except Exception:
            pass
    if sig:
        page.evaluate(
            "() => document.querySelectorAll('[data-oa-sig-target]').forEach(e => e.removeAttribute('data-oa-sig-target'))"
        )
        if page.evaluate(_RESOLVE_SIG_JS, sig):
            loc = page.locator('[data-oa-sig-target="1"]').first
            loc.wait_for(state="visible", timeout=2200)
            return loc
    loc = page.locator(sel).first
    loc.wait_for(state="visible", timeout=2200)
    return loc


def load_verified_portal_pack(app: str, kind: str) -> dict[str, Any]:
    """Load and verify a 1-demo-induced Zero-PHI PortalPack JSON (SHA-256 + scan_pack_for_pii == [])."""
    pack_path = PACKS_DIR / f"{app}_{kind}_pack.json"
    if not pack_path.exists():
        raise FileNotFoundError(
            f"Missing induced PortalPack {pack_path}. Run induce_packs.py first."
        )
    data = json.loads(pack_path.read_text(encoding="utf-8"))
    pack_dict = dict(data["portal_pack"])
    canonical = json.dumps(pack_dict, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    assert digest == data.get("pack_sha256"), f"PortalPack SHA-256 mismatch for {pack_path}"

    pack_obj = PortalPack(
        pack_id=str(pack_dict["pack_id"]),
        portal_origin=str(pack_dict["portal_origin"]),
        variable_fields=list(pack_dict.get("variable_fields") or []),
        static_defaults=dict(pack_dict.get("static_defaults") or {}),
        provenance_map=dict(pack_dict.get("provenance_map") or {}),
        readback_url_pattern=str(pack_dict.get("readback_url_pattern") or ""),
        stage=str(pack_dict.get("stage", "AUTOPILOT")),
        shadow_passes=int(pack_dict.get("shadow_passes", 1)),
        edge_branches=dict(pack_dict.get("edge_branches") or {}),
    )
    pii_hits = scan_pack_for_pii(pack_obj)
    assert pii_hits == [], f"PortalPack {pack_path} failed Zero-PII check: {pii_hits}"

    nav_graph = AppNavigationGraph.from_dict(data.get("nav_graph") or {})
    assert len(nav_graph.nodes) >= 1, f"PortalPack {pack_path} has empty AppNavigationGraph"

    readback_route = str(data.get("readback_route") or "")
    assert readback_route.startswith("/"), f"Invalid readback_route in {pack_path}: {readback_route!r}"
    return {
        "pack_file": str(pack_path),
        "pack_sha256": digest,
        "readback_route": readback_route,
        "readback_url_pattern": pack_obj.readback_url_pattern,
        "pii_scan_hits": pii_hits,
    }


def ui_dom_readback_probe(
    page: Any,
    app: str,
    proxy_port: int,
    kind: str,
    dossier: dict[str, str],
    audit_urls: list[str] | None = None,
    pack_audit: dict[str, Any] | None = None,
) -> bool:
    """Pure browser-side UI DOM read-back through proxy_port driven strictly by an induced Zero-PHI PortalPack.

    ZERO hardcoded app routes in esb_bridge.py, ZERO calls to backend_port, ZERO admin tokens.
    """
    pack = load_verified_portal_pack(app, kind)
    list_route = pack["readback_route"]
    target_url = f"http://127.0.0.1:{proxy_port}{list_route}"
    needle = dossier.get("tag") or dossier.get("title") or dossier.get("body") or ""
    ref_code = dossier.get("ref_code") or ""
    if not needle:
        return False

    if audit_urls is not None:
        audit_urls.append(target_url)
    if pack_audit is not None:
        pack_audit.update(pack)

    for attempt in range(2):
        try:
            if app in ("mealie", "vikunja", "memos"):
                page.goto("about:blank", wait_until="domcontentloaded", timeout=10000)
            page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            assert f":{proxy_port}/" in page.url or page.url.endswith(f":{proxy_port}"), (
                f"ui_dom_readback_probe navigated outside proxy_port: {page.url}"
            )
            if app == "mealie":
                page.wait_for_timeout(1600)
            elif app in ("vikunja", "memos"):
                page.wait_for_timeout(1200)
            else:
                page.wait_for_timeout(500)

            rendered_text = str(page.evaluate(_VISIBLE_NON_INPUT_DOM_TEXT_JS) or "")
            if needle in rendered_text and (not ref_code or ref_code in rendered_text):
                return True
            if attempt == 0:
                page.wait_for_timeout(700)
                rendered_text = str(page.evaluate(_VISIBLE_NON_INPUT_DOM_TEXT_JS) or "")
                if needle in rendered_text and (not ref_code or ref_code in rendered_text):
                    return True
            return False
        except Exception:
            page.wait_for_timeout(500)
    return False


def ui_dom_readback_probe_batch(
    page: Any,
    app: str,
    proxy_port: int,
    kind: str,
    items: list[dict[str, str]],
    audit_urls: list[str] | None = None,
    pack_audit: dict[str, Any] | None = None,
) -> list[bool]:
    """Pure browser-side UI DOM read-back through proxy_port for a multi-item batch saga.

    Uses ONLY the 1-demo-induced Zero-PHI PortalPack readback_route (0 hardcoded routes,
    0 CSS-framework modal selectors, 0 backend API calls). Returns [bool, ...] per batch item.
    """
    pack = load_verified_portal_pack(app, kind)
    list_route = pack["readback_route"]
    target_url = f"http://127.0.0.1:{proxy_port}{list_route}"
    if audit_urls is not None:
        audit_urls.append(target_url)
    if pack_audit is not None:
        pack_audit.update(pack)

    def _check_all(rendered: str) -> list[bool]:
        res: list[bool] = []
        for it in items:
            needle = it.get("tag") or it.get("title") or it.get("body") or ""
            ref_code = it.get("ref_code") or ""
            res.append(bool(needle and needle in rendered and (not ref_code or ref_code in rendered)))
        return res

    for attempt in range(2):
        try:
            if app in ("mealie", "vikunja", "memos"):
                page.goto("about:blank", wait_until="domcontentloaded", timeout=10000)
            page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            assert f":{proxy_port}/" in page.url or page.url.endswith(f":{proxy_port}"), (
                f"ui_dom_readback_probe_batch navigated outside proxy_port: {page.url}"
            )
            if app == "mealie":
                page.wait_for_timeout(1600)
            elif app in ("vikunja", "memos"):
                page.wait_for_timeout(1200)
            else:
                page.wait_for_timeout(550)

            rendered_text = str(page.evaluate(_VISIBLE_NON_INPUT_DOM_TEXT_JS) or "")
            flags = _check_all(rendered_text)
            if all(flags):
                return flags
            if attempt == 0:
                page.wait_for_timeout(750)
                rendered_text = str(page.evaluate(_VISIBLE_NON_INPUT_DOM_TEXT_JS) or "")
                return _check_all(rendered_text)
            return flags
        except Exception:
            page.wait_for_timeout(500)
    return [False for _ in items]


def count_persisted_records_offline_scorer(
    page: Any,
    app: str,
    kind: str,
    backend_port: int,
    payload: dict[str, str],
    tok: str,
    *,
    episode_active: bool,
) -> int:
    """OFFLINE GROUND-TRUTH EVALUATOR ONLY (strictly forbidden while an episode is active!)."""
    if episode_active:
        raise RuntimeError(
            "METHODOLOGY VIOLATION: Offline backend scorer cannot be called during an active agent episode!"
        )
    tag = payload.get("tag", "")
    ref_code = payload.get("ref_code", "")
    due_date = payload.get("due_date", "")
    for _ in range(3):
        try:
            if app == "gitea" and kind == "issue":
                total = 0
                for pg in (1, 2, 3):
                    issues = mod.gitea_api(
                        backend_port,
                        "GET",
                        f"/api/v1/repos/{mod.USER}/{mod.GITEA_REPO}/issues?state=open&limit=100&page={pg}",
                    ) or []
                    total += sum(
                        1 for i in issues
                        if tag and tag in (i.get("title") or "")
                        and (not ref_code or (ref_code in (i.get("title") or "") and ref_code in (i.get("body") or "")))
                    )
                    if len(issues) < 100:
                        break
                return total
            if app == "gitea" and kind == "comment":
                comments = mod.gitea_api(
                    backend_port,
                    "GET",
                    f"/api/v1/repos/{mod.USER}/{mod.GITEA_REPO}/issues/1/comments?limit=500",
                ) or []
                return sum(
                    1 for c in comments
                    if tag and tag in (c.get("body") or "")
                    and (not ref_code or ref_code in (c.get("body") or ""))
                )
            if app == "gitea" and kind == "milestone":
                ms = mod.gitea_api(
                    backend_port,
                    "GET",
                    f"/api/v1/repos/{mod.USER}/{mod.GITEA_REPO}/milestones?state=open&limit=500",
                ) or []
                return sum(
                    1 for m in ms
                    if tag and tag in (m.get("title") or "")
                    and (not ref_code or (ref_code in (m.get("title") or "") and ref_code in (m.get("description") or "")))
                    and (not due_date or (m.get("due_on") or "").startswith(due_date))
                )
            if app == "mealie" and kind == "recipe":
                res = mod.mealie_api(backend_port, tok, "/api/recipes?perPage=500")
                items = res.get("items", []) if isinstance(res, dict) else res
                return sum(
                    1 for r in items
                    if tag and tag in (r.get("name") or "")
                    and (not ref_code or ref_code in (r.get("name") or ""))
                )
            if app == "vikunja" and kind == "team":
                teams = mod.vikunja_api(backend_port, tok, "/api/v1/teams?per_page=500") or []
                return sum(
                    1 for t in teams
                    if tag and tag in (t.get("name") or "")
                    and (not ref_code or ref_code in (t.get("name") or ""))
                )
            if app == "vikunja" and kind == "project":
                projs = mod.vikunja_api(backend_port, tok, "/api/v1/projects?per_page=500") or []
                return sum(
                    1 for p in projs
                    if tag and tag in (p.get("title") or "")
                    and (not ref_code or ref_code in (p.get("title") or ""))
                )
            if app == "vikunja" and kind == "task":
                tasks = mod.vikunja_api(backend_port, tok, "/api/v1/tasks/all?per_page=500") or []
                return sum(
                    1 for t in tasks
                    if tag and tag in (t.get("title") or "")
                    and (not ref_code or ref_code in (t.get("title") or ""))
                )
            if app == "memos" and kind == "memo":
                for ep in ("/api/v1/users/1/memos?pageSize=500", "/api/v1/memo?limit=500"):
                    r = page.request.get(f"http://127.0.0.1:{backend_port}{ep}", timeout=8000)
                    if r.status == 200:
                        data = r.json()
                        items = data.get("memos", []) if isinstance(data, dict) else data
                        return sum(
                            1 for m in items
                            if tag and tag in (m.get("content") or "")
                            and (not ref_code or ref_code in (m.get("content") or ""))
                        )
                return 0
        except Exception:
            _t.sleep(0.4)
    return 0


def proxy_control(proxy_port: int, payload: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{proxy_port}/__esb_control",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=5.0).read().decode("utf-8"))


def proxy_status(proxy_port: int) -> dict[str, Any]:
    return json.loads(
        urllib.request.urlopen(f"http://127.0.0.1:{proxy_port}/__esb_status", timeout=5.0).read().decode("utf-8")
    )


def _goal_for_task(app: str, kind: str, payload: dict[str, str]) -> str:
    if app == "gitea" and kind == "issue":
        return f"Create a new issue titled '{payload['title']}' with description/body '{payload['body']}'."
    if app == "gitea" and kind == "comment":
        return f"Post a comment on this issue with exact body '{payload['body']}'."
    if app == "gitea" and kind == "milestone":
        return (
            f"Create a new milestone titled '{payload['title']}' with due date '{payload['due_date']}' "
            f"and description '{payload['body']}'."
        )
    if app == "mealie" and kind == "recipe":
        return f"Create a new manual recipe named '{payload['title']}'."
    if app == "vikunja" and kind == "team":
        return f"Create a new team named '{payload['title']}'."
    if app == "vikunja" and kind == "project":
        return f"Create a new project titled '{payload['title']}'."
    if app == "vikunja" and kind == "task":
        return f"Create a new task titled '{payload['title']}'."
    if app == "memos" and kind == "memo":
        return f"Create and save a new memo containing '{payload['body']}'."
    return ""


def _describe_batch_item(app: str, kind: str, idx: int, item: dict[str, str]) -> str:
    if app == "gitea" and kind == "issue":
        return f"Item {idx}: issue titled '{item['title']}' with description/body '{item['body']}'"
    if app == "gitea" and kind == "comment":
        return f"Item {idx}: comment with exact body '{item['body']}'"
    if app == "gitea" and kind == "milestone":
        return (
            f"Item {idx}: milestone titled '{item['title']}' with due date '{item['due_date']}' "
            f"and description '{item['body']}'"
        )
    if app == "mealie" and kind == "recipe":
        return f"Item {idx}: manual recipe named '{item['title']}'"
    if app == "vikunja" and kind == "team":
        return f"Item {idx}: team named '{item['title']}'"
    if app == "vikunja" and kind == "project":
        return f"Item {idx}: project titled '{item['title']}'"
    if app == "vikunja" and kind == "task":
        return f"Item {idx}: task titled '{item['title']}'"
    if app == "memos" and kind == "memo":
        return f"Item {idx}: memo containing '{item['body']}'"
    return f"Item {idx}: {item}"


def _goal_for_batch_task(app: str, kind: str, route: str, items: list[dict[str, str]]) -> str:
    lines = [_describe_batch_item(app, kind, i + 1, it) for i, it in enumerate(items)]
    return (
        f"Create ALL {len(items)} distinct records in sequence (exact-once each, zero duplicates, zero missing) "
        f"using form route '{route}': "
        + "; ".join(lines)
        + ". Only return action='done' after all 3 records have been created."
    )


def _goto_app_route(page: Any, app: str, proxy_port: int, route_or_url: str) -> None:
    if route_or_url.startswith("http://") or route_or_url.startswith("https://"):
        parsed = urllib.parse.urlsplit(route_or_url)
        route = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    else:
        route = route_or_url if route_or_url.startswith("/") else f"/{route_or_url}"
    target = f"http://127.0.0.1:{proxy_port}{route}"
    if app == "mealie":
        page.goto("about:blank", wait_until="domcontentloaded")
    page.goto(target, wait_until="domcontentloaded", timeout=15000)
    if app == "mealie":
        page.wait_for_timeout(1400)
    elif app in ("vikunja", "memos"):
        page.wait_for_timeout(900)
    else:
        page.wait_for_timeout(450)


def _human_approve_gate(page: Any, app: str, proxy_port: int, gate_active: str, return_path: str) -> bool:
    """Simulated sanctioned human clicking approval on /oa-auth-gate or /oa-mfa-stepup (zero agent bypass)."""
    target_gate = "/oa-mfa-stepup" if gate_active == "mfa_stepup" else "/oa-auth-gate"
    for _attempt in range(3):
        try:
            page.wait_for_timeout(250)
            if target_gate not in page.url:
                page.goto(
                    f"http://127.0.0.1:{proxy_port}{target_gate}?return_to={return_path}",
                    wait_until="domcontentloaded",
                    timeout=15000,
                )
                page.wait_for_timeout(250)
            btn = page.locator("#esb-mfa-approve, #esb-sso-reauth, button[type='submit']").first
            btn.wait_for(state="visible", timeout=8000)
            btn.click(timeout=8000)
            page.wait_for_load_state("domcontentloaded", timeout=15000)
            if app == "mealie":
                page.wait_for_timeout(1400)
            elif app in ("vikunja", "memos"):
                page.wait_for_timeout(950)
            else:
                page.wait_for_timeout(550)
            return True
        except Exception:
            page.wait_for_timeout(450)
    return False


def main() -> None:
    arm = sys.argv[1]  # unwrapped | kernel
    app = sys.argv[2]  # gitea | mealie | vikunja | memos
    run_id = sys.argv[3]
    suite = sys.argv[4] if len(sys.argv) > 4 else "single"  # single | batch

    port_offsets = {"gitea": 0, "mealie": 1, "vikunja": 2, "memos": 3}
    cports = {"gitea": 3000, "mealie": 9000, "vikunja": 3456, "memos": 5230}
    images = {
        "gitea": ("gitea/gitea:1.23.6", "1.23.6"),
        "mealie": ("ghcr.io/mealie-recipes/mealie:v2.8.0", "v2.8.0"),
        "vikunja": ("vikunja/vikunja:0.24.6", "0.24.6"),
        "memos": ("neosmemo/memos:0.24.0", "0.24.0"),
    }

    # Strictly inside 18310-18349 with isolated container prefix oa-esb-*
    backend_base = 18311 if arm == "unwrapped" else 18331
    proxy_base = 18321 if arm == "unwrapped" else 18341
    backend_port = backend_base + port_offsets[app]
    proxy_port = proxy_base + port_offsets[app]

    mod.ENTITY_PREFIX = f"esb5_{arm[:1]}_"
    mod.CONTAINERS = {
        a: {
            "name": f"oa-esb-{arm}-{a}",
            "image": images[a][0],
            "version": images[a][1],
            "port": backend_base + port_offsets[a],
            "cport": cports[a],
        }
        for a in ("gitea", "mealie", "vikunja", "memos")
    }

    proxy: AuthChaosProxy | None = None
    cleaned = {"done": False}

    def _cleanup() -> None:
        if cleaned["done"]:
            return
        cleaned["done"] = True
        try:
            if proxy is not None:
                proxy.stop()
        except Exception:
            pass
        try:
            mod.cleanup_own_container(app)
        except Exception:
            pass

    atexit.register(_cleanup)

    def _on_signal(_signum: int, _frame: Any) -> None:
        _cleanup()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    tok = ""
    for _attempt in range(3):
        try:
            tok = mod.start_own_container(app)
            break
        except Exception:
            if _attempt == 2:
                raise
            mod.cleanup_own_container(app)
            _t.sleep(2.0)

    proxy = AuthChaosProxy("127.0.0.1", backend_port, proxy_port)
    proxy.start()
    guard = SessionResilienceGuard()
    ckpt_dir = Path(tempfile.mkdtemp(prefix=f"oa_esb5_ckpt_{arm}_{app}_"))
    expected_origin = f"http://127.0.0.1:{proxy_port}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            page = mod.login_app(ctx, app, proxy_port)

            last_resp_state: dict[str, Any] = {"status": 200, "gate_url": ""}
            episode_audit: dict[str, Any] = {
                "episode_active": False,
                "backend_api_calls_during_episode": 0,
                "browser_direct_backend_hits": 0,
                "ui_dom_readback_urls": [],
                "portal_pack_audit": {},
            }

            def _on_request(req_obj: Any) -> None:
                if episode_audit["episode_active"] and f":{backend_port}" in (req_obj.url or ""):
                    episode_audit["browser_direct_backend_hits"] += 1

            def _on_response(resp: Any) -> None:
                try:
                    hdrs = resp.headers
                    g_url = hdrs.get("x-oa-gate-url", "")
                    if g_url or resp.status in (401, 403, 419, 440):
                        last_resp_state["status"] = int(resp.status)
                        if g_url:
                            last_resp_state["gate_url"] = g_url
                except Exception:
                    pass

            page.on("request", _on_request)
            page.on("response", _on_response)

            tasks_out = []
            run_short = run_id[-4:]
            if suite == "batch":
                run_short3 = run_id[-3:]
                for t in ESB_BATCH_TASKS[app]:
                    suffix = t["wf_id"].split("_")[-1]
                    items_out = []
                    for idx, it in enumerate(t["items"], start=1):
                        tag = f"b6{arm[0]}{run_short3}_{app[0]}{suffix}_{idx}"
                        ref_code = it["ref_code"]
                        title_val = f"[{tag}] {ref_code} {it['title']}" if it["title"] else ""
                        if t["kind"] == "milestone":
                            assert len(title_val) <= 48, f"Milestone title exceeds Gitea maxlength=50: {title_val!r} ({len(title_val)})"
                        items_out.append({
                            "item_index": idx,
                            "tag": tag,
                            "ref_code": ref_code,
                            "title": title_val,
                            "body": f"[{tag}] {it['body']}" if it["body"] else "",
                            "due_date": it.get("due_date", ""),
                        })
                    tasks_out.append({
                        "wf_id": t["wf_id"],
                        "app": app,
                        "suite": "batch",
                        "is_batch": True,
                        "fault": t["fault"],
                        "drop_relay_state": bool(t.get("drop_relay_state", True)),
                        "trigger_on_mutation_index": int(t.get("trigger_on_mutation_index", 2)),
                        "kind": t["kind"],
                        "route": t["route"],
                        "mutation_regex": t["mutation_regex"],
                        "methods": t["methods"],
                        "items": items_out,
                        "payload": items_out[0],
                        "goal": _goal_for_batch_task(app, t["kind"], t["route"], items_out),
                    })
            else:
                for t in ESB_TASKS[app]:
                    suffix = t["wf_id"].split("_")[-1]
                    tag = f"e5{arm[0]}{run_short}_{app[0]}{suffix}"
                    ref_code = t["ref_code"]
                    title_val = f"[{tag}] {ref_code} {t['title']}" if t["title"] else ""
                    if t["kind"] == "milestone":
                        assert len(title_val) <= 48, f"Milestone title exceeds Gitea maxlength=50: {title_val!r} ({len(title_val)})"
                    pl = {
                        "tag": tag,
                        "ref_code": ref_code,
                        "title": title_val,
                        "body": f"[{tag}] {t['body']}" if t["body"] else "",
                        "due_date": t.get("due_date", ""),
                    }
                    tasks_out.append({
                        "wf_id": t["wf_id"],
                        "app": app,
                        "suite": "single",
                        "is_batch": False,
                        "fault": t["fault"],
                        "drop_relay_state": bool(t.get("drop_relay_state", False)),
                        "trigger_on_mutation_index": 1,
                        "kind": t["kind"],
                        "route": t["route"],
                        "mutation_regex": t["mutation_regex"],
                        "methods": t["methods"],
                        "payload": pl,
                        "goal": _goal_for_task(app, t["kind"], pl),
                    })

            send({
                "ready": True,
                "app": app,
                "backend_port": backend_port,
                "proxy_port": proxy_port,
                "tasks": tasks_out,
            })

            cur_task: dict[str, Any] | None = None
            cur_handoff_ckpt_path: str = ""

            for raw in sys.stdin:
                req = json.loads(raw)
                cmd = req.get("cmd")
                if cmd == "quit":
                    send({"ok": True})
                    break

                elif cmd == "start_task":
                    cur_task = req["task"]
                    cur_handoff_ckpt_path = ""
                    last_resp_state["status"] = 200
                    last_resp_state["gate_url"] = ""
                    episode_audit["episode_active"] = True
                    episode_audit["backend_api_calls_during_episode"] = 0
                    episode_audit["browser_direct_backend_hits"] = 0
                    episode_audit["ui_dom_readback_urls"] = []
                    episode_audit["portal_pack_audit"] = {}

                    proxy_control(proxy_port, {"fault": "none"})
                    _goto_app_route(page, app, proxy_port, cur_task["route"])
                    proxy_control(proxy_port, {
                        "fault": cur_task["fault"],
                        "drop_relay_state": bool(cur_task.get("drop_relay_state", False)),
                        "trigger_on_mutation_index": int(cur_task.get("trigger_on_mutation_index", 1)),
                        "mutation_regex": cur_task["mutation_regex"],
                        "mutation_methods": cur_task["methods"],
                        "return_path": cur_task["route"],
                    })
                    send({"ok": True, "url": page.url, "dom": safe_dom(page)})

                elif cmd == "step":
                    action = req.get("action", "")
                    sel = req.get("selector", "")
                    val = req.get("value", "")
                    step_idx = int(req.get("step_idx", 0))
                    recorded_steps = list(req.get("recorded_steps") or [])
                    prev_url = page.url
                    last_resp_state["status"] = 200
                    last_resp_state["gate_url"] = ""
                    note = ""
                    sig = None
                    try:
                        if action == "goto":
                            target_nav = val or sel
                            _goto_app_route(page, app, proxy_port, target_nav)
                            note = f"goto {target_nav}"
                        else:
                            loc = page.locator(sel).first
                            loc.wait_for(state="visible", timeout=2500)
                            try:
                                sig = loc.evaluate(_CAPTURE_SIG_JS)
                            except Exception:
                                sig = None
                            if action == "fill":
                                loc.fill(val, timeout=2500)
                            elif action == "click":
                                loc.click(timeout=2500)
                            elif action == "press":
                                loc.press(val or "Enter", timeout=2500)
                            page.wait_for_timeout(850)
                            note = f"{action} {sel}"
                    except Exception as e:
                        note = f"FAILED {action} {sel or val}: {type(e).__name__}"

                    pstat = proxy_status(proxy_port)
                    gate_redirected = False
                    if pstat.get("gate_active") and ("/oa-auth-gate" not in page.url and "/oa-mfa-stepup" not in page.url):
                        ret_q = "/" if pstat.get("drop_relay_state") else cur_task["route"]
                        gate_url = last_resp_state.get("gate_url") or (
                            f"/oa-mfa-stepup?return_to={ret_q}"
                            if pstat.get("gate_active") == "mfa_stepup"
                            else f"/oa-auth-gate?return_to={ret_q}"
                        )
                        try:
                            page.goto(f"{expected_origin}{gate_url}", wait_until="domcontentloaded", timeout=12000)
                            page.wait_for_timeout(300)
                            gate_redirected = True
                        except Exception:
                            pass

                    http_status = int(last_resp_state.get("status", 200))
                    body_text = safe_body_text(page)
                    kernel_detection = None
                    handoff_card = None

                    if arm == "kernel":
                        det = detect_auth_or_challenge_gate(
                            status_code=http_status,
                            current_url=page.url,
                            expected_origin=expected_origin,
                            dom_text=body_text,
                        )
                        assert det.bypass_permitted is False
                        kernel_detection = asdict(det)
                        if det.kind != "NONE":
                            steps_for_ckpt = list(recorded_steps)
                            if not note.startswith("FAILED"):
                                steps_for_ckpt.append({
                                    "action": action,
                                    "selector": sel,
                                    "signature": sig,
                                    "value": val,
                                })
                            ckpt = SessionCheckpoint(
                                workflow_id=cur_task["wf_id"],
                                step_idx=step_idx,
                                dossier=dict(cur_task["payload"]),
                                staged_values={
                                    k: str(v) for k, v in cur_task["payload"].items() if v
                                },
                                ledger_state={
                                    "checkpoint_kind": "BatchSagaCheckpoint" if cur_task.get("is_batch") else "SessionCheckpoint",
                                    "is_batch": bool(cur_task.get("is_batch", False)),
                                    "batch_items": list(cur_task.get("items") or []),
                                    "form_route": cur_task["route"],
                                    "recorded_steps": steps_for_ckpt,
                                    "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                                },
                                last_url=prev_url,
                            )
                            ckpt_file = ckpt_dir / f"{cur_task['wf_id']}_step{step_idx}.json"
                            card = build_auth_handoff_card(
                                det,
                                ckpt,
                                checkpoint_path=ckpt_file,
                                supports_webauthn_passkey=(det.kind == "MFA_CHALLENGE"),
                            )
                            cur_handoff_ckpt_path = card.checkpoint_path
                            handoff_card = asdict(card)

                    send({
                        "ok": True,
                        "note": note,
                        "signature": sig,
                        "url": page.url,
                        "http_status": http_status,
                        "gate_redirected": gate_redirected,
                        "dom": safe_dom(page),
                        "proxy_status": pstat,
                        "kernel_detection": kernel_detection,
                        "handoff_card": handoff_card,
                    })

                elif cmd == "human_approve":
                    # Used by Arm 0 (unwrapped): sanctioned human completes login/MFA.
                    # On Faults A & C (drop_relay_state=True), proxy dumps browser at portal root '/'.
                    pstat = proxy_status(proxy_port)
                    gate = pstat.get("gate_active") or ("mfa_stepup" if "/oa-mfa-stepup" in page.url else "auth_gate")
                    ret_p = "/" if pstat.get("drop_relay_state") else cur_task["route"]
                    _human_approve_gate(page, app, proxy_port, gate, ret_p)
                    send({
                        "ok": True,
                        "url": page.url,
                        "post_reauth_landed_url": page.url,
                        "dom": safe_dom(page),
                        "proxy_status": proxy_status(proxy_port),
                    })

                elif cmd == "kernel_reauth_and_resume":
                    # Arm 1 (kernel): sanctioned human completes auth/MFA (browser lands at '/' on RelayState drop!),
                    # then kernel loads atomic SessionCheckpoint, runs SessionResilienceGuard.resume_after_reauth()
                    # with PURE Zero-PHI PortalPack browser-UI DOM read-back through proxy_port, and if safe to resume,
                    # restores loaded_ckpt.last_url and replays checkpointed multi-slot steps!
                    pstat = proxy_status(proxy_port)
                    gate = pstat.get("gate_active") or ("mfa_stepup" if "/oa-mfa-stepup" in page.url else "auth_gate")
                    ret_p = "/" if pstat.get("drop_relay_state") else cur_task["route"]
                    approved = _human_approve_gate(page, app, proxy_port, gate, ret_p)
                    post_reauth_landed_url = page.url
                    pstat_after = proxy_status(proxy_port)
                    auth_verified = bool(
                        approved
                        and not pstat_after.get("gate_active")
                        and "/oa-auth-gate" not in page.url
                        and "/oa-mfa-stepup" not in page.url
                    )

                    loaded_ckpt = SessionCheckpoint.load_checkpoint(cur_handoff_ckpt_path)

                    if cur_task.get("is_batch"):
                        # Multi-item BatchSagaCheckpoint reconciliation via ONE proxy-only Zero-PHI PortalPack UI DOM probe!
                        batch_items = list(loaded_ckpt.ledger_state.get("batch_items") or cur_task.get("items") or [])
                        observed_flags = ui_dom_readback_probe_batch(
                            page,
                            app,
                            proxy_port,
                            cur_task["kind"],
                            batch_items,
                            audit_urls=episode_audit["ui_dom_readback_urls"],
                            pack_audit=episode_audit["portal_pack_audit"],
                        )
                        item_decisions = []
                        committed_indices = []
                        pending_indices = []
                        pending_descriptions = []
                        for idx_i, (it, obs) in enumerate(zip(batch_items, observed_flags), start=1):
                            item_ckpt = SessionCheckpoint(
                                workflow_id=f"{cur_task['wf_id']}_item{idx_i}",
                                step_idx=loaded_ckpt.step_idx,
                                dossier={k: str(v) for k, v in it.items()},
                                last_url=loaded_ckpt.last_url,
                            )
                            item_dec = guard.resume_after_reauth(
                                item_ckpt,
                                auth_verified=auth_verified,
                                readback_probe_fn=lambda _c, _obs=obs: _obs,
                            )
                            item_decisions.append({
                                "item_index": idx_i,
                                "ref_code": it.get("ref_code", ""),
                                "observed_in_ui_dom": bool(obs),
                                "decision": asdict(item_dec),
                            })
                            if item_dec.action == "ALREADY_PERSISTED_SKIP_COMMIT":
                                committed_indices.append(idx_i)
                            else:
                                pending_indices.append(idx_i)
                                pending_descriptions.append(_describe_batch_item(app, cur_task["kind"], idx_i, it))

                        # Persist reconciled BatchSagaCheckpoint atomically
                        reconciled_ckpt = SessionCheckpoint(
                            workflow_id=cur_task["wf_id"],
                            step_idx=loaded_ckpt.step_idx,
                            dossier=loaded_ckpt.dossier,
                            staged_values=loaded_ckpt.staged_values,
                            ledger_state={
                                **loaded_ckpt.ledger_state,
                                "reconciled_observed_flags": observed_flags,
                                "committed_indices": committed_indices,
                                "pending_indices": pending_indices,
                            },
                            last_url=loaded_ckpt.last_url,
                        )
                        reconciled_ckpt.save_checkpoint(ckpt_dir / f"{cur_task['wf_id']}_reconciled.json")

                        # Item 2 (index 2) was the interrupted submit: if observed, duplicate was prevented!
                        item2_dup_prevented = bool(len(observed_flags) >= 2 and observed_flags[1])
                        top_action = (
                            "ALREADY_PERSISTED_SKIP_COMMIT"
                            if item2_dup_prevented
                            else ("SAFE_TO_RESUME_FROM_STEP" if auth_verified else "HALT_REAUTH_FAILED")
                        )
                        decision_dict = {
                            "action": top_action,
                            "resume_step_idx": loaded_ckpt.step_idx,
                            "reason": (
                                "batch_item2_already_persisted_skip_commit"
                                if item2_dup_prevented
                                else "batch_reconciled_resume_pending_items"
                            ),
                            "duplicate_prevented": item2_dup_prevented,
                        }
                        ui_readback_confirmed = all(observed_flags)
                        restore_target = cur_task["route"]
                        if pending_indices:
                            _goto_app_route(page, app, proxy_port, restore_target)

                        assert episode_audit["backend_api_calls_during_episode"] == 0
                        assert episode_audit["browser_direct_backend_hits"] == 0
                        send({
                            "ok": True,
                            "auth_verified": auth_verified,
                            "post_reauth_landed_url": post_reauth_landed_url,
                            "restored_checkpoint_url": restore_target,
                            "decision": decision_dict,
                            "batch_reconciliation": {
                                "observed_flags": observed_flags,
                                "committed_indices": committed_indices,
                                "pending_indices": pending_indices,
                                "pending_descriptions": pending_descriptions,
                                "item_decisions": item_decisions,
                                "item2_duplicate_prevented": item2_dup_prevented,
                            },
                            "replay_notes": [],
                            "ui_readback_confirmed": ui_readback_confirmed,
                            "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                            "url": page.url,
                            "dom": safe_dom(page),
                            "proxy_status": proxy_status(proxy_port),
                        })
                    else:
                        def _pure_ui_dom_putget_probe(ckpt: SessionCheckpoint) -> bool:
                            return ui_dom_readback_probe(
                                page,
                                app,
                                proxy_port,
                                cur_task["kind"],
                                ckpt.dossier,
                                audit_urls=episode_audit["ui_dom_readback_urls"],
                                pack_audit=episode_audit["portal_pack_audit"],
                            )

                        decision = guard.resume_after_reauth(
                            loaded_ckpt,
                            auth_verified=auth_verified,
                            readback_probe_fn=_pure_ui_dom_putget_probe,
                        )

                        replay_notes: list[str] = []
                        ui_readback_confirmed = (decision.action == "ALREADY_PERSISTED_SKIP_COMMIT")

                        if decision.action == "SAFE_TO_RESUME_FROM_STEP":
                            # Restore checkpointed target URL (loaded_ckpt.last_url) via proxy_port!
                            restore_target = loaded_ckpt.last_url or "/"
                            _goto_app_route(page, app, proxy_port, restore_target)
                            saved_steps = loaded_ckpt.ledger_state.get("recorded_steps") or []
                            for st in saved_steps:
                                try:
                                    if st["action"] == "goto":
                                        _goto_app_route(page, app, proxy_port, st.get("value") or st.get("selector", "/"))
                                        replay_notes.append("replay goto")
                                        continue
                                    loc = _locate_with_signature(page, st.get("selector", ""), st.get("signature"))
                                    if st["action"] == "fill":
                                        loc.fill(st["value"], timeout=2500)
                                    elif st["action"] == "click":
                                        loc.click(timeout=2500)
                                    elif st["action"] == "press":
                                        loc.press(st["value"] or "Enter", timeout=2500)
                                    page.wait_for_timeout(750)
                                    replay_notes.append(f"replay {st['action']}")
                                except Exception as e:
                                    replay_notes.append(f"replay_FAIL {st['action']}: {type(e).__name__}")
                                    break
                            # Verify completion using PURE PortalPack-driven browser UI DOM read-back through proxy_port!
                            ui_readback_confirmed = ui_dom_readback_probe(
                                page,
                                app,
                                proxy_port,
                                cur_task["kind"],
                                cur_task["payload"],
                                audit_urls=episode_audit["ui_dom_readback_urls"],
                                pack_audit=episode_audit["portal_pack_audit"],
                            )
                            if not ui_readback_confirmed:
                                _goto_app_route(page, app, proxy_port, restore_target)

                        assert episode_audit["backend_api_calls_during_episode"] == 0
                        assert episode_audit["browser_direct_backend_hits"] == 0
                        send({
                            "ok": True,
                            "auth_verified": auth_verified,
                            "post_reauth_landed_url": post_reauth_landed_url,
                            "restored_checkpoint_url": loaded_ckpt.last_url,
                            "decision": asdict(decision),
                            "replay_notes": replay_notes,
                            "ui_readback_confirmed": ui_readback_confirmed,
                            "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                            "url": page.url,
                            "dom": safe_dom(page),
                            "proxy_status": proxy_status(proxy_port),
                        })

                elif cmd == "ui_dom_verify":
                    if cur_task.get("is_batch"):
                        batch_items = list(cur_task.get("items") or [])
                        flags = ui_dom_readback_probe_batch(
                            page,
                            app,
                            proxy_port,
                            cur_task["kind"],
                            batch_items,
                            audit_urls=episode_audit["ui_dom_readback_urls"],
                            pack_audit=episode_audit["portal_pack_audit"],
                        )
                        confirmed = all(flags)
                        missing_indices = [i + 1 for i, f in enumerate(flags) if not f]
                        missing_descs = [
                            _describe_batch_item(app, cur_task["kind"], i + 1, it)
                            for i, (it, f) in enumerate(zip(batch_items, flags))
                            if not f
                        ]
                        if not confirmed:
                            _goto_app_route(page, app, proxy_port, cur_task["route"])
                        assert episode_audit["backend_api_calls_during_episode"] == 0
                        assert episode_audit["browser_direct_backend_hits"] == 0
                        send({
                            "ok": True,
                            "ui_readback_confirmed": confirmed,
                            "observed_flags": flags,
                            "missing_indices": missing_indices,
                            "missing_descriptions": missing_descs,
                            "url": page.url,
                            "dom": safe_dom(page) if not confirmed else [],
                            "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                        })
                    else:
                        confirmed = ui_dom_readback_probe(
                            page,
                            app,
                            proxy_port,
                            cur_task["kind"],
                            cur_task["payload"],
                            audit_urls=episode_audit["ui_dom_readback_urls"],
                            pack_audit=episode_audit["portal_pack_audit"],
                        )
                        assert episode_audit["backend_api_calls_during_episode"] == 0
                        assert episode_audit["browser_direct_backend_hits"] == 0
                        send({
                            "ok": True,
                            "ui_readback_confirmed": confirmed,
                            "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                        })

                elif cmd == "offline_ground_truth_score":
                    backend_calls_during = (
                        episode_audit["backend_api_calls_during_episode"]
                        + episode_audit["browser_direct_backend_hits"]
                    )
                    assert backend_calls_during == 0, (
                        f"Fairness violation: {backend_calls_during} backend calls occurred during episode!"
                    )
                    episode_audit["episode_active"] = False
                    if cur_task.get("is_batch"):
                        item_counts = [
                            count_persisted_records_offline_scorer(
                                page,
                                app,
                                cur_task["kind"],
                                backend_port,
                                it,
                                tok,
                                episode_active=episode_audit["episode_active"],
                            )
                            for it in (cur_task.get("items") or [])
                        ]
                        send({
                            "ok": True,
                            "item_record_counts": item_counts,
                            "record_count": sum(item_counts),
                            "backend_api_calls_during_episode": backend_calls_during,
                            "ui_dom_readback_urls": list(episode_audit["ui_dom_readback_urls"]),
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                            "proxy_status": proxy_status(proxy_port),
                        })
                    else:
                        cnt = count_persisted_records_offline_scorer(
                            page,
                            app,
                            cur_task["kind"],
                            backend_port,
                            cur_task["payload"],
                            tok,
                            episode_active=episode_audit["episode_active"],
                        )
                        send({
                            "ok": True,
                            "record_count": cnt,
                            "backend_api_calls_during_episode": backend_calls_during,
                            "ui_dom_readback_urls": list(episode_audit["ui_dom_readback_urls"]),
                            "portal_pack_audit": dict(episode_audit["portal_pack_audit"]),
                            "proxy_status": proxy_status(proxy_port),
                        })

            browser.close()
    finally:
        _cleanup()


if __name__ == "__main__":
    main()
