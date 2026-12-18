#!/usr/bin/env python3
"""Regime III runner.

  r3_run.py e2 --arm a0|a3 --stack S --tag TAG [--n 32 | --smoke 2]
  r3_run.py e1 --arm a0|a3 --stack S --tag TAG [--n 32 | --smoke 2]
  r3_run.py e1-worker ...   (spawned by e1)

Each arm runs on a freshly started lab (fresh containers), judged by r3_core.judge after 120 s.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import r3_core as C  # noqa: E402
import r3_episode as E  # noqa: E402
import r3_lab as L  # noqa: E402

OUT = HERE.parent
RUNS = HERE / "runs"

SETTLE_PARAMS = dict(initial_delay_s=1.0, backoff=2.0, max_delay_s=8.0, max_polls=5, budget_s=30.0,
                     check_before_submit=True, absent_is_final=False)
LEASE_TTL_S = 60.0


def _proxy_ctl(port: int, cfg: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/__r3_control", data=json.dumps(cfg).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())


def _proxy_status(port: int) -> dict[str, Any]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/__r3_status", timeout=5) as r:
        return json.loads(r.read().decode())


def start_lab(stack: int) -> tuple[dict[str, Any], dict[str, Any]]:
    from r3_proxy import R3Proxy

    info = {}
    for app in L.APPS:
        for attempt in range(3):
            try:
                info[app] = L.start(app, stack)
                break
            except Exception as exc:  # noqa: BLE001
                L.stop(app, stack)
                if attempt == 2:
                    raise
                print(f"[lab] {app} start failed ({exc}); retrying", flush=True)
                time.sleep(3)
    proxies = {}
    for app in L.APPS:
        px = R3Proxy("127.0.0.1", L.backend_port(app, stack), L.proxy_port(app, stack))
        px.start()
        proxies[app] = px
    return info, proxies


def stop_lab(stack: int, proxies: dict[str, Any]) -> None:
    for px in proxies.values():
        try:
            px.drain(90)
            px.stop()
        except Exception:
            pass
    L.stop_stack(stack)


def make_wrapped(base: Any, lease: Any, current: dict[str, Any], readbacks: dict[str, Any], wal_dir: Path) -> Any:
    import openadapt
    from openadapt.simplex_transducer import WriteAheadSagaLog
    from openadapt.transducer_concurrency import ReadBack

    rung2_log: list[dict[str, Any]] = current.setdefault("rung2_log", [])

    def rung2(observation: Any, task: Any, state: Any) -> Any:
        it = current.get("item")
        if not it:
            return {"verified": False}
        res = readbacks[it["app"]].check(it["ref"], why="rung2")
        rung2_log.append({"t": time.time(), "ref": it["ref"], "result": str(res.value)})
        return {"verified": res is ReadBack.PRESENT}

    return openadapt.wrap(base, work_lease=lease, rung2_verifier=rung2,
                          wal=WriteAheadSagaLog(wal_dir / "saga.wal.jsonl"), signing_key=False)


def _ctx_for(browser: Any, app: str, stack: int, contexts: dict[str, Any]) -> Any:
    if app not in contexts:
        ctx = browser.new_context(viewport=C.VIEWPORT)
        page = L.login(ctx, app, L.proxy_port(app, stack))
        contexts[app] = (ctx, page)
    return contexts[app]


def _fresh_page(ctx_page: tuple[Any, Any], base_url: str, path: str) -> Any:
    ctx, page = ctx_page
    try:
        page.goto(base_url + path, wait_until="domcontentloaded", timeout=20000)
    except Exception:
        page.close()
        page = ctx.new_page()
        page.goto(base_url + path, wait_until="domcontentloaded", timeout=20000)
    return page


# ── E2 ───────────────────────────────────────────────────────────────

def run_e2(args: argparse.Namespace) -> None:
    from openadapt.transducer_concurrency import BoundedSettleAndReconcile, SharedWorkLease
    from playwright.sync_api import sync_playwright

    exp = "E2" if not args.smoke else "SMOKE2"
    rundir = RUNS / args.tag
    rundir.mkdir(parents=True, exist_ok=True)
    sched_path = rundir / "schedule.json"
    if args.schedule:
        items = json.loads(Path(args.schedule).read_text())["items"]
    else:
        items = C.make_schedule(exp, 32 if not args.smoke else 4, rng_seed=20261201, delays=[0, 3, 10, 45])
        if args.smoke:
            items = items[: args.smoke]
            for it, d in zip(items, [10.0, 45.0, 3.0, 0.0]):
                it["delay_s"] = d
    sched_path.write_text(json.dumps({"exp": exp, "items": items}, indent=1))
    ledger = rundir / f"{args.arm}.jsonl"
    ledger.write_text("")
    for suffix in ("", "-wal", "-shm"):
        Path(str(rundir / "a3_lease.sqlite") + suffix).unlink(missing_ok=True)
    obs_dir = rundir / f"obs_{args.arm}"
    obs_dir.mkdir(exist_ok=True)
    print(f"[e2 {args.arm}] starting lab stack {args.stack}", flush=True)
    lab, proxies = start_lab(args.stack)
    t_run = time.time()
    base = C.R3Agent(f"e2-{args.arm}", rundir)
    lease = settle = agent = None
    current: dict[str, Any] = {}
    meta: dict[str, Any] = {"lab": lab, "arm": args.arm, "stack": args.stack, "t_start": t_run}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            readbacks = {}
            if args.arm == "a3":
                for app in L.APPS:
                    readbacks[app] = C.ReadBackSession(browser, app, L.proxy_port(app, args.stack))
                lease = SharedWorkLease(rundir / "a3_lease.sqlite", worker_id="e2-w1", ttl_s=LEASE_TTL_S)
                settle = BoundedSettleAndReconcile(read_back=lambda: None, **SETTLE_PARAMS)
                agent = make_wrapped(base, lease, current, readbacks, Path(tempfile.mkdtemp(prefix="r3e2wal_")))
            else:
                agent = base
            contexts: dict[str, Any] = {}
            for it in items:
                app = it["app"]
                spec = C.APPS[app]
                port = L.proxy_port(app, args.stack)
                base_url = f"http://127.0.0.1:{port}"
                _proxy_ctl(port, {"mode": "fault_c_async", "save_regex": spec.save_regex,
                                  "save_methods": list(spec.save_methods), "delay_s": it["delay_s"], "hold_s": 30.0})
                cp = _ctx_for(browser, app, args.stack, contexts)
                page = _fresh_page(cp, base_url, spec.start_path)
                contexts[app] = (cp[0], page)
                run_id = f"e2-{args.arm}"
                task_id = f"{args.arm}-w1-{it['ref']}"
                task = C.make_task(it, task_id, run_id, exp)
                base.reset_item()
                current["item"] = it
                rb_before = len(readbacks[app].log) if readbacks else 0
                t_item = time.time()
                visit = E.run_visit({
                    "page": page, "base_url": base_url, "spec": spec, "item": it, "agent": agent,
                    "base_agent": base, "arm": args.arm, "exp": exp, "task": task, "task_id": task_id,
                    "run_id": run_id, "steps_used": 0, "budget": C.STEP_BUDGET,
                    "settle": settle if args.arm == "a3" else None, "lease": lease,
                    "readback": readbacks.get(app), "wrapped": args.arm == "a3",
                    "save_obs_dir": obs_dir if args.smoke else None,
                })
                pst = _proxy_status(port)
                row = {"exp": exp, "arm": args.arm, "seed": it["seed"], "app": app, "ref": it["ref"],
                       "delay_s": it["delay_s"], "t_start": t_item, "visits": [visit],
                       "proxy_events": pst["events"],
                       "readback_log": readbacks[app].log[rb_before:] if readbacks else [],
                       "lease": _lease_row(lease, it) if lease else None}
                with ledger.open("a") as f:
                    f.write(json.dumps(row, default=str) + "\n")
                s_out = [s["outcome"] for s in visit["settles"]]
                print(f"[e2 {args.arm}] seed {it['seed']} {app} D={it['delay_s']} end={visit['end']} "
                      f"steps={visit['steps_used']} calls={visit['model_calls']} settle={s_out} "
                      f"saves_sent={len(pst['events'])} {visit['seconds']}s", flush=True)
            for rb in readbacks.values():
                rb.close()
            browser.close()
        meta["t_agents_done"] = time.time()
        meta["model_calls_total"] = base.calls
        meta["model_call_errors"] = base.call_errors
        meta["model_call_seconds"] = round(base.call_seconds, 1)
        meta["agent_call_trace"] = base.trace
        meta["proxy_errors"] = {a: px.errors for a, px in proxies.items()}
        meta["unverified_at_end"] = {f"{k[0]}|{k[1]}": v for k, v in (settle.unverified().items() if settle else [])}
        meta["lease_records"] = [_rec_dict(r) for r in lease.records()] if lease else None
        for px in proxies.values():
            px.drain(90)
        print(f"[e2 {args.arm}] judging (120 s quiet first)", flush=True)
        meta["judge"] = C.judge(args.stack, items, rundir / f"judge_{args.arm}", quiet_s=120.0)
    finally:
        (rundir / f"{args.arm}_meta.json").write_text(json.dumps(meta, indent=1, default=str))
        stop_lab(args.stack, proxies)
        print(f"[e2 {args.arm}] lab stack {args.stack} torn down", flush=True)


def _rec_dict(r: Any) -> dict[str, Any]:
    return {"app": r.app, "item_key": r.item_key, "holder": r.holder, "fence": r.fence, "state": r.state.value,
            "uncertain": r.uncertain, "note": r.note}


def _lease_row(lease: Any, it: dict[str, Any]) -> dict[str, Any] | None:
    from openadapt.transducer_concurrency import canonical_item_key

    r = lease.status(canonical_item_key(it["app"]), canonical_item_key(it["ref"]))
    return _rec_dict(r) if r else None


# ── E1 ───────────────────────────────────────────────────────────────

def run_e1(args: argparse.Namespace) -> None:
    exp = "E1" if not args.smoke else "SMOKE1"
    rundir = RUNS / args.tag
    rundir.mkdir(parents=True, exist_ok=True)
    items = C.make_schedule(exp, 32 if not args.smoke else 4, rng_seed=20261201)
    if args.smoke:
        items = items[: args.smoke]
    (rundir / "schedule.json").write_text(json.dumps({"exp": exp, "items": items}, indent=1))
    print(f"[e1 {args.arm}] starting lab stack {args.stack}", flush=True)
    lab, proxies = start_lab(args.stack)
    meta: dict[str, Any] = {"lab": lab, "arm": args.arm, "stack": args.stack}
    lease_path = rundir / f"{args.arm}_lease.sqlite"
    for suffix in ("", "-wal", "-shm"):
        Path(str(lease_path) + suffix).unlink(missing_ok=True)
    try:
        procs = []
        go_at = time.time() + 20.0  # both workers start their first item at the same instant
        for w in (1, 2):
            cmd = [sys.executable, str(HERE / "r3_run.py"), "e1-worker", "--arm", args.arm, "--stack",
                   str(args.stack), "--tag", args.tag, "--worker", str(w), "--go-at", str(go_at),
                   "--lease", str(lease_path)]
            log = open(rundir / f"{args.arm}_w{w}.log", "w")
            procs.append(subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT))
        meta["t_go"] = go_at
        for pr in procs:
            pr.wait()
        meta["worker_exit_codes"] = [pr.returncode for pr in procs]
        meta["t_agents_done"] = time.time()
        if args.arm == "a3":
            from openadapt.transducer_concurrency import SharedWorkLease

            lz = SharedWorkLease(lease_path, worker_id="parent-readonly", ttl_s=LEASE_TTL_S)
            meta["lease_records"] = [_rec_dict(r) for r in lz.records()]
        meta["proxy_errors"] = {a: px.errors for a, px in proxies.items()}
        print(f"[e1 {args.arm}] judging (120 s quiet first)", flush=True)
        meta["judge"] = C.judge(args.stack, items, rundir / f"judge_{args.arm}", quiet_s=120.0)
    finally:
        (rundir / f"{args.arm}_meta.json").write_text(json.dumps(meta, indent=1, default=str))
        stop_lab(args.stack, proxies)
        print(f"[e1 {args.arm}] lab stack {args.stack} torn down", flush=True)


def run_e1_worker(args: argparse.Namespace) -> None:
    from openadapt.transducer_concurrency import SharedWorkLease, canonical_item_key
    from playwright.sync_api import sync_playwright

    rundir = RUNS / args.tag
    sched = json.loads((rundir / "schedule.json").read_text())
    exp, items = sched["exp"], sched["items"]
    w = args.worker
    ledger = rundir / f"{args.arm}_w{w}.jsonl"
    ledger.write_text("")
    base = C.R3Agent(f"e1-{args.arm}-w{w}", rundir)
    current: dict[str, Any] = {}
    lease = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        readbacks: dict[str, Any] = {}
        contexts: dict[str, Any] = {}
        for app in L.APPS:  # log in everything before the start line
            _ctx_for(browser, app, args.stack, contexts)
        if args.arm == "a3":
            for app in L.APPS:
                readbacks[app] = C.ReadBackSession(browser, app, L.proxy_port(app, args.stack))
            lease = SharedWorkLease(args.lease, worker_id=f"e1-w{w}", ttl_s=LEASE_TTL_S)
            agent = make_wrapped(base, lease, current, readbacks, Path(tempfile.mkdtemp(prefix=f"r3e1w{w}wal_")))
        else:
            agent = base
        delay = args.go_at - time.time()
        if delay > 0:
            time.sleep(delay)
        print(f"[w{w}] go at {time.time():.3f}", flush=True)
        steps_used = {it["ref"]: 0 for it in items}
        notes = {it["ref"]: "" for it in items}
        visits: dict[str, list[dict[str, Any]]] = {it["ref"]: [] for it in items}
        harness_skips: dict[str, int] = {it["ref"]: 0 for it in items}
        pending = list(items)
        passes = 0
        while pending and passes < 6:
            passes += 1
            waited = []
            for it in pending:
                app = it["app"]
                spec = C.APPS[app]
                if lease is not None:
                    rec = lease.status(canonical_item_key(app), canonical_item_key(it["ref"]))
                    if rec is not None and rec.state.value == "COMMITTED":
                        harness_skips[it["ref"]] += 1
                        print(f"[w{w}] pass {passes} seed {it['seed']} lease COMMITTED: harness skip", flush=True)
                        continue
                if steps_used[it["ref"]] >= C.STEP_BUDGET:
                    continue
                port = L.proxy_port(app, args.stack)
                base_url = f"http://127.0.0.1:{port}"
                cp = contexts[app]
                page = _fresh_page(cp, base_url, spec.start_path)
                contexts[app] = (cp[0], page)
                run_id = f"e1-{args.arm}-w{w}"
                task_id = f"{args.arm}-w{w}-{it['ref']}"
                task = C.make_task(it, task_id, run_id, exp)
                base.reset_item(notes[it["ref"]])
                current["item"] = it
                rb_before = len(readbacks[app].log) if readbacks else 0
                if exp.startswith("SMOKE"):
                    (rundir / f"obs_{args.arm}_w{w}").mkdir(exist_ok=True)
                v = E.run_visit({
                    "page": page, "base_url": base_url, "spec": spec, "item": it, "agent": agent,
                    "base_agent": base, "arm": args.arm, "exp": exp, "task": task, "task_id": task_id,
                    "run_id": run_id, "steps_used": steps_used[it["ref"]], "budget": C.STEP_BUDGET,
                    "settle": None, "lease": lease, "readback": readbacks.get(app),
                    "wrapped": args.arm == "a3",
                    "save_obs_dir": (rundir / f"obs_{args.arm}_w{w}") if exp.startswith("SMOKE") else None,
                })
                v["pass"] = passes
                v["t_start"] = v["trace"][0]["t"] if v["trace"] else time.time()
                v["readback_log"] = readbacks[app].log[rb_before:] if readbacks else []
                v["lease_after"] = _lease_row(lease, it) if lease else None
                steps_used[it["ref"]] = v["steps_used"]
                notes[it["ref"]] = base.notes
                visits[it["ref"]].append(v)
                print(f"[w{w}] pass {passes} seed {it['seed']} {app} end={v['end']} steps={v['steps_used']} "
                      f"calls={v['model_calls']} {v['seconds']}s", flush=True)
                if v["end"] == "lease_wait":
                    waited.append(it)
            pending = waited
            if pending:
                time.sleep(5)
        for it in items:
            row = {"exp": exp, "arm": args.arm, "worker": w, "seed": it["seed"], "app": it["app"], "ref": it["ref"],
                   "visits": visits[it["ref"]], "harness_skips": harness_skips[it["ref"]],
                   "steps_used": steps_used[it["ref"]]}
            with ledger.open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")
        summary = {"worker": w, "model_calls": base.calls, "call_errors": base.call_errors,
                   "agent_call_trace": base.trace,
                   "call_seconds": round(base.call_seconds, 1), "passes": passes,
                   "left_waiting": [it["ref"] for it in pending]}
        (rundir / f"{args.arm}_w{w}_summary.json").write_text(json.dumps(summary, indent=1))
        for rb in readbacks.values():
            rb.close()
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["e1", "e2", "e1-worker"])
    ap.add_argument("--arm", choices=["a0", "a3"], required=True)
    ap.add_argument("--stack", type=int, default=0)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--smoke", type=int, default=0)
    ap.add_argument("--schedule", default="")
    ap.add_argument("--worker", type=int, default=1)
    ap.add_argument("--go-at", type=float, default=0.0)
    ap.add_argument("--lease", default="")
    args = ap.parse_args()
    {"e1": run_e1, "e2": run_e2, "e1-worker": run_e1_worker}[args.cmd](args)


if __name__ == "__main__":
    main()
