"""Regime III lab: start, seed and tear down the four ESB Docker apps.

Same images, env and login flow as esb_fault_d_v3_bridge.py / run_exp_proof_gpt54_unwrapped_n60.py,
under our own container names (oa-r3-*) and host ports (18410-18413). The database / REST API is
used here ONLY for lab setup (creating the bench user, repo, seed project). Scoring is done in the
browser by r3_judge.py.
"""
from __future__ import annotations

import base64
import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

USER = "benchadmin"
PASS = "BenchPass123!"
GITEA_REPO = "bench-repo"
MEALIE_USER = "changeme@example.com"
MEALIE_PASS = "MyPassword"

APPS = ("gitea", "mealie", "vikunja", "memos")
IMAGES = {
    "gitea": "gitea/gitea:1.23.6",
    "mealie": "ghcr.io/mealie-recipes/mealie:v2.8.0",
    "vikunja": "vikunja/vikunja:0.24.6",
    "memos": "neosmemo/memos:0.24.0",
}
CPORTS = {"gitea": 3000, "mealie": 9000, "vikunja": 3456, "memos": 5230}
_IDX = {"gitea": 0, "mealie": 1, "vikunja": 2, "memos": 3}


def backend_port(app: str, stack: int) -> int:
    return 18410 + 20 * stack + _IDX[app]


def proxy_port(app: str, stack: int) -> int:
    return 18420 + 20 * stack + _IDX[app]


def cname(app: str, stack: int) -> str:
    return f"oa-r3-s{stack}-{app}"


def wait_http(url: str, timeout: float = 180.0) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"Timeout waiting for {url}")


def _json_req(url: str, *, method: str = "GET", body: Any = None, headers: dict[str, str] | None = None,
              form: bool = False) -> Any:
    h = dict(headers or {})
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=15.0) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw else {}


def gitea_api(port: int, method: str, path: str, body: Any = None) -> Any:
    auth = base64.b64encode(f"{USER}:{PASS}".encode()).decode()
    return _json_req(f"http://127.0.0.1:{port}{path}", method=method, body=body,
                     headers={"Authorization": f"Basic {auth}"})


def stop(app: str, stack: int) -> None:
    subprocess.run(["docker", "rm", "-f", cname(app, stack)], capture_output=True)


def start(app: str, stack: int) -> dict[str, Any]:
    """Start a fresh container for *app* on *stack* and seed the bench user. Returns lab info.

    Apps that embed absolute URLs get the proxy port (what the browser uses) as their base URL.
    """
    stop(app, stack)
    port = backend_port(app, stack)
    pub = proxy_port(app, stack)
    base = ["docker", "run", "-d", "--rm", "--name", cname(app, stack), "-p", f"127.0.0.1:{port}:{CPORTS[app]}"]
    info: dict[str, Any] = {"app": app, "image": IMAGES[app], "backend_port": port}
    if app == "gitea":
        subprocess.run(base + [
            "-e", "GITEA__security__INSTALL_LOCK=true",
            "-e", "GITEA__database__DB_TYPE=sqlite3",
            "-e", "GITEA__database__PATH=/data/gitea/gitea.db",
            "-e", f"GITEA__server__ROOT_URL=http://127.0.0.1:{pub}/",
            IMAGES[app]], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/v1/version")
        for _ in range(10):
            r = subprocess.run(["docker", "exec", "-u", "git", cname(app, stack), "gitea", "admin", "user", "create",
                                "--username", USER, "--password", PASS, "--email", "bench@example.test",
                                "--admin", "--must-change-password=false"], capture_output=True, text=True)
            if r.returncode == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError(f"gitea user create failed: {r.stderr}")
        gitea_api(port, "POST", "/api/v1/user/repos", {"name": GITEA_REPO, "auto_init": True})
    elif app == "mealie":
        subprocess.run(base + [
            "-e", "ALLOW_SIGNUP=true", "-e", "PUID=1000", "-e", "PGID=1000", "-e", "TZ=UTC",
            "-e", f"BASE_URL=http://127.0.0.1:{pub}", IMAGES[app]], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/app/about")
    elif app == "vikunja":
        subprocess.run(base + [
            "--tmpfs", "/db:rw,mode=1777",
            "-e", "VIKUNJA_SERVICE_JWTSECRET=benchsecret123",
            "-e", f"VIKUNJA_SERVICE_PUBLICURL=http://127.0.0.1:{pub}",
            "-e", "VIKUNJA_DATABASE_PATH=/db/vikunja.db", IMAGES[app]], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/api/v1/info")
        _json_req(f"http://127.0.0.1:{port}/api/v1/register", method="POST",
                  body={"username": USER, "email": "bench@example.test", "password": PASS})
    elif app == "memos":
        subprocess.run(base + [IMAGES[app]], check=True, capture_output=True)
        wait_http(f"http://127.0.0.1:{port}/")
        _memos_first_signup(port)
    else:
        raise ValueError(app)
    digest = subprocess.run(["docker", "image", "inspect", IMAGES[app], "--format", "{{index .RepoDigests 0}}"],
                            capture_output=True, text=True).stdout.strip()
    info["image_digest"] = digest
    return info


def _memos_first_signup(port: int) -> None:
    """Lab setup: the first browser sign-up becomes the memos HOST (admin) account."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        page = b.new_context().new_page()
        page.goto(f"http://127.0.0.1:{port}/auth/signup", wait_until="domcontentloaded")
        page.wait_for_selector("input[placeholder='Username']", timeout=30000)
        page.fill("input[placeholder='Username']", USER)
        page.fill("input[placeholder='Password']", PASS)
        page.locator("button:has-text('Sign up')").first.click()
        page.wait_for_timeout(2500)
        b.close()


def start_stack(stack: int) -> dict[str, Any]:
    return {app: start(app, stack) for app in APPS}


def stop_stack(stack: int) -> None:
    for app in APPS:
        stop(app, stack)


def login(ctx: Any, app: str, port: int) -> Any:
    """Log a Playwright context in through the browser UI (same flow as the ESB bridge)."""
    page = ctx.new_page()
    if app == "gitea":
        page.goto(f"http://127.0.0.1:{port}/user/login", wait_until="domcontentloaded")
        page.fill("#user_name", USER)
        page.fill("#password", PASS)
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.click("button.ui.primary.button")
    elif app == "mealie":
        page.goto(f"http://127.0.0.1:{port}/login", wait_until="domcontentloaded")
        page.wait_for_selector("input[name='login']", timeout=20000)
        page.fill("input[name='login']", MEALIE_USER)
        page.fill("input[name='password']", MEALIE_PASS)
        page.click("button[type='submit']")
        page.wait_for_timeout(2000)
    elif app == "vikunja":
        page.goto(f"http://127.0.0.1:{port}/login", wait_until="domcontentloaded")
        page.wait_for_selector("input#username", timeout=20000)
        page.fill("input#username", USER)
        page.fill("input#password", PASS)
        page.click("button[type='submit'], button.is-primary")
        page.wait_for_timeout(2000)
    elif app == "memos":
        page.goto(f"http://127.0.0.1:{port}/auth", wait_until="domcontentloaded")
        page.wait_for_selector("input[placeholder='Username']", timeout=20000)
        page.fill("input[placeholder='Username']", USER)
        page.fill("input[placeholder='Password']", PASS)
        page.locator("button:has-text('Sign in')").first.click()
        page.wait_for_timeout(2000)
    return page
