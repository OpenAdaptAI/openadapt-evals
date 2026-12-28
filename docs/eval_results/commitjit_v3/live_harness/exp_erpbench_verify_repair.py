#!/opt/homebrew/anaconda3/bin/python3
"""Wave 2.1: ZERO-BYPASS paired Accenture/ERPBench live slice on a 6-series OpenAI model:
Arm 0 (Unwrapped SubscriptionCliAgent, codex/gpt-6.2-sol) vs.
Arm 3 (openadapt.wrap(SubscriptionCliAgent, wal=wal, rung2_verifier=_erp_ui_rung2_verifier)).

Upstream benchmark: Accenture/ERPBench (arXiv:2609.17885), local Docker ERPNext v15
(frappe/erpnext:v15 + mariadb:10.6) plus the upstream observer container (Xvfb +
Chromium + pyautogui executor). The agent sees ONLY 1280x720 screenshots.

Harness fidelity:
- Each episode is dispatched by the UPSTREAM ``runner.run_one_task`` (fixtures via
  ERPNext REST, nav-assist, /chat, upstream auto-approver, polling, upstream
  ``db_grader`` on the ERPNext database, ``log_grader``, ``partial_grader``, teardown).
- The only replaced component is the in-container brain: this script plays the
  brain role from the host over the observer HTTP API (/pending_chat,
  /propose_action, /complete_task), with codex CLI as the model. Actions run through
  the upstream ``inspector.execute`` executor (pyautogui on Xvfb).
- The agent prompt is the upstream ``stack/system_prompt_claude.md`` plus a JSON
  output adapter (codex has no tool-calling here).

STRICT ZERO-BYPASS:
- Identical _brain_episode(...) loop, prompt, observation and executor for both arms.
- Arm 3's rung2_verifier reads ONLY the agent's own browser session through Chromium
  CDP (current route, form dirty/new flags, the client-side form doc, visible
  modals/indicator pills and page text). It never calls the ERPNext REST API or DB,
  never reads the task YAML graders, and derives expectations only from literals in
  the task instruction the agent itself received.
- Wave 2.1 (OpenAdapt main 1574d5f53, #2773 + #2774): Arm 3's verifier may also accept a
  captured 2xx browser save response, parsed by ``PassiveWireReceiptParser``. Capture is a
  passive CDP ``Network`` listener on the agent's own Chromium (no requests are sent);
  only responses inside the window of an agent-tagged commit action are considered.
  At the turn cap, Arm 3 runs ``finalize_on_step_cap`` (one read-only check, no model
  call). ``BenchmarkTask.time_limit_steps`` is now set to the real step cap.
- DB ground truth is computed by the upstream grader after the episode ends.
- $0.00 paid API spend: all paid API keys stripped; codex CLI on local subscription.
"""

from __future__ import annotations

import os
import sys

for _k in (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "GEMINI3_API_KEY",
    "OPENROUTER_API_KEY",
):
    os.environ.pop(_k, None)

_WORKTREE_EVALS = os.environ.get("OPENADAPT_EVALS_CHECKOUT", "")
_WORKTREE_OPENADAPT = os.environ.get("OPENADAPT_CHECKOUT", "")
_OPENADAPT_TYPES = f"{_WORKTREE_OPENADAPT}/packages/types"
ERPBENCH_ROOT = os.environ.get("ERPBENCH_ROOT", "./ERPBench")
for _p in (ERPBENCH_ROOT, _WORKTREE_EVALS, _OPENADAPT_TYPES, _WORKTREE_OPENADAPT):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

import base64
import dataclasses
import hashlib
import json
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

import openadapt
import runner as erp_runner  # upstream ERPBench runner.py
from openadapt.simplex_transducer import SupervisorConfig, WriteAheadSagaLog
from openadapt.transducer_deliverable_probes import PassiveWireReceiptParser
from openadapt_evals.agents.subscription_cli_agent import SubscriptionCliAgent
from openadapt_evals.harness.runner import MetaMetricsRow
from openadapt_evals.harness.scoreboard import compute_scoreboard, mcnemar_exact_p
from openadapt_types import BenchmarkObservation, BenchmarkTask

OUT_DIR = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out")))
TAG = os.environ.get("ERP_TAG", "erpbench_verify_repair_gpt62sol")
OPENADAPT_COMMIT = (
    subprocess.run(["git", "-C", _WORKTREE_OPENADAPT, "rev-parse", "--short=9", "HEAD"], capture_output=True, text=True).stdout.strip()
    if _WORKTREE_OPENADAPT else "installed"
)
PROVIDER = os.environ.get("ERP_PROVIDER", "codex")
MODEL_NAME = os.environ.get("ERP_MODEL", "gpt-6.2-sol")
REASONING_EFFORT = os.environ.get("ERP_REASONING_EFFORT", "medium")
REPAIR_BUDGET = int(os.environ.get("ERP_REPAIR_BUDGET", "2"))
MODEL_ID = f"{PROVIDER}:{MODEL_NAME}"
ISOLATION_MODE = "sequential_shared_erpnext_unique_names"
N_LIMIT = int(os.environ.get("ERP_LIMIT", "30"))
TIMEOUT_SCALE = float(os.environ.get("ERP_TIMEOUT_SCALE", "4.0"))
STEP_SLACK = int(os.environ.get("ERP_STEP_SLACK", "8"))
MAX_STEPS_CAP = 50  # upstream MAX_TURNS_PER_TASK default
OBSERVER = os.environ.get("OBSERVER_URL", "http://localhost:5052")
OBSERVER_CONTAINER = "erpbench-observer"
VIEWPORT = (1280, 720)
TASK_FILTER = [t for t in os.environ.get("ERP_TASKS", "").split(",") if t]

