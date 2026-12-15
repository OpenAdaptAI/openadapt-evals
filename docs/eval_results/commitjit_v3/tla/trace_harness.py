#!/opt/homebrew/anaconda3/bin/python3
"""Record real multi-fault CommitJIT execution traces from Python + TypeScript workers.

What is real: the lease client libraries (openadapt RemoteWorkLease in Python, @openadapt/wrap
RemoteWorkLease in Node), the lease store (openadapt SharedWorkLease on SQLite behind the same HTTP
wire contract as the experiments), real worker subprocesses, and real SIGKILL / SIGSTOP / SIGCONT.

How events are captured: no SDK changes. The lease coordinator and the target app are in this process
and log every operation, in one global order, together with the SQLite lease row read back under the
same lock. The harness adds the signals it sends. Each event then maps to one TLA+ action and a full
abstract state; trace_to_steps() does that mapping and cross-checks the lease variables against the
real SQLite row.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
ROOT = os.environ.get("OPENADAPT_CHECKOUT", "")
if ROOT:
    sys.path[:0] = [ROOT + "/packages/types", ROOT + "/packages/flow", ROOT]
from openadapt.transducer_concurrency import ClaimDecision, LeaseClaim, RemoteWorkLease, SharedWorkLease  # noqa: E402

HERE = Path(__file__).resolve().parent
PY = os.environ.get("PYTHON_BIN", sys.executable)
NODE = "node"
HMAC_KEY = "openadapt-trace-conformance-hmac-key"
APP = "billing_portal"
TTL = 1.0
G = threading.RLock()  # one global order for every logged event
SEQ = [0]
EVENTS: dict[str, list[dict]] = {}
DIGEST2REF: dict[str, str] = {}
_KEYER = RemoteWorkLease("http://127.0.0.1:1", worker_id="keyer", ttl_s=TTL, hmac_key=HMAC_KEY)


def log(ref: str, **ev) -> dict:
    with G:
        SEQ[0] += 1
        ev.update(seq=SEQ[0], t=time.time())
        EVENTS.setdefault(ref, []).append(ev)
        return ev


def row_json(r) -> dict | None:
    if r is None:
        return None
    return {"state": r.state.value, "holder": r.holder, "fence": r.fence, "uncertain": bool(r.uncertain),
            "expires_at": r.expires_at}


class Servers:
    def __init__(self, td: Path):
        self.db = td / "lease.sqlite3"
        SharedWorkLease(self.db, worker_id="coord", ttl_s=TTL)
        self.writes: dict[str, dict] = {}   # ref -> {t, vis_at}
        self.cfg: dict[str, dict] = {}      # ref -> {mode, vis_delay}
        self.holds: dict[str, threading.Event] = {}
        self.visible: dict[str, bool] = {}
        self.lease_url = self._lease_server()
        self.app_url = self._app_server()

    def _lease_server(self) -> str:
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): return

            def _reply(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._reply(200, {"record": None})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or "0")
                body = json.loads(self.rfile.read(n).decode() or "{}")
                verb = urllib.parse.urlsplit(self.path).path.rstrip("/").rsplit("/", 1)[-1]
                app, ik, holder = str(body.get("app", "")), str(body.get("item_key", "")), str(body.get("holder", ""))
                ref = DIGEST2REF.get(ik, "?")
                with G:
                    w = SharedWorkLease(srv.db, worker_id=holder, ttl_s=float(body.get("ttl_s", TTL)))
                    prev = w.status(app, ik)
                    now = time.time()
                    ev = {"src": "lease", "verb": verb, "holder": holder, "prev": row_json(prev), "now": now}
                    if verb == "claim":
                        c = w.claim(app, ik)
                        ev.update(decision=c.decision.value, fence=c.fence, http=200)
                        code, resp = 200, {"decision": c.decision.value, "granted": c.granted, "fence": c.fence,
                                           "expires_at": c.expires_at, "previous_holder": c.previous_holder,
                                           "record": None}
                    elif verb == "resolve":
                        ok = w.resolve(app, ik, committed=bool(body.get("committed")), note=str(body.get("note", "")))
                        code, resp = (200 if ok else 409), {"ok": ok}
                        ev.update(ok=ok, http=code)
                    else:
                        fc = LeaseClaim(app=app, item_key=ik, holder=holder, fence=int(body.get("fence", 0)),
                                        decision=ClaimDecision.GRANTED, expires_at=now + 10)
                        ok = {"heartbeat": lambda: w.heartbeat(fc, ttl_s=float(body.get("ttl_s", TTL))),
                              "uncertain": lambda: w.mark_uncertain(fc, note=str(body.get("note", ""))),
                              "commit": lambda: w.commit(fc, note=str(body.get("note", ""))),
                              "release": lambda: w.release(fc, note=str(body.get("note", "")))}[verb]()
                        code, resp = (200 if ok else 409), {"ok": ok}
                        ev.update(ok=ok, http=code, fence_in=fc.fence)
                    ev["row"] = row_json(w.status(app, ik))
                    log(ref, **ev)
                self._reply(code, resp)

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self._ls = s
        return f"http://127.0.0.1:{s.server_address[1]}"

    def _app_server(self) -> str:
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): return

            def _reply(self, code, obj):
                b = json.dumps(obj).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                except OSError:
                    pass

            def do_GET(self):
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                ref = (q.get("ref") or [""])[0]
                with G:
                    wr = srv.writes.get(ref)
                    present = bool(wr) and time.time() >= wr["vis_at"]
                    if present and not srv.visible.get(ref):
                        srv.visible[ref] = True
                        log(ref, src="app", verb="BecomeVisible")
                self._reply(200, {"present": present})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or "0")
                data = json.loads(self.rfile.read(n).decode() or "{}")
                ref = str(data.get("ref", ""))
                cfg = srv.cfg.get(ref, {})
                with G:
                    mode = cfg.get("mode", "normal")
                    if mode == "drop":
                        log(ref, src="app", verb="POST_DROPPED", worker=data.get("worker"))
                        code = 502
                    else:
                        t = time.time()
                        srv.writes[ref] = {"t": t, "vis_at": t + cfg.get("vis_delay", 0.15)}
                        log(ref, src="app", verb="POST_WRITE", worker=data.get("worker"), fence=data.get("fence"))
                        code = 201
                if code == 201 and mode == "hold":
                    srv.holds.setdefault(ref, threading.Event()).wait(timeout=6)
                self._reply(code, {"ok": code == 201})

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self._as = s
        return f"http://127.0.0.1:{s.server_address[1]}"

    def stop(self):
        for s in (self._ls, self._as):
            s.shutdown(); s.server_close()


class Ctx:
    """One record's scenario: logical workers w1..w3 backed by real python/node subprocesses."""

    def __init__(self, srv: Servers, ref: str, langs: list[str], tag: str):
        self.srv, self.ref, self.langs, self.tag = srv, ref, langs, tag
        self.procs: dict[str, subprocess.Popen] = {}
        self.holder: dict[str, str] = {}
        self.signals: list[dict] = []
        DIGEST2REF[_KEYER.item_key_digest(ref)] = ref
        EVENTS[ref] = []

    def spawn(self, w: str):
        lang = self.langs[int(w[1]) - 1]
        hid = f"{lang}-{self.tag}-{w}"
        cfg = json.dumps({"workerId": hid, "app": APP, "ref": self.ref, "appUrl": self.srv.app_url,
                          "leaseUrl": self.srv.lease_url, "hmacKey": HMAC_KEY})
        argv = [PY, str(HERE / "py_worker.py"), cfg] if lang == "py" else [NODE, str(HERE / "ts_worker.mjs"), cfg]
        self.procs[w] = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.holder[w] = hid
        log(self.ref, src="harness", verb="Spawn", w=w, holder=hid, lang=lang, pid=self.procs[w].pid)

    def send(self, w: str, cmd: dict) -> None:
        p = self.procs[w]
        p.stdin.write(json.dumps(cmd) + "\n"); p.stdin.flush()

    def recv(self, w: str, timeout=15.0) -> dict:
        p = self.procs[w]
        res: list = []
        t = threading.Thread(target=lambda: res.append(p.stdout.readline()), daemon=True)
        t.start(); t.join(timeout)
        if not res or not res[0]:
            raise RuntimeError(f"{self.ref} {w}: no reply (rc={p.poll()})")
        rep = json.loads(res[0])
        log(self.ref, src="harness", verb="Reply", w=w, rep=rep)
        return rep

    def cmd(self, w: str, c: dict, **kw) -> dict:
        self.send(w, c)
        return self.recv(w, **kw)

    def sig(self, w: str, s: int):
        p = self.procs[w]
        log(self.ref, src="harness", verb="Signal", w=w, sig=signal.Signals(s).name, pid=p.pid)
        self.signals.append({"w": w, "sig": signal.Signals(s).name, "pid": p.pid})
        os.kill(p.pid, s)

    def kill(self, w: str):
        self.sig(w, signal.SIGKILL)
        self.procs[w].wait(timeout=5)
        log(self.ref, src="harness", verb="Crash", w=w, returncode=self.procs[w].returncode)

    def expire(self):
        time.sleep(TTL + 0.15)

    def wait_event(self, verb: str, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            with G:
                if any(e.get("verb") == verb for e in EVENTS[self.ref]):
                    return
            time.sleep(0.01)
        raise RuntimeError(f"{self.ref}: timeout waiting for {verb}")

    def cleanup(self):
        for p in self.procs.values():
            if p.poll() is None:
                try:
                    os.kill(p.pid, signal.SIGCONT); p.kill(); p.wait(timeout=3)
                except Exception:
                    pass


# ------------------------------------------------------------------ scenarios
def full_commit(c: Ctx, w: str, **settle):
    assert c.cmd(w, {"cmd": "claim"})["decision"] in ("GRANTED", "TAKEOVER")
    assert c.cmd(w, {"cmd": "reserve"})["ev"] == "reserved"
    assert c.cmd(w, {"cmd": "submit"})["status"] == 201
    assert c.cmd(w, {"cmd": "settle", **settle})["ev"] == "committed"


def sc_clean(c):
    c.spawn("w1"); full_commit(c, "w1")


def sc_pre_click_crash(c):
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.kill("w1"); c.expire()
    full_commit(c, "w2")


def sc_reserve_crash_parked(c):
    """SIGKILL after reserve, before any click: HELD_UNCERTAIN, nothing written, second worker must not retry."""
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.cmd("w1", {"cmd": "reserve"}); c.kill("w1"); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "readback_absent"


def sc_post_commit_pre_ack(c):
    """Server writes, response is held, worker SIGKILLed before it sees the ack."""
    c.srv.cfg[c.ref] = {"mode": "hold", "vis_delay": 0.1}
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.cmd("w1", {"cmd": "reserve"})
    c.send("w1", {"cmd": "submit"}); c.wait_event("POST_WRITE"); c.kill("w1")
    c.srv.holds.setdefault(c.ref, threading.Event()).set(); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "reconciled"


def sc_during_verify_crash(c):
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.cmd("w1", {"cmd": "reserve"}); c.cmd("w1", {"cmd": "submit"})
    assert c.cmd("w1", {"cmd": "settle", "pause_before_commit": True})["ev"] == "visible_seen"
    c.kill("w1"); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "reconciled"


def sc_zombie_sigstop(c):
    """Kleppmann: w1 holds fence 1, SIGSTOP past TTL, w2 takes over (fence 2) and commits, SIGCONT w1."""
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.sig("w1", signal.SIGSTOP); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "TAKEOVER"
    assert c.cmd("w2", {"cmd": "reserve"})["ev"] == "reserved"
    c.cmd("w2", {"cmd": "submit"}); assert c.cmd("w2", {"cmd": "settle"})["ev"] == "committed"
    c.send("w1", {"cmd": "reserve"}); c.sig("w1", signal.SIGCONT)
    assert c.recv("w1")["ev"] == "fenced"


def sc_zombie_then_held(c):
    """w1 stopped; w2 takes over, reserves, is SIGKILLed; w1 wakes (fenced); w3 finds HELD_UNCERTAIN."""
    for w in ("w1", "w2", "w3"): c.spawn(w)
    c.cmd("w1", {"cmd": "claim"}); c.sig("w1", signal.SIGSTOP); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "TAKEOVER"
    c.cmd("w2", {"cmd": "reserve"}); c.kill("w2")
    c.send("w1", {"cmd": "reserve"}); c.sig("w1", signal.SIGCONT)
    assert c.recv("w1")["ev"] == "fenced"
    c.expire()
    assert c.cmd("w3", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w3", {"cmd": "reconcile"})["ev"] == "readback_absent"


def sc_zombie_triple(c):
    """w1 stopped holding fence 1; w2 takes over (fence 2), dies; w3 takes over (fence 3), commits; w1 fenced."""
    for w in ("w1", "w2", "w3"): c.spawn(w)
    c.cmd("w1", {"cmd": "claim"}); c.sig("w1", signal.SIGSTOP); c.expire()
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "TAKEOVER"; c.kill("w2"); c.expire()
    r = c.cmd("w3", {"cmd": "claim"}); assert r["decision"] == "TAKEOVER" and r["fence"] == 3
    c.cmd("w3", {"cmd": "reserve"}); c.cmd("w3", {"cmd": "submit"}); assert c.cmd("w3", {"cmd": "settle"})["ev"] == "committed"
    c.send("w1", {"cmd": "reserve"}); c.sig("w1", signal.SIGCONT)
    assert c.recv("w1")["ev"] == "fenced"


def sc_double_fault(c):
    for w in ("w1", "w2", "w3"): c.spawn(w)
    c.cmd("w1", {"cmd": "claim"}); c.kill("w1"); c.expire()
    c.cmd("w2", {"cmd": "claim"}); c.kill("w2"); c.expire()
    full_commit(c, "w3")


def sc_drop_escalate(c):
    """Submit dropped before the backend (HTTP 502, nothing written): read-back absent -> escalate; second worker refuses to retry."""
    c.srv.cfg[c.ref] = {"mode": "drop"}
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.cmd("w1", {"cmd": "reserve"})
    assert c.cmd("w1", {"cmd": "submit"})["status"] == 502
    assert c.cmd("w1", {"cmd": "settle", "budget_s": 0.4})["ev"] == "escalated"
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "readback_absent"


def sc_slow_visibility_reconcile(c):
    """Write lands but is invisible within the settle budget: escalate; later it appears and a second worker reconciles."""
    c.srv.cfg[c.ref] = {"mode": "normal", "vis_delay": 2.5}
    c.spawn("w1"); c.spawn("w2")
    c.cmd("w1", {"cmd": "claim"}); c.cmd("w1", {"cmd": "reserve"}); c.cmd("w1", {"cmd": "submit"})
    assert c.cmd("w1", {"cmd": "settle", "budget_s": 0.4})["ev"] == "escalated"
    assert c.cmd("w2", {"cmd": "claim"})["decision"] == "HELD_UNCERTAIN"
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "readback_absent"
    with G:
        c.srv.writes[c.ref]["vis_at"] = time.time()
    assert c.cmd("w2", {"cmd": "reconcile"})["ev"] == "reconciled"


SCENARIOS = {  # name -> (fn, workers used)
    "clean_commit": (sc_clean, 1),
    "pre_click_crash_takeover": (sc_pre_click_crash, 2),
    "reserve_crash_held_uncertain": (sc_reserve_crash_parked, 2),
    "post_commit_pre_ack_reconcile": (sc_post_commit_pre_ack, 2),
    "during_verify_crash_reconcile": (sc_during_verify_crash, 2),
    "zombie_sigstop_fenced": (sc_zombie_sigstop, 2),
    "zombie_then_held_uncertain": (sc_zombie_then_held, 3),
    "zombie_double_takeover": (sc_zombie_triple, 3),
    "double_fault_takeover": (sc_double_fault, 3),
    "dropped_submit_escalate": (sc_drop_escalate, 2),
    "slow_visibility_escalate_reconcile": (sc_slow_visibility_reconcile, 2),
}
PATTERNS = {1: ["p", "t"], 2: ["pp", "tt", "pt", "tp"], 3: ["ppp", "ttt", "ptp", "tpt", "ptt", "tpp"]}


# ------------------------------------------------------------------ event -> TLA+ step
class MappingError(Exception):
    pass


def trace_to_steps(ref: str, holder2w: dict[str, str], workers: list[str]) -> tuple[list[dict], dict]:
    st = {"leaseState": "FREE", "leaseHolder": "NONE", "leaseFence": 0, "leaseUncertain": False,
          "leaseExpired": False, "pc": {w: "IDLE" for w in workers}, "myFence": {w: 0 for w in workers},
          "dbWrites": 0, "visible": False, "reportedDone": False}
    steps: list[dict] = []
    obs = {"non_transition_observations": 0, "heartbeat_ok": 0, "events": 0}

    def emit(action, w=None, ev=None):
        s = json.loads(json.dumps(st))
        s.update(action=action, w=w or "none", src_seq=ev["seq"] if ev else 0)
        steps.append(s)

    def check_row(ev, settled=False):
        # settled: the SQLite store clears `uncertain` on commit/resolve; the spec keeps leaseUncertain
        # (irrelevant once COMMITTED), so that one field is not compared after settlement.
        r = ev["row"]
        exp = (st["leaseState"], st["leaseHolder"], st["leaseFence"], False if settled else st["leaseUncertain"])
        got = (r["state"], holder2w.get(r["holder"], r["holder"]), r["fence"], r["uncertain"]) if r else None
        if got != exp:
            raise MappingError(f"{ref} seq {ev['seq']} {ev['verb']}: abstract {exp} != SQLite row {got}")

    for ev in EVENTS[ref]:
        obs["events"] += 1
        src, verb = ev["src"], ev["verb"]
        w = holder2w.get(ev.get("holder", ""), None)
        if src == "lease":
            if verb == "claim":
                if ev["decision"] in ("GRANTED", "TAKEOVER"):
                    if ev["decision"] == "TAKEOVER":
                        if not ev["prev"]["expires_at"] <= ev["now"]:
                            raise MappingError(f"{ref}: takeover before TTL elapsed")
                        st["leaseExpired"] = True; emit("ExpireLease", None, ev)
                    st.update(leaseState="PENDING", leaseHolder=w, leaseFence=st["leaseFence"] + 1,
                              leaseExpired=False)
                    st["leaseUncertain"] = False
                    st["myFence"][w] = st["leaseFence"]; st["pc"][w] = "CLAIMED"
                    emit("Claim", w, ev); check_row(ev)
                else:
                    obs["non_transition_observations"] += 1
            elif verb == "heartbeat":
                if ev["ok"]: obs["heartbeat_ok"] += 1
                else: st["pc"][w] = "IDLE"; emit("ZombieFencedOut", w, ev)
            elif verb == "uncertain":
                if ev["ok"]:
                    st["leaseUncertain"] = True; st["pc"][w] = "RESERVED"; emit("ReserveBeforeSubmit", w, ev); check_row(ev)
                else:
                    st["pc"][w] = "IDLE"; emit("ZombieFencedOut", w, ev)
            elif verb == "commit":
                if not ev["ok"]: raise MappingError(f"{ref}: commit refused")
                st.update(leaseState="COMMITTED", reportedDone=True); st["pc"][w] = "VERIFIED"
                emit("VerifyAndCommit", w, ev); check_row(ev, settled=True)
            elif verb == "resolve":
                if not ev["ok"]: raise MappingError(f"{ref}: resolve refused")
                st.update(leaseState="COMMITTED", reportedDone=True); st["pc"][w] = "VERIFIED"
                emit("ReconcileUncertain", w, ev); check_row(ev, settled=True)
        elif src == "app":
            if verb == "POST_WRITE":
                w = holder2w[ev["worker"]]; st["dbWrites"] += 1; st["pc"][w] = "SUBMITTED"; emit("SubmitCommits", w, ev)
            elif verb == "POST_DROPPED":
                w = holder2w[ev["worker"]]; st["pc"][w] = "SUBMITTED"; emit("SubmitDroppedPreBackend", w, ev)
            elif verb == "BecomeVisible":
                st["visible"] = True; emit("BecomeVisible", None, ev)
        elif src == "harness":
            if verb == "Crash":
                st["pc"][ev["w"]] = "CRASHED"; emit("Crash", ev["w"], ev)
            elif verb == "Reply" and ev["rep"].get("ev") == "escalated":
                st["pc"][ev["w"]] = "ESCALATED"; emit("EscalateUncertain", ev["w"], ev)
    return steps, obs


def run_trace(srv: Servers, tid: int, scenario: str, pattern: str) -> dict:
    fn, _ = SCENARIOS[scenario]
    ref = f"REC-{tid:03d}"
    langs = ["py" if ch == "p" else "ts" for ch in pattern]
    langs += ["py"] * (3 - len(langs))
    c = Ctx(srv, ref, langs, f"t{tid:03d}")
    err = None
    t0 = time.time()
    try:
        fn(c)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    finally:
        c.cleanup()
    holder2w = {h: w for w, h in c.holder.items()}
    workers = ["w1", "w2", "w3"]
    out = {"trace_id": tid, "ref": ref, "scenario": scenario, "pattern": pattern, "langs": langs,
           "worker_langs": {f"w{i+1}": l for i, l in enumerate(langs)}, "signals": c.signals,
           "scenario_error": err, "seconds": round(time.time() - t0, 2),
           "workers_spawned": sorted(c.holder), "raw_event_count": len(EVENTS[ref])}
    if err is None:
        try:
            steps, obs = trace_to_steps(ref, holder2w, workers)
            out.update(steps=steps, observations=obs, final_db_writes=srv_writes(srv, ref))
        except MappingError as e:
            out["scenario_error"] = f"MappingError: {e}"
    out["raw_events"] = EVENTS[ref]
    return out


def srv_writes(srv: Servers, ref: str) -> int:
    return sum(1 for e in EVENTS[ref] if e.get("verb") == "POST_WRITE")


def main():
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 2
    outp = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "traces" / "raw_traces.json"
    outp.parent.mkdir(exist_ok=True)
    jobs = []
    tid = 0
    for r in range(reps):
        for name, (_, k) in SCENARIOS.items():
            for pat in PATTERNS[k]:
                tid += 1; jobs.append((tid, name, pat))
    with tempfile.TemporaryDirectory() as td:
        srv = Servers(Path(td))
        try:
            with ThreadPoolExecutor(max_workers=12) as ex:
                res = list(ex.map(lambda j: run_trace(srv, *j), jobs))
        finally:
            srv.stop()
    ok = [r for r in res if r["scenario_error"] is None]
    print(f"traces={len(res)} ok={len(ok)} failed={len(res)-len(ok)}")
    for r in res:
        if r["scenario_error"]: print("FAIL", r["trace_id"], r["scenario"], r["pattern"], r["scenario_error"])
    outp.write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
