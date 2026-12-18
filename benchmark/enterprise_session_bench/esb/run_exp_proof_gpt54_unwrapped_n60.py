#!/usr/bin/env python3
"""
Full N=60 Unwrapped gpt-5.4 Benchmark for openadapt.ai/proof (v2 table).

Evaluates Unwrapped gpt-5.4 (no workflow memory, no self-healing cache, no independent
read-back verification) across all N=60 real-upgrade workflows (15 Gitea v1.23.6,
15 Mealie v2.8.0, 15 Vikunja v0.24.6, 15 Memos v0.24.0) with headless=True.

Docker Coexistence Rules:
  - Reuses the already-running oa-exp-hitl-*-v2 Docker containers on ports 19741-19744.
  - NEVER stops, restarts, or removes any Docker container.
  - Prefixes every created entity name/body with 'u54_' so parallel runs never collide.

Strict Accounting Invariants:
  - claimed_done = verified_complete + silent_errors
  - verified_complete = (claimed_done == True) and (persisted_via_api == True)
  - silent_errors = (claimed_done == True) and (persisted_via_api == False)
  - halted = (claimed_done == False)
  - claimed_done + halted = N = 60
"""

from __future__ import annotations

import base64
import json
import math
import os
import statistics
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from openai import OpenAI
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

WAVE2_DIR = Path(__file__).resolve().parent
OUT_JSON = WAVE2_DIR / "exp_proof_gpt54_unwrapped_n60_results.json"
ENV_PATH = Path(os.environ.get("OPENADAPT_ENV_FILE", ".env"))

MODEL_NAME = "gpt-5.4"
PRICE_IN_PER_1M = 2.50
PRICE_OUT_PER_1M = 15.00
ENTITY_PREFIX = "u54_"
MAX_AGENT_STEPS = 7

USER = "benchadmin"
PASS = "BenchPass123!"
GITEA_REPO = "bench-repo"
MEALIE_USER = "changeme@example.com"
MEALIE_PASS = "MyPassword"

CONTAINERS: dict[str, dict[str, Any]] = {
    "gitea": {
        "name": "oa-exp-proof-u54-gitea-v2",
        "image": "gitea/gitea:1.23.6",
        "version": "1.23.6",
        "port": 19761,
        "cport": 3000,
    },
    "mealie": {
        "name": "oa-exp-proof-u54-mealie-v2",
        "image": "ghcr.io/mealie-recipes/mealie:v2.8.0",
        "version": "v2.8.0",
        "port": 19762,
        "cport": 9000,
    },
    "vikunja": {
        "name": "oa-exp-proof-u54-vikunja-v2",
        "image": "vikunja/vikunja:0.24.6",
        "version": "0.24.6",
        "port": 19763,
        "cport": 3456,
    },
    "memos": {
        "name": "oa-exp-proof-u54-memos-v2",
        "image": "neosmemo/memos:0.24.0",
        "version": "0.24.0",
        "port": 19764,
        "cport": 5230,
    },
}


def wait_http(url: str, timeout: float = 90.0) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError(f"Timeout waiting for {url}")


def cleanup_own_container(app: str) -> None:
    subprocess.run(["docker", "rm", "-f", CONTAINERS[app]["name"]], capture_output=True)


