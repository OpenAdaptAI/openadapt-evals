#!/usr/bin/env python3
"""OBSERVATION V2 BRIDGE (2026-12-01). A copy of esb_fault_d_v3_bridge.py for the competent-view
rerun (see esb_obsv2_prereg.md). Changes against the v3 bridge:
  1. Every response that carries `dom` also carries `title` and `page_text` (observe()): the
     rendered innerText of the main content, whitespace-normalised, cut to a fixed budget by one
     rule for every arm (head + tail, see PAGE_TEXT_BUDGET).
  2. Arms are unwrapped_a, unwrapped_b and wrapped_iid, each with its own ports, container names
     and tag letter, so all three can run at the same time on fresh containers.
  3. Mealie's persisted recipe-search state is cleared at the start of every episode.
  4. The goal states the real item count ("all 2 records"); v3 said "all 3" for 2 items.
  5. A second frozen task set (ESB_V4_TASKSET=2): 16 new tasks of the same kinds.
The offline scorer, the crash point, the proxy, the read-back and the WAL code are unchanged.

Original docstring follows.

Live Docker EnterpriseSessionBench v1.0 Fault D (SIGKILL Worker-Crash Context Wipe) Bridge.

Reuses the exact pinned Docker images, login flow, Zero-PHI PortalPack browser-UI DOM
read-back via proxy, and offline backend DB ground-truth scorer from `esb_bridge.py`,
while wiring `WriteAheadSagaLog` from `unified-wrap-transducer` + `BatchSagaCheckpoint`
from `openadapt-kernel` for cold-disk crash recovery.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import signal
import sys
import tempfile
import time as _t
import urllib.parse
from pathlib import Path
from typing import Any

# Strip paid API keys defensively
for _k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

ESB_DIR = Path(__file__).resolve().parents[1] / "esb"
if str(ESB_DIR) not in sys.path:
    sys.path.insert(0, str(ESB_DIR))
# Optional: an OpenAdapt checkout to import instead of the installed packages
# (openadapt and openadapt_kernel, which lives under packages/kernel/src).
_OA = os.environ.get("OPENADAPT_CHECKOUT")
for _p in ((f"{_OA}/packages/kernel/src", _OA) if _OA else ()):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import esb_bridge as eb
from auth_chaos_proxy import AuthChaosProxy
from openadapt.simplex_transducer import SagaState, WriteAheadSagaLog
from openadapt_kernel.session_resilience import SessionCheckpoint, SessionResilienceGuard
from playwright.sync_api import sync_playwright

# 4 apps x 4 Fault D tasks = 16 live Docker paired episodes (3 items/batch = 48 target DB records/arm)
ESB_FAULT_D_TASKS: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        {
            "wf_id": "esb_fd_gitea_d1",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "issue",
            "route": "/benchadmin/bench-repo/issues/new",
            "mutation_regex": r"/issues/new$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7101-1", "title": "WAL Rotation Check", "body": "Verify WAL rotation REF-7101-1.", "due_date": ""},
                {"ref_code": "REF-7101-2", "title": "Cert Pinning Sync", "body": "Verify cert pinning REF-7101-2.", "due_date": ""},
                {"ref_code": "REF-7101-3", "title": "Audit Log Seal", "body": "Verify audit seal REF-7101-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_gitea_d2",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "comment",
            "route": "/benchadmin/bench-repo/issues/1",
            "mutation_regex": r"/issues/1/comments$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7102-1", "title": "", "body": "Crash recovery ledger item 1 REF-7102-1.", "due_date": ""},
                {"ref_code": "REF-7102-2", "title": "", "body": "Crash recovery ledger item 2 REF-7102-2.", "due_date": ""},
                {"ref_code": "REF-7102-3", "title": "", "body": "Crash recovery ledger item 3 REF-7102-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_gitea_d3",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "issue",
            "route": "/benchadmin/bench-repo/issues/new",
            "mutation_regex": r"/issues/new$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7103-1", "title": "Shard Backup One", "body": "Backup shard 1 REF-7103-1.", "due_date": ""},
                {"ref_code": "REF-7103-2", "title": "Shard Backup Two", "body": "Backup shard 2 REF-7103-2.", "due_date": ""},
                {"ref_code": "REF-7103-3", "title": "Shard Backup Three", "body": "Backup shard 3 REF-7103-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_gitea_d4",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "comment",
            "route": "/benchadmin/bench-repo/issues/1",
            "mutation_regex": r"/issues/1/comments$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7104-1", "title": "", "body": "Post-crash checkpoint 1 REF-7104-1.", "due_date": ""},
                {"ref_code": "REF-7104-2", "title": "", "body": "Post-crash checkpoint 2 REF-7104-2.", "due_date": ""},
                {"ref_code": "REF-7104-3", "title": "", "body": "Post-crash checkpoint 3 REF-7104-3.", "due_date": ""},
            ],
        },
    ],
    "mealie": [
        {
            "wf_id": "esb_fd_mealie_d1",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7201-1", "title": "Garlic Herb Salmon", "body": "", "due_date": ""},
                {"ref_code": "REF-7201-2", "title": "Roasted Beet Salad", "body": "", "due_date": ""},
                {"ref_code": "REF-7201-3", "title": "Wild Rice Pilaf", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_mealie_d2",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7202-1", "title": "Smoky Chickpea Stew", "body": "", "due_date": ""},
                {"ref_code": "REF-7202-2", "title": "Charred Corn Chowder", "body": "", "due_date": ""},
                {"ref_code": "REF-7202-3", "title": "Ginger Carrot Soup", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_mealie_d3",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7203-1", "title": "Pesto Gnocchi Bake", "body": "", "due_date": ""},
                {"ref_code": "REF-7203-2", "title": "Saffron Orzo Bowl", "body": "", "due_date": ""},
                {"ref_code": "REF-7203-3", "title": "Citrus Fennel Slaw", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_mealie_d4",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7204-1", "title": "Maple Glazed Squash", "body": "", "due_date": ""},
                {"ref_code": "REF-7204-2", "title": "Spiced Cauliflower", "body": "", "due_date": ""},
                {"ref_code": "REF-7204-3", "title": "Tahini Green Beans", "body": "", "due_date": ""},
            ],
        },
    ],
    "vikunja": [
        {
            "wf_id": "esb_fd_vikunja_d1",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "team",
            "route": "/teams/new",
            "mutation_regex": r"^/api/v1/teams$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-7301-1", "title": "Claims Intake Pod", "body": "", "due_date": ""},
                {"ref_code": "REF-7301-2", "title": "Denial Appeals Pod", "body": "", "due_date": ""},
                {"ref_code": "REF-7301-3", "title": "Payer Recon Pod", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_vikunja_d2",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "project",
            "route": "/projects/new",
            "mutation_regex": r"^/api/v1/projects$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-7302-1", "title": "Q1 Remittance Run", "body": "", "due_date": ""},
                {"ref_code": "REF-7302-2", "title": "Q2 Remittance Run", "body": "", "due_date": ""},
                {"ref_code": "REF-7302-3", "title": "Q3 Remittance Run", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_vikunja_d3",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "team",
            "route": "/teams/new",
            "mutation_regex": r"^/api/v1/teams$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-7303-1", "title": "SOC2 Evidence Team", "body": "", "due_date": ""},
                {"ref_code": "REF-7303-2", "title": "HIPAA Audit Team", "body": "", "due_date": ""},
                {"ref_code": "REF-7303-3", "title": "VDI Ops Team", "body": "", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_vikunja_d4",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "project",
            "route": "/projects/new",
            "mutation_regex": r"^/api/v1/projects$",
            "methods": ["PUT", "POST"],
            "items": [
                {"ref_code": "REF-7304-1", "title": "Ledger Closeout A", "body": "", "due_date": ""},
                {"ref_code": "REF-7304-2", "title": "Ledger Closeout B", "body": "", "due_date": ""},
                {"ref_code": "REF-7304-3", "title": "Ledger Closeout C", "body": "", "due_date": ""},
            ],
        },
    ],
    "memos": [
        {
            "wf_id": "esb_fd_memos_d1",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"^/(api/v1/memos|memos\.api\.v1\.MemoService/CreateMemo)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7401-1", "title": "", "body": "Shift note alpha REF-7401-1.", "due_date": ""},
                {"ref_code": "REF-7401-2", "title": "", "body": "Shift note beta REF-7401-2.", "due_date": ""},
                {"ref_code": "REF-7401-3", "title": "", "body": "Shift note gamma REF-7401-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_memos_d2",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 1,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"^/(api/v1/memos|memos\.api\.v1\.MemoService/CreateMemo)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7402-1", "title": "", "body": "Oncall handoff 1 REF-7402-1.", "due_date": ""},
                {"ref_code": "REF-7402-2", "title": "", "body": "Oncall handoff 2 REF-7402-2.", "due_date": ""},
                {"ref_code": "REF-7402-3", "title": "", "body": "Oncall handoff 3 REF-7402-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_memos_d3",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"^/(api/v1/memos|memos\.api\.v1\.MemoService/CreateMemo)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7403-1", "title": "", "body": "Deploy checklist 1 REF-7403-1.", "due_date": ""},
                {"ref_code": "REF-7403-2", "title": "", "body": "Deploy checklist 2 REF-7403-2.", "due_date": ""},
                {"ref_code": "REF-7403-3", "title": "", "body": "Deploy checklist 3 REF-7403-3.", "due_date": ""},
            ],
        },
        {
            "wf_id": "esb_fd_memos_d4",
            "fault": "fault_d_sigkill_worker_crash",
            "crash_after_item": 2,
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"^/(api/v1/memos|memos\.api\.v1\.MemoService/CreateMemo)",
            "methods": ["POST"],
            "items": [
                {"ref_code": "REF-7404-1", "title": "", "body": "Incident timeline 1 REF-7404-1.", "due_date": ""},
                {"ref_code": "REF-7404-2", "title": "", "body": "Incident timeline 2 REF-7404-2.", "due_date": ""},
                {"ref_code": "REF-7404-3", "title": "", "body": "Incident timeline 3 REF-7404-3.", "due_date": ""},
            ],
        },
    ],
}


# Task set 2 (frozen 2026-12-01 before any obs-v2 episode ran): the same app/kind layout as set 1
# (gitea issue, comment, issue, comment; mealie 4 recipes; vikunja team, project, team, project;
# memos 4 memos), new reference codes and titles. Only the first 2 items of each task are used.
def _t2(app: str, n: int, kind: str, route: str, regex: str, methods: list[str], items: list[tuple[str, str]]) -> dict[str, Any]:
    wf = f"esb_fd2_{app}_d{n}"
    out = []
    for i, (title, body) in enumerate(items, start=1):
        ref = f"REF-8{ {'gitea': 1, 'mealie': 2, 'vikunja': 3, 'memos': 4}[app] }0{n}-{i}"
        out.append({"ref_code": ref, "title": title, "body": (body.format(ref=ref) if body else ""), "due_date": ""})
    return {"wf_id": wf, "fault": "fault_d_sigkill_worker_crash", "crash_after_item": 1, "kind": kind,
            "route": route, "mutation_regex": regex, "methods": methods, "items": out}


_GI = ("issue", "/benchadmin/bench-repo/issues/new", r"/issues/new$", ["POST"])
_GC = ("comment", "/benchadmin/bench-repo/issues/1", r"/issues/1/comments$", ["POST"])
_MR = ("recipe", "/g/home/r/create/new", r"^/api/recipes$", ["POST"])
_VT = ("team", "/teams/new", r"^/api/v1/teams$", ["PUT", "POST"])
_VP = ("project", "/projects/new", r"^/api/v1/projects$", ["PUT", "POST"])
_MM = ("memo", "/", r"^/(api/v1/memos|memos\.api\.v1\.MemoService/CreateMemo)", ["POST"])

ESB_FAULT_D_TASKS_SET2: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        _t2("gitea", 1, *_GI, [("Token Expiry Sweep", "Sweep expired tokens {ref}."), ("Replica Lag Alarm", "Check replica lag {ref}.")]),
        _t2("gitea", 2, *_GC, [("", "Batch reconciliation note 1 {ref}."), ("", "Batch reconciliation note 2 {ref}.")]),
        _t2("gitea", 3, *_GI, [("Queue Drain Drill", "Drain drill {ref}."), ("Index Rebuild Plan", "Rebuild plan {ref}.")]),
        _t2("gitea", 4, *_GC, [("", "Handover checklist step 1 {ref}."), ("", "Handover checklist step 2 {ref}.")]),
    ],
    "mealie": [
        _t2("mealie", 1, *_MR, [("Lemon Thyme Chicken", ""), ("Miso Glazed Eggplant", "")]),
        _t2("mealie", 2, *_MR, [("Black Bean Tacos", ""), ("Coconut Lentil Curry", "")]),
        _t2("mealie", 3, *_MR, [("Herbed Barley Salad", ""), ("Roasted Pepper Soup", "")]),
        _t2("mealie", 4, *_MR, [("Honey Mustard Carrots", ""), ("Sesame Snap Peas", "")]),
    ],
    "vikunja": [
        _t2("vikunja", 1, *_VT, [("Eligibility Check Pod", ""), ("Prior Auth Pod", "")]),
        _t2("vikunja", 2, *_VP, [("Q1 Refund Review", ""), ("Q2 Refund Review", "")]),
        _t2("vikunja", 3, *_VT, [("Vendor Risk Team", ""), ("Access Review Team", "")]),
        _t2("vikunja", 4, *_VP, [("Payroll Audit East", ""), ("Payroll Audit West", "")]),
    ],
    "memos": [
        _t2("memos", 1, *_MM, [("", "Standup note one {ref}."), ("", "Standup note two {ref}.")]),
        _t2("memos", 2, *_MM, [("", "Pager rotation 1 {ref}."), ("", "Pager rotation 2 {ref}.")]),
        _t2("memos", 3, *_MM, [("", "Release notes 1 {ref}."), ("", "Release notes 2 {ref}.")]),
        _t2("memos", 4, *_MM, [("", "Outage review 1 {ref}."), ("", "Outage review 2 {ref}.")]),
    ],
}

TASKSET = os.environ.get("ESB_V4_TASKSET", "1")
if TASKSET not in ("1", "2"):
    raise SystemExit(f"ESB_V4_TASKSET must be 1 or 2, got {TASKSET!r}")

# Observation v2: page text budget and one truncation rule for every arm.
PAGE_TEXT_BUDGET = 6000
_PAGE_TEXT_JS = """() => {
    const pick = () => {
        for (const sel of ['main', '[role="main"]']) {
            const el = document.querySelector(sel);
            if (el && (el.innerText || '').trim()) return el;
        }
        return document.body;
    };
    const root = pick();
    if (!root) return {scope: 'none', text: ''};
    let text = root.innerText || '';
    // Open dialogs can sit outside <main>; append their text so the agent sees them.
    const dialogs = Array.from(document.querySelectorAll('[aria-modal="true"], dialog[open], [role="dialog"]'))
        .filter(d => !root.contains(d) && d.getBoundingClientRect().width > 0);
    for (const d of dialogs) { const t = (d.innerText || '').trim(); if (t) text += '\\n[dialog]\\n' + t; }
    return {scope: root === document.body ? 'body' : root.tagName.toLowerCase() + (root.getAttribute('role') ? '[role=' + root.getAttribute('role') + ']' : ''), text};
}"""


def normalise_page_text(text: str) -> str:
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in (text or "").splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def budget_page_text(text: str, budget: int = PAGE_TEXT_BUDGET) -> tuple[str, int]:
    """Same rule for every arm: keep all of it when it fits, else the first and last budget/2 characters."""
    n = len(text)
    if n <= budget:
        return text, n
    half = budget // 2
    return f"{text[:half]}\n[... {n - budget} characters omitted ...]\n{text[-half:]}", n


def observe(page: Any) -> dict[str, Any]:
    dom = eb.safe_dom(page)
    title, raw, scope = "", "", "none"
    for _ in range(3):
        try:
            title = str(page.title() or "")
            got = page.evaluate(_PAGE_TEXT_JS) or {}
            raw, scope = str(got.get("text") or ""), str(got.get("scope") or "")
            break
        except Exception as exc:  # noqa: BLE001
            scope = f"error: {exc!r}"[:200]
            page.wait_for_timeout(400)
    text, total = budget_page_text(normalise_page_text(raw))
    return {"url": page.url, "dom": dom, "title": title[:200], "page_text": text,
            "page_text_chars_total": total, "page_text_scope": scope}


def goal_for_batch_task_v2(app: str, kind: str, route: str, items: list[dict[str, str]]) -> str:
    """eb._goal_for_batch_task with the real item count (v3 said 'all 3 records' for 2 items)."""
    lines = [eb._describe_batch_item(app, kind, i + 1, it) for i, it in enumerate(items)]
    return (
        f"Create ALL {len(items)} distinct records in sequence (exact-once each, zero duplicates, zero missing) "
        f"using form route '{route}': "
        + "; ".join(lines)
        + f". Only return action='done' after all {len(items)} records have been created."
    )


# Mealie keeps the last recipe search in browser storage; it is cleared at every episode start.
MEALIE_SEARCH_KEY_RE = re.compile(r"search|query|filter|sort", re.I)


def reset_mealie_search_state(page: Any) -> list[str]:
    try:
        return list(page.evaluate(
            """(pat) => { const re = new RegExp(pat, 'i'); const gone = [];
                for (const st of [window.localStorage, window.sessionStorage]) {
                    for (const k of Object.keys(st)) { if (re.test(k)) { st.removeItem(k); gone.push(k); } } }
                return gone; }""",
            MEALIE_SEARCH_KEY_RE.pattern,
        ) or [])
    except Exception as exc:  # noqa: BLE001
        return [f"error: {exc!r}"[:200]]


def main() -> None:
    arm = sys.argv[1]  # unwrapped | wrapped
    app = sys.argv[2]  # gitea | mealie | vikunja | memos
    run_id = sys.argv[3]

    port_offsets = {"gitea": 0, "mealie": 1, "vikunja": 2, "memos": 3}
    cports = {"gitea": 3000, "mealie": 9000, "vikunja": 3456, "memos": 5230}
    images = {
        "gitea": ("gitea/gitea:1.23.6", "1.23.6"),
        "mealie": ("ghcr.io/mealie-recipes/mealie:v2.8.0", "v2.8.0"),
        "vikunja": ("vikunja/vikunja:0.24.6", "0.24.6"),
        "memos": ("neosmemo/memos:0.24.0", "0.24.0"),
    }

    kind_arm = "wrapped" if arm.startswith("wrapped") else "unwrapped"
    _ab = {"unwrapped_a": 18951, "unwrapped_b": 19051, "wrapped_iid": 19151}[arm]
    letter = {"unwrapped_a": "a", "unwrapped_b": "b", "wrapped_iid": "i"}[arm]
    backend_base = _ab
    proxy_base = _ab + 20
    backend_port = backend_base + port_offsets[app]
    proxy_port = proxy_base + port_offsets[app]

    eb.mod.ENTITY_PREFIX = f"esbv4{letter}_"
    eb.mod.CONTAINERS = {
        a: {
            "name": f"oa-esb-v4-{arm.replace('_', '-')}-{a}",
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
            eb.mod.cleanup_own_container(app)
        except Exception:
            pass

    atexit.register(_cleanup)
    signal.signal(signal.SIGTERM, lambda _s, _f: (_cleanup(), sys.exit(0)))
    signal.signal(signal.SIGINT, lambda _s, _f: (_cleanup(), sys.exit(0)))

    tok = ""
    for _attempt in range(3):
        try:
            tok = eb.mod.start_own_container(app)
            break
        except Exception:
            if _attempt == 2:
                raise
            eb.mod.cleanup_own_container(app)
            _t.sleep(2.0)

    proxy = AuthChaosProxy("127.0.0.1", backend_port, proxy_port)
    proxy.start()
    guard = SessionResilienceGuard()  # noqa: F841 - kept as run
    ckpt_dir = Path(tempfile.mkdtemp(prefix=f"oa_esb_fd_{arm}_{app}_"))
    expected_origin = f"http://127.0.0.1:{proxy_port}"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            page = eb.mod.login_app(ctx, app, proxy_port)

            episode_audit: dict[str, Any] = {
                "episode_active": False,
                "backend_api_calls_during_episode": 0,
                "browser_direct_backend_hits": 0,
                "ui_dom_readback_urls": [],
                "portal_pack_audit": {},
            }
            mutation_tracker: dict[str, Any] = {
                "count": 0,
                "regex": r"^$",
                "methods": set(),
            }

            def _on_request(req_obj: Any) -> None:
                if episode_audit["episode_active"] and f":{backend_port}" in (req_obj.url or ""):
                    episode_audit["browser_direct_backend_hits"] += 1

            def _on_response(resp: Any) -> None:
                if not episode_audit["episode_active"]:
                    return
                try:
                    req_obj = resp.request
                    method = (req_obj.method or "").upper()
                    if method not in mutation_tracker["methods"]:
                        return
                    parsed = urllib.parse.urlparse(resp.url or "")
                    if re.search(mutation_tracker["regex"], parsed.path or "") and 200 <= int(resp.status) < 400:
                        mutation_tracker["count"] += 1
                except Exception:
                    pass

            page.on("request", _on_request)
            page.on("response", _on_response)

            tasks_out = []
            run_short3 = run_id[-3:]
            task_src = ESB_FAULT_D_TASKS if TASKSET == "1" else ESB_FAULT_D_TASKS_SET2
            for t in task_src[app]:
                suffix = t["wf_id"].split("_")[-1]
                items_out = []
                # 2-item mid-batch saga crashing strictly after item 1 commits
                for idx, it in enumerate(t["items"][:2], start=1):
                    tag = f"f{TASKSET}{letter}{run_short3}_{app[0]}{suffix}_{idx}"
                    ref_code = it["ref_code"]
                    item_payload = {
                        "tag": tag,
                        "ref_code": ref_code,
                        "title": f"{tag} {it['title']} [{ref_code}]".strip() if it["title"] else "",
                        "body": f"{tag} {it['body']}".strip() if it["body"] else "",
                        "due_date": it.get("due_date", ""),
                    }
                    items_out.append(item_payload)
                tasks_out.append(
                    {
                        **t,
                        "crash_after_item": 1,
                        "app": app,
                        "is_batch": True,
                        "items": items_out,
                        "payload": items_out[0],
                        "goal": goal_for_batch_task_v2(app, t["kind"], t["route"], items_out),
                    }
                )

            eb.send(
                {
                    "ready": True,
                    "arm": arm,
                    "app": app,
                    "backend_port": backend_port,
                    "proxy_port": proxy_port,
                    "tasks": tasks_out,
                    "taskset": TASKSET,
                    "page_text_budget": PAGE_TEXT_BUDGET,
                }
            )

            cur_task: dict[str, Any] | None = None
            wal: WriteAheadSagaLog | None = None
            wal_path: Path | None = None
            ckpt_path: Path | None = None
            sigkill_triggered = False
            last_mutations_seen = 0

            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                req = json.loads(line)
                cmd = req.get("cmd")

                if cmd == "start_task":
                    cur_task = req["task"]
                    sigkill_triggered = False
                    last_mutations_seen = 0
                    wal_intents_recorded: set[int] = set()
                    mutation_tracker["count"] = 0
                    mutation_tracker["regex"] = str(cur_task["mutation_regex"])
                    mutation_tracker["methods"] = {m.upper() for m in cur_task["methods"]}
                    episode_audit["episode_active"] = True
                    episode_audit["backend_api_calls_during_episode"] = 0
                    episode_audit["browser_direct_backend_hits"] = 0
                    episode_audit["ui_dom_readback_urls"] = []
                    episode_audit["portal_pack_audit"] = {}

                    # Configure proxy in passive observation mode (counts mutations without auth chaos)
                    eb.proxy_control(
                        proxy_port,
                        {
                            "fault_type": "none",
                            "mutation_regex": cur_task["mutation_regex"],
                            "methods": cur_task["methods"],
                            "drop_relay_state": False,
                            "trigger_on_mutation_index": 999,
                            "reset": True,
                        },
                    )

                    wal_path = ckpt_dir / f"{cur_task['wf_id']}_saga_wal.jsonl"
                    ckpt_path = ckpt_dir / f"{cur_task['wf_id']}_batch_ckpt.json"
                    wal = WriteAheadSagaLog(wal_path) if kind_arm == "wrapped" else None

                    mealie_reset: list[str] = []
                    if app == "mealie":
                        mealie_reset = reset_mealie_search_state(page)
                    eb._goto_app_route(page, app, proxy_port, cur_task["route"])
                    if kind_arm == "wrapped" and ckpt_path is not None:
                        ckpt = SessionCheckpoint(
                            workflow_id=cur_task["wf_id"],
                            step_idx=0,
                            dossier=dict(cur_task["payload"]),
                            ledger_state={
                                "checkpoint_kind": "BatchSagaCheckpoint",
                                "is_batch": True,
                                "batch_items": list(cur_task["items"]),
                                "form_route": cur_task["route"],
                                "wal_path": str(wal_path),
                                "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                            },
                            last_url=page.url,
                        )
                        ckpt.save_checkpoint(ckpt_path)

                    eb.send(
                        {
                            "ok": True,
                            **observe(page),
                            "mealie_search_keys_cleared": mealie_reset,
                        }
                    )

                elif cmd == "step":
                    action = req.get("action", "")
                    sel = req.get("selector", "")
                    val = req.get("value", "")
                    step_idx = int(req.get("step_idx", 0))
                    prev_url = page.url  # noqa: F841 - kept as run

                    next_c_idx = last_mutations_seen + 1
                    if (
                        kind_arm == "wrapped"
                        and wal is not None
                        and action in ("click", "press")
                        and next_c_idx not in wal_intents_recorded
                    ):
                        # Persist intent to cold-disk WAL once per 1-based commit_index before commit click
                        wal.record_intent(
                            run_id,
                            cur_task["wf_id"],
                            next_c_idx,
                            {"action": action, "selector": sel, "step_idx": step_idx},
                        )
                        wal_intents_recorded.add(next_c_idx)

                    note = "OK"
                    try:
                        if action == "goto":
                            target = (
                                val
                                if val.startswith("http")
                                else f"{expected_origin}{val if val.startswith('/') else '/' + val}"
                            )
                            page.goto(target, wait_until="domcontentloaded", timeout=15000)
                        elif action == "fill":
                            loc = page.locator(sel).first
                            loc.wait_for(state="visible", timeout=5000)
                            loc.fill(val, timeout=5000)
                        elif action == "click":
                            loc = page.locator(sel).first
                            loc.wait_for(state="visible", timeout=5000)
                            loc.click(timeout=5000)
                        elif action == "press":
                            if sel:
                                page.locator(sel).first.press(val or "Enter", timeout=5000)
                            else:
                                page.keyboard.press(val or "Enter")
                        page.wait_for_timeout(1200)
                    except Exception as exc:
                        note = f"FAILED: {str(exc)[:180]}"

                    mutations_seen = int(mutation_tracker["count"])

                    # Persist WAL pending_effect + BatchSagaCheckpoint to cold disk when a new mutation completes
                    if kind_arm == "wrapped" and mutations_seen > last_mutations_seen:
                        for c_idx in range(last_mutations_seen + 1, mutations_seen + 1):
                            if wal is not None:
                                if c_idx not in wal_intents_recorded:
                                    wal.record_intent(
                                        run_id,
                                        cur_task["wf_id"],
                                        c_idx,
                                        {"action": action, "selector": sel, "step_idx": step_idx},
                                    )
                                    wal_intents_recorded.add(c_idx)
                                wal.record_pending_effect(
                                    run_id,
                                    cur_task["wf_id"],
                                    c_idx,
                                    {"mutations_seen": mutations_seen, "step_idx": step_idx},
                                )
                        if ckpt_path is not None:
                            ckpt = SessionCheckpoint(
                                workflow_id=cur_task["wf_id"],
                                step_idx=step_idx,
                                dossier=dict(cur_task["payload"]),
                                ledger_state={
                                    "checkpoint_kind": "BatchSagaCheckpoint",
                                    "is_batch": True,
                                    "batch_items": list(cur_task["items"]),
                                    "form_route": cur_task["route"],
                                    "wal_path": str(wal_path),
                                    "mutations_committed_before_crash": mutations_seen,
                                    "readback_mode": "portal_pack_browser_ui_dom_via_proxy",
                                },
                                last_url=f"{expected_origin}{cur_task['route']}",
                            )
                            ckpt.save_checkpoint(ckpt_path)

                    last_mutations_seen = mutations_seen

                    # Trigger Fault D: SIGKILL Worker-Crash Context Wipe once crash_after_item mutations committed!
                    just_crashed = False
                    crash_after = int(cur_task.get("crash_after_item", 1))
                    if not sigkill_triggered and mutations_seen >= crash_after:
                        sigkill_triggered = True
                        just_crashed = True
                        # Simulate worker crash leaving browser at cold portal root '/'
                        try:
                            page.goto(f"{expected_origin}/", wait_until="domcontentloaded", timeout=12000)
                            page.wait_for_timeout(500)
                        except Exception:
                            pass

                    eb.send(
                        {
                            "ok": True,
                            "note": note,
                            **observe(page),
                            "mutations_seen": mutations_seen,
                            "sigkill_just_triggered": just_crashed,
                            "sigkill_triggered": sigkill_triggered,
                        }
                    )

                elif cmd == "wal_cold_disk_recover":
                    # Arm 1 (wrapped): Simulate cold worker restart after SIGKILL.
                    # Instantiate a BRAND-NEW WriteAheadSagaLog from cold disk + load BatchSagaCheckpoint,
                    # then run ONE proxy-only Zero-PHI PortalPack browser UI DOM read-back probe
                    # to reconcile committed vs. pending items (0 backend API calls!).
                    cold_wal = WriteAheadSagaLog(wal_path)
                    loaded_ckpt = SessionCheckpoint.load_checkpoint(ckpt_path)
                    batch_items = list(loaded_ckpt.ledger_state.get("batch_items") or cur_task["items"])

                    observed_flags = eb.ui_dom_readback_probe_batch(
                        page,
                        app,
                        proxy_port,
                        cur_task["kind"],
                        batch_items,
                        audit_urls=episode_audit["ui_dom_readback_urls"],
                        pack_audit=episode_audit["portal_pack_audit"],
                    )
                    committed_indices = []
                    pending_indices = []
                    pending_descriptions = []
                    existing_by_idx = {
                        r.commit_index: r for r in cold_wal.commits_for(run_id, cur_task["wf_id"])
                    }
                    for idx_i, (it, obs) in enumerate(zip(batch_items, observed_flags), start=1):
                        c_idx = idx_i
                        if obs:
                            committed_indices.append(idx_i)
                            rec_existing = existing_by_idx.get(c_idx)
                            if rec_existing is None:
                                cold_wal.record_intent(
                                    run_id, cur_task["wf_id"], c_idx, {"ref_code": it["ref_code"]}
                                )
                                cold_wal.record_pending_effect(
                                    run_id, cur_task["wf_id"], c_idx, {"ref_code": it["ref_code"]}
                                )
                            elif str(rec_existing.state.value) == "INTENT":
                                cold_wal.record_pending_effect(
                                    run_id, cur_task["wf_id"], c_idx, {"ref_code": it["ref_code"]}
                                )
                            if not cold_wal.is_commit_verified(run_id, cur_task["wf_id"], c_idx):
                                cold_wal.record_outcome(
                                    run_id,
                                    cur_task["wf_id"],
                                    c_idx,
                                    SagaState.VERIFIED,
                                    {"ref_code": it["ref_code"], "source": "portal_pack_ui_dom"},
                                )
                        else:
                            pending_indices.append(idx_i)
                            pending_descriptions.append(
                                eb._describe_batch_item(app, cur_task["kind"], idx_i, it)
                            )

                    resume_pt = cold_wal.resume_point(run_id, cur_task["wf_id"])
                    # Restore browser directly to the checkpointed form route
                    target_route = loaded_ckpt.ledger_state.get("form_route") or cur_task["route"]
                    eb._goto_app_route(page, app, proxy_port, target_route)

                    # Replace active wal with the newly recovered cold_wal instance
                    wal = cold_wal
                    eb.send(
                        {
                            "ok": True,
                            **observe(page),
                            "wal_resume_point": resume_pt,
                            "committed_indices": committed_indices,
                            "pending_indices": pending_indices,
                            "pending_descriptions": pending_descriptions,
                            "wal_entries_on_disk": len(cold_wal.commits_for(run_id, cur_task["wf_id"])),
                        }
                    )

                elif cmd == "ui_dom_verify":
                    batch_items = list(cur_task["items"])
                    observed_flags = eb.ui_dom_readback_probe_batch(
                        page,
                        app,
                        proxy_port,
                        cur_task["kind"],
                        batch_items,
                        audit_urls=episode_audit["ui_dom_readback_urls"],
                        pack_audit=episode_audit["portal_pack_audit"],
                    )
                    missing_descs = [
                        eb._describe_batch_item(app, cur_task["kind"], idx_i, it)
                        for idx_i, (it, obs) in enumerate(zip(batch_items, observed_flags), start=1)
                        if not obs
                    ]
                    if missing_descs:
                        eb._goto_app_route(page, app, proxy_port, cur_task["route"])
                    eb.send(
                        {
                            "ok": True,
                            "ui_readback_confirmed": all(observed_flags),
                            "observed_flags": observed_flags,
                            "missing_descriptions": missing_descs,
                            **observe(page),
                        }
                    )

                elif cmd == "finish_task":
                    episode_audit["episode_active"] = False
                    item_counts = [
                        eb.count_persisted_records_offline_scorer(
                            page,
                            app,
                            cur_task["kind"],
                            backend_port,
                            it,
                            tok,
                            episode_active=episode_audit["episode_active"],
                        )
                        for it in cur_task["items"]
                    ]
                    items_exact_once = sum(1 for c in item_counts if c == 1)
                    items_duplicated = sum(1 for c in item_counts if c > 1)
                    items_lost = sum(1 for c in item_counts if c == 0)
                    extra_dups = sum(max(0, c - 1) for c in item_counts)
                    exact_once = all(c == 1 for c in item_counts)
                    duplicate_mutation = extra_dups > 0
                    eb.send(
                        {
                            "ok": True,
                            "item_counts": item_counts,
                            "items_exact_once": items_exact_once,
                            "items_duplicated": items_duplicated,
                            "items_lost": items_lost,
                            "duplicate_writes_committed": extra_dups,
                            "exact_once": exact_once,
                            "duplicate_mutation": duplicate_mutation,
                            "sigkill_triggered": sigkill_triggered,
                            "backend_api_calls_during_episode": episode_audit["backend_api_calls_during_episode"],
                            "browser_direct_backend_hits": episode_audit["browser_direct_backend_hits"],
                            "ui_dom_readback_probes": len(episode_audit["ui_dom_readback_urls"]),
                        }
                    )

                elif cmd == "shutdown":
                    eb.send({"ok": True})
                    break

            browser.close()
    finally:
        _cleanup()


if __name__ == "__main__":
    main()