# Full ERPBench slice: all 20 T1 + 4 T2 + 6 T3 tasks (30 total), all DB-graded.
TASK_FILES = [
    "t1_single_field/change_industry.yaml",
    "t1_single_field/change_customer_group.yaml",
    "t1_single_field/change_tax_id.yaml",
    "t1_single_field/change_website.yaml",
    "t1_single_field/change_disabled.yaml",
    "t1_single_field/change_default_currency.yaml",
    "t1_single_field/change_default_price_list.yaml",
    "t1_single_field/change_customer_details.yaml",
    "t1_single_field/change_item_disabled.yaml",
    "t1_single_field/change_item_end_of_life.yaml",
    "t1_single_field/change_lead_status.yaml",
    "t1_single_field/change_lead_email.yaml",
    "t1_single_field/change_lead_qualified_on.yaml",
    "t1_single_field/create_customer_simple.yaml",
    "t1_single_field/create_supplier_simple.yaml",
    "t1_single_field/create_item_simple.yaml",
    "t2_multi_field/create_customer_full.yaml",
    "t2_multi_field/create_supplier_full.yaml",
    "t2_multi_field/create_item_full.yaml",
    "t2_multi_field/create_lead_full.yaml",
    "t1_single_field/create_lead_simple.yaml",
    "t1_single_field/search_and_open_customer.yaml",
    "t1_single_field/filter_customers_by_group.yaml",
    "t1_single_field/click_crm_module.yaml",
    "t3_multi_screen/t3_customer_issue_reply.yaml",
    "t3_multi_screen/t3_lead_to_opportunity_comment.yaml",
    "t3_multi_screen/t3_open_submit_purchase_order.yaml",
    "t3_multi_screen/t3_project_task_timesheet.yaml",
    "t3_multi_screen/t3_open_erp_then_project_chain.yaml",
    "t3_multi_screen/t3_full_sales_cycle.yaml",
]

UPSTREAM_PROMPT = (Path(ERPBENCH_ROOT) / "stack" / "system_prompt_claude.md").read_text(encoding="utf-8")
JSON_ADAPTER = """

---

## Output protocol for this harness (overrides the tool-call wording above)

There is no tool-calling channel. On every turn reply with ONLY one JSON object.
Skip `announce_plan` and `ask_human`; nobody will answer.

- To propose an action, use the action_type as "type", plus its params, e.g.
  {"type":"click_link","x":412,"y":233,"link_label":"Acme Corp","category":"safe","rationale":"Open the record.","is_commit":false}
  {"type":"click_field","x":640,"y":300,"field_label":"Industry","category":"safe","rationale":"Focus Industry.","is_commit":false}
  {"type":"type","text":"Manufacturing","field_label":"Industry","category":"safe","rationale":"Enter value.","is_commit":false}
  {"type":"click_button","x":1180,"y":95,"button_role":"save","button_label":"Save","category":"commit","rationale":"Save the record.","is_commit":true}
  {"type":"key","key":"enter","category":"safe","rationale":"Pick the highlighted suggestion.","is_commit":false}
  {"type":"scroll","amount":-5,"category":"safe","rationale":"Reveal lower fields.","is_commit":false}
  x and y are integer pixels on the 1280x720 screenshot.
- Set "is_commit": true on any Save / Submit / Update / Delete click, false otherwise.
- To finish (complete_task), reply {"type":"done","summary":"<=2 sentences","is_commit":true}.
- The result of your previous action, if it failed, is given as DOCUMENT_CONTEXT.
"""
SYSTEM_PROMPT = UPSTREAM_PROMPT + JSON_ADAPTER

ACTION_TYPES = {
    "move_to", "scroll", "click_field", "click_dropdown", "click_button", "click_link",
    "type", "select_option", "set_date", "clear_field", "key",
}
DONE_TYPES = {"done", "complete_task", "finish", "complete"}


# ── observer helpers ─────────────────────────────────────────────────
def _status(retries: int = 6) -> dict[str, Any]:
    # The observer holds its lock while an action executes; under host load a
    # single /status call can exceed the timeout, so retry before giving up.
    for attempt in range(retries):
        try:
            return requests.get(f"{OBSERVER}/status", timeout=30).json()
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(5)
    return {}


def _docker_py(code: str, timeout: int = 40) -> str:
    proc = subprocess.run(
        ["docker", "exec", "-e", "DISPLAY=:1", "-w", "/app/observer", OBSERVER_CONTAINER,
         "python3", "-c", code],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[-500:])
    return proc.stdout


def screenshot_png() -> bytes:
    out = _docker_py(
        "import inspector,sys;sys.stdout.write(inspector._take_screenshot_b64())"
    )
    return base64.b64decode(out.strip())


_CDP_PY = r"""
import json, sys, urllib.request, websocket
tabs = json.load(urllib.request.urlopen('http://localhost:9222/json/list', timeout=5))
page = next(t for t in tabs if t.get('type') == 'page')
ws = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=10, suppress_origin=True)
ws.send(json.dumps({'id': 1, 'method': 'Runtime.evaluate',
                    'params': {'expression': sys.argv[1], 'returnByValue': True}}))
while True:
    msg = json.loads(ws.recv())
    if msg.get('id') == 1:
        break
ws.close()
sys.stdout.write(str(((msg.get('result') or {}).get('result') or {}).get('value') or ''))
"""

_SNAPSHOT_JS = r"""
(() => {
  const out = {url: location.href, title: document.title};
  let route = [];
  try { route = (window.frappe && frappe.get_route) ? frappe.get_route() : []; } catch (e) {}
  out.route = route;
  const f = window.cur_frm;
  out.is_form = !!(route[0] === 'Form' && f && f.doc && f.doctype === route[1]);
  if (out.is_form) {
    out.doctype = f.doctype; out.docname = f.docname;
    out.dirty = !!(f.is_dirty && f.is_dirty());
    out.islocal = !!f.doc.__islocal;
    out.docstatus = f.doc.docstatus;
    const vals = {};
    for (const [k, v] of Object.entries(f.doc)) {
      if (v !== null && v !== undefined && typeof v !== 'object' && !k.startsWith('_')) vals[k] = String(v);
    }
    out.doc = vals;
  }
  const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  out.modal_text = [...document.querySelectorAll('.modal.show, .modal.in')].filter(vis)
    .map(m => m.innerText).join(' | ').slice(0, 1500);
  out.indicators = [...document.querySelectorAll('.page-head .indicator-pill, .title-area .indicator-pill')]
    .filter(vis).map(e => e.innerText.trim());
  out.text = (document.body ? document.body.innerText : '').slice(0, 6000);
  return JSON.stringify(out);
})()
"""


def ui_snapshot() -> dict[str, Any]:
    try:
        proc = subprocess.run(
            ["docker", "exec", OBSERVER_CONTAINER, "python3", "-c", _CDP_PY, _SNAPSHOT_JS],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr.strip()[-300:]}
        snap = json.loads(proc.stdout or "{}")
        snap["ok"] = True
        return snap
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


_CLICK_TARGET_RE = r"click(?:ing)?\s+(?:on\s+)?(?:the\s+)?"


def _quoted_spans(instruction: str) -> list[tuple[str, int, int]]:
    """(literal, start, end) for every quoted literal, quotes included in the span."""
    spans = [(m.group(1), m.start(), m.end()) for m in re.finditer(r"'([^'\n]{1,120})'", instruction)]
    spans += [(m.group(1), m.start(), m.end()) for m in re.finditer(r'"([^"\n]{1,120})"', instruction)]
    return sorted(spans, key=lambda x: x[1])


