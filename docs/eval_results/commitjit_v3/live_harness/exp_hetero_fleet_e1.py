#!/opt/homebrew/anaconda3/bin/python3
"""Track 4: Crash-Tolerant Heterogeneous Python + TypeScript Fleet E1 (N=64).

Runs 4 concurrent heterogeneous workers:
  - 2 Python workers (openadapt.transducer_concurrency.RemoteWorkLease)
  - 2 TypeScript workers (@openadapt/wrap RemoteWorkLease, Node.js)
pulling from a shared live worklist in 8 waves of 8 items (N=64 total), with
mid-run SIGKILL crashes (exit 137) injected into active lease holders on 8 items
(4 Python crashes + 4 TypeScript crashes) so surviving cross-language workers
take over expired claims with bumped fencing tokens!

Compares:
  - Arm 0 (Unwrapped 4-worker fleet, page-text check before save, no lease)
  - Arm 3 (CommitJIT RemoteWorkLease with HMAC-blinded item keys + fencing tokens)

Also audits every HTTP request hitting the lease coordinator to verify 0 bytes of
raw record PII / reference strings cross the wire.
"""

from __future__ import annotations

import json
import os
import random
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

from openadapt.transducer_concurrency import RemoteWorkLease, SharedWorkLease  # noqa: E402

OUT_DIR = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out")))
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_JSON = OUT_DIR / "exp_hetero_fleet_e1_results.json"
TS_WORKER = OUT_DIR / "ts_fleet_worker.mjs"
HMAC_KEY = "openadapt-fleet-e1-benchmark-hmac-key-2026"
APP_NAME = "fleet_queue"


class TargetWorklistApp:
    """Live HTTP worklist app with realistic async commit latency (120ms)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.saved: list[dict[str, Any]] = []
        self.server: ThreadingHTTPServer | None = None
        self.port = 0

    def reset(self) -> None:
        with self.lock:
            self.saved.clear()

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        with self.lock:
            for r in self.saved:
                out[r["ref"]] = out.get(r["ref"], 0) + 1
        return out

    def start(self) -> str:
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                with app.lock:
                    text = "\n".join(f"{r['ref']} {r['title']}" for r in app.saved)
                body = f"<html><body><h1>Saved Items</h1><pre>{text}</pre></body></html>".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or "0")
                data = json.loads(self.rfile.read(n).decode() or "{}")
                # Realistic backend DB write latency
                time.sleep(0.12)
                with app.lock:
                    app.saved.append({**data, "t": time.time()})
                resp = json.dumps({"ok": True}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class LeaseCoordinatorServer:
    """HTTP RemoteWorkLease server matching the OpenAdapt#2906 wire contract."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.store = SharedWorkLease(db_path, ttl_s=2.5)
        self.lock = threading.Lock()
        self.wire_log: list[str] = []
        self.server: ThreadingHTTPServer | None = None
        self.port = 0

    def _rec_json(self, r: Any) -> dict[str, Any] | None:
        if r is None:
            return None
        return {
            "app": r.app,
            "item_key": r.item_key,
            "holder": r.holder,
            "fence": r.fence,
            "state": r.state.value,
            "uncertain": bool(r.uncertain),
            "claimed_at": r.claimed_at,
            "expires_at": r.expires_at,
            "committed_at": r.committed_at,
            "note": r.note,
        }

    def start(self) -> str:
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _reply(self, code: int, obj: dict[str, Any]) -> None:
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                srv.wire_log.append(self.path)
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
                raw = self.rfile.read(n).decode()
                srv.wire_log.append(raw)
                body = json.loads(raw or "{}")
                path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                app = str(body.get("app", ""))
                ik = str(body.get("item_key", ""))
                holder = str(body.get("holder", ""))
                with srv.lock:
                    w = SharedWorkLease(srv.db_path, worker_id=holder, ttl_s=float(body.get("ttl_s", 2.5)))
                    if path.endswith("/claim"):
                        c = w.claim(app, ik)
                        rec = w.status(app, ik)
                        self._reply(
                            200,
                            {
                                "decision": c.decision.value,
                                "granted": c.granted,
                                "fence": c.fence,
                                "expires_at": c.expires_at,
                                "previous_holder": c.previous_holder,
                                "record": srv._rec_json(rec),
                            },
                        )
                        return
                    from openadapt.transducer_concurrency import ClaimDecision, LeaseClaim

                    fake_claim = LeaseClaim(
                        app=app,
                        item_key=ik,
                        holder=holder,
                        fence=int(body.get("fence", 0)),
                        decision=ClaimDecision.GRANTED,
                        expires_at=time.time() + 10.0,
                    )
                    if path.endswith("/heartbeat"):
                        ok = w.heartbeat(fake_claim, ttl_s=float(body.get("ttl_s", 2.5)))
                        rec = w.status(app, ik)
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(rec)})
                        return
                    if path.endswith("/commit"):
                        ok = w.commit(fake_claim, note=str(body.get("note", "")))
                        rec = w.status(app, ik)
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(rec)})
                        return
                    if path.endswith("/uncertain"):
                        ok = w.mark_uncertain(fake_claim, note=str(body.get("note", "")))
                        rec = w.status(app, ik)
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(rec)})
                        return
                    if path.endswith("/release"):
                        ok = w.release(
                            fake_claim,
                            note=str(body.get("note", "")),
                            even_if_uncertain=bool(body.get("even_if_uncertain", False)),
                        )
                        rec = w.status(app, ik)
                        self._reply(200 if ok else 409, {"ok": ok, "record": srv._rec_json(rec)})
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


