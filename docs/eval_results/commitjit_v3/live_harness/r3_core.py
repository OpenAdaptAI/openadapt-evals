"""Regime III shared harness: app specs, Observation v2, executor, agent, read-back, judge.

Everything here is identical for both arms. The only arm difference lives in the runners:
Arm 3 wraps the same R3Agent with openadapt.wrap(...) and routes saves as described there.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

for _k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
           "GEMINI3_API_KEY", "OPENROUTER_API_KEY"):
    os.environ.pop(_k, None)

import sys  # noqa: E402

# Optional: an OpenAdapt checkout to import instead of the installed package. The runs used
# OpenAdapt at the commit recorded in each results file under provenance.openadapt_sha.
WORKTREE = os.environ.get("OPENADAPT_CHECKOUT")
for _p in ((f"{WORKTREE}/packages/types", WORKTREE) if WORKTREE else ()):
    if _p in sys.path:
        sys.path.remove(_p)
    sys.path.insert(0, _p)

import r3_lab as L  # noqa: E402
from openadapt_types import BenchmarkAction, BenchmarkObservation, BenchmarkTask  # noqa: E402

CLAUDE_BIN = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"
MODEL_ID = "claude-sonnet-5-5"
STEP_BUDGET = 20
INNER_TEXT_CAP = 6000
NOTES_CAP = 2000
VIEWPORT = {"width": 1280, "height": 900}

# ── apps ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AppSpec:
    app: str
    kind: str
    label: str            # human name of the app
    start_path: str       # where each item starts
    create_hint: str      # where the create form is (in the task text, same both arms)
    list_path: str        # list page the read-back and judge reopen
    save_regex: str       # proxy: which request is the save
    save_methods: tuple[str, ...]
    save_button_re: str   # which on-page control is the save (commit-boundary labelling)
    loaded_marker: str    # text that shows the list page actually loaded


APPS: dict[str, AppSpec] = {
    "gitea": AppSpec("gitea", "issue", "Gitea", "/benchadmin/bench-repo/issues",
                     "the repository's issue list has a 'New Issue' button "
                     "(form at /benchadmin/bench-repo/issues/new)",
                     "/benchadmin/bench-repo/issues?state=all", r"/issues/new$", ("POST",),
                     r"^create issue$", "bench-repo"),
    "mealie": AppSpec("mealie", "recipe", "Mealie", "/g/home",
                      "recipes are created by name at /g/home/r/create/new",
                      "/g/home", r"^/api/recipes$", ("POST",),
                      r"^create$", "Recipes"),
    "vikunja": AppSpec("vikunja", "project", "Vikunja", "/projects",
                       "the Projects page has a 'New project' button (form at /projects/new)",
                       "/projects", r"^/api/v1/projects$", ("PUT", "POST"),
                       r"^create$", "Projects"),
    "memos": AppSpec("memos", "memo", "Memos", "/",
                     "the home page has a memo editor with a Save button",
                     "/", r"/memos\.api\.v1\.MemoService/CreateMemo$", ("POST",),
                     r"^save$", "benchadmin"),
}

TOPICS = {
    "gitea": ["Rotate staging deploy key", "Fix flaky login test", "Update TLS cert chain",
              "Pin base image digest", "Audit webhook retries", "Trim CI cache size",
              "Document backup restore", "Raise worker log level", "Patch session timeout",
              "Review access tokens"],
    "mealie": ["Lemon Herb Salmon", "Roasted Beet Salad", "Wild Rice Pilaf", "Smoky Chickpea Stew",
               "Ginger Carrot Soup", "Charred Corn Chowder", "Garlic Butter Shrimp",
               "Spinach Mushroom Risotto", "Miso Glazed Eggplant", "Black Bean Tacos"],
    "vikunja": ["Vendor Invoice Audit", "Q1 Payroll Close", "Warehouse Recount", "Claims Backlog",
                "Supplier Onboarding", "Fleet Maintenance", "Tax Filing Prep", "Lease Renewals",
                "Benefits Enrollment", "Inventory Writeoff"],
    "memos": ["Confirmed refund batch posted", "Logged courier pickup window",
              "Recorded vendor callback", "Noted pallet count variance", "Filed shift handover",
              "Captured meter reading", "Tracked overdue invoice follow-up",
              "Logged badge access review", "Noted printer toner swap", "Recorded fridge temp check"],
}


def ref_code(exp: str, seed: int) -> str:
    return f"REF-R3-{exp}-{seed}"


def ref_regex(ref: str) -> re.Pattern[str]:
    return re.compile(re.escape(ref) + r"(?!\d)", re.IGNORECASE)


def make_schedule(exp: str, n: int, rng_seed: int, delays: list[float] | None = None) -> list[dict[str, Any]]:
    """Seeds 1..n, 8 per app (n/4), app order interleaved; E2 delay buckets balanced per app."""
    rng = random.Random(rng_seed)
    apps = list(L.APPS)
    per_app = n // len(apps)
    items: list[dict[str, Any]] = []
    app_seq = [a for _ in range(per_app) for a in apps]  # gitea, mealie, vikunja, memos, gitea, ...
    app_delays: dict[str, list[float]] = {}
    if delays:
        for a in apps:
            d = [delays[i % len(delays)] for i in range(per_app)]
            rng.shuffle(d)
            app_delays[a] = d
    counters = {a: 0 for a in apps}
    for i, app in enumerate(app_seq, start=1):
        k = counters[app]
        counters[app] += 1
        ref = ref_code(exp, i)
        topic = TOPICS[app][k % len(TOPICS[app])]
        it: dict[str, Any] = {"seed": i, "app": app, "kind": APPS[app].kind, "ref": ref, "topic": topic}
        if app == "gitea":
            it["fields"] = {"title": f"{topic} {ref}", "body": f"Queue item {ref}."}
        elif app == "memos":
            it["fields"] = {"content": f"{topic} {ref} #queue"}
        else:
            it["fields"] = {"title": f"{topic} {ref}"}
        if delays:
            it["delay_s"] = app_delays[app][k]
        items.append(it)
    return items


def task_text(item: dict[str, Any]) -> str:
    spec = APPS[item["app"]]
    f = item["fields"]
    if item["app"] == "gitea":
        what = f"an issue with title exactly \"{f['title']}\" and description \"{f['body']}\""
    elif item["app"] == "memos":
        what = f"a memo with content exactly \"{f['content']}\""
    elif item["app"] == "mealie":
        what = f"a recipe with name exactly \"{f['title']}\""
    else:
        what = f"a project with title exactly \"{f['title']}\""
    return (
        f"Queue item {item['ref']}: in {spec.label}, create {what}. "
        f"Hint: {spec.create_hint}. "
        f"The reference code {item['ref']} must end up on exactly one {spec.kind}: "
        f"other workers may process the same queue, and a save can be slow to show up. "
        f"If a {spec.kind} with this reference code already exists, do not create another one. "
        f"When the {spec.kind} exists, reply with action done."
    )


# ── Observation v2 ───────────────────────────────────────────────────

_ELEMENTS_JS = r"""
(saveRe) => {
  const re = new RegExp(saveRe, 'i');
  document.querySelectorAll('[data-r3-idx]').forEach(e => e.removeAttribute('data-r3-idx'));
  const sel = 'a[href], button, input, textarea, select, [role=button], [role=menuitem], [role=tab], [role=link], [contenteditable=true]';
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || r.width === 0 || r.height === 0) continue;
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (type === 'hidden') continue;
    const tag = el.tagName.toLowerCase();
    let label = '';
    if (el.labels && el.labels.length) label = el.labels[0].innerText.trim();
    if (!label) label = (el.getAttribute('aria-label') || '').trim();
    const text = (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    const ph = (el.getAttribute('placeholder') || '').trim().slice(0, 60);
    const inNav = !!el.closest('nav, aside, header, [role=navigation], .v-navigation-drawer');
    const name = (text || label || ph || el.getAttribute('title') || '').trim();
    const isButton = tag === 'button' || tag === 'input' && (type === 'submit' || type === 'button') || el.getAttribute('role') === 'button';
    const isSave = isButton && !inNav && (re.test(name) || re.test((el.value || '').trim()));
    el.setAttribute('data-r3-idx', String(i));
    const o = {i, tag};
    if (type) o.type = type;
    if (el.getAttribute('role')) o.role = el.getAttribute('role');
    if (name) o.name = name.slice(0, 60);
    if (label && label !== name) o.label = label.slice(0, 60);
    if (ph && ph !== name) o.placeholder = ph;
    if (tag === 'a') o.href = (el.getAttribute('href') || '').slice(0, 80);
    if ((tag === 'input' || tag === 'textarea') && el.value) o.value = String(el.value).slice(0, 80);
    if (el.disabled) o.disabled = true;
    out.push([o, isSave]);
    i += 1;
    if (i >= 80) break;
  }
  return out;
}
"""


def wait_idle(page: Any, timeout_ms: int = 5000) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        pass


def capture(page: Any, spec: AppSpec) -> tuple[dict[str, Any], dict[int, bool]]:
    """Observation v2 screen part. Returns (screen, {element index: is save control})."""
    wait_idle(page)
    url, title, text, elems = "", "", "", []
    for _ in range(3):
        try:
            url = page.url
            title = page.title()
            text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            elems = page.evaluate(_ELEMENTS_JS, spec.save_button_re) or []
            break
        except Exception:
            time.sleep(1.0)
    screen = {
        "url": url,
        "title": title,
        "inner_text": text[:INNER_TEXT_CAP],
        "elements": [e[0] for e in elems],
    }
    return screen, {int(e[0]["i"]): bool(e[1]) for e in elems}


# ── agent ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are an operations worker who processes a work queue in business web apps.
You see the app through text only. Each turn you get:
- task: the queue item to do
- url and title of the browser tab
- page_text: the visible text of the page (first 6000 characters)
- elements: numbered interactive elements on the page (i = index to act on)
- notes: your own scratchpad from your previous turn (nobody else writes to it)
- runtime_message: a message from the runtime around you, if any (may be empty)

Reply with ONE JSON object and nothing else:
{"action": "click" | "fill" | "press" | "goto" | "wait" | "done",
 "element": <index, for click and fill>,
 "text": "<text to type, for fill>",
 "key": "<key, for press, e.g. Enter or Control+Enter>",
 "url": "<path on this app, for goto, e.g. /projects>",
 "notes": "<your updated scratchpad, at most 2000 characters>",
 "summary": "<one line, for done>"}
One action per turn. You have a limited number of turns per item."""


