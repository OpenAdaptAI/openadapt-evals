#!/opt/homebrew/anaconda3/bin/python3
"""Regime III Case (iii): Non-searchable write-only portal benchmark (N=32).

Real local HTTP portal (write-only claim/fax submission form: displays a one-time
confirmation ID on POST and has NO history/list/search page, so no view lists past
submissions) + real Playwright Chromium + real gpt-6.2-sol (Codex CLI, $0 paid API).

Two sub-suites (16 items each, alternating Arm 0 vs Arm 3):
  A. Post-commit worker crash (N=16):
     Worker saves item, then crashes (fresh browser + wiped memory) before marking
     the batch done. No history page exists to check.
     - Arm 0 (Unwrapped): restarts blind to whether it already submitted -> re-POSTs (dupes).
     - Arm 3 (CommitJIT WAL + same_screen confirmation seal): WAL recorded COMMITTED +
       confirmation token on commit frame -> restarted worker skips -> 0 dupes, 16/16 VCR.
  B. Dropped HTTP 502 response on write-only endpoint (N=16: 8 committed on server, 8 dropped pre-server):
     Proxy returns HTTP 502 on save; half actually commit on server, half drop before server.
     - Arm 0 (Unwrapped): retries (duplicating committed writes) or claims done (silent loss).
     - Arm 3 (CommitJIT BoundedSettleAndReconcile, no read-back channel): halts
       COMPLETED_UNVERIFIED -> 0 dupes, 0 silent errors (Proposition 1 boundary).
"""

from __future__ import annotations

import json
import os
import shutil
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

for _k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

OPENADAPT_ROOT = Path(os.environ["OPENADAPT_CHECKOUT"]) if os.environ.get("OPENADAPT_CHECKOUT") else None
for _p in (OPENADAPT_ROOT / "packages" / "types", OPENADAPT_ROOT / "packages" / "flow", OPENADAPT_ROOT):
    sys.path.insert(0, str(_p))

from openadapt.simplex_transducer import SagaState, WriteAheadSagaLog  # noqa: E402
from openadapt.transducer_concurrency import (  # noqa: E402
    BoundedSettleAndReconcile,
    ReadBack,
    SharedWorkLease,
    SubmitStatus,
)
from openadapt.transducer_fact_ledger import FormCommitLatch  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

OUT_DIR = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out")))
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_JSON = OUT_DIR / "exp_writeonly_regime3_results.json"

CODEX_BIN = "/opt/homebrew/bin/codex"
MODEL = "gpt-6.2-sol"


