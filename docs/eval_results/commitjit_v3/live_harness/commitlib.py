"""Shared harness for the ICML-spotlight live Docker experiments (Strike Team 3).

Everything runs against REAL Docker apps (gitea 1.23.6, mealie v2.8.0, vikunja 0.24.6,
memos 0.24.0) through the real HTTP fault proxy (MixedR3Proxy: forwards a save to the
backend after a delay or never, and answers the browser 502).

Experiments 1 and 2 use one scripted Playwright driver for ALL policies (no LLM), so the
only thing that differs between arms is the post-click policy. Lease = real
openadapt.transducer_concurrency.SharedWorkLease (fence tokens, HELD_UNCERTAIN).
The WAL is a small append-only JSONL journal written by this harness.
Judge = fresh Playwright context, logs in, opens list + each matching record's detail page.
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
import urllib.request
from math import comb
from pathlib import Path
from typing import Any

os.environ["NO_PROXY"] = "127.0.0.1,localhost"
os.environ["no_proxy"] = "127.0.0.1,localhost"
for _k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

HERE = Path(__file__).resolve().parent
R3_DIR = os.environ.get("R3_DIR", str(HERE))
OA = os.environ.get("OPENADAPT_CHECKOUT", "")
for _p in ([f"{OA}/packages/types", f"{OA}/packages/flow", OA] if OA else []) + [R3_DIR, str(HERE)]:
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)

import r3_core as C  # noqa: E402
import r3_lab as L  # noqa: E402
from exp_mixed_e2_codex import MixedR3Proxy  # noqa: E402  (real fault proxy: fault_c_async / fault_c_drop)
from openadapt.transducer_concurrency import SharedWorkLease, ClaimDecision  # noqa: E402

OUT = Path(os.environ.get("COMMITJIT_OUT_DIR", str(Path(__file__).resolve().parent / "out")))
HOLD_S = 1.5                    # proxy answers 502 this long after the click
COSTS = dict(c_dup=10.0, c_loss=10.0, c_esc=1.0, c_wait=0.01, c_act=0.05)
T_SETTLE = 10.0                 # settle window (s after the 502), static and adaptive
TAU_STAR = (COSTS["c_esc"] - COSTS["c_act"]) / COSTS["c_dup"]   # retry if P(late commit | absent) < 0.095


# ───────────────────────── stack / env ─────────────────────────

def boot_stack(stack: int) -> None:
    for attempt in range(3):          # memos first-signup occasionally times out under parallel load
        errs: list[Exception] = []

        def _go(a: str) -> None:
            try:
                L.start(a, stack)
            except Exception as exc:  # noqa: BLE001
                errs.append(exc)

        th = [threading.Thread(target=_go, args=(a,)) for a in L.APPS]
        [t.start() for t in th]
        [t.join() for t in th]
        if not errs:
            return
        print(f"boot attempt {attempt} failed: {errs[0]}", flush=True)
        L.stop_stack(stack)
    raise RuntimeError("stack boot failed 3x")


def _ctl(port: int, cfg: dict[str, Any]) -> None:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/__r3_control", data=json.dumps(cfg).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        r.read()


class Env:
    """One fresh 4-app stack + proxies + two logged-in worker contexts per app + read-back sessions."""

    def __init__(self, stack: int) -> None:
        from playwright.sync_api import sync_playwright
        self.stack = stack
        boot_stack(stack)                       # outside playwright (memos signup uses its own)
        self.px = {}
        for a in L.APPS:
            p = MixedR3Proxy("127.0.0.1", L.backend_port(a, stack), L.proxy_port(a, stack))
            p.start()
            self.px[a] = p
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        self.ctx: dict[tuple[str, str], Any] = {}
        for w in ("A", "B"):
            for a in L.APPS:
                c = self.browser.new_context(viewport=C.VIEWPORT)
                pg = L.login(c, a, L.proxy_port(a, stack))
                pg.close()
                self.ctx[(w, a)] = c
        self.rb = {a: C.ReadBackSession(self.browser, a, L.proxy_port(a, stack)) for a in L.APPS}
        self._verify_logins()
        self.n_readbacks = 0

    def _verify_logins(self) -> None:
        """Open (not submit) each app's create form for each worker; re-login if the session is not really logged in."""
        probe = {"app": "", "fields": {"title": "probe", "body": "probe", "content": "probe"}}
        for (w, a), c in list(self.ctx.items()):
            for attempt in range(4):
                try:
                    pg, _ = open_form(self, w, dict(probe, app=a))
                    pg.close()
                    break
                except Exception:
                    c.close()
                    c = self.browser.new_context(viewport=C.VIEWPORT)
                    L.login(c, a, L.proxy_port(a, self.stack)).close()
                    self.ctx[(w, a)] = c
                    time.sleep(2)
            else:
                raise RuntimeError(f"login verify failed {w} {a}")
        for a in L.APPS:
            if not (self.rb[a].page.url and "login" not in self.rb[a].page.url and "/auth" not in self.rb[a].page.url):
                self.rb[a].close()
                self.rb[a] = C.ReadBackSession(self.browser, a, L.proxy_port(a, self.stack))

    def base(self, app: str) -> str:
        return f"http://127.0.0.1:{L.proxy_port(app, self.stack)}"

    def set_fault(self, app: str, fault: dict[str, Any] | None) -> None:
        spec = C.APPS[app]
        if fault is None:
            _ctl(L.proxy_port(app, self.stack), {"mode": "none"})
        else:
            _ctl(L.proxy_port(app, self.stack), {
                "mode": fault["mode"], "save_regex": spec.save_regex, "save_methods": list(spec.save_methods),
                "delay_s": fault.get("delay_s", 0.0), "hold_s": HOLD_S})

    def readback(self, app: str, ref: str) -> str:
        self.n_readbacks += 1
        r = self.rb[app].check(ref, why="policy")
        return str(getattr(r, "value", r))

    def count(self, app: str, ref: str) -> int:
        self.n_readbacks += 1
        rbs = self.rb[app]
        lst = C.list_records(rbs.page, rbs.base, app, search=ref, thorough=False)
        return C.count_ref(lst, ref) if lst["ok"] else -1

    def drain_and_close(self) -> None:
        for p in self.px.values():
            p.drain(30)
        for a in L.APPS:
            try:
                _ctl(L.proxy_port(a, self.stack), {"mode": "none"})
            except Exception:
                pass
        for rb in self.rb.values():
            rb.close()
        for c in self.ctx.values():
            try:
                c.close()
            except Exception:
                pass
        try:
            self.browser.close()
            self.pw.stop()
        except Exception:
            pass

    def teardown(self) -> None:
        for p in self.px.values():
            try:
                p.stop()
            except Exception:
                pass
        L.stop_stack(self.stack)