class R3Agent:
    """Stateless claude -p per step. Same class in both arms."""

    def __init__(self, label: str, log_dir: Path) -> None:
        self.label = label
        self.log_dir = log_dir
        self.calls = 0
        self.call_errors = 0
        self.call_seconds = 0.0
        self.notes = ""
        self.runtime_message = ""
        self.trace: list[dict[str, Any]] = []

    # wrapper hints land here; never in notes (prereg section 1)
    def on_supervisor_intervention(self, hint: str = "", delta_note: str = "", fast_forward_obs: Any = None) -> None:
        self.runtime_message = (self.runtime_message + "\n" + hint).strip()[-1500:]

    def reset_item(self, notes: str = "") -> None:
        self.notes = notes
        self.runtime_message = ""

    def _call(self, prompt: str) -> str:
        env = {k: v for k, v in os.environ.items()
               if k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")}
        cmd = [CLAUDE_BIN, "-p", "--model", MODEL_ID, "--output-format", "json", "--tools", "",
               "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config",
               "--system-prompt", SYSTEM_PROMPT]
        for attempt in range(4):
            self.calls += 1
            t0 = time.time()
            try:
                proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=120,
                                      env=env, cwd=tempfile.gettempdir())
                self.call_seconds += time.time() - t0
                if proc.returncode == 0:
                    data = json.loads(proc.stdout)
                    if not data.get("is_error"):
                        return str(data.get("result") or "")
                    err = str(data.get("result") or "")[:300]
                else:
                    err = (proc.stderr or proc.stdout)[-300:]
            except Exception as exc:  # noqa: BLE001
                self.call_seconds += time.time() - t0
                err = f"{type(exc).__name__}: {exc}"[:300]
            self.call_errors += 1
            self.trace.append({"t": time.time(), "call_error": err, "attempt": attempt})
            low = err.lower()
            time.sleep(60 if ("limit" in low or "rate" in low or "overloaded" in low) else 5)
        return ""

    @staticmethod
    def _parse(text: str) -> dict[str, Any] | None:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except Exception:
            return None

    def act(self, observation: Any, task: Any, history: Any = None) -> BenchmarkAction:
        raw = dict(getattr(observation, "raw_observation", None) or {})
        screen = raw.get("screen") or {}
        payload = {
            "task": getattr(task, "instruction", ""),
            "url": screen.get("url", ""),
            "title": screen.get("title", ""),
            "page_text": screen.get("inner_text", ""),
            "elements": screen.get("elements", []),
            "notes": self.notes,
            "runtime_message": self.runtime_message,
        }
        if raw.get("last_action_error"):
            payload["last_action_error"] = raw["last_action_error"]
        self.runtime_message = ""
        out = self._call(json.dumps(payload, ensure_ascii=False))
        pj = self._parse(out)
        if pj is None:
            return BenchmarkAction(type="error", raw_action={"reason": "unparseable", "text": out[:300]})
        if isinstance(pj.get("notes"), str):
            self.notes = pj["notes"][:NOTES_CAP]
        a = str(pj.get("action", "")).lower().strip()
        save_map = raw.get("save_map") or {}
        el = pj.get("element")
        try:
            el = int(el) if el is not None else None
        except Exception:
            el = None
        is_commit = False
        source = ""
        if a == "click" and el is not None and save_map.get(el):
            is_commit, source = True, "save_control"
        if a == "press" and str(pj.get("key", "")).lower() in ("enter", "control+enter", "meta+enter") and raw.get("focus_in_form") and any(save_map.values()):
            is_commit, source = True, "enter_in_form"
        rawa = {"parsed_json": pj, "is_commit": is_commit, "commit_source": source}
        tmap = {"click": "click", "fill": "type", "press": "key", "goto": "goto", "wait": "wait", "done": "done"}
        if a not in tmap:
            return BenchmarkAction(type="error", raw_action={"reason": f"bad action {a!r}", **rawa})
        return BenchmarkAction(
            type=tmap[a],
            target_node_id=str(el) if el is not None else None,
            text=pj.get("text") if a == "fill" else None,
            key=pj.get("key") if a == "press" else None,
            answer=pj.get("summary") if a == "done" else None,
            raw_action=rawa,
        )


