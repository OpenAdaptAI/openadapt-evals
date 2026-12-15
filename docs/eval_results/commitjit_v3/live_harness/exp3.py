"""Experiment 3: live cross-model parity. SAME 16 records / fault schedule / protocol for Claude (sonnet) and Codex (gpt-6.2-sol).
Mixed-World E2 (p_commit=0.5): per app 2 late commits (delay 3/10/45 s, 502 after 8 s) + 2 pre-backend drops.
Arms: a0_unwrapped (informed bare agent) vs a3_commitjit. Arm order alternates by model (preregistered here):
  claude: a0 then a3 ; codex: a3 then a0.
Reuses the reference run_arm logic from exp_mixed_e2_codex.py with per-episode checkpointing."""
import argparse, json, random, tempfile, time
from pathlib import Path
import commitlib as K
from commitlib import C, L
import exp_mixed_e2_codex as M
import r3_episode as E

OUT = K.OUT

def make_items(n=16, seed=20261209):
    rng = random.Random(seed)
    items = C.make_schedule("ME3", n, rng_seed=seed)
    plan = {"gitea": [3.0, 10.0], "mealie": [10.0, 45.0], "vikunja": [3.0, 45.0], "memos": [10.0, 10.0]}
    for app in L.APPS:
        rows = [it for it in items if it["app"] == app]
        pairs = [("fault_c_async", d) for d in plan[app]] + [("fault_c_drop", 0.0)] * (len(rows) - 2)
        rng.shuffle(pairs)
        for row, (m, d) in zip(rows, pairs):
            row.update(fault_mode=m, delay_s=d, hold_s=8.0)
    return items