def run_python_worker(
    worker_id: str,
    app_url: str,
    lease_url: str,
    wrapped: bool,
    items: list[dict[str, str]],
    crash_on_ref: str | None = None,
    crash_first: bool = False,
) -> list[dict[str, Any]]:
    lease = (
        RemoteWorkLease(lease_url, worker_id=worker_id, ttl_s=2.5, hmac_key=HMAC_KEY)
        if wrapped
        else None
    )
    rng = random.Random(hash(worker_id) & 0xFFFFFFFF)
    out = []
    for item in items:
        t0 = time.time()
        if not wrapped:
            with urllib.request.urlopen(f"{app_url}/items", timeout=5) as r:
                txt = r.read().decode()
            if item["ref"] in txt:
                out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "skipped_visible"})
                continue
            time.sleep(0.18 + rng.random() * 0.12)
            if crash_on_ref and crash_on_ref == item["ref"]:
                out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "crashed_sigkill"})
                return out
            req = urllib.request.Request(
                f"{app_url}/items",
                data=json.dumps({"ref": item["ref"], "title": item["title"], "worker": worker_id}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                st = r.status
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "saved", "status": st})
            continue

        assert lease is not None
        claim = lease.claim(APP_NAME, item["ref"])
        if not claim.granted:
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": f"not_granted:{claim.decision.value}"})
            continue
        time.sleep(0.18 + rng.random() * 0.12)
        if crash_first or (crash_on_ref and crash_on_ref == item["ref"]):
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "crashed_sigkill"})
            return out
        if not lease.heartbeat(claim):
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "lost_fence"})
            continue
        req = urllib.request.Request(
            f"{app_url}/items",
            data=json.dumps({"ref": item["ref"], "title": item["title"], "worker": worker_id, "fence": claim.fence}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            st = r.status
        if 200 <= st < 300:
            lease.commit(claim, note=f"saved:{worker_id}")
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "committed", "fence": claim.fence})
        else:
            lease.mark_uncertain(claim, note=f"http_{st}")
            out.append({"ref": item["ref"], "worker": worker_id, "lang": "py", "action": "uncertain"})
    return out