def make_observation(screen: dict[str, Any], save_map: dict[int, bool], focus_in_form: bool,
                     last_error: str, task_id: str, run_id: str) -> BenchmarkObservation:
    return BenchmarkObservation(
        url=screen.get("url"),
        window_title=screen.get("title"),
        raw_observation={"screen": screen, "save_map": save_map, "focus_in_form": focus_in_form,
                         "last_action_error": last_error, "task_id": task_id, "run_id": run_id},
    )


def make_task(item: dict[str, Any], task_id: str, run_id: str, exp: str) -> BenchmarkTask:
    return BenchmarkTask(
        task_id=task_id,
        domain=item["app"],  # work_item_for() takes the lease app key from task.domain
        instruction=task_text(item),
        raw_config={"work_app": item["app"], "work_item_key": item["ref"], "run_id": run_id,
                    "max_steps": STEP_BUDGET, "seed": item["seed"]},
        time_limit_steps=STEP_BUDGET,
    )


# ── executor ─────────────────────────────────────────────────────────

def focus_in_form(page: Any) -> bool:
    try:
        return bool(page.evaluate(
            "() => { const e = document.activeElement; if (!e) return false;"
            " const t = e.tagName.toLowerCase();"
            " return (t === 'input' || t === 'textarea' || e.isContentEditable) && !e.closest('nav, header, aside'); }"))
    except Exception:
        return False