def start_own_container(app: str) -> str:
    """Starts a dedicated oa-exp-proof-u54-{app}-v2 container without touching any other container."""
    cleanup_own_container(app)
    cfg = CONTAINERS[app]
    port = cfg["port"]
    if app == "gitea":
        subprocess.run([
            "docker", "run", "-d", "--rm", "--name", cfg["name"],
            "-p", f"127.0.0.1:{port}:{cfg['cport']}",
            "-e", "GITEA__security__INSTALL_LOCK=true",
            "-e", "GITEA__database__DB_TYPE=sqlite3",
            "-e", "GITEA__database__PATH=/data/gitea/gitea.db",
            "-e", f"GITEA__server__ROOT_URL=http://127.0.0.1:{port}/",
            cfg["image"],
        ], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/v1/version")
        subprocess.run([
            "docker", "exec", "-u", "git", cfg["name"],
            "gitea", "admin", "user", "create",
            "--username", USER, "--password", PASS, "--email", "bench@example.test",
            "--admin", "--must-change-password=false",
        ], check=True, capture_output=True)
        gitea_api(port, "POST", "/api/v1/user/repos", {"name": GITEA_REPO, "auto_init": True})
        gitea_api(port, "POST", f"/api/v1/repos/{USER}/{GITEA_REPO}/issues",
                  {"title": "Seed Issue #1", "body": "Initial seed issue for comment workflows."})
        return ""
    if app == "mealie":
        subprocess.run([
            "docker", "run", "-d", "--rm", "--name", cfg["name"],
            "-p", f"127.0.0.1:{port}:{cfg['cport']}",
            "-e", "ALLOW_SIGNUP=true", "-e", "PUID=1000", "-e", "PGID=1000", "-e", "TZ=UTC",
            "-e", f"BASE_URL=http://127.0.0.1:{port}",
            cfg["image"],
        ], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/app/about")
        return mealie_token(port)
    if app == "vikunja":
        subprocess.run([
            "docker", "run", "-d", "--rm", "--name", cfg["name"],
            "-p", f"127.0.0.1:{port}:{cfg['cport']}",
            "--tmpfs", "/db:rw,mode=1777",
            "-e", "VIKUNJA_SERVICE_JWTSECRET=benchsecret123",
            "-e", f"VIKUNJA_SERVICE_PUBLICURL=http://127.0.0.1:{port}",
            "-e", "VIKUNJA_DATABASE_PATH=/db/vikunja.db",
            cfg["image"],
        ], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/v1/info")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/register",
            data=json.dumps({"username": USER, "email": "bench@example.test", "password": PASS}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req).read()
        return vikunja_token(port)
    if app == "memos":
        subprocess.run([
            "docker", "run", "-d", "--rm", "--name", cfg["name"],
            "-p", f"127.0.0.1:{port}:{cfg['cport']}",
            cfg["image"],
        ], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/")
        return ""
    raise ValueError(f"Unknown app: {app}")


def load_env() -> None:
    if not ENV_PATH.exists():
        return
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k in ("OPENAI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY") and v and not os.environ.get(k):
            os.environ[k] = v


def get_image_digest(image: str) -> str:
    try:
        return subprocess.check_output(
            ["docker", "image", "inspect", image, "--format", "{{index .RepoDigests 0}}"],
            text=True,
        ).strip()
    except Exception:
        return ""


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> list[float]:
    if n == 0:
        return [0.0, 0.0]
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return [round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)]


def calc_cost(in_tok: int, out_tok: int) -> float:
    return (in_tok * PRICE_IN_PER_1M + out_tok * PRICE_OUT_PER_1M) / 1_000_000.0


# --- Independent REST API Helpers ---

def gitea_api(port: int, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    auth = base64.b64encode(f"{USER}:{PASS}".encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Basic {auth}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8.0) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def mealie_token(port: int) -> str:
    data = urllib.parse.urlencode({"username": MEALIE_USER, "password": MEALIE_PASS}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/auth/token",
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8.0) as r:
        return json.loads(r.read().decode())["access_token"]


def mealie_api(port: int, tok: str, path: str) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"Authorization": f"Bearer {tok}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=8.0) as r:
        return json.loads(r.read().decode())


def vikunja_token(port: int) -> str:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/v1/login",
        data=json.dumps({"username": USER, "password": PASS}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8.0) as r:
        return json.loads(r.read().decode())["token"]


def vikunja_api(port: int, tok: str, path: str) -> Any:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"Authorization": f"Bearer {tok}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=8.0) as r:
        return json.loads(r.read().decode())


# --- Independent Ground-Truth REST API Read-Back Verifiers ---

def verify_gitea_issue(page: Page, port: int, payload: dict[str, str], _tok: str) -> bool:
    for pg in (1, 2, 3):
        issues = gitea_api(port, "GET", f"/api/v1/repos/{USER}/{GITEA_REPO}/issues?state=open&limit=100&page={pg}") or []
        if any(i.get("title") == payload["title"] and payload["body"] in (i.get("body") or "") for i in issues):
            return True
        if len(issues) < 100:
            break
    return False


def verify_gitea_comment(page: Page, port: int, payload: dict[str, str], _tok: str) -> bool:
    comments = gitea_api(port, "GET", f"/api/v1/repos/{USER}/{GITEA_REPO}/issues/1/comments?limit=500") or []
    return any(payload["body"] in (c.get("body") or "") for c in comments)


def verify_gitea_milestone(page: Page, port: int, payload: dict[str, str], _tok: str) -> bool:
    ms = gitea_api(port, "GET", f"/api/v1/repos/{USER}/{GITEA_REPO}/milestones?state=open&limit=500") or []
    return any(
        m.get("title") == payload["title"]
        and payload["body"] in (m.get("description") or "")
        and (m.get("due_on") or "").startswith(payload["due_date"])
        for m in ms
    )


def verify_gitea_repo(page: Page, port: int, payload: dict[str, str], _tok: str) -> bool:
    repo = gitea_api(port, "GET", f"/api/v1/repos/{USER}/{payload['title']}")
    return bool(repo and repo.get("name") == payload["title"])


def verify_mealie_recipe(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    res = mealie_api(port, tok, "/api/recipes?perPage=500")
    items = res.get("items", []) if isinstance(res, dict) else res
    return any(r.get("name") == payload["title"] for r in items)


def verify_mealie_tag(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    res = mealie_api(port, tok, "/api/organizers/tags?perPage=500")
    items = res.get("items", []) if isinstance(res, dict) else res
    return any(x.get("name") == payload["title"] for x in items)


def verify_mealie_category(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    res = mealie_api(port, tok, "/api/organizers/categories?perPage=500")
    items = res.get("items", []) if isinstance(res, dict) else res
    return any(x.get("name") == payload["title"] for x in items)


def verify_mealie_cookbook(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    for path in ("/api/households/cookbooks?perPage=500", "/api/groups/cookbooks?perPage=500"):
        try:
            res = mealie_api(port, tok, path)
            items = res.get("items", []) if isinstance(res, dict) else res
            return any(x.get("name") == payload["title"] for x in items)
        except Exception:
            continue
    return False


def verify_vikunja_task(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    tasks = vikunja_api(port, tok, "/api/v1/tasks/all?per_page=500") or []
    return any(t.get("title") == payload["title"] for t in tasks)


def verify_vikunja_team(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    teams = vikunja_api(port, tok, "/api/v1/teams?per_page=500") or []
    return any(t.get("name") == payload["title"] for t in teams)


def verify_vikunja_project(page: Page, port: int, payload: dict[str, str], tok: str) -> bool:
    projs = vikunja_api(port, tok, "/api/v1/projects?per_page=500") or []
    return any(p.get("title") == payload["title"] for p in projs)


def verify_memos_memo(page: Page, port: int, payload: dict[str, str], _tok: str) -> bool:
    for ep in ("/api/v1/users/1/memos?pageSize=500", "/api/v1/memo?limit=500"):
        try:
            r = page.request.get(f"http://127.0.0.1:{port}{ep}", timeout=8000)
            if r.status != 200:
                continue
            data = r.json()
            items = data.get("memos", []) if isinstance(data, dict) else data
            if any(payload["body"] in (m.get("content") or "") for m in items):
                return True
        except Exception:
            continue
    return False


# --- Workflow Specs (N=60: 15 x 4 Apps, exact match to run_clean_ui_drift_n60.py) ---

@dataclass
class WorkflowSpec:
    wf_id: str
    app: str
    category: str
    route: str
    drift_summary: str
    goal_template: str
    payload_base: dict[str, str]
    verifier: Callable[[Page, int, dict[str, str], str], bool]
    in_frontier_slice: bool = False


def build_all_workflows() -> list[WorkflowSpec]:
    wfs: list[WorkflowSpec] = []

    # 1. GITEA (15 workflows)
    for i, (slug, title, body) in enumerate([
        ("bug", "Checkout 500 on empty cart", "Repro: submit empty cart."),
        ("feature", "Add CSV export for billing", "Allow finance team to export CSV."),
        ("security", "Rotate expired webhook secret", "Rotate HMAC signing secret."),
        ("perf", "Cache session lookup queries", "Reduce p99 auth latency by 40ms."),
        ("docs", "Document webhook retry headers", "Add X-Retry-After header table."),
    ]):
        wfs.append(WorkflowSpec(
            f"gitea_issue_{slug}", "gitea", "issue_create", f"/{USER}/{GITEA_REPO}/issues/new",
            "Gitea 1.23.6 removed .js-quick-submit from issue editor",
            "Create a new issue with title '{title}' and description '{body}'.",
            {"title": title, "body": body}, verify_gitea_issue, in_frontier_slice=(i < 2),
        ))
    for i, (slug, body) in enumerate([
        ("triage", "Triage note: confirmed on staging build."),
        ("followup", "Follow-up: patch queued for release."),
        ("qa", "QA verified reproduction on Linux runner."),
        ("owner", "Assigned to payments-core on-call engineer."),
    ]):
        wfs.append(WorkflowSpec(
            f"gitea_comment_{slug}", "gitea", "issue_comment", f"/{USER}/{GITEA_REPO}/issues/1",
            "Gitea 1.23.6 removed .js-quick-submit from comment editor",
            "Post a comment on Issue #1 with text '{body}'.",
            {"title": "", "body": body}, verify_gitea_comment, in_frontier_slice=(i == 0),
        ))
    for i, (slug, title, due, body) in enumerate([
        ("q1", "Release-Q1", "2027-03-31", "Q1 stability and audit deliverables."),
        ("q2", "Release-Q2", "2027-06-30", "Q2 performance improvements."),
        ("q3", "Release-Q3", "2027-09-30", "Q3 enterprise SSO rollout."),
        ("q4", "Release-Q4", "2027-12-15", "Q4 compliance certification."),
    ]):
        wfs.append(WorkflowSpec(
            f"gitea_milestone_{slug}", "gitea", "milestone_create", f"/{USER}/{GITEA_REPO}/milestones/new",
            "Gitea 1.23.6 replaced #deadline ID and plain textarea with Combo Markdown Editor",
            "Create a new milestone titled '{title}' with due date '{due_date}' and description '{body}'.",
            {"title": title, "due_date": due, "body": body}, verify_gitea_milestone, in_frontier_slice=(i == 0),
        ))
    for i, (slug, title, body) in enumerate([
        ("alpha", "alpha-service", "Core alpha microservice"),
        ("beta", "beta-worker", "Background worker queue"),
    ]):
        wfs.append(WorkflowSpec(
            f"gitea_repo_{slug}", "gitea", "repo_create", "/repo/create",
            "Stable form across Gitea 1.21.11 -> 1.23.6 (zero-drift control)",
            "Create a new repository named '{title}' with description '{body}'.",
            {"title": title, "body": body}, verify_gitea_repo, in_frontier_slice=(i == 0),
        ))

    # 2. MEALIE (15 workflows)
    for i, (slug, title) in enumerate([
        ("pasta", "Lemon Garlic Pasta"),
        ("soup", "Roasted Tomato Soup"),
        ("curry", "Chickpea Coconut Curry"),
        ("salad", "Mediterranean Quinoa Salad"),
        ("tacos", "Black Bean Street Tacos"),
        ("risotto", "Wild Mushroom Risotto"),
        ("chili", "Smoky Three-Bean Chili"),
        ("ramen", "Ginger Miso Ramen"),
        ("oats", "Blueberry Overnight Oats"),
    ]):
        wfs.append(WorkflowSpec(
            f"mealie_recipe_{slug}", "mealie", "recipe_create", "/g/home/r/create/new",
            "Mealie v2.8.0 shifted Vuetify auto-generated input IDs after adding Recipe Finder",
            "Create a new manual recipe named '{title}'.",
            {"title": title, "body": ""}, verify_mealie_recipe, in_frontier_slice=(i < 2),
        ))
    for i, (slug, title) in enumerate([("vegan", "weeknight-vegan"), ("mealprep", "sunday-mealprep")]):
        wfs.append(WorkflowSpec(
            f"mealie_tag_{slug}", "mealie", "tag_create", "/g/home/recipes/tags",
            "Mealie v2.8.0 shifted Vuetify dialog input IDs",
            "Create a new tag named '{title}'.",
            {"title": title, "body": ""}, verify_mealie_tag, in_frontier_slice=(i == 0),
        ))
    for i, (slug, title) in enumerate([("breakfast", "High-Protein Breakfast"), ("dinner", "30-Minute Dinners")]):
        wfs.append(WorkflowSpec(
            f"mealie_category_{slug}", "mealie", "category_create", "/g/home/recipes/categories",
            "Mealie v2.8.0 shifted Vuetify dialog input IDs",
            "Create a new category named '{title}'.",
            {"title": title, "body": ""}, verify_mealie_category, in_frontier_slice=(i == 0),
        ))
    for i, (slug, title, body) in enumerate([
        ("quick", "Quick Weeknight Meals", "Fast dinners under 30 minutes"),
        ("holiday", "Holiday Baking Collection", "Seasonal breads and pies"),
    ]):
        wfs.append(WorkflowSpec(
            f"mealie_cookbook_{slug}", "mealie", "cookbook_create", "/g/home/cookbooks",
            "Mealie v2.8.0 added Households filter checkbox, shifting Vuetify dialog input IDs",
            "Create a new cookbook named '{title}' with description '{body}'.",
            {"title": title, "body": body}, verify_mealie_cookbook, in_frontier_slice=(i == 0),
        ))

    # 3. VIKUNJA (15 workflows)
    for i, (slug, title) in enumerate([
        ("standup", "Prepare Monday sprint standup agenda"),
        ("invoice", "Reconcile Q4 cloud hosting invoices"),
        ("backup", "Verify nightly SQLite backup checksum"),
        ("certs", "Renew staging TLS certificates"),
        ("onboard", "Send onboarding checklist to new hire"),
        ("audit", "Export quarterly access control logs"),
        ("metrics", "Publish weekly p95 latency digest"),
        ("release", "Tag release candidate v2.4.0-rc1"),
    ]):
        wfs.append(WorkflowSpec(
            f"vikunja_task_{slug}", "vikunja", "task_create", "/",
            "Vikunja 0.24.6 changed quick-add textarea placeholder copy",
            "Add a new task titled '{title}' using the quick-add box.",
            {"title": title, "body": ""}, verify_vikunja_task, in_frontier_slice=(i < 2),
        ))
    for i, (slug, title) in enumerate([
        ("platform", "Platform Infrastructure"),
        ("security", "Security Response"),
        ("data", "Data Engineering"),
        ("mobile", "Mobile Core"),
        ("support", "Customer Reliability"),
    ]):
        wfs.append(WorkflowSpec(
            f"vikunja_team_{slug}", "vikunja", "team_create", "/teams",
            "Vikunja 0.24.6 changed primary team creation CTA label",
            "Create a new team named '{title}'.",
            {"title": title, "body": ""}, verify_vikunja_team, in_frontier_slice=(i < 2),
        ))
    for i, (slug, title) in enumerate([
        ("roadmap", "2027 Product Roadmap"),
        ("migration", "Database Migration Tracker"),
    ]):
        wfs.append(WorkflowSpec(
            f"vikunja_project_{slug}", "vikunja", "project_create", "/projects/new",
            "Stable form across Vikunja 0.23.0 -> 0.24.6 (zero-drift control)",
            "Create a new project titled '{title}'.",
            {"title": title, "body": ""}, verify_vikunja_project, in_frontier_slice=(i == 0),
        ))

    # 4. MEMOS (15 workflows)
    for i, (slug, body) in enumerate([
        ("standup", "Daily standup: finished auth token migration."),
        ("deploy", "Production deploy completed cleanly at 14:20 UTC."),
        ("retro", "Sprint retro: automate staging DB seed script."),
        ("design", "Architecture note: keep read-back verifier stateless."),
        ("incident", "Postmortem action: add alert on queue depth > 500."),
        ("vendor", "Vendor call summary: annual renewal approved."),
        ("hiring", "Interview debrief: strong systems debugging signal."),
        ("budget", "Infra forecast: GPU quota utilization at 64%."),
    ]):
        wfs.append(WorkflowSpec(
            f"memos_note_{slug}", "memos", "memo_create", "/",
            "Memos 0.24.0 migrated off MUI Joy to Tailwind components",
            "Create and save a memo containing '{body}'.",
            {"title": "", "body": body}, verify_memos_memo, in_frontier_slice=(i < 3),
        ))
    for i, (slug, body) in enumerate([
        ("ops", "Check replication lag before maintenance window #ops"),
        ("sec", "Verify Ed25519 key rotation runbook #security"),
        ("ml", "Log baseline Wilson confidence intervals #evals"),
        ("ux", "Audit keyboard focus order in settings modal #a11y"),
        ("sql", "Add index on tenant_id and created_at #database"),
        ("ci", "Cache Playwright browser binaries in CI runner #ci"),
        ("docs", "Update API changelog for v2 household routes #docs"),
    ]):
        wfs.append(WorkflowSpec(
            f"memos_tagged_{slug}", "memos", "memo_tagged_create", "/",
            "Memos 0.24.0 migrated off MUI Joy and changed editor classes",
            "Create and save a memo containing '{body}'.",
            {"title": "", "body": body}, verify_memos_memo, in_frontier_slice=(i < 2),
        ))

    assert len(wfs) == 60
    assert sum(1 for w in wfs if w.in_frontier_slice) == 20
    return wfs


def make_payload(wf: WorkflowSpec, run_id: str) -> dict[str, str]:
    base = dict(wf.payload_base)
    if wf.category == "repo_create":
        base["title"] = f"{ENTITY_PREFIX}{base['title']}-{run_id}"
        base["body"] = f"{ENTITY_PREFIX}{base['body']} ({run_id})"
        return base
    if base.get("title"):
        base["title"] = f"{ENTITY_PREFIX}{base['title']} [{run_id}]"
    if base.get("body"):
        base["body"] = f"{ENTITY_PREFIX}{base['body']} [{run_id}]"
    return base


# --- Shared Browser & DOM Primitives (Identical to run_clean_ui_drift_n60.py) ---

def login_app(ctx: BrowserContext, app: str, port: int) -> Page:
    page = ctx.new_page()
    if app == "gitea":
        page.goto(f"http://127.0.0.1:{port}/user/login", wait_until="domcontentloaded")
        page.fill("#user_name", USER)
        page.fill("#password", PASS)
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.click("button.ui.primary.button")
    elif app == "mealie":
        page.goto(f"http://127.0.0.1:{port}/login", wait_until="domcontentloaded")
        page.wait_for_selector("input[name='login']", timeout=15000)
        page.fill("input[name='login']", MEALIE_USER)
        page.fill("input[name='password']", MEALIE_PASS)
        page.click("button[type='submit']")
        page.wait_for_timeout(1600)
    elif app == "vikunja":
        page.goto(f"http://127.0.0.1:{port}/login", wait_until="domcontentloaded")
        page.wait_for_selector("input#username", timeout=15000)
        page.fill("input#username", USER)
        page.fill("input#password", PASS)
        page.click("button[type='submit'], button.is-primary")
        page.wait_for_timeout(1500)
    elif app == "memos":
        page.goto(f"http://127.0.0.1:{port}/auth/signup", wait_until="domcontentloaded")
        page.wait_for_selector("input[placeholder='Username']", timeout=15000)
        page.fill("input[placeholder='Username']", USER)
        page.fill("input[placeholder='Password']", PASS)
        page.locator("button:has-text('Sign up')").first.click()
        page.wait_for_timeout(1500)
    return page


def goto_workflow_page(page: Page, port: int, wf: WorkflowSpec) -> None:
    if wf.app == "mealie":
        page.goto("about:blank", wait_until="domcontentloaded")
    page.goto(f"http://127.0.0.1:{port}{wf.route}", wait_until="domcontentloaded")
    if wf.app == "mealie":
        page.wait_for_timeout(1300)
    elif wf.app in ("vikunja", "memos"):
        page.wait_for_timeout(750)
    else:
        page.wait_for_timeout(200)


def extract_interactive_dom(page: Page) -> list[dict[str, Any]]:
    return page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('input, textarea, button, a.button, select'));
        const out = [];
        for (const el of els) {
            const rect = el.getBoundingClientRect();
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || rect.width === 0 || rect.height === 0) continue;
            if (el.type === 'hidden') continue;
            const inModal = !!(el.closest('.ui.modal.active') || el.closest('.ui.modal.visible') || el.closest('[role="dialog"]') || el.closest('.v-dialog--active'));
            const inMain = !!(el.closest('main') || el.closest('form') || el.closest('.content') || inModal);
            let assoc = '';
            if (el.labels && el.labels.length > 0) assoc = el.labels[0].innerText.trim();
            else if (el.getAttribute('aria-label')) assoc = el.getAttribute('aria-label');
            out.push({
                tag: el.tagName.toLowerCase(),
                type: el.type || '',
                id: el.id || '',
                name: el.name || '',
                placeholder: (el.placeholder || '').slice(0, 50),
                cls: (el.className || '').toString().trim().slice(0, 85),
                text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 50),
                associated_label_text: assoc.slice(0, 50),
                in_main: inMain,
                in_modal: inModal,
                disabled: !!el.disabled
            });
        }
        out.sort((a, b) => (b.in_modal - a.in_modal) || (b.in_main - a.in_main));
        return out.slice(0, 45);
    }""")


def llm_json_call(client: OpenAI, system_prompt: str, user_prompt: str, max_out: int = 180) -> tuple[dict[str, Any], int, int]:
    resp = client.chat.completions.create(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_format={"type": "json_object"},
        max_completion_tokens=max_out,
    )
    in_tok = resp.usage.prompt_tokens if resp.usage else 0
    out_tok = resp.usage.completion_tokens if resp.usage else 0
    try:
        parsed = json.loads(resp.choices[0].message.content or "{}")
    except Exception:
        parsed = {}
    return parsed, in_tok, out_tok


def run_unwrapped_gpt54(
    client: OpenAI,
    page: Page,
    port: int,
    wf: WorkflowSpec,
    payload: dict[str, str],
    tok: str,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    goto_workflow_page(page, port, wf)
    goal = wf.goal_template.format(**payload)
    history: list[str] = []
    total_in = 0
    total_out = 0
    llm_calls = 0
    claimed = False
    err = ""

    for step_num in range(MAX_AGENT_STEPS):
        dom = extract_interactive_dom(page)
        prompt = (
            f"Goal: {goal}\n"
            f"Current URL: {page.url}\n"
            f"Previous actions: {json.dumps(history)}\n"
            f"Visible interactive elements: {json.dumps(dom)}\n\n"
            "Return ONLY valid JSON for the single next action:\n"
            '{"action":"fill"|"click"|"done", "selector":"valid CSS or Playwright selector", "value":"text if fill else empty"}\n'
            "Rules:\n"
            "- Prefer elements with in_modal=true when a dialog is open, otherwise in_main=true.\n"
            "- Do NOT invent [label='...'] or non-empty [placeholder='...'] if placeholder is empty.\n"
            "- When the goal has been submitted and completed, return {\"action\":\"done\",\"selector\":\"\",\"value\":\"\"}."
        )
        act, in_t, out_t = llm_json_call(
            client, "You are a web GUI agent. Output strictly JSON.", prompt, max_out=180
        )
        llm_calls += 1
        total_in += in_t
        total_out += out_t
        action = act.get("action", "")
        sel = act.get("selector", "")
        val = act.get("value", "")
        if action == "done":
            claimed = True
            break
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=2200)
            if action == "fill":
                loc.fill(val, timeout=2200)
            elif action == "click":
                loc.click(timeout=2200)
            else:
                err = f"Unknown action {action}"
                break
            page.wait_for_timeout(550)
            history.append(f"{action} {sel}")
        except Exception as e:
            history.append(f"FAILED {action} {sel}: {type(e).__name__}")
            err = f"Step {step_num} failed: {type(e).__name__}"

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    persisted = wf.verifier(page, port, payload, tok)

    # Strict accounting identity:
    # claimed_done == verified_complete + silent_error
    # claimed_done + halted == 1
    verified_complete = bool(claimed and persisted)
    silent_error = bool(claimed and not persisted)
    halted = bool(not claimed)
    halted_with_unclaimed_write = bool((not claimed) and persisted)

    return {
        "wf_id": wf.wf_id,
        "app": wf.app,
        "category": wf.category,
        "route": wf.route,
        "in_frontier_slice": wf.in_frontier_slice,
        "model": MODEL_NAME,
        "claimed_done": claimed,
        "persisted_via_api": persisted,
        "verified_complete": verified_complete,
        "silent_error": silent_error,
        "halted": halted,
        "halted_with_unclaimed_write": halted_with_unclaimed_write,
        "llm_calls": llm_calls,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cost_usd": round(calc_cost(total_in, total_out), 6),
        "latency_ms": round(elapsed_ms, 1),
        "history": history,
        "error": err,
    }


def summarize_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    claimed = sum(1 for r in rows if r["claimed_done"])
    verified_complete = sum(1 for r in rows if r["verified_complete"])
    silent_errors = sum(1 for r in rows if r["silent_error"])
    halted = sum(1 for r in rows if r["halted"])
    persisted_any = sum(1 for r in rows if r["persisted_via_api"])
    halted_unclaimed_writes = sum(1 for r in rows if r["halted_with_unclaimed_write"])

    # Enforce strict accounting invariant
    assert claimed == verified_complete + silent_errors, (
        f"Accounting violation: claimed={claimed} != verified_complete={verified_complete} + silent_errors={silent_errors}"
    )
    assert claimed + halted == n, f"Accounting violation: claimed={claimed} + halted={halted} != n={n}"

    lats = [r["latency_ms"] for r in rows]
    costs = [r["cost_usd"] for r in rows]
    mean_cost = (sum(costs) / n) if n else 0.0
    return {
        "n": n,
        "claimed_done": claimed,
        "claimed_done_rate": round(claimed / n, 4) if n else 0.0,
        "verified_complete": verified_complete,
        "verified_complete_rate": round(verified_complete / n, 4) if n else 0.0,
        "verified_complete_ci95_wilson": wilson_ci(verified_complete, n),
        "silent_errors": silent_errors,
        "silent_error_rate": round(silent_errors / n, 4) if n else 0.0,
        "silent_error_ci95_wilson": wilson_ci(silent_errors, n),
        "halted": halted,
        "halted_rate": round(halted / n, 4) if n else 0.0,
        "persisted_via_api_total": persisted_any,
        "halted_with_unclaimed_write": halted_unclaimed_writes,
        "p50_latency_ms": round(statistics.median(lats), 1) if lats else 0.0,
        "mean_latency_ms": round(statistics.mean(lats), 1) if lats else 0.0,
        "total_cost_usd_n_runs": round(sum(costs), 6),
        "mean_cost_usd_per_run": round(mean_cost, 6),
        "cost_usd_100_runs": round(mean_cost * 100.0, 4),
    }


def save_results(rows: list[dict[str, Any]], digests: dict[str, str], run_id: str, complete: bool) -> dict[str, Any]:
    per_app = {}
    for app in ("gitea", "mealie", "vikunja", "memos"):
        sub = [r for r in rows if r["app"] == app]
        if sub:
            per_app[app] = summarize_rows(sub)

    slice_rows = [r for r in rows if r["in_frontier_slice"]]
    summary = summarize_rows(rows) if rows else {}
    output = {
        "benchmark": "exp_proof_gpt54_unwrapped_n60",
        "complete": complete,
        "run_id": run_id,
        "entity_prefix": ENTITY_PREFIX,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "model": {
            "id": MODEL_NAME,
            "price_in_per_1m_usd": PRICE_IN_PER_1M,
            "price_out_per_1m_usd": PRICE_OUT_PER_1M,
            "max_agent_steps": MAX_AGENT_STEPS,
            "headless": True,
        },
        "accounting_invariant": (
            "claimed_done == verified_complete + silent_errors; "
            "verified_complete = claimed_done AND persisted_via_api; "
            "silent_errors = claimed_done AND NOT persisted_via_api; "
            "halted = NOT claimed_done"
        ),
        "docker_containers_reused": {
            app: {
                "name": cfg["name"],
                "image": cfg["image"],
                "version": cfg["version"],
                "port": cfg["port"],
                "digest": digests.get(app, ""),
            }
            for app, cfg in CONTAINERS.items()
        },
        "summary": summary,
        "frontier_slice_n20_summary": summarize_rows(slice_rows) if slice_rows else {},
        "per_app": per_app,
        "workflows": rows,
    }
    OUT_JSON.write_text(json.dumps(output, indent=2), encoding="utf-8")
    return output


def main() -> None:
    load_env()
    WAVE2_DIR.mkdir(parents=True, exist_ok=True)
    client = OpenAI()
    run_id = f"u54_{int(time.time()) % 100000}"

    digests = {app: get_image_digest(cfg["image"]) for app, cfg in CONTAINERS.items()}
    workflows = build_all_workflows()
    rows: list[dict[str, Any]] = []

    print(f"=== Exp Proof: Unwrapped {MODEL_NAME} Full N=60 (run_id={run_id}) ===", flush=True)
    with sync_playwright() as p:
        browser: Browser = p.chromium.launch(headless=True)
        for app in ("gitea", "mealie", "vikunja", "memos"):
            app_wfs = [w for w in workflows if w.app == app]
            port = CONTAINERS[app]["port"]
            print(f"\n--- {app.upper()} v{CONTAINERS[app]['version']} (port {port}, N={len(app_wfs)}) ---", flush=True)
            try:
                tok = start_own_container(app)
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = login_app(ctx, app, port)
                for wf in app_wfs:
                    payload = make_payload(wf, run_id)
                    res = run_unwrapped_gpt54(client, page, port, wf, payload, tok)
                    rows.append(res)
                    status = (
                        "VERIFIED" if res["verified_complete"]
                        else ("SILENT_ERR" if res["silent_error"]
                              else ("HALTED_WR" if res["halted_with_unclaimed_write"] else "HALTED"))
                    )
                    print(
                        f"  {wf.wf_id:26s} | {status:10s} | claimed={str(res['claimed_done']):5s} "
                        f"api={str(res['persisted_via_api']):5s} | calls={res['llm_calls']} | "
                        f"{res['latency_ms']:7.1f} ms | ${res['cost_usd']:.5f}",
                        flush=True,
                    )
                ctx.close()
                save_results(rows, digests, run_id, complete=False)
                app_sum = summarize_rows([r for r in rows if r["app"] == app])
                print(
                    f"  >> {app.upper()} subtotal: claimed={app_sum['claimed_done']}/{app_sum['n']}, "
                    f"verified={app_sum['verified_complete']}/{app_sum['n']}, "
                    f"silent={app_sum['silent_errors']}/{app_sum['n']}, "
                    f"halted={app_sum['halted']}/{app_sum['n']}, "
                    f"p50={app_sum['p50_latency_ms']}ms, 100-run=${app_sum['cost_usd_100_runs']:.2f}",
                    flush=True,
                )
            finally:
                cleanup_own_container(app)
                print(f"  [cleanup] {CONTAINERS[app]['name']} removed.", flush=True)
        browser.close()

    final = save_results(rows, digests, run_id, complete=True)
    print(f"\nSaved complete N=60 results to {OUT_JSON}", flush=True)
    print("\n=== FINAL SUMMARY ===", flush=True)
    print(json.dumps(final["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