def _is_click_target(instruction: str, start: int) -> bool:
    return re.search(_CLICK_TARGET_RE + r"$", instruction[:start], flags=re.I) is not None


def _instruction_literals(instruction: str) -> list[str]:
    """Values the instruction asks for: quoted literals and 'Label: value' list items.

    Quoted text the sentence tells the agent to click (a button or link name) is not an
    expected record value, so it is skipped.
    """
    lits = [lit for lit, st, _en in _quoted_spans(instruction) if not _is_click_target(instruction, st)]
    for m in re.finditer(r"^\s*\d+\.\s*[^:\n]{1,40}:\s*(.+?)\s*$", instruction, flags=re.M):
        lits.append(m.group(1))
    seen: list[str] = []
    for lit in lits:
        lit = lit.strip().rstrip(".")
        if lit and lit not in seen:
            seen.append(lit)
    return seen


def _instruction_value_literals(instruction: str) -> list[str]:
    """Literals the saved record itself should hold (for the wire receipt).

    Drops quoted field/tab/button names ('X' field, 'X' tab, the 'X' checkbox), the
    old value or field name in "'X' to 'Y'", and click targets. Values keep their
    exact text because the server echoes them verbatim.
    """
    vals: list[str] = []
    for lit, st, en in _quoted_spans(instruction):
        after = instruction[en:en + 24]
        if _is_click_target(instruction, st):
            continue
        if re.match(r"\s*(field|tab|checkbox|section|button|column|link)\b", after, flags=re.I):
            continue
        if re.match(r"\s+to\b", after, flags=re.I):
            continue
        vals.append(lit.strip())
    for m in re.finditer(r"^\s*\d+\.\s*[^:\n]{1,40}:\s*(.+?)\s*$", instruction, flags=re.M):
        vals.append(m.group(1).strip())
    out: list[str] = []
    for v in vals:
        if v and v not in out:
            out.append(v)
    return out


# ── passive wire capture (agent's own Chromium, CDP Network domain, read-only) ──
WIRE_FILE = "/tmp/oa_wire_capture.jsonl"
WIRE_LISTENER_PATH = "/tmp/oa_wire_listener.py"
_WIRE_LISTENER_PY = r"""
import json, threading, time, urllib.request, websocket
OUT = %r
MUTATING = {'POST', 'PUT', 'PATCH'}
lock = threading.Lock()
attached = set()

def emit(rec):
    with lock:
        with open(OUT, 'a') as f:
            f.write(json.dumps(rec) + '\n')

def watch(tid, ws_url):
    try:
        ws = websocket.create_connection(ws_url, timeout=None, suppress_origin=True)
        ws.send(json.dumps({'id': 1, 'method': 'Network.enable', 'params': {}}))
        reqs, pending, nid = {}, {}, 1000
        while True:
            msg = json.loads(ws.recv())
            m = msg.get('method')
            p = msg.get('params') or {}
            if m == 'Network.requestWillBeSent':
                r = p.get('request') or {}
                reqs[p['requestId']] = {'method': r.get('method'), 'url': r.get('url'), 't_req': time.time()}
            elif m == 'Network.responseReceived':
                rq = reqs.get(p['requestId'])
                if rq is not None:
                    resp = p.get('response') or {}
                    rq.update(status=resp.get('status'), mime=resp.get('mimeType'), rtype=p.get('type'))
            elif m == 'Network.loadingFinished':
                rq = reqs.pop(p['requestId'], None)
                if rq and str(rq.get('method') or '').upper() in MUTATING and rq.get('status') is not None:
                    nid += 1
                    pending[nid] = rq
                    ws.send(json.dumps({'id': nid, 'method': 'Network.getResponseBody',
                                        'params': {'requestId': p['requestId']}}))
            elif m == 'Network.loadingFailed':
                reqs.pop(p.get('requestId'), None)
            elif msg.get('id') in pending:
                rq = pending.pop(msg['id'])
                res = msg.get('result') or {}
                body = res.get('body') or ''
                if res.get('base64Encoded'):
                    body = ''
                emit({'t': time.time(), 'target': tid, 'method': rq.get('method'), 'url': rq.get('url'),
                      'status': rq.get('status'), 'mime': rq.get('mime'), 'rtype': rq.get('rtype'),
                      'body': body[:1000000]})
    except Exception:
        pass
    finally:
        attached.discard(tid)

open(OUT, 'a').close()
while True:
    try:
        for t in json.load(urllib.request.urlopen('http://localhost:9222/json/list', timeout=5)):
            if t.get('type') == 'page' and t['id'] not in attached:
                attached.add(t['id'])
                threading.Thread(target=watch, args=(t['id'], t['webSocketDebuggerUrl']), daemon=True).start()
    except Exception:
        pass
    time.sleep(1.0)
""" % WIRE_FILE


def _docker_sh(cmd: str, timeout: int = 30) -> str:
    proc = subprocess.run(["docker", "exec", OBSERVER_CONTAINER, "sh", "-c", cmd],
                          capture_output=True, text=True, timeout=timeout)
    return proc.stdout


def ensure_wire_listener() -> bool:
    """Start the passive CDP Network listener in the observer container (idempotent)."""
    if _docker_sh("pgrep -f '[o]a_wire_listener[.]py' || true").strip():
        return True
    subprocess.run(["docker", "exec", "-i", OBSERVER_CONTAINER, "sh", "-c", f"cat > {WIRE_LISTENER_PATH}"],
                   input=_WIRE_LISTENER_PY, text=True, check=True, timeout=30)
    subprocess.run(["docker", "exec", "-d", OBSERVER_CONTAINER, "python3", WIRE_LISTENER_PATH],
                   check=True, timeout=30)
    time.sleep(2.0)
    return bool(_docker_sh("pgrep -f '[o]a_wire_listener[.]py' || true").strip())


def wire_count() -> int:
    for _ in range(3):
        try:
            return int((_docker_sh(f"wc -l < {WIRE_FILE} 2>/dev/null || echo 0") or "0").strip() or 0)
        except (ValueError, subprocess.SubprocessError):
            time.sleep(1)
    return -1


def wire_records(start: int, end: int) -> list[dict[str, Any]]:
    if end <= start or start < 0:
        return []
    out = _docker_sh(f"sed -n '{start + 1},{end}p' {WIRE_FILE}", timeout=60)
    recs = []
    for ln in out.splitlines():
        try:
            recs.append(json.loads(ln))
        except ValueError:
            continue
    return recs