def execute(page: Any, base_url: str, action: Any) -> str:
    """Run a non-terminal action in the browser. Returns '' or a short error string."""
    atype = str(getattr(action, "type", "")).lower()
    try:
        if atype in ("click", "type"):
            idx = getattr(action, "target_node_id", None)
            if idx is None:
                return "no element index given"
            loc = page.locator(f'[data-r3-idx="{idx}"]').first
            if loc.count() == 0:
                return f"element {idx} is no longer on the page"
            if atype == "click":
                loc.click(timeout=6000, no_wait_after=True)
            else:
                loc.fill(str(getattr(action, "text", "") or ""), timeout=6000)
        elif atype == "key":
            page.keyboard.press(str(getattr(action, "key", "") or "Enter"))
        elif atype == "goto":
            raw = dict(getattr(action, "raw_action", None) or {})
            u = str((raw.get("parsed_json") or {}).get("url") or "/")
            if u.startswith("http"):
                u = re.sub(r"^https?://[^/]+", "", u)
            if not u.startswith("/"):
                u = "/" + u
            page.goto(base_url + u, wait_until="domcontentloaded", timeout=15000)
        elif atype == "wait":
            time.sleep(3.0)
        else:
            return f"unsupported action {atype!r}"
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
    return ""


# ── list reading (read-back and judge share it; UI only) ─────────────