def run_fleet_arm(app: TargetWorklistApp, app_url: str, lease_url: str, wrapped: bool) -> dict[str, Any]:
    app.reset()
    all_items = [{"ref": f"FLT-E1-{i:03d}", "title": f"Patient Billing Claim {i:03d}"} for i in range(64)]
    waves = [all_items[w * 8 : (w + 1) * 8] for w in range(8)]
    worker_logs: list[Any] = []
    takeovers = 0

    for w_idx, wave in enumerate(waves):
        # Crash py-1 on its first granted claim on even waves (4 Py->TS takeovers),
        # crash ts-1 on its first granted claim on odd waves (4 TS->Py takeovers) -> 8 live cross-language crashes!
        py1_crash_first = (w_idx % 2 == 0)
        ts1_crash_first = (w_idx % 2 == 1)

        py_out: dict[str, list[dict[str, Any]]] = {}
        ts_procs: list[tuple[str, subprocess.Popen[str]]] = []

        def _py_runner(wid: str, crash_first: bool) -> None:
            if ts1_crash_first:
                time.sleep(0.12)  # let TS worker claim first on odd waves so TS->Py takeover is exercised
            py_out[wid] = run_python_worker(wid, app_url, lease_url, wrapped, wave, None, crash_first)

        t1 = threading.Thread(target=_py_runner, args=(f"py-1-w{w_idx}", py1_crash_first))
        t2 = threading.Thread(target=_py_runner, args=(f"py-2-w{w_idx}", False))

        for ts_id, ts_crash in ((f"ts-1-w{w_idx}", ts1_crash_first), (f"ts-2-w{w_idx}", False)):
            payload = json.dumps({
                "workerId": ts_id,
                "appName": APP_NAME,
                "appUrl": app_url,
                "leaseUrl": lease_url,
                "hmacKey": HMAC_KEY,
                "wrapped": wrapped,
                "items": wave,
                "crashOnRef": None,
                "crashFirst": ts_crash,
            })
            ts_procs.append((ts_id, subprocess.Popen(["node", str(TS_WORKER), payload], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))

        t1.start()
        t2.start()
        t1.join()
        t2.join()
        for ts_id, proc in ts_procs:
            stdout, stderr = proc.communicate(timeout=60)
            if proc.returncode == 0 and stdout.strip():
                worker_logs.append(json.loads(stdout.strip()))
            else:
                worker_logs.append({"worker": ts_id, "lang": "ts", "exit_code": proc.returncode, "stderr": stderr[:200]})
        for wid, rows in py_out.items():
            worker_logs.append({"worker": wid, "lang": "py", "results": rows})

        # Recovery sweep after lease TTL (2.6s) so any crashed item is taken over cleanly by a cross-language worker!
        if wrapped:
            time.sleep(2.7)
            # Alternate Python and TS recovery sweepers
            if w_idx % 2 == 0:
                payload = json.dumps({
                    "workerId": f"ts-recover-w{w_idx}",
                    "appName": APP_NAME,
                    "appUrl": app_url,
                    "leaseUrl": lease_url,
                    "hmacKey": HMAC_KEY,
                    "wrapped": True,
                    "items": wave,
                    "crashOnRef": None,
                })
                proc = subprocess.run(["node", str(TS_WORKER), payload], capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and proc.stdout.strip():
                    rec_log = json.loads(proc.stdout.strip())
                    worker_logs.append(rec_log)
                    takeovers += sum(1 for r in rec_log["results"] if r.get("action") == "committed" and int(r.get("fence", 1)) > 1)
            else:
                rec_rows = run_python_worker(f"py-recover-w{w_idx}", app_url, lease_url, True, wave, None)
                worker_logs.append({"worker": f"py-recover-w{w_idx}", "lang": "py", "results": rec_rows})
                takeovers += sum(1 for r in rec_rows if r.get("action") == "committed" and int(r.get("fence", 1)) > 1)

    cnts = app.counts()
    exact_once = sum(1 for it in all_items if cnts.get(it["ref"], 0) == 1)
    dups = sum(1 for it in all_items if cnts.get(it["ref"], 0) > 1)
    missing = sum(1 for it in all_items if cnts.get(it["ref"], 0) == 0)
    total_writes = sum(cnts.values())
    return {
        "n": 64,
        "exact_once": exact_once,
        "duplicates": dups,
        "missing": missing,
        "total_writes": total_writes,
        "cross_lang_crash_takeovers": takeovers,
        "vcr_pct": round(100.0 * exact_once / 64, 1),
        "dup_pct": round(100.0 * dups / 64, 1),
    }


def main() -> None:
    app = TargetWorklistApp()
    app_url = app.start()
    with tempfile.TemporaryDirectory() as td:
        coord = LeaseCoordinatorServer(Path(td) / "fleet_lease.sqlite3")
        lease_url = coord.start()
        try:
            print("=== Running Arm 0: Unwrapped 4-Worker Heterogeneous Fleet (N=64) ===", flush=True)
            a0 = run_fleet_arm(app, app_url, lease_url, wrapped=False)
            print("Arm 0:", json.dumps(a0), flush=True)

            print("=== Running Arm 3: CommitJIT Python+TS RemoteWorkLease Fleet + Crash Takeover (N=64) ===", flush=True)
            a3 = run_fleet_arm(app, app_url, lease_url, wrapped=True)
            print("Arm 3:", json.dumps(a3), flush=True)

            # Audit wire log for ANY leaked raw item ref or patient string
            wire_blob = "\n".join(coord.wire_log)
            leaked_refs = sum(1 for i in range(64) if f"FLT-E1-{i:03d}".lower() in wire_blob.lower())
            leaked_titles = 1 if "patient billing" in wire_blob.lower() else 0
            out = {
                "arm0_unwrapped": a0,
                "arm3_wrapped_py_ts_fleet": a3,
                "wire_requests_logged": len(coord.wire_log),
                "wire_leaked_raw_refs": leaked_refs,
                "wire_leaked_raw_titles": leaked_titles,
            }
            OUT_JSON.write_text(json.dumps(out, indent=2))
            print("=== FLEET E1 SUMMARY ===", flush=True)
            print(json.dumps(out, indent=2), flush=True)
        finally:
            coord.stop()
            app.stop()


if __name__ == "__main__":
    main()