# ───────────────────────── scripted UI submit ─────────────────────────

def open_form(env: Env, worker: str, it: dict[str, Any]) -> tuple[Any, Any]:
    app, f = it["app"], it["fields"]
    page = env.ctx[(worker, app)].new_page()
    base = env.base(app)
    if app == "gitea":
        page.goto(base + "/benchadmin/bench-repo/issues/new", wait_until="domcontentloaded", timeout=20000)
        page.fill("input[name=title]", f["title"], timeout=15000)
        page.fill("textarea[name=content]", f["body"], timeout=15000)
        save = page.locator("button:has-text('Create Issue')").first
    elif app == "mealie":
        page.goto(base + "/g/home/r/create/new", wait_until="domcontentloaded", timeout=20000)
        page.locator("input[type=text]:not([readonly])").first.fill(f["title"], timeout=15000)
        save = page.locator("button:has-text('Create')").last
    elif app == "vikunja":
        page.goto(base + "/projects/new", wait_until="domcontentloaded", timeout=20000)
        page.locator("input[placeholder^=\"The project\"]").first.fill(f["title"], timeout=15000)
        save = page.locator("button:has-text('Create')").first
    else:
        page.goto(base + "/", wait_until="domcontentloaded", timeout=20000)
        page.locator("textarea").first.fill(f["content"], timeout=15000)
        save = page.locator("button:has-text('Save')").first
    return page, save