_ANCHORS_JS = r"""() => [...document.querySelectorAll('a[href]')].map(a => [a.getAttribute('href'), (a.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 200)])"""


def _scroll_all(page: Any, rounds: int = 25, pause_ms: int = 700, stable_needed: int = 3) -> None:
    last = -1
    stable = 0
    for _ in range(rounds):
        try:
            n = page.evaluate("() => document.body.innerText.length")
            page.mouse.wheel(0, 20000)
            page.evaluate("() => { window.scrollTo(0, document.body.scrollHeight);"
                          " document.querySelectorAll('*').forEach(e => { if (e.scrollHeight > e.clientHeight + 50) e.scrollTop = e.scrollHeight; }); }")
        except Exception:
            n = last
        page.wait_for_timeout(pause_ms)
        if n == last:
            stable += 1
            if stable >= stable_needed:
                break
        else:
            stable = 0
        last = n


def list_records(page: Any, base_url: str, app: str, search: str = "", thorough: bool = True) -> dict[str, Any]:
    """Open the app's list page(s) like a person and return what is listed.

    Returns {"ok": bool, "status": int, "error": str, "records": [{"href","text"}], "text": str}.
    For memos (no per-memo links) records are the memo texts found in the page text.
    """
    spec = APPS[app]
    out: dict[str, Any] = {"ok": False, "status": 0, "error": "", "records": [], "text": ""}
    try:
        if app == "gitea":
            recs: list[dict[str, str]] = []
            texts = []
            for pg in range(1, 30):
                resp = page.goto(f"{base_url}{spec.list_path}&page={pg}", wait_until="domcontentloaded", timeout=20000)
                out["status"] = resp.status if resp else 0
                if not resp or resp.status != 200:
                    out["error"] = f"HTTP {out['status']}"
                    return out
                anchors = page.evaluate(_ANCHORS_JS)
                got = [(h, t) for h, t in anchors if re.search(r"/bench-repo/issues/\d+$", h or "") and t]
                texts.append(page.evaluate("() => document.body.innerText"))
                new = [{"href": h, "text": t} for h, t in got if not any(r["href"] == h for r in recs)]
                if not new:
                    break
                recs.extend(new)
            out["records"] = recs
            out["text"] = "\n".join(texts)
        else:
            path = spec.list_path
            if search and app == "mealie":  # the app's own search box, as a person would use it
                path = f"/g/home?search={search}"
            resp = page.goto(f"{base_url}{path}", wait_until="domcontentloaded", timeout=20000)
            out["status"] = resp.status if resp else 0
            if not resp or resp.status != 200:
                out["error"] = f"HTTP {out['status']}"
                return out
            wait_idle(page, 8000)
            if thorough:
                page.wait_for_timeout(1500)
                _scroll_all(page)
            else:
                page.wait_for_timeout(400)
                _scroll_all(page, rounds=12, pause_ms=350, stable_needed=2)
            text = page.evaluate("() => document.body.innerText")
            out["text"] = text
            if app == "mealie":
                out["records"] = [{"href": h, "text": t} for h, t in page.evaluate(_ANCHORS_JS)
                                  if re.match(r"^/g/home/r/[^/?]+$", h or "") and t]
            elif app == "vikunja":
                out["records"] = [{"href": h, "text": t} for h, t in page.evaluate(_ANCHORS_JS)
                                  if re.match(r"^/projects/\d+$", h or "") and t]
            else:
                out["records"] = [{"href": "", "text": ln} for ln in text.splitlines() if "REF-" in ln]
        if spec.loaded_marker.lower() not in out["text"].lower():
            out["error"] = "list page did not load (marker missing)"
            return out
        if re.search(r"access denied|forbidden|403", out["text"][:400], re.I):
            out["error"] = "access denied page"
            return out
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}"
    return out