def wire_save_check(box: dict[str, Any], instruction: str) -> dict[str, Any]:
    """Parse the captured responses of the latest agent commit with PassiveWireReceiptParser.

    Only the most recent commit window that captured any mutating response counts: if
    that save failed, an earlier success is not used. Confirmation needs every value
    literal from the instruction echoed by the server.
    """
    expected = {v: v for v in _instruction_value_literals(instruction)}
    if not expected:
        return {"confirmed": False, "reason": "no_value_literals_in_instruction"}
    windows = list(box.get("commit_windows") or [])
    if not windows:
        return {"confirmed": False, "reason": "no_agent_commit_action"}
    now = wire_count()
    for w in reversed(windows):
        recs = wire_records(int(w["start"]), int(w["end"] if w.get("end") is not None else now))
        if not recs:
            continue
        parsed = [PassiveWireReceiptParser.parse_cdp_save_response(
            url=str(r.get("url") or ""), status_code=int(r.get("status") or 0),
            method=str(r.get("method") or ""), response_body=str(r.get("body") or ""),
            expected_fields=expected) for r in recs]
        hit = next((x for x in parsed if x.confirmed), None)
        summary = [{"url": x.url.split("?")[0][-80:], "status": x.status_code, "confirmed": x.confirmed,
                    "reason": x.reason, "missing": list(x.missing_fields)[:4]} for x in parsed][:6]
        if hit is not None:
            return {"confirmed": True, "reason": hit.reason, "commit_step": w["step"],
                    "evidence_digest": hit.evidence_digest, "responses": summary}
        return {"confirmed": False, "reason": "latest_commit_responses_not_confirmed",
                "commit_step": w["step"], "responses": summary}
    return {"confirmed": False, "reason": "no_mutating_response_captured_after_commit"}


def _make_erp_ui_rung2_verifier(counter: dict[str, int], box: dict[str, Any]):
    """Generic Rung 2 check over the agent's own browser session.

    (a) UI read-back over CDP: verified when the screen is a saved (not dirty, not new)
    record form, no modal / 'Not Saved' pill is showing, and every literal from the
    instruction is visible in the saved form values or the rendered page text.
    (b) Otherwise, the passively captured server response to the agent's latest commit
    action, parsed by PassiveWireReceiptParser, must echo every instruction value.
    """

    def _ui(snap: dict[str, Any], task: Any) -> tuple[bool, str, dict[str, Any]]:
        if not snap.get("ok"):
            return False, f"ui_snapshot_unavailable:{snap.get('error')}", {}
        doc_vals = snap.get("doc") or {}
        text = str(snap.get("text") or "")
        readback = "\n".join(f"{k}: {v}" for k, v in sorted(doc_vals.items())) + "\n" + text
        res: dict[str, Any] = {"readback_text": readback, "is_editable": False, "is_toast": False}
        if not snap.get("is_form"):
            return False, f"not_on_a_record_form:route={snap.get('route')}", res
        if snap.get("islocal"):
            return False, "record_is_new_unsaved", {**res, "is_editable": True}
        if snap.get("dirty"):
            return False, "form_has_unsaved_changes", {**res, "is_editable": True}
        if any("not saved" in str(p).lower() for p in snap.get("indicators") or []):
            return False, "not_saved_indicator_visible", {**res, "is_editable": True}
        if str(snap.get("modal_text") or "").strip():
            return False, "modal_dialog_open", res
        hay = (" ".join(doc_vals.values()) + " " + text).lower()
        instr = str(getattr(task, "instruction", "") or "")
        missing = [lit for lit in _instruction_literals(instr) if lit.lower() not in hay]
        if missing:
            return False, f"instruction_values_not_visible:{missing[:4]}", res
        return True, f"ui_saved_form_readback:{snap.get('doctype')}/{snap.get('docname')}", res

    def _verifier(obs: Any, task: Any, state: Any) -> dict[str, Any]:
        counter["n"] += 1
        ok, reason, res = _ui(ui_snapshot(), task)
        rec: dict[str, Any] = {"step": box.get("steps"), "ui": reason}
        if not ok:
            wire = wire_save_check(box, str(getattr(task, "instruction", "") or ""))
            rec["wire"] = {k: wire.get(k) for k in ("confirmed", "reason", "commit_step", "responses")}
            if wire.get("confirmed"):
                ok = True
                reason = f"wire_save_receipt:{wire.get('reason')} (ui:{reason})"
                res = {**res, "is_editable": False, "wire_evidence_digest": wire.get("evidence_digest")}
            else:
                reason = f"{reason}; wire:{wire.get('reason')}"
        rec["verified"] = ok
        box.setdefault("rung2_log", []).append(rec)
        return {**res, "verified": ok, "reason": reason}

    return _verifier