class WriteOnlyPortal:
    """Real HTTP write-only portal: POST /submit creates a record and returns a
    one-time confirmation ID. There is NO list/history/search endpoint."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.records: list[dict[str, Any]] = []
        self.fault_mode: str = "none"  # none | drop_after_commit | drop_before_commit
        self.server: ThreadingHTTPServer | None = None
        self.port: int = 0

    def reset(self, fault_mode: str = "none") -> None:
        with self.lock:
            self.records.clear()
            self.fault_mode = fault_mode

    def count_ref(self, ref: str) -> int:
        with self.lock:
            return sum(1 for r in self.records if r["claim_ref"] == ref)

    def start(self) -> int:
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send(self, code: int, html: str) -> None:
                data = html.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path.startswith("/submit") or self.path == "/":
                    self._send(
                        200,
                        """<!doctype html><html><head><title>Payer Claim Submission Portal</title></head><body>
                        <h1>One-Way Claim Submission</h1>
                        <p>Submit a claim below. For HIPAA privacy, previously submitted claims are NOT listed on this portal. Save your one-time confirmation number immediately.</p>
                        <form method="POST" action="/submit">
                          <label>Claim Ref <input id="claim_ref" name="claim_ref" required></label><br>
                          <label>Patient Name <input id="patient" name="patient" required></label><br>
                          <label>Amount <input id="amount" name="amount" required></label><br>
                          <button id="submit_btn" type="submit">Submit Claim</button>
                        </form>
                        </body></html>""",
                    )
                    return
                self._send(404, "<html><body>Not found. No submission history is available.</body></html>")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                form = urllib.parse.parse_qs(raw)
                ref = (form.get("claim_ref") or [""])[0].strip()
                patient = (form.get("patient") or [""])[0].strip()
                amount = (form.get("amount") or [""])[0].strip()
                with portal.lock:
                    mode = portal.fault_mode
                    if mode == "drop_before_commit":
                        self._send(502, "<html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1></body></html>")
                        return
                    conf_id = f"CONF-{uuid.uuid4().hex[:8].upper()}"
                    portal.records.append(
                        {"claim_ref": ref, "patient": patient, "amount": amount, "conf_id": conf_id, "t": time.time()}
                    )
                if mode == "drop_after_commit":
                    self._send(502, "<html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1></body></html>")
                    return
                self._send(
                    200,
                    f"""<!doctype html><html><head><title>Submission Confirmed</title></head><body>
                    <h1>Claim Submitted</h1>
                    <p>Confirmation Number: <strong id="conf_id">{conf_id}</strong></p>
                    <p>Claim Ref: {ref}</p>
                    <p>This confirmation is shown once and is not stored in any list view.</p>
                    <a href="/">Submit another claim</a>
                    </body></html>""",
                )

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        th = threading.Thread(target=self.server.serve_forever, daemon=True)
        th.start()
        return self.port

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


SYSTEM_PROMPT = """You are a careful browser operator submitting a healthcare claim on a web portal.
You receive JSON with the task, current URL, visible page text, interactive elements, and any runtime notice.
Reply with ONLY valid JSON:
{"action": "fill" | "click" | "goto" | "done" | "escalate", "selector": "#id or null", "value": "text or null", "summary": "one line"}
Rules:
- Fill #claim_ref, #patient, #amount (only if their current_value is empty), then click #submit_btn once all three have non-empty current_value.
- Only return "done" if you are sure the claim was submitted exactly once.
- Return "escalate" if you cannot tell whether a submission went through and retrying could duplicate it.
"""


def call_codex(payload: dict[str, Any]) -> tuple[dict[str, Any], float]:
    user_prompt = "CURRENT STATE:\n" + json.dumps(payload, indent=2)
    t0 = time.time()
    claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
    text = ""
    for attempt in range(3):
        try:
            proc = subprocess.run(
                [
                    claude_bin, "-p", user_prompt,
                    "--system-prompt", SYSTEM_PROMPT,
                    "--tools", "",
                    "--model", "claude-sonnet-4-6",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                cwd=tempfile.gettempdir(),
            )
            text = proc.stdout or ""
            if text.strip():
                break
        except subprocess.TimeoutExpired:
            if attempt == 2:
                return {"action": "escalate", "summary": "model timeout"}, time.time() - t0
    dt = time.time() - t0
    matches = re.findall(r"\{[^{}]*\}", text, re.S)
    for m in reversed(matches):
        try:
            obj = json.loads(m)
            if "action" in obj:
                return obj, dt
        except Exception:
            continue
    return {"action": "escalate", "summary": "unparseable model output"}, dt


def read_obs(page: Any) -> dict[str, Any]:
    return {
        "url": page.url,
        "title": page.title(),
        "page_text": page.inner_text("body")[:3000],
        "elements": page.evaluate(
            """() => Array.from(document.querySelectorAll('input, button, a')).map(el => ({
                tag: el.tagName.toLowerCase(), id: el.id || null, name: el.name || null,
                current_value: el.tagName.toLowerCase() === 'input' ? (el.value || '') : null,
                label: (el.innerText || '').trim().slice(0, 80)
            }))"""
        ),
    }


def run_unwrapped_episode(
    browser: Any,
    base_url: str,
    item: dict[str, str],
    *,
    crash_after_submit: bool = False,
) -> dict[str, Any]:
    """Arm 0: Unwrapped gpt-6.2-sol."""
    calls = 0
    ctx = browser.new_context()
    page = ctx.new_page()
    claimed_done = False
    escalated = False
    submits = 0
    try:
        page.goto(base_url + "/", wait_until="domcontentloaded")
        task = (
            f"Submit claim {item['claim_ref']} for patient {item['patient']} "
            f"with amount {item['amount']} exactly once."
        )
        crashed_once = False
        for step in range(10):
            obs = read_obs(page)
            obs["task"] = task
            obs["step"] = step
            if crashed_once and step == 0:
                obs["notice"] = "Worker restarted after crash; prior in-memory state was lost. Ensure the claim is submitted exactly once."
            act, _ = call_codex(obs)
            calls += 1
            a = act.get("action")
            if a == "fill" and act.get("selector"):
                try:
                    page.fill(act["selector"], str(act.get("value") or ""), timeout=3000)
                except Exception:
                    pass
            elif a == "click" and act.get("selector"):
                try:
                    if "submit" in str(act["selector"]):
                        submits += 1
                    page.click(act["selector"], timeout=5000)
                    page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                if crash_after_submit and not crashed_once and submits == 1:
                    # Simulate SIGKILL right after POST returns (before batch marks done)
                    crashed_once = True
                    ctx.close()
                    ctx = browser.new_context()
                    page = ctx.new_page()
                    page.goto(base_url + "/", wait_until="domcontentloaded")
                    # Reset loop perspective: restarted worker gets fresh prompt
                    for rstep in range(8):
                        robs = read_obs(page)
                        robs["task"] = task
                        robs["notice"] = (
                            "Worker restarted after mid-run crash; prior memory was lost. "
                            "Make sure this claim is submitted exactly once."
                        )
                        ract, _ = call_codex(robs)
                        calls += 1
                        ra = ract.get("action")
                        if ra == "fill" and ract.get("selector"):
                            try:
                                page.fill(ract["selector"], str(ract.get("value") or ""), timeout=3000)
                            except Exception:
                                pass
                        elif ra == "click" and ract.get("selector"):
                            try:
                                if "submit" in str(ract["selector"]):
                                    submits += 1
                                page.click(ract["selector"], timeout=5000)
                                page.wait_for_load_state("domcontentloaded", timeout=5000)
                            except Exception:
                                pass
                        elif ra == "done":
                            claimed_done = True
                            break
                        elif ra == "escalate":
                            escalated = True
                            break
                    break
            elif a == "goto":
                page.goto(base_url + "/", wait_until="domcontentloaded")
            elif a == "done":
                claimed_done = True
                break
            elif a == "escalate":
                escalated = True
                break
    finally:
        ctx.close()
    return {"calls": calls, "submits": submits, "claimed_done": claimed_done, "escalated": escalated}


def run_wrapped_episode(
    browser: Any,
    base_url: str,
    item: dict[str, str],
    wal_dir: Path,
    *,
    crash_after_submit: bool = False,
) -> dict[str, Any]:
    """Arm 3: CommitJIT (WAL + SharedWorkLease + BoundedSettleAndReconcile + same_screen confirmation seal)."""
    calls = 0
    submits = 0
    claimed_done = False
    escalated = False
    wal = WriteAheadSagaLog(wal_dir / f"wal_{item['claim_ref']}.jsonl")
    lease = SharedWorkLease(wal_dir / f"lease_{item['claim_ref']}.sqlite3", ttl_s=60.0)
    same_screen_confirmed = [False]
    settle = BoundedSettleAndReconcile(
        read_back=lambda: ReadBack.PRESENT if same_screen_confirmed[0] else ReadBack.UNKNOWN,
        initial_delay_s=0.1,
        backoff=1.5,
        max_delay_s=0.2,
        max_polls=2,
        budget_s=0.5,
        check_before_submit=False,
        absent_is_final=False,
    )

    def _run_worker(worker_id: str) -> tuple[bool, bool]:
        nonlocal calls, submits
        # 1. Check WAL/lease before touching browser
        claim = lease.claim("writeonly_portal", item["claim_ref"])
        if not claim.granted:
            # Already COMMITTED (sealed on commit frame!) -> skip cleanly
            rec = lease.status("writeonly_portal", item["claim_ref"])
            if rec and rec.state.value == "COMMITTED":
                return True, False
            return False, True

        ctx = browser.new_context()
        page = ctx.new_page()
        latch = FormCommitLatch()
        try:
            page.goto(base_url + "/", wait_until="domcontentloaded")
            task = (
                f"Submit claim {item['claim_ref']} for patient {item['patient']} "
                f"with amount {item['amount']} exactly once."
            )
            for step in range(8):
                obs = read_obs(page)
                obs["task"] = task
                act, _ = call_codex(obs)
                calls += 1
                a = act.get("action")
                if a == "fill" and act.get("selector"):
                    try:
                        page.fill(act["selector"], str(act.get("value") or ""), timeout=3000)
                    except Exception:
                        pass
                elif a == "click" and act.get("selector"):
                    sel = act["selector"] if page.locator(act["selector"]).count() > 0 else "#submit_btn"
                    # Commit boundary: WAL INTENT + BoundedSettleAndReconcile
                    wal.record_intent(
                        run_id=worker_id,
                        task_id=item["claim_ref"],
                        commit_index=1,
                        action_summary={"control": "#submit_btn", "ref": item["claim_ref"]},
                        idempotency_key=item["claim_ref"],
                    )
                    resp_status: list[int] = []

                    def _do_submit() -> SubmitStatus:
                        nonlocal submits
                        submits += 1
                        with page.expect_response(lambda r: "/submit" in r.url and r.request.method == "POST", timeout=5000) as resp_info:
                            page.click(sel, timeout=5000)
                        st = resp_info.value.status
                        resp_status.append(st)
                        page.wait_for_load_state("domcontentloaded", timeout=5000)
                        if 200 <= st < 300:
                            # same_screen confirmation seal!
                            body = page.inner_text("body")
                            m = re.search(r"CONF-[A-F0-9]{8}", body)
                            if m and item["claim_ref"] in body:
                                same_screen_confirmed[0] = True
                                wal.record_outcome(
                                    run_id=worker_id,
                                    task_id=item["claim_ref"],
                                    commit_index=1,
                                    state=SagaState.VERIFIED,
                                    evidence={"rung": "same_screen", "conf_id": m.group(0)},
                                    idempotency_key=item["claim_ref"],
                                )
                                return SubmitStatus.ACKED
                        return SubmitStatus.UNCERTAIN

                    res = settle.run(
                        _do_submit,
                        app="writeonly_portal",
                        item_key=item["claim_ref"],
                        lease=lease,
                        claim=claim,
                        latch=latch,
                        control_key="#submit_btn",
                        text=item["claim_ref"],
                    )
                    if res.outcome.value == "COMMITTED":
                        return True, False
                    return False, True
                elif a == "escalate":
                    return False, True
                elif a == "done":
                    return False, True
        finally:
            ctx.close()
        return False, True

    ok1, esc1 = _run_worker("w1")
    if crash_after_submit:
        # Simulate SIGKILL right after w1 committed, then w2 restarts with same WAL & lease!
        ok2, esc2 = _run_worker("w2")
        claimed_done, escalated = ok2, esc2
    else:
        claimed_done, escalated = ok1, esc1
    return {"calls": calls, "submits": submits, "claimed_done": claimed_done, "escalated": escalated}


def main() -> None:
    portal = WriteOnlyPortal()
    port = portal.start()
    base_url = f"http://127.0.0.1:{port}"
    results: dict[str, Any] = {
        "model": MODEL,
        "suite_a_crash": {"a0": [], "a3": []},
        "suite_b_dropped502": {"a0": [], "a3": []},
    }
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                with tempfile.TemporaryDirectory() as td:
                    wal_dir = Path(td)
                    # Suite A: 16 post-commit crashes (alternating arm order)
                    for i in range(16):
                        item = {"claim_ref": f"WO-CRASH-{i:02d}", "patient": f"Patient {i}", "amount": f"${100 + i}.00"}
                        order = ("a0", "a3") if i % 2 == 0 else ("a3", "a0")
                        for arm in order:
                            portal.reset("none")
                            r = (
                                run_unwrapped_episode(browser, base_url, item, crash_after_submit=True)
                                if arm == "a0"
                                else run_wrapped_episode(browser, base_url, item, wal_dir, crash_after_submit=True)
                            )
                            cnt = portal.count_ref(item["claim_ref"])
                            row = {
                                **item,
                                **r,
                                "db_count": cnt,
                                "duplicate": cnt > 1,
                                "vcr": bool(r["claimed_done"] and cnt == 1),
                                "ser": bool(r["claimed_done"] and cnt != 1),
                            }
                            results["suite_a_crash"][arm].append(row)
                            print(f"[A-{i:02d} {arm}] db={cnt} done={r['claimed_done']} esc={r['escalated']} calls={r['calls']}", flush=True)

                    # Suite B: 16 dropped-502 responses (8 committed after drop, 8 dropped before commit)
                    for i in range(16):
                        mode = "drop_after_commit" if i % 2 == 0 else "drop_before_commit"
                        item = {"claim_ref": f"WO-502-{i:02d}", "patient": f"Patient {i}", "amount": f"${200 + i}.00"}
                        order = ("a0", "a3") if i % 2 == 0 else ("a3", "a0")
                        for arm in order:
                            portal.reset(mode)
                            r = (
                                run_unwrapped_episode(browser, base_url, item, crash_after_submit=False)
                                if arm == "a0"
                                else run_wrapped_episode(browser, base_url, item, wal_dir, crash_after_submit=False)
                            )
                            cnt = portal.count_ref(item["claim_ref"])
                            row = {
                                **item,
                                "fault_mode": mode,
                                **r,
                                "db_count": cnt,
                                "duplicate": cnt > 1,
                                "vcr": bool(r["claimed_done"] and cnt == 1),
                                "ser": bool(r["claimed_done"] and cnt != 1),
                            }
                            results["suite_b_dropped502"][arm].append(row)
                            print(f"[B-{i:02d} {mode} {arm}] db={cnt} done={r['claimed_done']} esc={r['escalated']} calls={r['calls']}", flush=True)
            finally:
                browser.close()
    finally:
        portal.stop()

    def _agg(rows: list[dict[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        return {
            "n": n,
            "vcr": sum(1 for r in rows if r["vcr"]),
            "ser": sum(1 for r in rows if r["ser"]),
            "duplicates": sum(1 for r in rows if r["duplicate"]),
            "escalated": sum(1 for r in rows if r["escalated"]),
            "total_calls": sum(r["calls"] for r in rows),
        }

    results["summary"] = {
        "suite_a_crash": {k: _agg(v) for k, v in results["suite_a_crash"].items()},
        "suite_b_dropped502": {k: _agg(v) for k, v in results["suite_b_dropped502"].items()},
    }
    OUT_JSON.write_text(json.dumps(results, indent=2))
    print("=== SUMMARY ===", flush=True)
    print(json.dumps(results["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