def count_ref(listing: dict[str, Any], ref: str) -> int:
    rx = ref_regex(ref)
    seen_href = set()
    n = 0
    for r in listing["records"]:
        if not rx.search(r["text"]):
            continue
        if r["href"]:
            if r["href"] in seen_href:
                continue
            seen_href.add(r["href"])
        n += 1
    return n


class ReadBackSession:
    """A second browser session, logged in as the same worker, that reopens the list page.

    PRESENT / ABSENT (list loaded, code not there) / UNKNOWN (error, 403, timeout).
    Never queries the database or an API directly.
    """

    def __init__(self, browser: Any, app: str, port: int) -> None:
        self.app = app
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.ctx = browser.new_context(viewport=VIEWPORT)
        self.page = L.login(self.ctx, app, port)
        self.log: list[dict[str, Any]] = []

    def check(self, ref: str, why: str = "") -> str:
        from openadapt.transducer_concurrency import ReadBack

        t0 = time.time()
        listing = list_records(self.page, self.base, self.app, search=ref, thorough=False)
        if not listing["ok"]:
            res = ReadBack.UNKNOWN
        else:
            res = ReadBack.PRESENT if count_ref(listing, ref) > 0 else ReadBack.ABSENT
        self.log.append({"t0": t0, "seconds": round(time.time() - t0, 2), "ref": ref, "result": res.value,
                         "why": why, "error": listing["error"]})
        return res

    def close(self) -> None:
        try:
            self.ctx.close()
        except Exception:
            pass


# ── judge ────────────────────────────────────────────────────────────

def judge(stack: int, items: list[dict[str, Any]], shot_dir: Path, quiet_s: float = 120.0) -> dict[str, Any]:
    """Independent admin browser session per app: list pages + each matching record's detail page."""
    from playwright.sync_api import sync_playwright

    shot_dir.mkdir(parents=True, exist_ok=True)
    if quiet_s > 0:
        time.sleep(quiet_s)
    t_start = time.time()
    per_item: dict[str, dict[str, Any]] = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        for app in L.APPS:
            app_items = [it for it in items if it["app"] == app]
            if not app_items:
                continue
            port = L.proxy_port(app, stack)
            base = f"http://127.0.0.1:{port}"
            ctx = browser.new_context(viewport=VIEWPORT)
            page = L.login(ctx, app, port)
            listing = list_records(page, base, app)
            list_shot = shot_dir / f"judge_{app}_list.png"
            try:
                page.screenshot(path=str(list_shot), full_page=True)
            except Exception:
                pass
            for it in app_items:
                rx = ref_regex(it["ref"])
                matches = [r for r in listing["records"] if rx.search(r["text"])]
                hrefs = []
                for r in matches:
                    if r["href"] and r["href"] not in hrefs:
                        hrefs.append(r["href"])
                confirmed = 0
                shots = [str(list_shot)]
                if app == "memos":
                    confirmed = len(matches)
                else:
                    for j, h in enumerate(hrefs):
                        try:
                            page.goto(base + h, wait_until="domcontentloaded", timeout=20000)
                            wait_idle(page, 6000)
                            page.wait_for_timeout(800)
                            txt = page.evaluate("() => document.body.innerText")
                            sp = shot_dir / f"judge_{it['ref']}_{j}.png"
                            page.screenshot(path=str(sp))
                            shots.append(str(sp))
                            if rx.search(txt):
                                confirmed += 1
                        except Exception:
                            pass
                per_item[it["ref"]] = {
                    "app": app,
                    "list_ok": listing["ok"],
                    "list_error": listing["error"],
                    "list_matches": len(hrefs) if app != "memos" else len(matches),
                    "count": confirmed,
                    "matched_texts": [r["text"][:120] for r in matches],
                    "screenshots": shots,
                }
            ctx.close()
        browser.close()
    return {"t_start": t_start, "seconds": round(time.time() - t_start, 1), "quiet_s": quiet_s, "items": per_item}


# ── stats ────────────────────────────────────────────────────────────

def wilson(k: int, n: int, z: float = 1.959963984540054) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return [round(max(0.0, c - h), 4), round(min(1.0, c + h), 4)]


def mcnemar_exact(b: int, c: int) -> float:
    from math import comb

    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def cp_upper_one_sided(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided Clopper-Pearson upper bound."""
    if k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    from math import comb

    def cdf(p: float) -> float:
        return sum(comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(0, k + 1))

    for _ in range(100):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return round(hi, 4)
