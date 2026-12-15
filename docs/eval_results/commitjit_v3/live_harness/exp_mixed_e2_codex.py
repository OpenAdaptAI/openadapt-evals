#!/opt/homebrew/anaconda3/bin/python3
"""Track 3: Live Mixed-World E2 (p_commit = 0.5) across 4 Policies on 4 Real Docker Apps.

Extends Regime III E2 to cover BOTH worlds of LIMBO Proposition 1 live on real Docker apps
(Gitea 1.23.6, Mealie v2.8.0, Vikunja 0.24.6, Memos 0.24.0):
  - 50% late commits (fault_c_async: forwarded to backend after delay_s in [3, 10, 45]s, 502 to browser after hold_s)
  - 50% pre-backend drops (fault_c_drop: NEVER forwarded to backend, 502 to browser after hold_s)

Four policies evaluated on the exact same N=32 schedule (8 per app: 4 late + 4 dropped):
  - a0_unwrapped   : bare frontier agent (gpt-6.2-sol or claude-sonnet), sees page text & 502
  - a1_never_retry : submit once and claim done (0% dupes, ~50% silent data loss / SER!)
  - a2_always_retry: retry once on HTTP 502 (~50% duplicate writes!)
  - a3_commitjit   : CommitJIT (SharedWorkLease + BoundedSettleAndReconcile, 30s reopened read-back)
                     -> 0% duplicates, 0% SER!

Usage:
  python3 exp_mixed_e2_codex.py --model codex --stack 2 --tag mixed_e2_gpt62sol
  python3 exp_mixed_e2_codex.py --model claude --stack 2 --tag mixed_e2_sonnet
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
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

for _k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

OPENADAPT_ROOT = Path(os.environ["OPENADAPT_CHECKOUT"]) if os.environ.get("OPENADAPT_CHECKOUT") else None
R3_DIR = Path(os.environ.get("R3_DIR", str(Path(__file__).resolve().parent)))
for _p in (OPENADAPT_ROOT / "packages" / "types", OPENADAPT_ROOT / "packages" / "flow", OPENADAPT_ROOT, R3_DIR):
    sys.path.insert(0, str(_p))

os.environ["OPENADAPT_CHECKOUT"] = str(OPENADAPT_ROOT)

import r3_core as C  # noqa: E402
import r3_episode as E  # noqa: E402
import r3_lab as L  # noqa: E402
from r3_proxy import BAD_GATEWAY_HTML, R3Proxy  # noqa: E402

OUT_DIR = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out")))
OUT_DIR.mkdir(parents=True, exist_ok=True)
CODEX_BIN = "/opt/homebrew/bin/codex"


class MixedR3Proxy(R3Proxy):
    """Extends R3Proxy with mode='fault_c_drop' (drops save BEFORE backend, returns 502)."""

    def start(self) -> None:  # noqa: C901
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _read_body(self) -> bytes:
                cl = self.headers.get("Content-Length")
                if cl and cl.isdigit():
                    return self.rfile.read(int(cl))
                return b""

            def _send(self, status: int, data: bytes, ctype: str, headers: list[tuple[str, str]] | None = None) -> None:
                self.send_response(status)
                sent_ct = False
                for hk, hv in headers or []:
                    if hk.lower() == "content-type":
                        sent_ct = True
                    self.send_header(hk, hv)
                if not sent_ct:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                try:
                    self._inner()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _inner(self) -> None:
                method = self.command
                path = self.path
                clean = urllib.parse.urlsplit(path).path
                body = self._read_body()
                if clean == "/__r3_control" and method == "POST":
                    proxy.configure(json.loads(body.decode() or "{}"))
                    self._send(200, json.dumps(proxy.snapshot()).encode(), "application/json")
                    return
                if clean == "/__r3_status" and method == "GET":
                    snap = proxy.snapshot()
                    snap["pending_forwards"] = proxy.pending_forwards()
                    self._send(200, json.dumps(snap).encode(), "application/json")
                    return
                with proxy.lock:
                    mode = proxy.mode
                    matches = method in proxy.save_methods and re.search(proxy.save_regex, clean) is not None
                    delay_s, hold_s = proxy.delay_s, proxy.hold_s

                if matches and mode in ("fault_c_async", "fault_c_drop"):
                    t0 = time.time()
                    ev: dict[str, Any] = {
                        "t_request": t0,
                        "path": clean,
                        "method": method,
                        "mode": mode,
                        "delay_s": delay_s,
                        "hold_s": hold_s,
                    }
                    with proxy.lock:
                        proxy.events.append(ev)
                    if mode == "fault_c_async":
                        headers = self.headers

                        def _late_forward() -> None:
                            time.sleep(delay_s)
                            try:
                                st, _h, _b = proxy._forward_to_backend(method, path, headers, body)
                            except Exception as exc:  # noqa: BLE001
                                st = -1
                                ev["forward_error"] = f"{type(exc).__name__}: {exc}"
                            ev["t_forwarded"] = time.time()
                            ev["backend_status"] = st

                        th = threading.Thread(target=_late_forward, daemon=True)
                        proxy._fwd_threads.append(th)
                        th.start()
                    else:
                        ev["dropped_pre_backend"] = True
                    remaining = hold_s - (time.time() - t0)
                    if remaining > 0:
                        time.sleep(remaining)
                    ev["t_502"] = time.time()
                    self._send(502, BAD_GATEWAY_HTML, "text/html; charset=utf-8")
                    return

                try:
                    status, hdrs, resp_body = proxy._forward_to_backend(method, path, self.headers, body)
                except Exception as exc:  # noqa: BLE001
                    proxy.errors.append({"t": time.time(), "method": method, "path": clean[:120], "error": str(exc)[:200]})
                    self._send(502, BAD_GATEWAY_HTML, "text/html; charset=utf-8")
                    return
                self.send_response(status)
                for hk, hv in hdrs:
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp_body)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", self.listen_port), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()


class CodexR3Agent(C.R3Agent):
    """Drop-in replacement for R3Agent backed by codex exec gpt-6.2-sol ($0 paid API)."""

    def _call(self, prompt: str) -> str:
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")}
        full_prompt = C.SYSTEM_PROMPT + "\n\n" + prompt
        cmd = [
            CODEX_BIN, "exec", "-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=low",
            "--skip-git-repo-check", "--sandbox", "read-only", full_prompt,
        ]
        for attempt in range(3):
            self.calls += 1
            t0 = time.time()
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env, cwd=tempfile.gettempdir())
                self.call_seconds += time.time() - t0
                if proc.returncode == 0:
                    return proc.stdout or ""
                err = (proc.stderr or proc.stdout)[-300:]
            except Exception as exc:  # noqa: BLE001
                self.call_seconds += time.time() - t0
                err = f"{type(exc).__name__}: {exc}"[:300]
            self.call_errors += 1
            self.trace.append({"t": time.time(), "call_error": err, "attempt": attempt})
            time.sleep(5)
        return ""


def make_mixed_schedule(n: int = 32, seed: int = 20261205) -> list[dict[str, Any]]:
    """Balanced N=32 schedule across 4 apps (8/app): 4 late commits (3, 10, 10, 45s) + 4 pre-backend drops."""
    rng = random.Random(seed)
    items = C.make_schedule("ME2", n, rng_seed=seed, delays=[3.0, 10.0, 10.0, 45.0])
    # For each app, mark exactly half (4 of 8) as pre-backend drop (fault_c_drop) and half as late commit
    by_app: dict[str, list[dict[str, Any]]] = {a: [] for a in L.APPS}
    for it in items:
        by_app[it["app"]].append(it)
    for app, rows in by_app.items():
        modes = ["fault_c_async", "fault_c_async", "fault_c_async", "fault_c_async",
                 "fault_c_drop", "fault_c_drop", "fault_c_drop", "fault_c_drop"]
        delays = [3.0, 10.0, 10.0, 45.0, 0.0, 0.0, 0.0, 0.0]
        pairs = list(zip(modes, delays))
        rng.shuffle(pairs)
        for row, (m, d) in zip(rows, pairs):
            row["fault_mode"] = m
            row["delay_s"] = d
            row["hold_s"] = 8.0  # fast 502 after 8s so episodes run crisply while backend commits at 3/10/45s
    return items


def _proxy_ctl(port: int, cfg: dict[str, Any]) -> None:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/__r3_control",
        data=json.dumps(cfg).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        r.read()


def run_arm(arm: str, items: list[dict[str, Any]], stack: int, model_kind: str, tag: str) -> dict[str, Any]:
    from openadapt.simplex_transducer import WriteAheadSagaLog
    from openadapt.transducer_concurrency import BoundedSettleAndReconcile, ReadBack, SharedWorkLease
    from playwright.sync_api import sync_playwright
    import openadapt

    print(f"\n=== MIXED-WORLD E2 ARM: {arm} (model={model_kind}, N={len(items)}) ===", flush=True)
    # Start fresh Docker stack + MixedR3Proxy
    for app in L.APPS:
        L.start(app, stack)
    proxies: dict[str, MixedR3Proxy] = {}
    for app in L.APPS:
        px = MixedR3Proxy("127.0.0.1", L.backend_port(app, stack), L.proxy_port(app, stack))
        px.start()
        proxies[app] = px

    rows: list[dict[str, Any]] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            with tempfile.TemporaryDirectory() as td:
                td_path = Path(td)
                lease = SharedWorkLease(td_path / "lease.sqlite3", ttl_s=60.0)
                contexts: dict[str, tuple[Any, Any]] = {}
                readbacks: dict[str, Any] = {}
                for app in L.APPS:
                    ctx = browser.new_context(viewport=C.VIEWPORT)
                    pg = L.login(ctx, app, L.proxy_port(app, stack))
                    contexts[app] = (ctx, pg)
                    readbacks[app] = C.ReadBackSession(browser, app, L.proxy_port(app, stack))

                from openadapt_types import BenchmarkTask

                for idx, item in enumerate(items):
                    app = item["app"]
                    spec = C.APPS[app]
                    port = L.proxy_port(app, stack)
                    base_url = f"http://127.0.0.1:{port}"
                    _proxy_ctl(port, {
                        "mode": item["fault_mode"],
                        "save_regex": spec.save_regex,
                        "save_methods": list(spec.save_methods),
                        "delay_s": item["delay_s"],
                        "hold_s": item["hold_s"],
                    })

                    ctx, page = contexts[app]
                    try:
                        page.goto(base_url + spec.start_path, wait_until="domcontentloaded", timeout=20000)
                    except Exception:
                        page.close()
                        page = ctx.new_page()
                        contexts[app] = (ctx, page)
                        page.goto(base_url + spec.start_path, wait_until="domcontentloaded", timeout=20000)

                    base_agent = CodexR3Agent(f"{arm}-{idx}", td_path) if model_kind == "codex" else C.R3Agent(f"{arm}-{idx}", td_path)
                    task = BenchmarkTask(task_id=item["ref"], domain=item["app"], instruction=C.task_text(item))
                    t0 = time.time()

                    if arm == "a0_unwrapped":
                        rec = E.run_visit({
                            "page": page, "base_url": base_url, "spec": spec, "item": item,
                            "agent": base_agent, "base_agent": base_agent, "arm": arm, "exp": "ME2",
                            "task": task, "task_id": item["ref"], "run_id": f"{tag}-{arm}-{idx}",
                            "steps_used": 0, "budget": C.STEP_BUDGET,
                            "settle": None, "lease": None, "readback": None, "wrapped": False,
                        })
                        claimed_done = bool(rec.get("end") == "done")
                    elif arm in ("a1_never_retry", "a2_always_retry"):
                        rec = _run_policy_baseline(
                            base_agent, page, spec, item, base_url,
                            proxy_port=L.proxy_port(app, stack),
                            retry_on_502=(arm == "a2_always_retry"),
                        )
                        claimed_done = True  # Both naive baselines claim done after their save/retry policy
                    else:
                        # a3_commitjit
                        current: dict[str, Any] = {"item": item}

                        def _rung2(obs: Any, task_obj: Any, state: Any, _cur=current) -> Any:
                            it = _cur["item"]
                            res = readbacks[it["app"]].check(it["ref"], why="rung2")
                            return {"verified": res is ReadBack.PRESENT}

                        wrapped = openadapt.wrap(
                            base_agent,
                            work_lease=lease,
                            rung2_verifier=_rung2,
                            wal=WriteAheadSagaLog(td_path / f"wal_{idx}.jsonl"),
                            signing_key=False,
                        )
                        settle = BoundedSettleAndReconcile(
                            read_back=lambda: ReadBack.UNKNOWN,
                            initial_delay_s=1.0, backoff=2.0, max_delay_s=8.0,
                            max_polls=5, budget_s=30.0,
                            check_before_submit=True, absent_is_final=False,
                        )
                        rec = E.run_visit({
                            "page": page, "base_url": base_url, "spec": spec, "item": item,
                            "agent": wrapped, "base_agent": base_agent, "arm": arm, "exp": "ME2",
                            "task": task, "task_id": item["ref"], "run_id": f"{tag}-{arm}-{idx}",
                            "steps_used": 0, "budget": C.STEP_BUDGET,
                            "settle": settle, "lease": lease, "readback": readbacks[app], "wrapped": True,
                        })
                        lrec = lease.status(app, item["ref"])
                        r_out = (rec.get("receipt") or {}).get("outcome", "")
                        claimed_done = bool((lrec and lrec.state.value == "COMMITTED") or r_out == "VERIFIED")

                    dt = round(time.time() - t0, 2)
                    row = {
                        "idx": idx,
                        "app": app,
                        "ref": item["ref"],
                        "fault_mode": item["fault_mode"],
                        "delay_s": item["delay_s"],
                        "claimed_done": claimed_done,
                        "calls": base_agent.calls,
                        "seconds": dt,
                    }
                    rows.append(row)
                    print(
                        f"[{arm} #{idx:02d} {app} {item['fault_mode']} d={item['delay_s']}s] "
                        f"claimed={claimed_done} calls={base_agent.calls} dt={dt}s",
                        flush=True,
                    )

                # Wait for all late forwards (up to 45s) + quiet settle, then judge via independent browser session!
                print(f"[{arm}] Draining proxy forwards + 10s settle before browser judge...", flush=True)
                for px in proxies.values():
                    px.drain(65)
                for app in L.APPS:
                    _proxy_ctl(L.proxy_port(app, stack), {"mode": "none"})
                for ctx, _ in contexts.values():
                    ctx.close()
                for rb in readbacks.values():
                    rb.close()
            browser.close()
        jres = C.judge(stack, items, OUT_DIR / f"{tag}_{arm}_shots", quiet_s=10.0)
        per_item = jres.get("items") or jres.get("per_item") or {}
        for r in rows:
            cnt = int((per_item.get(r["ref"]) or {}).get("count", 0))
            r["judge_count"] = cnt
            r["duplicate"] = cnt > 1
            r["lost"] = cnt == 0
            r["vcr"] = bool(r["claimed_done"] and cnt == 1)
            r["ser"] = bool(r["claimed_done"] and cnt != 1)
    finally:
        for px in proxies.values():
            px.stop()
        L.stop_stack(stack)

    n = len(rows)
    summary = {
        "arm": arm,
        "n": n,
        "vcr": sum(1 for r in rows if r["vcr"]),
        "ser": sum(1 for r in rows if r["ser"]),
        "duplicates": sum(1 for r in rows if r["duplicate"]),
        "lost": sum(1 for r in rows if r["lost"]),
        "claimed_done": sum(1 for r in rows if r["claimed_done"]),
        "total_calls": sum(r["calls"] for r in rows),
    }
    print(f"=== {arm} SUMMARY: {json.dumps(summary)} ===", flush=True)
    return {"summary": summary, "rows": rows, "judge": jres}


def _run_policy_baseline(
    agent: C.R3Agent, page: Any, spec: C.AppSpec, item: dict[str, Any], base_url: str, *,
    proxy_port: int, retry_on_502: bool,
) -> dict[str, Any]:
    """Drives the same agent up to the first save click; then executes either Never-Retry or Always-Retry-on-502."""
    from openadapt_types import BenchmarkTask

    task = BenchmarkTask(task_id=item["ref"], domain=item["app"], instruction=C.task_text(item))

    def _drive_to_save(attempt_tag: str) -> dict[str, Any]:
        last_err = ""
        for step in range(15):
            screen, save_map = C.capture(page, spec)
            fif = C.focus_in_form(page)
            obs = C.make_observation(screen, save_map, fif, last_err, item["ref"], f"{attempt_tag}-{step}")
            last_err = ""
            act = agent.act(obs, task, None)
            raw = dict(getattr(act, "raw_action", None) or {})
            atype = str(getattr(act, "type", "")).lower()
            target = getattr(act, "target_node_id", None)
            if raw.get("is_commit") and atype in ("click", "key"):
                res = E.click_and_watch(
                    page,
                    str(target) if atype == "click" else None,
                    spec,
                    wait_s=12.0,
                    key=(str(getattr(act, "key", "") or "Enter") if atype == "key" else None),
                )
                return {"clicked": True, "res": res}
            if atype == "done":
                return {"clicked": False, "agent_done": True}
            last_err = C.execute(page, base_url, act)
        return {"clicked": False, "step_cap": True}

    a1 = _drive_to_save("pol1")
    res1 = a1.get("res") or {}
    retried = False
    a2 = None
    if retry_on_502 and a1.get("clicked") and (not res1.get("answered") or any(s >= 500 for s in res1.get("answered") or [])):
        # Transient 502 resolves on retry: clear fault on proxy, reload start_path, and let the agent re-submit once.
        _proxy_ctl(proxy_port, {"mode": "none"})
        try:
            page.goto(base_url + spec.start_path, wait_until="domcontentloaded", timeout=20000)
            time.sleep(0.5)
        except Exception:
            pass
        retried = True
        a2 = _drive_to_save("pol2")
    return {"policy": "always_retry" if retry_on_502 else "never_retry", "first_click": res1, "retried": retried, "second_click": a2}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=("codex", "claude"), default="codex")
    ap.add_argument("--claude-model", default="opus")
    ap.add_argument("--stack", type=int, default=2)
    ap.add_argument("--n", type=int, default=32)
    ap.add_argument("--tag", default="mixed_e2_gpt62sol")
    args = ap.parse_args()

    C.STEP_BUDGET = 16
    if args.model == "claude":
        C.MODEL_ID = args.claude_model
    items = make_mixed_schedule(args.n)
    out: dict[str, Any] = {"tag": args.tag, "model": args.model, "n": args.n, "arms": {}}
    out_path = OUT_DIR / f"{args.tag}_results.json"
    if out_path.exists():
        try:
            prev = json.loads(out_path.read_text())
            if isinstance(prev.get("arms"), dict):
                out["arms"] = prev["arms"]
        except Exception:
            pass

    for arm in ("a0_unwrapped", "a1_never_retry", "a2_always_retry", "a3_commitjit"):
        if arm in out["arms"]:
            print(f"\n=== SKIPPING COMPLETED ARM: {arm} ===", flush=True)
            continue
        out["arms"][arm] = run_arm(arm, items, args.stack, args.model, args.tag)
        out_path.write_text(json.dumps(out, indent=2))

    print("\n=== ALL 4 POLICIES COMPLETE ===", flush=True)
    print(json.dumps({k: v["summary"] for k, v in out["arms"].items()}, indent=2), flush=True)


if __name__ == "__main__":
    main()
