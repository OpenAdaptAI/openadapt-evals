#!/usr/bin/env python3
"""Python CommitJIT worker: real openadapt RemoteWorkLease, driven step by step by trace_harness.py.

Each stdin line is a JSON command; each stdout line is a JSON reply. The worker never decides
the interleaving, so the harness can SIGKILL / SIGSTOP / SIGCONT it between protocol steps.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.environ.get("OPENADAPT_CHECKOUT", "")
if ROOT:
    sys.path[:0] = [ROOT + "/packages/types", ROOT + "/packages/flow", ROOT]
from openadapt.transducer_concurrency import RemoteWorkLease  # noqa: E402

cfg = json.loads(sys.argv[1])
lease = RemoteWorkLease(cfg["leaseUrl"], worker_id=cfg["workerId"], ttl_s=1.0, hmac_key=cfg["hmacKey"])
app, ref, app_url = cfg["app"], cfg["ref"], cfg["appUrl"]
claim = None


def out(**kw):
    sys.stdout.write(json.dumps(kw) + "\n")
    sys.stdout.flush()


def present() -> bool:
    with urllib.request.urlopen(f"{app_url}/items?ref={urllib.parse.quote(ref)}", timeout=5) as r:
        return bool(json.loads(r.read().decode()).get("present"))


for line in sys.stdin:
    cmd = json.loads(line)
    op = cmd["cmd"]
    if op == "claim":
        claim = lease.claim(app, ref)
        out(ev="claimed", decision=claim.decision.value, fence=claim.fence)
    elif op == "reserve":
        if not lease.heartbeat(claim):
            out(ev="fenced", at="heartbeat")
        elif not lease.mark_uncertain(claim, note="about_to_submit"):
            out(ev="fenced", at="uncertain")
        else:
            out(ev="reserved")
    elif op == "submit":
        body = json.dumps({"ref": ref, "worker": cfg["workerId"], "fence": claim.fence}).encode()
        req = urllib.request.Request(f"{app_url}/items", data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                st = r.status
        except urllib.error.HTTPError as e:
            st = e.code
        out(ev="submitted", status=st)
    elif op == "settle":
        deadline = time.time() + cmd.get("budget_s", 0.6)
        seen = False
        while time.time() < deadline:
            if present():
                seen = True
                break
            time.sleep(0.05)
        if not seen:
            out(ev="escalated")
        else:
            if cmd.get("pause_before_commit"):
                out(ev="visible_seen")
                sys.stdin.readline()
            out(ev="committed", ok=lease.commit(claim, note="verified"))
    elif op == "reconcile":
        if present():
            body = json.dumps({"app": lease.wire_app(app), "item_key": lease.item_key_digest(ref), "holder": cfg["workerId"],
                               "committed": True, "note": "readback"}).encode()
            req = urllib.request.Request(cfg["leaseUrl"] + "/api/v1/leases/resolve", data=body,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as r:
                out(ev="reconciled", status=r.status)
        else:
            out(ev="readback_absent")
    elif op == "quit":
        break