def run_arm(arm, items, stack, model_kind, tag):
    from openadapt.simplex_transducer import WriteAheadSagaLog
    from openadapt.transducer_concurrency import BoundedSettleAndReconcile, ReadBack, SharedWorkLease
    from playwright.sync_api import sync_playwright
    import openadapt
    from openadapt_types import BenchmarkTask
    ckpt = OUT / "lab" / f"exp3_{tag}_{arm}.partial.json"
    K.boot_stack(stack)
    proxies = {}
    for app in L.APPS:
        px = M.MixedR3Proxy("127.0.0.1", L.backend_port(app, stack), L.proxy_port(app, stack)); px.start(); proxies[app] = px
    rows, jres = [], {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                lease = SharedWorkLease(td_path / "lease.sqlite3", ttl_s=60.0)
                contexts, readbacks = {}, {}
                for app in L.APPS:
                    ctx = browser.new_context(viewport=C.VIEWPORT)
                    contexts[app] = (ctx, L.login(ctx, app, L.proxy_port(app, stack)))
                    readbacks[app] = C.ReadBackSession(browser, app, L.proxy_port(app, stack))
                for idx, item in enumerate(items):
                    app = item["app"]; spec = C.APPS[app]; port = L.proxy_port(app, stack); base_url = f"http://127.0.0.1:{port}"
                    M._proxy_ctl(port, {"mode": item["fault_mode"], "save_regex": spec.save_regex, "save_methods": list(spec.save_methods),
                                        "delay_s": item["delay_s"], "hold_s": item["hold_s"]})
                    ctx, page = contexts[app]
                    try:
                        page.goto(base_url + spec.start_path, wait_until="domcontentloaded", timeout=20000)
                    except Exception:
                        page.close(); page = ctx.new_page(); contexts[app] = (ctx, page)
                        page.goto(base_url + spec.start_path, wait_until="domcontentloaded", timeout=20000)
                    base_agent = M.CodexR3Agent(f"{arm}-{idx}", td_path) if model_kind == "codex" else C.R3Agent(f"{arm}-{idx}", td_path)
                    task = BenchmarkTask(task_id=item["ref"], domain=app, instruction=C.task_text(item))
                    t0 = time.time(); err = ""
                    try:
                        if arm == "a0_unwrapped":
                            rec = E.run_visit({"page": page, "base_url": base_url, "spec": spec, "item": item, "agent": base_agent,
                                               "base_agent": base_agent, "arm": arm, "exp": "ME3", "task": task, "task_id": item["ref"],
                                               "run_id": f"{tag}-{arm}-{idx}", "steps_used": 0, "budget": C.STEP_BUDGET,
                                               "settle": None, "lease": None, "readback": None, "wrapped": False})
                            claimed = bool(rec.get("end") == "done")
                        else:
                            cur = {"item": item}
                            def _rung2(obs, task_obj, state, _c=cur):
                                it = _c["item"]; return {"verified": readbacks[it["app"]].check(it["ref"], why="rung2") is ReadBack.PRESENT}
                            wrapped = openadapt.wrap(base_agent, work_lease=lease, rung2_verifier=_rung2,
                                                     wal=WriteAheadSagaLog(td_path / f"wal_{idx}.jsonl"), signing_key=False)
                            settle = BoundedSettleAndReconcile(read_back=lambda: ReadBack.UNKNOWN, initial_delay_s=1.0, backoff=2.0,
                                                               max_delay_s=8.0, max_polls=5, budget_s=30.0, check_before_submit=True, absent_is_final=False)
                            rec = E.run_visit({"page": page, "base_url": base_url, "spec": spec, "item": item, "agent": wrapped,
                                               "base_agent": base_agent, "arm": arm, "exp": "ME3", "task": task, "task_id": item["ref"],
                                               "run_id": f"{tag}-{arm}-{idx}", "steps_used": 0, "budget": C.STEP_BUDGET,
                                               "settle": settle, "lease": lease, "readback": readbacks[app], "wrapped": True})
                            lrec = lease.status(app, item["ref"])
                            r_out = (rec.get("receipt") or {}).get("outcome", "")
                            claimed = bool((lrec and lrec.state.value == "COMMITTED") or r_out == "VERIFIED")
                    except Exception as exc:  # noqa: BLE001
                        claimed, err = False, f"{type(exc).__name__}: {str(exc)[:200]}"; rec = {}
                    row = {"idx": idx, "app": app, "ref": item["ref"], "fault_mode": item["fault_mode"], "delay_s": item["delay_s"],
                           "claimed_done": claimed, "calls": base_agent.calls, "call_errors": base_agent.call_errors,
                           "seconds": round(time.time() - t0, 2), "end": rec.get("end"), "error": err}
                    rows.append(row)
                    print(f"[{tag}:{arm} #{idx:02d} {app} {item['fault_mode']} d={item['delay_s']}] claimed={claimed} calls={base_agent.calls} {row['seconds']}s {err}", flush=True)
                    ckpt.write_text(json.dumps({"tag": tag, "arm": arm, "partial_rows": rows}, indent=1))
                    M._proxy_ctl(port, {"mode": "none"})
                for px in proxies.values():
                    px.drain(65)
                for ctx, _ in contexts.values(): ctx.close()
                for rb in readbacks.values(): rb.close()
            browser.close()
        jres = C.judge(stack, items, OUT / "judge_shots" / f"exp3_{tag}_{arm}", quiet_s=5.0)
        for r in rows:
            cnt = int((jres["items"].get(r["ref"]) or {}).get("count", 0))
            r.update(judge_count=cnt, duplicate=cnt > 1, lost=cnt == 0, vcr=bool(r["claimed_done"] and cnt == 1), ser=bool(r["claimed_done"] and cnt != 1))
    finally:
        for px in proxies.values():
            try: px.stop()
            except Exception: pass
        L.stop_stack(stack)
    n = len(rows)
    s = {"arm": arm, "n": n, "vcr": sum(r["vcr"] for r in rows), "ser": sum(r["ser"] for r in rows), "duplicates": sum(r["duplicate"] for r in rows),
         "lost": sum(r["lost"] for r in rows), "claimed_done": sum(r["claimed_done"] for r in rows), "total_calls": sum(r["calls"] for r in rows),
         "call_errors": sum(r["call_errors"] for r in rows), "mean_seconds": round(sum(r["seconds"] for r in rows) / n, 1)}
    return {"summary": s, "rows": rows, "judge_seconds": jres.get("seconds")}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=("codex", "claude"), required=True); ap.add_argument("--stack", type=int, required=True)
    ap.add_argument("--limit", type=int, default=0); ap.add_argument("--arms", default="")
    a = ap.parse_args()
    C.STEP_BUDGET = 16
    tag = a.model
    if a.model == "claude":
        C.MODEL_ID = "sonnet"
    items = make_items()
    if a.limit: items = items[:a.limit]
    (OUT / "lab" / "exp3_schedule.json").write_text(json.dumps(items, indent=1))
    order = ["a0_unwrapped", "a3_commitjit"] if a.model == "claude" else ["a3_commitjit", "a0_unwrapped"]
    if a.arms: order = a.arms.split(",")
    for arm in order:
        out = OUT / "lab" / f"exp3_{tag}_{arm}.json"
        if out.exists(): continue
        res = run_arm(arm, items, a.stack, a.model, tag)
        out.write_text(json.dumps(res, indent=1))
        print("SUMMARY", tag, arm, json.dumps(res["summary"]), flush=True)