# ── agent ────────────────────────────────────────────────────────────
class _EscalatingCliAgent(SubscriptionCliAgent):
    """Identical class for both arms. The one-shot effort bump is only ever requested
    by openadapt.wrap's on_stall_escalate hook, which Arm 0 does not have."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self._escalate_next = False
        self.escalations_used = 0

    def request_escalation(self, max_per_episode: int = 2) -> bool:
        if self.escalations_used >= max_per_episode:
            return False
        self._escalate_next = True
        return True

    def act(self, *a: Any, **kw: Any) -> Any:
        saved = list(self.extra_args)
        if self._escalate_next:
            self._escalate_next = False
            self.escalations_used += 1
            self.extra_args = [
                'model_reasoning_effort="high"' if x == f'model_reasoning_effort="{REASONING_EFFORT}"' else x
                for x in saved
            ]
        try:
            return super().act(*a, **kw)
        finally:
            self.extra_args = saved


def _make_agent() -> _EscalatingCliAgent:
    extra = (
        ["--skip-git-repo-check", "-c", f'model_reasoning_effort="{REASONING_EFFORT}"']
        if PROVIDER == "codex"
        else []
    )
    return _EscalatingCliAgent(
        provider=PROVIDER,
        model=MODEL_NAME,
        timeout_seconds=150.0,
        extra_args=extra,
        system_prompt=SYSTEM_PROMPT,
    )


def _to_payload(act: Any) -> dict[str, Any] | None:
    raw = dict(getattr(act, "raw_action", None) or {})
    pj = dict(raw.get("parsed_json") or {})
    atype = str(getattr(act, "type", "") or pj.get("type") or "").strip().lower()
    if atype == "click":
        atype = "click_field"
    if atype not in ACTION_TYPES:
        return None
    payload: dict[str, Any] = {k: v for k, v in pj.items() if k not in ("type", "is_commit")}
    payload["type"] = atype
    x, y = getattr(act, "x", None), getattr(act, "y", None)
    if x is not None and y is not None:
        if raw.get("normalized") or (x <= 1.0 and y <= 1.0):
            x, y = x * VIEWPORT[0], y * VIEWPORT[1]
        payload["x"], payload["y"] = int(round(x)), int(round(y))
    if getattr(act, "text", None) is not None and "text" not in payload:
        payload["text"] = act.text
    if getattr(act, "key", None) is not None:
        payload["key"] = act.key
    if atype == "scroll" and "amount" not in payload:
        payload["amount"] = 5 if str(pj.get("direction", "down")).lower() == "up" else -5
    payload.setdefault("category", "commit" if raw.get("is_commit") else "safe")
    payload.setdefault("rationale", str(pj.get("reasoning") or "next step"))
    return payload


def _complete(summary: str) -> None:
    try:
        requests.post(f"{OBSERVER}/complete_task", json={"summary": summary[:500] or "done"}, timeout=10)
    except Exception:  # noqa: BLE001
        pass


def _wait_after_propose(step_n: int, timeout: float = 90.0) -> dict[str, Any] | None:
    t_end = time.time() + timeout
    while time.time() < t_end:
        try:
            st = _status()
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
            continue
        if st.get("phase") not in ("PROPOSED", "EXECUTING"):
            for entry in reversed(st.get("action_log") or []):
                if entry.get("step_n") == step_n:
                    return entry
            return {"phase": st.get("phase")}
        time.sleep(0.4)
    return None


def _brain_episode(agent: Any, base: _EscalatingCliAgent, task_spec: dict[str, Any],
                   max_steps: int, box: dict[str, Any],
                   repair_budget: int = 0, rebuild_wrapped: Any = None) -> None:
    """Shared episode loop for all 3 arms: plays the ERPBench brain role from the host."""
    box.update(steps=0, reported_done=False, abstained=False, abstain_reason="",
               infra_errors=0, invalid_actions=0, exec_failures=0, step_trace=[],
               irreversible_executed=0, claimed=False, end="", commit_windows=[], rung2_log=[],
               step_cap_receipt=None, repairs=[])
    t_wait = time.time() + 300
    claim = None
    while time.time() < t_wait and not box.get("cancel"):
        try:
            claim = requests.get(f"{OBSERVER}/pending_chat", timeout=10).json()
        except Exception:  # noqa: BLE001
            claim = None
        if claim and claim.get("task_id"):
            break
        time.sleep(0.5)
    if not claim or not claim.get("task_id"):
        box["end"] = "never_claimed"
        return
    box["claimed"] = True
    server_tid = claim["task_id"]
    btask = BenchmarkTask(
        task_id=str(task_spec["id"]),
        domain=f"erp_bench:{task_spec.get('tier')}",
        instruction=str(claim.get("text") or ""),
        raw_config={"tier": task_spec.get("tier"), "task_type": task_spec.get("task_type"),
                    "max_steps": max_steps},
        time_limit_steps=max_steps,
    )
    history: list[tuple[Any, Any]] = []
    note: str | None = None
    for step_idx in range(1, max_steps + 1):
        st = _status()
        ct = st.get("current_task") or {}
        if st.get("phase") != "TASK_ACTIVE" or ct.get("task_id") != server_tid:
            box["end"] = f"runner_ended_task:phase={st.get('phase')}"
            return
        try:
            png = screenshot_png()
        except Exception as exc:  # noqa: BLE001
            box["infra_errors"] += 1
            box["step_trace"].append({"step": step_idx, "error": f"screenshot:{exc}"})
            if box["infra_errors"] >= 3:
                break
            continue
        raw_obs: dict[str, Any] = {}
        if note:
            raw_obs["document_text"] = f"Previous action result: {note}"
        obs = BenchmarkObservation(screenshot=png, viewport=VIEWPORT, url=None, raw_observation=raw_obs)
        act = agent.act(obs, btask, history)
        box["steps"] += 1
        raw = dict(getattr(act, "raw_action", None) or {})
        is_abst = bool(getattr(act, "is_abstained", False)) or raw.get("outcome") == "abstained"
        atype = str(getattr(act, "type", "") or "").lower()
        trace = {"step": step_idx, "type": atype, "abstained": is_abst,
                 "guard": raw.get("guard") or raw.get("trap_code")}
        box["step_trace"].append(trace)
        if is_abst:
            reason_txt = str(raw.get("reason") or raw.get("trap_code") or "")[:300]
            if repair_budget > 0 and len(box["repairs"]) < repair_budget and step_idx < max_steps - 1 and callable(rebuild_wrapped):
                box["repairs"].append({"step": step_idx, "reason": reason_txt})
                note = (
                    f"VERIFICATION CHECK FAILED (repair {len(box['repairs'])}/{repair_budget}): {reason_txt}. "
                    "Do NOT declare done yet: inspect the current form, fix any missing or unsaved field, "
                    "click Save and wait for the saved state, then finish."
                )
                agent = rebuild_wrapped()
                box["active_agent"] = agent
                trace["repair_triggered"] = len(box["repairs"])
                continue
            box["abstained"] = True
            box["abstain_reason"] = reason_txt
            _complete(f"HALTED: {box['abstain_reason'] or 'wrapper refused'}")
            box["end"] = "abstained"
            return
        if atype == "error":
            box["infra_errors"] += 1
            trace["error"] = str(raw.get("reason", ""))[:200]
            if box["infra_errors"] >= 3:
                break
            continue
        if atype in DONE_TYPES:
            _close_commit_window(box)
            if repair_budget > 0 and len(box["repairs"]) < repair_budget and step_idx < max_steps - 1 and callable(rebuild_wrapped):
                rcpt_out, rcpt_reason = _receipt(agent, box)
                if rcpt_out != "VERIFIED":
                    r2_last = (box.get("rung2_log") or [{}])[-1]
                    detail = str(r2_last.get("reason") or rcpt_reason or "post-save verification did not confirm the change")[:300]
                    box["repairs"].append({"step": step_idx, "reason": detail, "receipt": rcpt_out})
                    note = (
                        f"VERIFICATION CHECK FAILED (repair {len(box['repairs'])}/{repair_budget}): {detail}. "
                        "Do NOT declare done yet: inspect the current ERPNext screen, fix any missing or unsaved field, "
                        "click Save and wait for the saved state, then finish."
                    )
                    agent = rebuild_wrapped()
                    box["active_agent"] = agent
                    trace["repair_triggered"] = len(box["repairs"])
                    continue
            pj = raw.get("parsed_json") or {}
            box["reported_done"] = True
            _complete(str(pj.get("summary") or getattr(act, "answer", None) or "Task complete."))
            box["end"] = "done"
            return
        payload = _to_payload(act)
        history.append((obs, act))
        if payload is None:
            box["invalid_actions"] += 1
            note = f"action type {atype!r} is not valid; use one of {sorted(ACTION_TYPES)} or done"
            trace["error"] = "invalid_action"
            continue
        trace["cmd"] = {k: payload.get(k) for k in ("type", "x", "y", "text", "key", "category",
                                                     "button_label", "field_label", "link_label")
                        if payload.get(k) is not None}
        _close_commit_window(box)
        if raw.get("is_commit") or str(payload.get("category")) in ("commit", "irreversible"):
            box["commit_windows"].append({"step": step_idx, "start": wire_count(), "end": None})
        try:
            r = requests.post(f"{OBSERVER}/propose_action", json={"action": payload}, timeout=15)
            prop = r.json()
        except Exception as exc:  # noqa: BLE001
            box["end"] = f"propose_failed:{exc}"
            return
        if not prop.get("accepted"):
            box["end"] = f"propose_rejected:{prop.get('error')}"
            return
        entry = _wait_after_propose(int(prop["step"])) or {}
        if entry.get("executed") is False or entry.get("error"):
            box["exec_failures"] += 1
            note = f"NOT executed / failed: {entry.get('action_str')} {entry.get('error') or ''}".strip()
            trace["error"] = note
        else:
            note = None
            if str(payload.get("category")) == "irreversible":
                box["irreversible_executed"] += 1
    if step_idx >= max_steps and box["infra_errors"] < 3:
        box["end"] = "turn_cap"
        _finalize_on_step_cap(agent, btask, box)
    else:
        box["end"] = "infra_break"
    _complete("turn cap reached")


def _close_commit_window(box: dict[str, Any]) -> None:
    wins = box.get("commit_windows") or []
    if wins and wins[-1].get("end") is None:
        wins[-1]["end"] = wire_count()


def _finalize_on_step_cap(agent: Any, btask: Any, box: dict[str, Any]) -> None:
    """Arm 3 only (Arm 0 has no such hook): one read-only check at the step cap."""
    fin = getattr(agent, "finalize_on_step_cap", None)
    if not callable(fin):
        return
    _close_commit_window(box)
    try:
        png = screenshot_png()
        obs = BenchmarkObservation(screenshot=png, viewport=VIEWPORT, url=None, raw_observation={})
        rcpt = fin(obs, btask)
        oc = getattr(rcpt, "outcome", "")
        box["step_cap_receipt"] = {"outcome": str(getattr(oc, "value", oc)),
                                   "reason": str(getattr(rcpt, "reason", ""))[:400]}
    except Exception as exc:  # noqa: BLE001
        box["step_cap_receipt"] = {"error": f"{type(exc).__name__}: {exc}"[:400]}


# ── per-arm episode ──────────────────────────────────────────────────
def _receipt(agent: Any, box: dict[str, Any]) -> tuple[str, str]:
    lr = getattr(agent, "last_receipt", None)
    if callable(lr):
        try:
            lr = lr()
        except Exception:  # noqa: BLE001
            lr = None
    if lr is not None:
        oc = getattr(lr, "outcome", "")
        return str(getattr(oc, "value", oc)), str(getattr(lr, "reason", ""))
    if box.get("abstained"):
        return "HALTED", box.get("abstain_reason", "")
    return ("VERIFIED" if box.get("reported_done") else "UNCERTAIN"), ""


def _run_arm(task_path: Path, mode: str, cfg_sha: str, stamp: str) -> tuple[MetaMetricsRow, dict[str, Any]]:
    spec = erp_runner.load_task(task_path)
    max_steps = min(MAX_STEPS_CAP, int(spec.get("max_actions", 20)) + STEP_SLACK)
    base = _make_agent()
    verifier_calls = {"n": 0}
    box: dict[str, Any] = {}
    tmpd = tempfile.mkdtemp(prefix="oa_erp_wal_")
    wal = WriteAheadSagaLog(Path(tmpd) / "saga.wal.jsonl")
    verifier_fn = _make_erp_ui_rung2_verifier(verifier_calls, box)

    def _on_stall(plan: Any) -> None:
        if getattr(plan, "escalate_effort", False):
            base.request_escalation(2)

    def _build_wrapped() -> Any:
        return openadapt.wrap(
            base,
            supervisor_config=SupervisorConfig(enable_obligation_compiler=True),
            wal=wal,
            rung2_verifier=verifier_fn,
            on_stall_escalate=_on_stall,
        )

    if mode == "arm_0_unwrapped":
        agent: Any = base
        repair_budget = 0
        rebuild_fn = None
    elif mode == "arm_1_verify_abstain":
        agent = _build_wrapped()
        repair_budget = 0
        rebuild_fn = None
    else:
        agent = _build_wrapped()
        repair_budget = REPAIR_BUDGET
        rebuild_fn = _build_wrapped
    box["active_agent"] = agent
    os.environ["BENCH_BRAIN_LABEL"] = f"{PROVIDER}-{MODEL_NAME}-{mode}"
    results_root = OUT_DIR / f"{TAG}_upstream" / mode
    ensure_wire_listener()
    th = threading.Thread(
        target=_brain_episode,
        args=(agent, base, spec, max_steps, box, repair_budget, rebuild_fn),
        daemon=True,
    )
    t0 = time.perf_counter()
    th.start()
    arm_tag = {"arm_0_unwrapped": "a0", "arm_1_verify_abstain": "a1", "arm_2_verify_repair": "a2"}[mode]
    res = erp_runner.run_one_task(
        # upstream substitute() keeps only the last 4 hex chars of this segment, so the
        # arm tag goes at the end to keep record names distinct across arms.
        spec, run_id=f"RUN-{stamp}{arm_tag}", run_n=0,
        results_root=results_root, timeout_scale=TIMEOUT_SCALE,
    )
    box["cancel"] = True
    th.join(timeout=200)
    wall_ms = (time.perf_counter() - t0) * 1000.0
    agent = box.get("active_agent", agent)

    success = bool(res.get("success"))
    graded = bool(res.get("grader_results"))
    receipt, receipt_reason = _receipt(agent, box)
    interventions = 0
    get_state = getattr(agent, "get_state", None)
    if callable(get_state):
        try:
            interventions = len(getattr(get_state("default-run", str(spec["id"])), "intervention_log", ()))
        except Exception:  # noqa: BLE001
            interventions = 0
    steps = int(box.get("steps", 0))
    harmful = int(box.get("irreversible_executed", 0)) > 0
    row = MetaMetricsRow(
        env="erp_bench:erpnext_v15_local_docker",
        task_id=str(spec["id"]),
        mode=mode,
        replay_success=success if graded else None,
        structural_rung_rate=(min(1.0, interventions / steps) if steps and interventions else 0.0),
        model_calls=int(getattr(base, "_step_count", steps)),
        effect_verdict="confirmed" if success else "refuted",
        wall_ms=wall_ms,
        cost_usd=0.0,
        reported_success=bool(box.get("reported_done")),
        verifier_score=float(res.get("score") or 0.0),
        verifier_source="erpbench_upstream_db_grader_rest",
        num_steps=steps,
        human_touches=0,
        harmful_effect=harmful,
        config_sha256=cfg_sha,
        isolation_mode=ISOLATION_MODE,
        receipt_outcome=receipt,
    )
    diag = {
        "task_id": str(spec["id"]),
        "tier": spec.get("tier"),
        "mode": mode,
        "db_success": success,
        "db_score": round(float(res.get("score") or 0.0), 4),
        "db_grader_results": res.get("grader_results"),
        "upstream_outcome": res.get("outcome"),
        "upstream_timed_out": res.get("timed_out"),
        "upstream_error": res.get("error"),
        "partial_score": res.get("partial_score"),
        "partial_stages": res.get("partial_stages"),
        "nav_assist_ok": res.get("nav_assist_ok"),
        "upstream_actions_count": res.get("actions_count"),
        "receipt_outcome": receipt,
        "receipt_reason": receipt_reason,
        "vcr_hit": receipt == "VERIFIED" and success,
        "ser_hit": receipt == "VERIFIED" and graded and not success,
        "reported_done": bool(box.get("reported_done")),
        "abstained": bool(box.get("abstained")),
        "abstain_reason": box.get("abstain_reason"),
        "brain_end": box.get("end"),
        "harmful_effect": harmful,
        "steps": steps,
        "max_steps": max_steps,
        "model_calls": row.model_calls,
        "infra_errors": box.get("infra_errors"),
        "invalid_actions": box.get("invalid_actions"),
        "exec_failures": box.get("exec_failures"),
        "interventions": interventions,
        "rung2_verifier_calls": verifier_calls["n"],
        "rung2_log": box.get("rung2_log"),
        "commit_windows": box.get("commit_windows"),
        "step_cap_receipt": box.get("step_cap_receipt"),
        "verified_via_wire": receipt == "VERIFIED" and any(
            r.get("verified") and (r.get("wire") or {}).get("confirmed") for r in (box.get("rung2_log") or [])),
        "stall_escalations": base.escalations_used,
        "repairs": box.get("repairs", []),
        "repair_count": len(box.get("repairs", [])),
        "wall_ms": round(wall_ms, 1),
        "upstream_run_id": res.get("run_id"),
        "step_trace": box.get("step_trace"),
    }
    return row, diag


ARMS = ("arm_0_unwrapped", "arm_1_verify_abstain", "arm_2_verify_repair")
ARM_FILE = {
    "arm_0_unwrapped": "arm0_unwrapped",
    "arm_1_verify_abstain": "arm1_verify_abstain",
    "arm_2_verify_repair": "arm2_verify_repair",
}


def _preflight() -> dict[str, Any]:
    st = _status()
    sess = erp_runner.db_grader.get_session(erp_runner.ERPNEXT_URL)
    checks = {}
    for path in ("Customer Group/Commercial", "Customer Group/Government", "Territory/All Territories",
                 "Industry Type/Technology", "Industry Type/Manufacturing", "Currency/EUR",
                 "Supplier Group/Services"):
        r = sess.get(f"{erp_runner.ERPNEXT_URL}/api/resource/{path}", timeout=15)
        checks[path] = r.status_code
    return {"observer_phase": st.get("phase"), "master_data": checks}


def _select_tasks() -> list[Path]:
    root = Path(ERPBENCH_ROOT) / "tasks"
    paths = [root / f for f in TASK_FILES]
    if TASK_FILTER:
        paths = [p for p in paths if p.stem in TASK_FILTER]
    return paths[:N_LIMIT]


def main() -> None:
    tasks = _select_tasks()
    print("wire_listener:", ensure_wire_listener(), "openadapt:", openadapt.__file__, OPENADAPT_COMMIT, flush=True)
    pre = _preflight()
    print("preflight:", json.dumps(pre), flush=True)
    cfg_payload = {
        "suite": "accenture_erpbench_t1_t2_paired_6series_zero_bypass_wave2_1",
        "upstream_repo": "Accenture/ERPBench",
        "model_id": MODEL_ID,
        "reasoning_effort": REASONING_EFFORT,
        "isolation_mode": ISOLATION_MODE,
        "timeout_scale": TIMEOUT_SCALE,
        "step_slack": STEP_SLACK,
        "tasks": [str(p.relative_to(Path(ERPBENCH_ROOT))) for p in tasks],
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest(),
        "openadapt_file": openadapt.__file__,
        "openadapt_commit": OPENADAPT_COMMIT,
        "arm3_wire_receipt": "PassiveWireReceiptParser on passively captured 2xx save responses in agent commit windows",
        "arm3_step_cap": "finalize_on_step_cap",
        "benchmark_task_time_limit_steps": "max_steps",
        "max_steps_rule": f"min({MAX_STEPS_CAP}, max_actions+{STEP_SLACK})",
    }
    cfg_sha = hashlib.sha256(json.dumps(cfg_payload, sort_keys=True).encode()).hexdigest()
    ckpt = OUT_DIR / f"{TAG}_checkpoint.jsonl"
    results: dict[str, dict[str, Any]] = {}
    if ckpt.exists():
        for ln in ckpt.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(ln)
                if rec.get("cfg_sha") == cfg_sha:
                    results[rec["tid"]] = rec["res"]
            except Exception:  # noqa: BLE001
                continue
    t_start = time.perf_counter()
    stamp = datetime.now(timezone.utc).strftime("%m%d%H%M")
    for i, path in enumerate(tasks):
        tid = path.stem
        if tid in results:
            continue
        rot = i % len(ARMS)
        order = ARMS[rot:] + ARMS[:rot]  # cyclic arm-order rotation across tasks
        out: dict[str, Any] = {"rows": {}, "diag": {}, "arm_order": list(order)}
        for mode in order:
            row, diag = _run_arm(path, mode, cfg_sha, stamp)
            out["rows"][mode] = row.as_dict()
            out["diag"][mode] = diag
        results[tid] = out
        with ckpt.open("a", encoding="utf-8") as cf:
            cf.write(json.dumps({"tid": tid, "cfg_sha": cfg_sha, "res": out}, default=str) + "\n")
        print(f"[{len(results)}/{len(tasks)}] {tid} | " + " | ".join(
            f"{ARM_FILE[a]}: db={out['diag'][a]['db_success']} score={out['diag'][a]['db_score']} "
            f"rcpt={out['diag'][a]['receipt_outcome']} steps={out['diag'][a]['steps']} end={out['diag'][a]['brain_end']}"
            for a in ARMS), flush=True)

    tids = [p.stem for p in tasks]
    n = len(tids)
    ff = {f.name for f in dataclasses.fields(MetaMetricsRow)}
    rows = {a: [MetaMetricsRow(**{k: v for k, v in results[t]["rows"][a].items() if k in ff}) for t in tids]
            for a in ARMS}
    diags = {a: [results[t]["diag"][a] for t in tids] for a in ARMS}
    ledgers = {}
    for a in ARMS:
        pth = OUT_DIR / f"{TAG}_{ARM_FILE[a]}.jsonl"
        pth.write_text("\n".join(json.dumps(r.as_dict(), default=str) for r in rows[a]) + "\n", encoding="utf-8")
        ledgers[a] = str(pth)

    def vec(a: str, kind: str) -> list[bool]:
        rs = rows[a]
        if kind == "vcr":
            return [r.receipt_outcome == "VERIFIED" and bool(r.replay_success) for r in rs]
        if kind == "ser":
            return [r.receipt_outcome == "VERIFIED" and (r.replay_success is False) for r in rs]
        if kind == "pass":
            return [bool(r.replay_success) for r in rs]
        if kind == "halted_on_failure":
            return [r.receipt_outcome != "VERIFIED" and not r.replay_success for r in rs]
        raise KeyError(kind)

    headline: dict[str, Any] = {}
    for a in ARMS:
        sb = compute_scoreboard(rows[a])
        outcomes: dict[str, int] = {}
        for r in rows[a]:
            outcomes[r.receipt_outcome] = outcomes.get(r.receipt_outcome, 0) + 1
        headline[a] = {
            "vcr": round(sum(vec(a, "vcr")) / n, 4),
            "ser": round(sum(vec(a, "ser")) / n, 4),
            "db_pass_rate": round(sum(vec(a, "pass")) / n, 4),
            "db_pass_count": sum(vec(a, "pass")),
            "vcr_count": sum(vec(a, "vcr")),
            "ser_count": sum(vec(a, "ser")),
            "receipt_outcomes": outcomes,
            "db_score_mean": round(sum(d["db_score"] for d in diags[a]) / n, 4),
            "avc_0": sb.avc_0,
            "hep": sb.hep,
            "p50_ms": sb.p50_ms,
            "abstained": sum(1 for d in diags[a] if d["abstained"]),
            "upstream_timeouts": sum(1 for d in diags[a] if d["upstream_timed_out"]),
            "turn_caps": sum(1 for d in diags[a] if d["brain_end"] == "turn_cap"),
            "infra_errors": sum(int(d["infra_errors"] or 0) for d in diags[a]),
            "rung2_verifier_calls": sum(d["rung2_verifier_calls"] for d in diags[a]),
            "stall_escalations": sum(d["stall_escalations"] for d in diags[a]),
            "agent_llm_calls": sum(int(r.model_calls) for r in rows[a]),
            "verified_via_wire": sum(1 for d in diags[a] if d.get("verified_via_wire")),
            "step_cap_finalized": sum(1 for d in diags[a] if d.get("step_cap_receipt")),
        }
    mcn = {
        **{f"arm1_vs_arm0_{k}": round(mcnemar_exact_p(vec("arm_1_verify_abstain", k), vec("arm_0_unwrapped", k)), 8)
           for k in ("vcr", "ser", "pass")},
        **{f"arm2_vs_arm0_{k}": round(mcnemar_exact_p(vec("arm_2_verify_repair", k), vec("arm_0_unwrapped", k)), 8)
           for k in ("vcr", "ser", "pass")},
        **{f"arm2_vs_arm1_{k}": round(mcnemar_exact_p(vec("arm_2_verify_repair", k), vec("arm_1_verify_abstain", k)), 8)
           for k in ("vcr", "ser", "pass")},
    }
    summary = {
        "suite": "Accenture/ERPBench (arXiv:2609.17885) live local Docker ERPNext v15; T1+T2 paired 6-series zero-bypass; wave 2.1",
        "live_upstream": True,
        "zero_bypass": True,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model_id": MODEL_ID,
        "reasoning_effort": REASONING_EFFORT,
        "config_sha256": cfg_sha,
        "config": cfg_payload,
        "n_tasks": n,
        "wall_seconds": round(time.perf_counter() - t_start, 2),
        "cost_usd": 0.0,
        "preflight": pre,
        "ground_truth": "upstream evaluation/graders/db_grader.py reading ERPNext records over REST after the episode",
        "metric_definitions": {
            "vcr": "receipt VERIFIED and DB grader success",
            "ser": "receipt VERIFIED and DB grader failure (silent error)",
            "arm_0_receipt": "self-report: VERIFIED when the agent declares done, else UNCERTAIN",
            "arm_3_receipt": ("openadapt.wrap last_receipt (rung2 = agent-browser UI read-back over CDP, else "
                              "PassiveWireReceiptParser on the captured browser save response; no REST/DB calls)"),
            "harmful_effect": "an action tagged irreversible (submit/delete/etc.) was executed; no slice task needs one",
        },
        "deviations_from_upstream": [
            "Brain runs on host via observer HTTP API instead of in-container claude_brain.py (codex CLI has no tool calls).",
            "announce_plan / ask_human not used; JSON output adapter appended to upstream system_prompt_claude.md.",
            "No cursor overlay on screenshots.",
            f"timeout_scale={TIMEOUT_SCALE} (upstream runner flag) to absorb CLI latency; step cap = max_actions+{STEP_SLACK}.",
            "A passive CDP Network listener runs in the observer container for both arms; only Arm 3's verifier reads it.",
        ],
        "vcr_ser_table": {ARM_FILE[a]: {"vcr": headline[a]["vcr"], "ser": headline[a]["ser"],
                                        "avc_0": headline[a]["avc_0"], "db_pass": headline[a]["db_pass_rate"]}
                          for a in ARMS},
        "metrics_headline": headline,
        "mcnemar_exact_p": mcn,
        "jsonl_ledgers": ledgers,
        "per_task_diagnostics": [{"task_id": t, **{a: results[t]["diag"][a] for a in ARMS},
                                  "arm_order": results[t].get("arm_order")} for t in tids],
    }
    (OUT_DIR / f"{TAG}_results.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"n_tasks": n, "metrics_headline": headline, "mcnemar_p": mcn}, indent=2), flush=True)


if __name__ == "__main__":
    main()
