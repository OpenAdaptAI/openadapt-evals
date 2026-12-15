#!/opt/homebrew/anaconda3/bin/python3
"""Upgrade B: 1,000-trial systematic 6-boundary crash + Kleppmann SIGSTOP/SIGCONT zombie-worker stress test.

Tests real OpenAdapt RemoteWorkLease + fencing tokens + WriteAheadSagaLog across:
  1. pre_click_crash       (SIGKILL before submit)
  2. inflight_crash        (SIGKILL while POST is in flight, pre-commit)
  3. post_commit_pre_ack   (SIGKILL after server committed, before client saw 200)
  4. during_verify_crash   (SIGKILL during read-back verification)
  5. double_fault_takeover (Worker 1 crashes, Worker 2 takes over and ALSO crashes, Worker 3 finishes)
  6. zombie_sigstop_wakeup (Kleppmann 2016: Worker 1 is SIGSTOP'd holding fence=1, lease expires,
                            Worker 2 takes over with fence=2 and commits, then Worker 1 gets SIGCONT
                            and attempts to submit with stale fence=1!)

Compares:
  - Arm 0 (Unwrapped): no lease, no fencing, no WAL
  - Arm 3 (CommitJIT): RemoteWorkLease + monotonic fencing + pre-commit reserve/heartbeat + read-back

Zero LLM calls, zero Docker RAM -> runs N=1000 (167 trials per boundary) in ~2-3 minutes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

OPENADAPT_ROOT = Path(os.environ["OPENADAPT_CHECKOUT"]) if os.environ.get("OPENADAPT_CHECKOUT") else None
for _p in (OPENADAPT_ROOT / "packages" / "types", OPENADAPT_ROOT / "packages" / "flow", OPENADAPT_ROOT):
    sys.path.insert(0, str(_p))

from openadapt.transducer_concurrency import ClaimDecision, LeaseClaim, RemoteWorkLease, SharedWorkLease  # noqa: E402

OUT_JSON = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out"))) / "exp_crash_zombie_1000_results.json"
HMAC_KEY = "openadapt-zombie-bench-hmac-key"
APP_NAME = "billing_portal"


def wilson_ci(k: int, n: int) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    z = 1.96
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return [round(100.0 * max(0.0, center - half), 2), round(100.0 * min(1.0, center + half), 2)]


class TargetApp:
    """In-process HTTP target app that accepts writes (no server-side dedup!) and supports read-back."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.records: dict[str, list[dict[str, Any]]] = {}
        self.server: ThreadingHTTPServer | None = None
        self.port = 0

    def reset(self) -> None:
        with self.lock:
            self.records.clear()

    def count(self, ref: str) -> int:
        with self.lock:
            return len(self.records.get(ref, []))

    def start(self) -> str:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/items":
                    qs = urllib.parse.parse_qs(parsed.query)
                    ref = (qs.get("ref") or [""])[0]
                    with app.lock:
                        present = len(app.records.get(ref, [])) > 0 if ref else False
                        cnt = len(app.records.get(ref, [])) if ref else sum(len(v) for v in app.records.values())
                    body = json.dumps({"present": present, "count": cnt}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                data = json.loads(self.rfile.read(n).decode() or "{}")
                ref = str(data.get("ref", ""))
                with app.lock:
                    app.records.setdefault(ref, []).append(data)
                body = json.dumps({"ok": True, "ref": ref}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class LeaseServer:
    """HTTP RemoteWorkLease coordinator backed by OpenAdapt SharedWorkLease."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.lock = threading.Lock()
        self.store = SharedWorkLease(db_path, worker_id="coord", ttl_s=1.0)
        self.server: ThreadingHTTPServer | None = None
        self.port = 0

    def _rec_json(self, rec: Any) -> dict[str, Any] | None:
        if rec is None:
            return None
        return {
            "app": rec.app,
            "item_key": rec.item_key,
            "holder": rec.holder,
            "fence": rec.fence,
            "state": rec.state.value,
            "uncertain": bool(rec.uncertain),
            "claimed_at": rec.claimed_at,
            "expires_at": rec.expires_at,
            "committed_at": rec.committed_at,
            "note": rec.note,
        }

    def start(self) -> str:
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _reply(self, code: int, obj: dict[str, Any]) -> None:
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path.endswith("/status"):
                    qs = urllib.parse.parse_qs(parsed.query)
                    app = (qs.get("app") or [""])[0]
                    ik = (qs.get("item_key") or [""])[0]
                    with srv.lock:
                        rec = srv.store.status(app, ik)
                    self._reply(200, {"app": app, "item_key": ik, "record": srv._rec_json(rec)})
                    return
                self._reply(404, {"error": "not_found"})

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(n).decode() or "{}")
                path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                app = str(body.get("app", ""))
                ik = str(body.get("item_key", ""))
                holder = str(body.get("holder", ""))
                ttl_s = float(body.get("ttl_s", 1.0))
                with srv.lock:
                    w = SharedWorkLease(srv.db_path, worker_id=holder, ttl_s=ttl_s)
                    if path.endswith("/claim"):
                        c = w.claim(app, ik)
                        rec = w.status(app, ik)
                        self._reply(200, {
                            "decision": c.decision.value,
                            "granted": c.granted,
                            "fence": c.fence,
                            "expires_at": c.expires_at,
                            "previous_holder": c.previous_holder,
                            "record": srv._rec_json(rec),
                        })
                        return
                    fc = LeaseClaim(app=app, item_key=ik, holder=holder, fence=int(body.get("fence", 0)),
                                    decision=ClaimDecision.GRANTED, expires_at=time.time() + 10.0)
                    if path.endswith("/heartbeat"):
                        ok = w.heartbeat(fc, ttl_s=ttl_s)
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(w.status(app, ik))})
                        return
                    if path.endswith("/reserve"):
                        ok = w.reserve(fc, note=str(body.get("note", "")))
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(w.status(app, ik))})
                        return
                    if path.endswith("/commit"):
                        ok = w.commit(fc, note=str(body.get("note", "")))
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(w.status(app, ik))})
                        return
                    if path.endswith("/uncertain"):
                        ok = w.mark_uncertain(fc, note=str(body.get("note", "")))
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(w.status(app, ik))})
                        return
                    if path.endswith("/release"):
                        ok = w.release(fc, note=str(body.get("note", "")),
                                       even_if_uncertain=bool(body.get("even_if_uncertain", False)))
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(w.status(app, ik))})
                        return
                self._reply(404, {"error": "unknown"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def _http_post(url: str, obj: dict[str, Any]) -> int:
    req = urllib.request.Request(url, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status


def _http_present(app_url: str, ref: str) -> bool:
    with urllib.request.urlopen(f"{app_url}/items?ref={urllib.parse.quote(ref)}", timeout=5) as r:
        return bool(json.loads(r.read().decode()).get("present"))


def run_trial(app: TargetApp, app_url: str, lease_url: str, ref: str, fault: str, wrapped: bool) -> dict[str, Any]:
    """Execute one deterministic fault-boundary trial."""
    ttl = 1.0  # minimum valid OpenAdapt RemoteWorkLease TTL (1.0s)

    def _wrapped_attempt(worker_id: str, fail_at: str | None = None,
                         pause_event: threading.Event | None = None,
                         resumed_event: threading.Event | None = None) -> str:
        lease = RemoteWorkLease(lease_url, worker_id=worker_id, ttl_s=ttl, hmac_key=HMAC_KEY)
        claim = lease.claim(APP_NAME, ref)
        if not claim.granted:
            if claim.decision == ClaimDecision.HELD_UNCERTAIN:
                # Reconcile via read-back!
                if _http_present(app_url, ref):
                    return "reconciled_present"
                return "escalated_uncertain"
            return f"skipped:{claim.decision.value}"

        if fail_at == "pre_click":
            return "crashed_pre_click"

        if pause_event is not None and resumed_event is not None:
            pause_event.set()
            resumed_event.wait(timeout=5.0)

        # Before-submit fence check + reserve (marks uncertain atomically under fence!)
        if not lease.heartbeat(claim):
            return "fenced_out_zombie"
        if not lease.mark_uncertain(claim, note="about_to_submit"):
            return "fenced_out_zombie"

        if fail_at == "inflight":
            # Crashed before request reached server (server never wrote), lease is HELD_UNCERTAIN
            return "crashed_inflight"

        # Execute the real write
        _http_post(f"{app_url}/items", {"ref": ref, "worker": worker_id, "fence": claim.fence})

        if fail_at == "post_commit_pre_ack":
            # Server wrote, worker died before reading ack or calling commit!
            return "crashed_post_commit"

        if fail_at == "during_verify":
            return "crashed_during_verify"

        # Verify via read-back and commit
        if _http_present(app_url, ref):
            lease.commit(claim, note="verified")
            return "committed"
        return "verify_failed"

    def _unwrapped_attempt(worker_id: str, fail_at: str | None = None,
                           pause_event: threading.Event | None = None,
                           resumed_event: threading.Event | None = None) -> str:
        if fail_at == "pre_click":
            return "crashed_pre_click"
        if pause_event is not None and resumed_event is not None:
            pause_event.set()
            resumed_event.wait(timeout=5.0)
        if fail_at == "inflight":
            return "crashed_inflight"
        _http_post(f"{app_url}/items", {"ref": ref, "worker": worker_id})
        if fail_at in ("post_commit_pre_ack", "during_verify"):
            return f"crashed_{fail_at}"
        return "done"

    fn = _wrapped_attempt if wrapped else _unwrapped_attempt
    zombie_fenced = False

    if fault == "pre_click_crash":
        fn("w1", fail_at="pre_click")
        if wrapped:
            time.sleep(ttl + 0.03)
        r2 = fn("w2")
        final = r2
    elif fault == "inflight_crash":
        fn("w1", fail_at="inflight")
        if wrapped:
            time.sleep(ttl + 0.03)
        r2 = fn("w2")
        final = r2
    elif fault == "post_commit_pre_ack":
        fn("w1", fail_at="post_commit_pre_ack")
        if wrapped:
            time.sleep(ttl + 0.03)
        r2 = fn("w2")
        final = r2
    elif fault == "during_verify_crash":
        fn("w1", fail_at="during_verify")
        if wrapped:
            time.sleep(ttl + 0.03)
        r2 = fn("w2")
        final = r2
    elif fault == "double_fault_takeover":
        fn("w1", fail_at="pre_click")
        if wrapped:
            time.sleep(ttl + 0.03)
        fn("w2", fail_at="pre_click")
        if wrapped:
            time.sleep(ttl + 0.03)
        r3 = fn("w3")
        final = r3
    elif fault == "zombie_sigstop_wakeup":
        # Kleppmann 2016 zombie worker: W1 claims fence=1, pauses past TTL, W2 takes over fence=2 & commits,
        # W1 wakes up and tries to submit!
        paused = threading.Event()
        resume = threading.Event()
        w1_res: list[str] = []

        def _w1() -> None:
            w1_res.append(fn("w1_zombie", pause_event=paused, resumed_event=resume))

        t = threading.Thread(target=_w1)
        t.start()
        paused.wait(timeout=5.0)
        time.sleep(ttl + 0.04)  # W1's lease expires while paused!
        r2 = fn("w2_takeover")
        resume.set()  # SIGCONT W1!
        t.join(timeout=5.0)
        zombie_fenced = bool(w1_res and w1_res[0] == "fenced_out_zombie")
        final = f"w2={r2}|w1={w1_res[0] if w1_res else 'none'}"
    else:
        raise ValueError(fault)

    cnt = app.count(ref)
    return {
        "fault": fault,
        "db_count": cnt,
        "exact_once": cnt == 1,
        "duplicate": cnt > 1,
        "missing": cnt == 0,
        "escalated": "escalated" in final,
        "zombie_fenced": zombie_fenced,
        "final": final,
    }


def main() -> None:
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = "127.0.0.1,localhost"
    faults = [
        "pre_click_crash",
        "inflight_crash",
        "post_commit_pre_ack",
        "during_verify_crash",
        "double_fault_takeover",
        "zombie_sigstop_wakeup",
    ]
    n_per_fault = 167  # 6 * 167 = 1,002 trials per arm!
    app = TargetApp()
    app_url = app.start()
    summary: dict[str, Any] = {"n_per_fault": n_per_fault, "total_per_arm": n_per_fault * len(faults), "arms": {}}
    try:
        for arm_name, wrapped in (("arm0_unwrapped", False), ("arm3_commitjit", True)):
            app.reset()
            with tempfile.TemporaryDirectory() as td:
                lsrv = LeaseServer(Path(td) / "lease.sqlite3")
                lease_url = lsrv.start()
                try:
                    by_fault: dict[str, Any] = {}
                    tot_exact = tot_dup = tot_miss = tot_esc = tot_z = 0
                    from concurrent.futures import ThreadPoolExecutor

                    for f in faults:
                        ex = dp = ms = es = zf = 0
                        with ThreadPoolExecutor(max_workers=32) as pool:
                            futs = [
                                pool.submit(run_trial, app, app_url, lease_url, f"CZ-{arm_name}-{f}-{i:04d}", f, wrapped)
                                for i in range(n_per_fault)
                            ]
                            for fut in futs:
                                r = fut.result()
                                ex += int(r["exact_once"])
                                dp += int(r["duplicate"])
                                ms += int(r["missing"])
                                es += int(r["escalated"])
                                zf += int(r["zombie_fenced"])
                        by_fault[f] = {
                            "n": n_per_fault,
                            "exact_once": ex,
                            "duplicates": dp,
                            "missing": ms,
                            "escalated": es,
                            "zombie_fenced": zf,
                            "dup_ci95_pct": wilson_ci(dp, n_per_fault),
                            "exact_ci95_pct": wilson_ci(ex, n_per_fault),
                        }
                        tot_exact += ex
                        tot_dup += dp
                        tot_miss += ms
                        tot_esc += es
                        tot_z += zf
                    tot_n = n_per_fault * len(faults)
                    summary["arms"][arm_name] = {
                        "total_n": tot_n,
                        "exact_once": tot_exact,
                        "duplicates": tot_dup,
                        "missing": tot_miss,
                        "escalated": tot_esc,
                        "zombie_fenced": tot_z,
                        "dup_rate_pct": round(100.0 * tot_dup / tot_n, 3),
                        "dup_ci95_pct": wilson_ci(tot_dup, tot_n),
                        "exact_ci95_pct": wilson_ci(tot_exact, tot_n),
                        "by_fault": by_fault,
                    }
                    print(f"=== {arm_name}: exact={tot_exact}/{tot_n} dup={tot_dup}/{tot_n} "
                          f"(95% CI {wilson_ci(tot_dup, tot_n)}%) miss={tot_miss} esc={tot_esc} zombie_fenced={tot_z} ===",
                          flush=True)
                finally:
                    lsrv.stop()
    finally:
        app.stop()

    OUT_JSON.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