def click_save(env: Env, page: Any, save: Any, app: str, fault: dict[str, Any] | None,
               wait_s: float = 8.0, crash_after_sent: bool = False) -> dict[str, Any]:
    """Arm the proxy fault for this ONE submission, click save, watch the save request/response."""
    import re
    from urllib.parse import urlsplit
    spec = C.APPS[app]
    seen: dict[str, Any] = {"sent": 0, "answered": [], "failed": 0, "error": ""}

    def match(req: Any) -> bool:
        try:
            return req.method in spec.save_methods and re.search(spec.save_regex, urlsplit(req.url).path) is not None
        except Exception:
            return False

    def on_req(r: Any) -> None:
        if match(r):
            seen["sent"] += 1

    def on_resp(r: Any) -> None:
        if match(r.request):
            seen["answered"].append(r.status)

    def on_fail(r: Any) -> None:
        if match(r):
            seen["failed"] += 1

    page.on("request", on_req)
    page.on("response", on_resp)
    page.on("requestfailed", on_fail)
    env.set_fault(app, fault)
    seen["t_click"] = time.time()
    try:
        save.click(timeout=8000, no_wait_after=True)
        end = time.time() + wait_s
        while time.time() < end:
            if crash_after_sent and seen["sent"]:
                break
            if seen["sent"] and (seen["answered"] or seen["failed"]):
                break
            page.wait_for_timeout(100)
    except Exception as exc:  # noqa: BLE001
        seen["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
    seen["t_end"] = time.time()
    try:
        if crash_after_sent:
            time.sleep(0.2)          # let the proxy register the request before the worker dies
        env.set_fault(app, None)
    except Exception:
        pass
    for ev, fn in (("request", on_req), ("response", on_resp), ("requestfailed", on_fail)):
        try:
            page.remove_listener(ev, fn)
        except Exception:
            pass
    return seen


def ok(res: dict[str, Any]) -> bool:
    return bool(res["answered"]) and all(200 <= s < 400 for s in res["answered"])


def submit(env: Env, worker: str, it: dict[str, Any], fault: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
    page, save = open_form(env, worker, it)
    res = click_save(env, page, save, it["app"], fault, **kw)
    try:
        page.close()
    except Exception:
        pass
    return res


# ───────────────────────── WAL + online learner ─────────────────────────

class Journal:
    """Append-only intent journal (JSONL). Shared durable storage that a takeover worker replays."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def add(self, ref: str, state: str, **kw: Any) -> None:
        with open(self.path, "a") as fh:
            fh.write(json.dumps({"t": time.time(), "ref": ref, "state": state, **kw}) + "\n")

    def last(self, ref: str) -> dict[str, Any] | None:
        out = None
        if self.path.exists():
            for ln in self.path.read_text().splitlines():
                r = json.loads(ln)
                if r["ref"] == ref:
                    out = r
        return out


class OnlineLearner:
    """Learns p_commit (Beta posterior) and the commit-delay tail from read-back observations only.

    Prior: Beta(1,1) on p_commit; delay prior = 2 pseudo-samples uniform on [0, 2*T_SETTLE]
    (so a fresh learner thinks a commit may still land after the settle window and escalates).
    q+(t) = P(a commit lands later | the record is still absent t seconds after the 502)
          = p(1-F(t)) / (p(1-F(t)) + (1-p)).
    Rule: while absent, retry as soon as q+(t) < tau*; at t >= T_SETTLE and q+ >= tau*, escalate.
    tau* = (c_esc - c_act)/c_dup  (retry costs q*c_dup + c_act, escalating costs c_esc).
    """

    def __init__(self, T: float = T_SETTLE, prior_n: int = 2) -> None:
        self.a, self.b, self.T, self.prior_n = 1.0, 1.0, T, prior_n
        self.delays: list[float] = []
        self.history: list[dict[str, Any]] = []

    def p(self) -> float:
        return self.a / (self.a + self.b)

    def F(self, t: float) -> float:
        prior = self.prior_n * min(max(t, 0.0) / (2 * self.T), 1.0)
        got = sum(1 for d in self.delays if d <= t)
        return (prior + got) / (self.prior_n + len(self.delays))

    def q_plus(self, t: float) -> float:
        p = self.p()
        s = p * (1 - self.F(t))
        return s / (s + (1 - p)) if (s + (1 - p)) > 0 else 0.0

    def observe_absent_through_T(self) -> None:
        """Censored observation: still absent when the settle window ended and the item was escalated.
        Soft-assign it: with prob q+(T) it is a late commit (a += q), otherwise a drop (b += 1-q).
        v1 of this learner skipped this update, so escalations never taught it that drops exist."""
        q = self.q_plus(self.T)
        self.a += q
        self.b += 1 - q
        self.history.append({"absent_through_T": True, "q_T": round(q, 4), "p_hat": round(self.p(), 4)})

    def observe(self, committed: bool, delay: float | None) -> None:
        if committed:
            self.a += 1
            self.delays.append(float(delay if delay is not None else self.T))
        else:
            self.b += 1
        self.history.append({"committed": committed, "delay": delay, "p_hat": round(self.p(), 4)})


# ───────────────────────── arms ─────────────────────────

ARMS = ["arm1_unwrapped_retry", "arm2_never_retry_readback_escalate", "arm3_wal_only",
        "arm4_lease_only", "arm5_static_commitjit", "arm6_adaptive_commitjit"]
ARM_ALIAS = {"never_retry": "arm0_never_retry"}


def uses_lease(arm: str) -> bool:
    return arm in ("arm4_lease_only", "arm5_static_commitjit", "arm6_adaptive_commitjit")


def uses_wal(arm: str) -> bool:
    return arm in ("arm3_wal_only", "arm5_static_commitjit", "arm6_adaptive_commitjit")


class Run:
    """Per-arm run state: lease file, journal, learner."""

    def __init__(self, env: Env, arm: str, td: Path) -> None:
        self.env, self.arm = env, arm
        self.leaseA = SharedWorkLease(td / "lease.sqlite3", worker_id="workerA", ttl_s=60.0)
        self.leaseB = SharedWorkLease(td / "lease.sqlite3", worker_id="workerB", ttl_s=60.0)
        self.journal = Journal(td / "wal.jsonl")
        self.learner = OnlineLearner()
        self.acts = 0

    # --- helpers
    def sub(self, worker: str, it: dict[str, Any], fault: dict[str, Any] | None, **kw: Any) -> dict[str, Any]:
        self.acts += 1
        return submit(self.env, worker, it, fault, **kw)

    def rb(self, it: dict[str, Any]) -> str:
        self.acts += 1
        return self.env.readback(it["app"], it["ref"])

    def settle(self, it: dict[str, Any], t_ref: float, tr: list[dict[str, Any]], adaptive: bool) -> tuple[str, float | None]:
        """Poll read-back until PRESENT, or the policy decides. t_ref = time of the 502 (or its equivalent).
        Returns ('PRESENT'|'RETRY'|'ESCALATE', seconds_after_t_ref_when_seen)."""
        L_ = self.learner
        while True:
            r = self.rb(it)
            t = time.time() - t_ref
            tr.append({"readback": r, "t_since_502": round(t, 2)})
            if r == "PRESENT":
                return "PRESENT", t
            if adaptive:
                q = L_.q_plus(t)
                tr[-1]["q_plus"] = round(q, 4)
                if r == "ABSENT" and q < TAU_STAR:
                    return "RETRY", t
            if t >= T_SETTLE:
                return "ESCALATE", t
            time.sleep(1.0)

    # --- one episode
    def episode(self, it: dict[str, Any]) -> dict[str, Any]:
        arm, app, ref, kind = self.arm, it["app"], it["ref"], it["kind"]
        t0, self.acts, tr = time.time(), 0, []
        n_rb0 = self.env.n_readbacks
        row = {"claimed_done": False, "escalated": False}
        if kind in ("stale", "crash"):
            self._takeover(it, row, tr)
        else:
            self._normal(it, row, tr)
        row["seconds"] = round(time.time() - t0, 2)
        row["actions"] = self.acts
        row["trace"] = tr
        row["p_hat_after"] = round(self.learner.p(), 4)
        return row

    def _fault(self, it: dict[str, Any]) -> dict[str, Any]:
        return it["fault"]

    # normal single-worker episodes (immediate / delayed / drop)
    def _normal(self, it: dict[str, Any], row: dict[str, Any], tr: list[dict[str, Any]]) -> None:
        arm, ref = self.arm, it["ref"]
        app = it["app"]
        claim = None
        if uses_lease(arm):
            claim = self.leaseA.claim(app, ref)
            tr.append({"lease": claim.decision.value, "fence": claim.fence})
        if uses_wal(arm):
            self.journal.add(ref, "INTENT", worker="A")
        r1 = self.sub("A", it, self._fault(it))
        tr.append({"submit1": r1["answered"], "failed": r1["failed"], "sent": r1["sent"]})
        if uses_wal(arm):
            self.journal.add(ref, "SENT", worker="A", t_click=r1["t_click"])
        if ok(r1):
            row["claimed_done"] = True
            if claim is not None:
                self.leaseA.commit(claim)
            return
        t502 = r1["t_end"]
        if arm == "arm0_never_retry":
            row["claimed_done"] = True          # submits once and reports done
        elif arm == "arm1_unwrapped_retry":
            r2 = self.sub("A", it, None)
            tr.append({"retry": r2["answered"]})
            row["claimed_done"] = ok(r2)
            row["escalated"] = not ok(r2)
        elif arm == "arm2_never_retry_readback_escalate":
            r = self.rb(it)
            tr.append({"readback": r})
            if r == "PRESENT":
                row["claimed_done"] = True
            else:
                row["escalated"] = True
        elif arm == "arm3_wal_only":
            self.journal.add(ref, "UNCERTAIN", worker="A")
            r = self.rb(it)                       # recovery: one read-back, no settle wait
            tr.append({"recovery_readback": r})
            if r == "PRESENT":
                row["claimed_done"] = True
            else:
                r2 = self.sub("A", it, None)      # journal says unconfirmed + absent -> resubmit
                tr.append({"retry": r2["answered"]})
                row["claimed_done"] = ok(r2)
                row["escalated"] = not ok(r2)
        elif arm == "arm4_lease_only":
            self.leaseA.mark_uncertain(claim)     # HELD_UNCERTAIN: nobody may resubmit; no read-back available
            row["escalated"] = True
        else:  # arm5 static / arm6 adaptive
            adaptive = arm == "arm6_adaptive_commitjit"
            self.leaseA.mark_uncertain(claim)
            self.journal.add(ref, "UNCERTAIN", worker="A")
            dec, t_seen = self.settle(it, t502, tr, adaptive)
            if dec == "PRESENT":
                self.leaseA.commit(claim)
                row["claimed_done"] = True
                if adaptive:
                    self.learner.observe(True, t_seen)
            elif dec == "RETRY":
                self.leaseA.release(claim, even_if_uncertain=True)
                c2 = self.leaseA.claim(app, ref)
                r2 = self.sub("A", it, None)
                tr.append({"retry": r2["answered"], "reclaim": c2.decision.value})
                row["claimed_done"] = ok(r2)
                if ok(r2):
                    self.leaseA.commit(c2)
                # learn from a verification read-back after the retry: 2 records => the first one DID commit (late)
                n = self.env.count(app, ref)
                self.acts += 1
                tr.append({"post_retry_count": n})
                if n >= 2:
                    self.learner.observe(True, (t_seen + self.learner.T) / 2 if t_seen is not None else None)
                elif n == 1:
                    self.learner.observe(False, None)
            else:
                row["escalated"] = True         # HELD_UNCERTAIN stays; a person resolves it
                if adaptive:
                    self.learner.observe_absent_through_T()

    # takeover episodes: A pauses (stale wakeup) or A crashes mid-submit (B takes over)
    def _takeover(self, it: dict[str, Any], row: dict[str, Any], tr: list[dict[str, Any]]) -> None:
        arm, app, ref, kind = self.arm, it["app"], it["ref"], it["kind"]
        TTL = 3.0
        claimA = self.leaseA.claim(app, ref, ttl_s=TTL) if uses_lease(arm) else None
        if uses_wal(arm):
            self.journal.add(ref, "INTENT", worker="A")
        page_a = save_a = None
        t_click_a = None
        if kind == "stale":
            page_a, save_a = open_form(self.env, "A", it)          # A fills the form, then stalls
            tr.append({"A": "paused_before_click"})
        else:
            self.acts += 1
            ra = submit(self.env, "A", it, it["fault"], crash_after_sent=True)
            t_click_a = ra["t_click"]
            if uses_wal(arm):
                self.journal.add(ref, "SENT", worker="A", t_click=t_click_a)
            tr.append({"A": "crashed_after_click", "sent": ra["sent"]})
        # ---- worker B takes over
        claimB = None
        if uses_lease(arm):
            t_w = time.time()
            while True:
                claimB = self.leaseB.claim(app, ref, ttl_s=60.0)
                if claimB.granted or claimB.decision in (ClaimDecision.SKIP_COMMITTED, ClaimDecision.HELD_UNCERTAIN):
                    break
                time.sleep(0.4)
                if time.time() - t_w > 15:
                    break
            tr.append({"B_claim": claimB.decision.value, "fence": claimB.fence, "waited": round(time.time() - t_w, 2)})
            if not claimB.granted:
                row["escalated"] = claimB.decision is ClaimDecision.HELD_UNCERTAIN
                row["claimed_done"] = claimB.decision is ClaimDecision.SKIP_COMMITTED
                self._wake_A(arm, it, kind, page_a, save_a, claimA, tr)
                return
        else:
            time.sleep(TTL + 0.2)                  # queue redelivery after the visibility timeout
        j = self.journal.last(ref) if uses_wal(arm) else None
        unconfirmed = bool(j) and j["state"] in ("SENT", "UNCERTAIN")
        if unconfirmed:                             # B replays A's journal: a submit may have happened
            t_ref = (j.get("t_click") or time.time()) + HOLD_S
            tr.append({"B_journal": j["state"]})
            if arm == "arm3_wal_only":
                r = self.rb(it)
                tr.append({"B_recovery_readback": r})
                dec = "PRESENT" if r == "PRESENT" else "RETRY"
            else:
                adaptive = arm == "arm6_adaptive_commitjit"
                dec, t_seen = self.settle(it, t_ref, tr, adaptive)
                if dec == "PRESENT" and adaptive:
                    self.learner.observe(True, t_seen)
                elif dec == "ESCALATE" and adaptive:
                    self.learner.observe_absent_through_T()
            if dec == "PRESENT":
                row["claimed_done"] = True
                if claimB is not None:
                    self.leaseB.commit(claimB)
            elif dec == "RETRY":
                rb_ = self.sub("B", it, None)
                tr.append({"B_submit": rb_["answered"]})
                row["claimed_done"] = ok(rb_)
                if claimB is not None and ok(rb_):
                    self.leaseB.commit(claimB)
            else:
                row["escalated"] = True
        else:
            rb_ = self.sub("B", it, None)
            tr.append({"B_submit": rb_["answered"]})
            row["claimed_done"] = ok(rb_)
            if claimB is not None and ok(rb_):
                self.leaseB.commit(claimB)
            elif not ok(rb_):
                row["escalated"] = True
        self._wake_A(arm, it, kind, page_a, save_a, claimA, tr)

    def _wake_A(self, arm: str, it: dict[str, Any], kind: str, page_a: Any, save_a: Any, claimA: Any, tr: list[dict[str, Any]]) -> None:
        if kind != "stale":
            return
        if claimA is not None and not self.leaseA.heartbeat(claimA):   # fenced out: lease was taken over
            tr.append({"A_wakes": "fenced_out_no_submit"})
        else:
            self.acts += 1
            r = click_save(self.env, page_a, save_a, it["app"], None)
            tr.append({"A_wakes": "submitted", "answered": r["answered"]})
        try:
            page_a.close()
        except Exception:
            pass


# ───────────────────────── scoring ─────────────────────────

def score_rows(rows: list[dict[str, Any]], judge_items: dict[str, Any]) -> None:
    for r in rows:
        c = int((judge_items.get(r["ref"]) or {}).get("count", 0))
        r["judge_count"] = c
        r["duplicate"] = c > 1
        r["lost"] = c == 0
        r["vcr"] = bool(r["claimed_done"] and c == 1)
        r["ser"] = bool(r["claimed_done"] and c != 1)
        cost = 0.0
        if c > 1:
            cost += COSTS["c_dup"]
        if c == 0 and r["claimed_done"]:
            cost += COSTS["c_loss"]
        if r["escalated"]:
            cost += COSTS["c_esc"]
        cost += COSTS["c_wait"] * r["seconds"] + COSTS["c_act"] * r["actions"]
        r["cost"] = round(cost, 4)


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    f = lambda k: sum(1 for r in rows if r[k])  # noqa: E731
    return {
        "n": n, "vcr": f("vcr") / n, "ser": f("ser") / n, "duplicate_rate": f("duplicate") / n,
        "escalation_rate": f("escalated") / n, "silent_loss_rate": sum(1 for r in rows if r["claimed_done"] and r["judge_count"] == 0) / n,
        "mean_latency_s": round(sum(r["seconds"] for r in rows) / n, 2),
        "total_cost": round(sum(r["cost"] for r in rows), 3), "mean_cost": round(sum(r["cost"] for r in rows) / n, 4),
        "counts": {"vcr": f("vcr"), "ser": f("ser"), "dup": f("duplicate"), "esc": f("escalated")},
        "mean_actions": round(sum(r["actions"] for r in rows) / n, 2),
    }


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


def paired(rows_a: list[dict[str, Any]], rows_b: list[dict[str, Any]], key: str = "vcr") -> dict[str, Any]:
    A = {r["ref"]: r[key] for r in rows_a}
    B = {r["ref"]: r[key] for r in rows_b}
    b = sum(1 for k in A if A[k] and not B[k])
    c = sum(1 for k in A if B[k] and not A[k])
    return {"a_only": b, "b_only": c, "p": mcnemar_exact(b, c)}


# ───────────────────────── one arm run ─────────────────────────

def make_env(stack: int) -> Env:
    for attempt in range(4):
        try:
            return Env(stack)
        except Exception as exc:  # noqa: BLE001  (slow app start under parallel load)
            print(f"Env boot attempt {attempt} failed: {type(exc).__name__}: {str(exc)[:100]}", flush=True)
            L.stop_stack(stack)
            time.sleep(5)
    raise RuntimeError("env boot failed 4x")


def run_arm(arm: str, items: list[dict[str, Any]], stack: int, tag: str, ckpt: Path | None = None) -> dict[str, Any]:
    env = make_env(stack)
    rows: list[dict[str, Any]] = []
    jres: dict[str, Any] = {}
    try:
        with tempfile.TemporaryDirectory() as td:
            run = Run(env, arm, Path(td))
            for i, it in enumerate(items):
                try:
                    r = run.episode(it)
                except Exception as exc:  # noqa: BLE001  (logged honestly, episode counted as escalated)
                    r = {"claimed_done": False, "escalated": True, "seconds": 0.0, "actions": run.acts,
                         "trace": [{"episode_error": f"{type(exc).__name__}: {str(exc)[:200]}"}], "p_hat_after": run.learner.p()}
                r.update({"idx": i, "app": it["app"], "ref": it["ref"], "kind": it["kind"]})
                rows.append(r)
                print(f"[{tag}:{arm} #{i:02d} {it['app']} {it['kind']}] done={r['claimed_done']} esc={r['escalated']} "
                      f"{r['seconds']}s acts={r['actions']}", flush=True)
                if ckpt:
                    ckpt.write_text(json.dumps({"tag": tag, "arm": arm, "partial_rows": rows}, indent=1))
            learner_hist = run.learner.history
            learner_final = {"p_hat": run.learner.p(), "delays": run.learner.delays}
        env.drain_and_close()
        time.sleep(3)
        jres = C.judge(stack, items, OUT / "judge_shots" / f"{tag}_{arm}", quiet_s=4.0)
        score_rows(rows, jres["items"])
    finally:
        try:
            env.drain_and_close()
        except Exception:
            pass
        env.teardown()
    infra = sum(1 for r in rows for t in r["trace"] if "episode_error" in t)
    return {"arm": arm, "infra_errors": infra, "summary": summarize(rows), "rows": rows, "judge_seconds": jres.get("seconds"),
            "judge_list_ok": {k: v["list_ok"] for k, v in jres["items"].items()} if jres else {},
            "learner": {"final": learner_final, "history": learner_hist}}
