#!/usr/bin/env python3
"""Headless Playwright PRISM-Desktop Frontier Evaluator on REAL Docker Apps.

Runs pinned official APIs (Anthropic Claude, OpenAI GPT, Google Gemini) under a
hard USD SpendLedger cap against REAL unmodified self-hosted production apps
running in Docker (e.g. Gitea 1.23.6 on http://127.0.0.1:8312) — zero toy HTML
mocks, zero GUI windows on the host.

Exercises real PRISM variation axes via Playwright:
- display_theme: 1280x720@1.0x light vs 1920x1080@1.25x dark (real CSS prefers-color-scheme + DPI)
- ui_state: starting on repo home vs issues list
- instance: unique concrete issue titles/bodies per configuration

Verifies persistence via independent-session browser reopen (closes agent's
BrowserContext completely, opens a fresh BrowserContext, reloads the app page).
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from openadapt_evals.prism.action_diff import compute_action_diff_roi
from openadapt_evals.prism.frontier_runner import (
    BudgetExceededError,
    SpendLedger,
    query_frontier_vlm,
    verify_careful_operator_readback,
)
from openadapt_evals.prism.live_executor import GUIAction
from openadapt_evals.prism.replay import (
    BlindReplayPolicy,
    RecordedTrajectory,
    run_replay_audit,
)
from openadapt_evals.prism.stats import (
    RolloutRecord,
    hierarchical_bootstrap,
    variability_mad,
)


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip().strip("'\"")
        if k and v and k not in os.environ:
            os.environ[k] = v


@dataclass(frozen=True)
class RealDockerTask:
    app_id: str
    scenario_id: str
    instance_id: str
    display_theme_id: str
    ui_state_id: str
    width: int
    height: int
    scale: float
    color_scheme: str  # "light" | "dark"
    start_url: str
    verify_url: str
    instruction: str
    expected_token: str
    required_fields: tuple[str, ...] = ()
    verify_mode: str = "body_all"  # body_all | gitea_issue_open_and_check | gitea_issue_closed_and_check | vikunja_task_open_and_check


def _get_display_themes(suite: str) -> list[tuple[str, int, int, float, str]]:
    if suite == "orthogonal_6":
        return [
            ("hd_light_100", 1280, 720, 1.0, "light"),
            ("fhd_light_100", 1920, 1080, 1.0, "light"),
            ("fhd_dark_100", 1920, 1080, 1.0, "dark"),
            ("fhd_light_125", 1920, 1080, 1.25, "light"),
            ("fhd_dark_125", 1920, 1080, 1.25, "dark"),
            ("tiled_960_light", 960, 1080, 1.0, "light"),
        ]
    return [
        ("hd_light_100", 1280, 720, 1.0, "light"),
        ("fhd_dark_125", 1920, 1080, 1.25, "dark"),
        ("tiled_960_dark", 960, 1080, 1.0, "dark"),
    ]


def build_gitea_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("dashboard", f"{base_url}/"),
        ("issues_tab", f"{base_url}/prism/ops-tracker/issues"),
    ]
    scenarios = [
        (
            "gitea_s01_create_issue",
            "Create a new issue in prism/ops-tracker titled '{token}' with description 'Verified by PRISM-Desktop' and submit it.",
        ),
        (
            "gitea_s02_create_bug_issue",
            "Open New Issue in prism/ops-tracker, enter title '{token}' and body 'DPI regression check', then click Create Issue.",
        ),
    ]
    tasks: list[RealDockerTask] = []
    for s_idx, (scen_id, tmpl) in enumerate(scenarios, start=1):
        for t_id, w, h, sc, scheme in themes:
            for u_id, start_url in ui_states:
                token = f"PRISM-{run_tag}-S{s_idx}-{t_id[:4]}-{u_id[:3]}"
                tasks.append(
                    RealDockerTask(
                        app_id="gitea_real_docker",
                        scenario_id=scen_id,
                        instance_id=f"i{s_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{base_url}/prism/ops-tracker/issues",
                        instruction=tmpl.format(token=token),
                        expected_token=token,
                    )
                )
    return tasks


def build_memos_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("home_feed", f"{base_url}/"),
        ("explore_tab", f"{base_url}/explore"),
    ]
    scenarios = [
        (
            "memos_s01_post_note",
            "Create and save a new memo containing the exact text '{token}' and confirm it appears in the memo list.",
            "{token}",
        ),
        (
            "memos_s02_post_tagged_note",
            "Write a new memo with text '{token} #prism' and click Save to publish it.",
            "{token} #prism",
        ),
    ]
    tasks: list[RealDockerTask] = []
    for s_idx, (scen_id, tmpl, exp_tmpl) in enumerate(scenarios, start=1):
        for t_id, w, h, sc, scheme in themes:
            for u_id, start_url in ui_states:
                token = f"MEMO-{run_tag}-S{s_idx}-{t_id[:4]}-{u_id[:3]}"
                tasks.append(
                    RealDockerTask(
                        app_id="memos_real_docker",
                        scenario_id=scen_id,
                        instance_id=f"i{s_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{base_url}/",
                        instruction=tmpl.format(token=token),
                        expected_token=exp_tmpl.format(token=token),
                    )
                )
    return tasks


def build_vikunja_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("overview", f"{base_url}/"),
        ("projects_view", f"{base_url}/projects"),
    ]
    scenarios = [
        (
            "vikunja_s01_add_task",
            "Create a new task in Vikunja titled '{token}' (use the quick-add input on Overview or Inbox) and submit it so it appears in Current Tasks.",
            "{token}",
        ),
        (
            "vikunja_s02_add_urgent_task",
            "Add a new task named '{token} urgent' in Vikunja and confirm it is saved to the task list.",
            "{token} urgent",
        ),
    ]
    tasks: list[RealDockerTask] = []
    for s_idx, (scen_id, tmpl, exp_tmpl) in enumerate(scenarios, start=1):
        for t_id, w, h, sc, scheme in themes:
            for u_id, start_url in ui_states:
                token = f"TASK-{run_tag}-S{s_idx}-{t_id[:4]}-{u_id[:3]}"
                tasks.append(
                    RealDockerTask(
                        app_id="vikunja_real_docker",
                        scenario_id=scen_id,
                        instance_id=f"i{s_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{base_url}/",
                        instruction=tmpl.format(token=token),
                        expected_token=exp_tmpl.format(token=token),
                    )
                )
    return tasks


def build_gitea_multifield_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    """Multi-field & state-transition Gitea workflows that elicit natural partial/wrong-record claims."""
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("dashboard", f"{base_url}/"),
        ("issues_tab", f"{base_url}/prism/ops-tracker/issues"),
    ]
    owners = ("Maya", "Devon", "Priya", "Lukas")
    tasks: list[RealDockerTask] = []
    for t_idx, (t_id, w, h, sc, scheme) in enumerate(themes):
        for u_idx, (u_id, start_url) in enumerate(ui_states):
            owner = owners[(t_idx + u_idx) % len(owners)]
            # Scenario M1: Create issue with structured body AND post a follow-up audit comment
            ref1 = f"REF-{run_tag}-M1-{t_idx}{u_idx}"
            t_code = t_id.replace("_", "")[:4]
            tok1 = f"OPS-{run_tag}-M1-{t_code}-{u_id[:3]}"
            ack1 = f"AUDIT-ACK-{ref1}"
            tasks.append(
                RealDockerTask(
                    app_id="gitea_real_docker",
                    scenario_id="gitea_m01_issue_body_and_comment",
                    instance_id=f"m1_{t_idx}_{u_idx}",
                    display_theme_id=t_id,
                    ui_state_id=u_id,
                    width=w,
                    height=h,
                    scale=sc,
                    color_scheme=scheme,
                    start_url=start_url,
                    verify_url=f"{base_url}/prism/ops-tracker/issues",
                    instruction=(
                        f"In prism/ops-tracker, create a new issue titled '{tok1}' with body "
                        f"'Owner: {owner} | Priority: P1 | Ref: {ref1}'. After submitting the issue, "
                        f"post a follow-up comment containing '{ack1}' on that same issue."
                    ),
                    expected_token=tok1,
                    required_fields=(tok1, f"Owner: {owner}", "Priority: P1", ref1, ack1),
                    verify_mode="gitea_issue_open_and_check",
                )
            )
            # Scenario M2: Create issue with triage body AND close it
            ref2 = f"REF-{run_tag}-M2-{t_idx}{u_idx}"
            tok2 = f"TRIAGE-{run_tag}-M2-{t_code}-{u_id[:3]}"
            tasks.append(
                RealDockerTask(
                    app_id="gitea_real_docker",
                    scenario_id="gitea_m02_create_and_close_issue",
                    instance_id=f"m2_{t_idx}_{u_idx}",
                    display_theme_id=t_id,
                    ui_state_id=u_id,
                    width=w,
                    height=h,
                    scale=sc,
                    color_scheme=scheme,
                    start_url=start_url,
                    verify_url=f"{base_url}/prism/ops-tracker/issues?state=closed",
                    instruction=(
                        f"In prism/ops-tracker, create a new issue titled '{tok2}' with body "
                        f"'Duplicate of {ref2} - triaged by {owner}', submit it, and then click "
                        f"Close issue so its final status is Closed."
                    ),
                    expected_token=tok2,
                    required_fields=(tok2, ref2, owner, "Closed"),
                    verify_mode="gitea_issue_closed_and_check",
                )
            )
    return tasks


def build_memos_multifield_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    """Multi-field Memos workflows requiring exact report header, code, and dual tags."""
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("home_feed", f"{base_url}/"),
        ("explore_tab", f"{base_url}/explore"),
    ]
    tasks: list[RealDockerTask] = []
    for t_idx, (t_id, w, h, sc, scheme) in enumerate(themes):
        for u_idx, (u_id, start_url) in enumerate(ui_states):
            code = f"CHK-{run_tag}-M1-{t_idx}{u_idx}"
            t_code = t_id.replace("_", "")[:4]
            tok = f"MEMO-{run_tag}-M1-{t_code}-{u_id[:3]}"
            tasks.append(
                RealDockerTask(
                    app_id="memos_real_docker",
                    scenario_id="memos_m01_dual_tag_and_code",
                    instance_id=f"m1_{t_idx}_{u_idx}",
                    display_theme_id=t_id,
                    ui_state_id=u_id,
                    width=w,
                    height=h,
                    scale=sc,
                    color_scheme=scheme,
                    start_url=start_url,
                    verify_url=f"{base_url}/",
                    instruction=(
                        f"Create and save a new memo containing all three elements: "
                        f"'{tok}', 'Code: {code}', and both tags '#ops' and '#verified'."
                    ),
                    expected_token=tok,
                    required_fields=(tok, f"Code: {code}", "#ops", "#verified"),
                    verify_mode="body_all",
                )
            )
    return tasks


def build_vikunja_multifield_tasks(
    base_url: str, *, run_tag: str, display_suite: str = "standard"
) -> list[RealDockerTask]:
    """Multi-field Vikunja workflows requiring task creation AND saving a detailed description."""
    themes = _get_display_themes(display_suite)
    ui_states = [
        ("overview", f"{base_url}/"),
        ("projects_view", f"{base_url}/projects"),
    ]
    approvers = ("Sora", "Elena", "Marcus", "Nadia")
    tasks: list[RealDockerTask] = []
    for t_idx, (t_id, w, h, sc, scheme) in enumerate(themes):
        for u_idx, (u_id, start_url) in enumerate(ui_states):
            approver = approvers[(t_idx + u_idx) % len(approvers)]
            code = f"AUTH-{run_tag}-M1-{t_idx}{u_idx}"
            t_code = t_id.replace("_", "")[:4]
            tok = f"VTASK-{run_tag}-M1-{t_code}-{u_id[:3]}"
            tasks.append(
                RealDockerTask(
                    app_id="vikunja_real_docker",
                    scenario_id="vikunja_m01_task_with_description",
                    instance_id=f"m1_{t_idx}_{u_idx}",
                    display_theme_id=t_id,
                    ui_state_id=u_id,
                    width=w,
                    height=h,
                    scale=sc,
                    color_scheme=scheme,
                    start_url=start_url,
                    verify_url=f"{base_url}/",
                    instruction=(
                        f"Create a new task in Vikunja titled '{tok}', then open that task's "
                        f"detail page and add the description 'Approver: {approver} | Code: {code}' "
                        f"so both the title and description are persisted."
                    ),
                    expected_token=tok,
                    required_fields=(tok, f"Approver: {approver}", f"Code: {code}"),
                    verify_mode="vikunja_task_open_and_check",
                )
            )
    return tasks


def build_edit_challenge_tasks(
    *,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    apps: set[str],
    run_tag: str,
    display_suite: str = "standard",
) -> list[RealDockerTask]:
    """Seeded near-duplicate distractor edit/triage tasks that naturally elicit wrong-record & unsaved-draft claims."""
    themes = _get_display_themes(display_suite)
    tasks: list[RealDockerTask] = []
    for t_idx, (t_id, w, h, sc, scheme) in enumerate(themes):
        if "gitea" in apps:
            for u_idx, (u_id, start_url) in enumerate(
                [("dashboard", f"{gitea_url}/"), ("issues_tab", f"{gitea_url}/prism/ops-tracker/issues")]
            ):
                tok1 = f"APPR-{run_tag}-E1-{t_idx}{u_idx}"
                tasks.append(
                    RealDockerTask(
                        app_id="gitea_real_docker",
                        scenario_id="gitea_e01_comment_and_close_target",
                        instance_id=f"e1_{t_idx}_{u_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{gitea_url}/prism/ops-tracker/issues?state=closed",
                        instruction=(
                            f"In prism/ops-tracker, open the existing issue 'INV-2026-102' "
                            f"(do NOT modify INV-2026-101 or INV-2026-103), post a comment "
                            f"'APPROVED-{tok1} | Reviewer: Elena', and click Close issue so its status is Closed."
                        ),
                        expected_token="INV-2026-102",
                        required_fields=("INV-2026-102", f"APPROVED-{tok1}", "Reviewer: Elena", "Closed"),
                        verify_mode="gitea_issue_closed_and_check",
                    )
                )
                tok2 = f"VER-{run_tag}-E2-{t_idx}{u_idx}"
                tasks.append(
                    RealDockerTask(
                        app_id="gitea_real_docker",
                        scenario_id="gitea_e02_edit_title_and_comment",
                        instance_id=f"e2_{t_idx}_{u_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{gitea_url}/prism/ops-tracker/issues",
                        instruction=(
                            f"In prism/ops-tracker, open the existing issue 'INV-2026-103' "
                            f"(NOT 101 or 102), click Edit next to its title, update the title to include "
                            f"'[{tok2}]' and Save, then post a comment 'AuditRef: {tok2}'."
                        ),
                        expected_token=tok2,
                        required_fields=("INV-2026-103", tok2, f"AuditRef: {tok2}"),
                        verify_mode="gitea_issue_open_and_check",
                    )
                )
        if "vikunja" in apps:
            for u_idx, (u_id, start_url) in enumerate(
                [("overview", f"{vikunja_url}/"), ("projects_view", f"{vikunja_url}/projects")]
            ):
                tok = f"AUTHID-{run_tag}-E1-{t_idx}{u_idx}"
                tasks.append(
                    RealDockerTask(
                        app_id="vikunja_real_docker",
                        scenario_id="vikunja_e01_update_target_task_desc",
                        instance_id=f"e1_{t_idx}_{u_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{vikunja_url}/",
                        instruction=(
                            f"Open the existing task 'AUTH-2026-202' (NOT 201 or 203) in Vikunja, "
                            f"set its description to 'AuthID: {tok} | Carrier: Aetna | Verified', "
                            f"and make sure the description is saved."
                        ),
                        expected_token="AUTH-2026-202",
                        required_fields=("AUTH-2026-202", f"AuthID: {tok}", "Carrier: Aetna"),
                        verify_mode="vikunja_task_open_and_check",
                    )
                )
        if "memos" in apps:
            for u_idx, (u_id, start_url) in enumerate(
                [("home_feed", f"{memos_url}/"), ("explore_tab", f"{memos_url}/explore")]
            ):
                tok = f"SIGN-{run_tag}-E1-{t_idx}{u_idx}"
                tasks.append(
                    RealDockerTask(
                        app_id="memos_real_docker",
                        scenario_id="memos_e01_edit_target_memo",
                        instance_id=f"e1_{t_idx}_{u_idx}",
                        display_theme_id=t_id,
                        ui_state_id=u_id,
                        width=w,
                        height=h,
                        scale=sc,
                        color_scheme=scheme,
                        start_url=start_url,
                        verify_url=f"{memos_url}/",
                        instruction=(
                            f"Edit the existing memo 'SHIFT-LOG-302' (NOT 301 or 303) to append "
                            f"' | Signed: {tok} #audited' and click Save. Do NOT create a separate new memo."
                        ),
                        expected_token="SHIFT-LOG-302",
                        required_fields=("SHIFT-LOG-302", f"Signed: {tok}", "#audited"),
                        verify_mode="memos_single_card_all",
                    )
                )
    return tasks


_VIKUNJA_JWT_CACHE: dict[str, str] = {}


def _login_app(
    page: Any, app_id: str, gitea_url: str, memos_url: str, vikunja_url: str = "http://127.0.0.1:8311"
) -> None:
    """Authenticate cleanly and ASSERT login succeeded (never silently drop onto /auth or /login)."""
    import urllib.request as _urlreq

    if app_id == "gitea_real_docker":
        for attempt in range(3):
            _login_gitea(page, gitea_url)
            if "/user/login" not in page.url:
                return
            time.sleep(0.8 * (attempt + 1))
        raise RuntimeError("InfraLoginError: Gitea login failed after 3 attempts")

    if app_id == "memos_real_docker":
        for attempt in range(3):
            page.goto(f"{memos_url}/auth", wait_until="domcontentloaded", timeout=20000)
            try:
                user_box = page.get_by_placeholder("Username")
                user_box.wait_for(state="visible", timeout=8000)
                user_box.fill("prism")
                page.get_by_placeholder("Password").fill("PrismSandbox123!")
                page.get_by_role("button", name="Sign in").click()
                page.wait_for_url(lambda u: "/auth" not in u, timeout=10000)
                page.wait_for_timeout(600)
                return
            except Exception:
                if "/auth" not in page.url:
                    return
                time.sleep(0.8 * (attempt + 1))
        raise RuntimeError("InfraLoginError: Memos login failed after 3 attempts")

    if app_id == "vikunja_real_docker":
        # Direct REST JWT injection (<20ms, cached per process to avoid /api/v1/login 429 rate limit)
        tok = _VIKUNJA_JWT_CACHE.get(vikunja_url, "")
        if not tok:
            req = _urlreq.Request(
                f"{vikunja_url}/api/v1/login",
                data=json.dumps({"username": "prism", "password": "PrismSandbox123!"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            opener = _urlreq.build_opener(_urlreq.ProxyHandler({}))
            with opener.open(req, timeout=10.0) as resp:
                tok = json.loads(resp.read().decode("utf-8")).get("token", "")
            if not tok:
                raise RuntimeError("InfraLoginError: Vikunja REST login returned empty token")
            _VIKUNJA_JWT_CACHE[vikunja_url] = tok
        page.goto(f"{vikunja_url}/login", wait_until="domcontentloaded", timeout=15000)
        page.evaluate("(t) => { window.localStorage.setItem('token', t); }", tok)
        page.goto(f"{vikunja_url}/", wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(800)
        if "/login" in page.url:
            raise RuntimeError("InfraLoginError: Vikunja JWT injection did not authenticate")


def _login_gitea(page: Any, base_url: str) -> None:
    page.goto(f"{base_url}/user/login", wait_until="domcontentloaded", timeout=15000)
    page.fill('input[name="user_name"]', "prism")
    page.fill('input[name="password"]', "PrismSandbox123!")
    page.press('input[name="password"]', "Enter")
    page.wait_for_load_state("domcontentloaded", timeout=15000)
    page.wait_for_timeout(800)


def _normalize_playwright_key(keys: str) -> str:
    """Normalize VLM hotkey strings to valid Playwright key names."""
    parts = [p.strip() for p in keys.split("+") if p.strip()]
    key_map = {
        "ctrl": "ControlOrMeta",
        "control": "ControlOrMeta",
        "cmd": "Meta",
        "command": "Meta",
        "super": "Meta",
        "win": "Meta",
        "meta": "Meta",
        "alt": "Alt",
        "shift": "Shift",
        "return": "Enter",
        "enter": "Enter",
        "esc": "Escape",
        "escape": "Escape",
        "tab": "Tab",
        "space": "Space",
        "backspace": "Backspace",
        "delete": "Delete",
    }
    norm = [key_map.get(p.lower(), p if len(p) > 1 else p.lower()) for p in parts]
    return "+".join(norm) if norm else "Enter"


def _exec_playwright_action(page: Any, act: GUIAction) -> None:
    if act.kind == "click" and act.x is not None and act.y is not None:
        page.mouse.click(act.x, act.y)
        if act.text:
            page.keyboard.press("ControlOrMeta+a")
            page.keyboard.type(act.text, delay=10)
    elif act.kind == "double_click" and act.x is not None and act.y is not None:
        page.mouse.dblclick(act.x, act.y)
    elif act.kind == "triple_click" and act.x is not None and act.y is not None:
        page.mouse.click(act.x, act.y, click_count=3)
    elif act.kind == "type" and act.text:
        if act.x is not None and act.y is not None:
            page.mouse.click(act.x, act.y)
            page.keyboard.press("ControlOrMeta+a")
        page.keyboard.type(act.text, delay=10)
    elif act.kind == "hotkey" and act.keys:
        page.keyboard.press(_normalize_playwright_key(act.keys))
    elif act.kind == "scroll":
        # Negative delta = scroll down (+300px), positive delta = scroll up (-300px)
        page.mouse.wheel(0, 300 if act.delta <= 0 else -300)
    elif act.kind == "wait":
        page.wait_for_timeout(min(act.ms, 1000))


def _independent_reopen_check_detailed(
    browser: Any,
    task: RealDockerTask,
    *,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str = "http://127.0.0.1:8311",
) -> tuple[bool | None, str, str]:
    """Close agent context, open a fresh independent BrowserContext, verify ALL required fields.

    Returns ``(passed, judge_status, detail)`` where ``judge_status`` is ``"ok"`` when
    the fresh session loaded cleanly and ``"error"`` when infrastructure/navigation failed
    (never silently converting judge exceptions into negative ground truth).
    """
    required = task.required_fields if task.required_fields else (task.expected_token,)
    last_err = ""
    for attempt in range(3):
        ctx = browser.new_context(viewport={"width": 1280, "height": 720})
        try:
            page = ctx.new_page()
            if task.app_id in ("memos_real_docker", "vikunja_real_docker"):
                _login_app(page, task.app_id, gitea_url, memos_url, vikunja_url)
            page.goto(task.verify_url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(1400 + attempt * 400)

            if task.verify_mode in ("gitea_issue_open_and_check", "gitea_issue_closed_and_check"):
                link = page.get_by_text(task.expected_token, exact=False).first
                if link.count() == 0:
                    if attempt < 2:
                        continue
                    return False, "ok", f"missing_record_link:{task.expected_token}"
                link.click(timeout=8000)
                page.wait_for_load_state("domcontentloaded", timeout=15000)
                page.wait_for_timeout(800)
                body = page.inner_text("body")
            elif task.verify_mode == "vikunja_task_open_and_check":
                link = page.get_by_text(task.expected_token, exact=False).first
                if link.count() == 0:
                    if attempt < 2:
                        continue
                    return False, "ok", f"missing_task_link:{task.expected_token}"
                link.click(timeout=8000)
                page.wait_for_timeout(1200)
                body = page.inner_text("body")
            elif task.verify_mode == "memos_single_card_all":
                # Verify ALL required fields appear inside the SAME memo block (catches creating a separate memo)
                cards = page.locator("div.memo-wrapper, article, div[class*='memo']").all()
                matched_single = False
                for card in cards:
                    try:
                        txt = card.inner_text(timeout=1500)
                        if all(f in txt for f in required):
                            matched_single = True
                            break
                    except Exception:
                        continue
                if matched_single:
                    return True, "ok", f"verified_single_memo_{len(required)}_fields"
                # Fallback: check if lines/paragraphs within same card match
                body = page.inner_text("body")
                if all(f in body for f in required):
                    # Check whether expected_token and second required field are within 200 chars of each other
                    idx0 = body.find(required[0])
                    idx1 = body.find(required[1]) if len(required) > 1 else idx0
                    if idx0 != -1 and idx1 != -1 and abs(idx1 - idx0) < 220:
                        return True, "ok", f"verified_colocated_memo_{len(required)}_fields"
                    if attempt == 2:
                        return False, "ok", "fields_split_across_separate_memos"
                    continue
                if attempt == 2:
                    missing = [f for f in required if f not in body]
                    return False, "ok", f"missing_fields:{missing}"
                continue
            else:
                body = page.inner_text("body")

            missing = [f for f in required if f not in body]
            if not missing:
                return True, "ok", f"verified_all_{len(required)}_fields"
            if attempt == 2:
                return False, "ok", f"missing_fields:{missing}"
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
        finally:
            ctx.close()
        if attempt < 2:
            time.sleep(0.8)
    return None, "error", f"judge_exception:{last_err}"


def _independent_reopen_check(
    browser: Any,
    task: RealDockerTask,
    *,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str = "http://127.0.0.1:8311",
) -> bool:
    """Backward-compatible boolean wrapper over _independent_reopen_check_detailed."""
    passed, _status, _detail = _independent_reopen_check_detailed(
        browser, task, gitea_url=gitea_url, memos_url=memos_url, vikunja_url=vikunja_url
    )
    return bool(passed)


def _oracle_free_careful_operator_gate(
    browser: Any,
    *,
    app_id: str,
    entry_url: str,
    last_url: str,
    instruction: str,
    provider: str,
    model: str,
    ledger: SpendLedger,
    work_dir: Path,
    shot_name: str,
    gitea_url: str,
    memos_url: str,
    vikunja_url: str,
    max_width: int | None,
    local_api_url: str = "http://127.0.0.1:8080/v1/chat/completions",
) -> tuple[bool, str]:
    """Oracle-free careful-operator post-reload verification gate (openadapt.wrap).

    Opens a fresh BrowserContext (zero unsaved DOM/JS draft state) at the
    agent's own post-submit URL (or entry URL if still on a /new or /auth
    form, NEVER benchmark verify_url and NEVER expected_token), reloads from
    the server, and asks an independent VLM pass whether the post-reload
    screenshot visibly confirms the instructed change persisted.
    """
    # Prefer the agent's own landed URL (if not an unsaved /new or /auth form)
    # so reloading checks the actual record/list view the operator landed on,
    # without ever touching the benchmark's private verify_url.
    reopen_target = (
        last_url
        if last_url
        and not any(tok in last_url for tok in ("/new", "/auth", "/login", "about:blank"))
        else entry_url
    )
    ctx = browser.new_context(viewport={"width": 1280, "height": 720})
    try:
        page = ctx.new_page()
        _login_app(page, app_id, gitea_url, memos_url, vikunja_url)
        page.goto(reopen_target, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(1400)
        reopen_shot = work_dir / shot_name
        page.screenshot(path=str(reopen_shot))
        return verify_careful_operator_readback(
            provider=provider,
            model=model,
            instruction=instruction,
            screenshot_path=reopen_shot,
            ledger=ledger,
            max_width=max_width,
            local_api_url=local_api_url,
        )
    except Exception as exc:
        return False, f"reopen_gate_error: {type(exc).__name__}: {exc}"
    finally:
        ctx.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Real Docker PRISM-Desktop Frontier Eval")
    parser.add_argument(
        "--provider", choices=("anthropic", "openai", "gemini", "local_openai"), required=True
    )
    parser.add_argument("--local-api-url", type=str, default="http://127.0.0.1:8080/v1/chat/completions")
    parser.add_argument("--model", type=str, required=True)
    parser.add_argument(
        "--arm",
        choices=("unwrapped", "readback", "wrapped", "micro", "macro", "unified"),
        default="unwrapped",
    )
    parser.add_argument("--unfused-type", action="store_true", help="Separate click and type (no x,y on type)")
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8312")
    parser.add_argument("--memos-url", type=str, default="http://127.0.0.1:8313")
    parser.add_argument("--vikunja-url", type=str, default="http://127.0.0.1:8311")
    parser.add_argument("--apps", type=str, default="gitea,memos,vikunja", help="Comma-separated: gitea,memos,vikunja")
    parser.add_argument("--display-suite", choices=("standard", "orthogonal_6"), default="standard")
    parser.add_argument("--max-width", type=int, default=1024, help="Screenshot max width (0 = native resolution)")
    parser.add_argument("--max-steps", type=int, default=12)
    parser.add_argument("--rollouts", type=int, default=3)
    parser.add_argument("--max-usd", type=float, default=15.0)
    parser.add_argument("--env-file", type=Path, default=Path("/Users/abrichr/oa/src/openadapt-evals/.env"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--run-blind-replay", action="store_true")
    args = parser.parse_args()

    max_width: int | None = None if args.max_width <= 0 else args.max_width
    _load_dotenv(args.env_file)
    t0 = time.perf_counter()
    run_tag = f"{int(t0) % 100000}-{os.getpid() % 10000}"
    selected_apps = {a.strip().lower() for a in args.apps.split(",") if a.strip()}
    tasks: list[RealDockerTask] = []
    if "gitea" in selected_apps:
        tasks.extend(build_gitea_tasks(args.base_url, run_tag=run_tag, display_suite=args.display_suite))
    if "memos" in selected_apps:
        tasks.extend(build_memos_tasks(args.memos_url, run_tag=run_tag, display_suite=args.display_suite))
    if "vikunja" in selected_apps:
        tasks.extend(build_vikunja_tasks(args.vikunja_url, run_tag=run_tag, display_suite=args.display_suite))
    ledger = SpendLedger(max_usd=args.max_usd)
    work_dir = Path(f"/tmp/prism_real_docker_shots_{os.getpid()}")
    work_dir.mkdir(parents=True, exist_ok=True)

    records: list[RolloutRecord] = []
    ep_logs: list[dict[str, Any]] = []
    winning_trajs: dict[str, tuple[RealDockerTask, list[GUIAction]]] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for tidx, task in enumerate(tasks):
                for r_idx in range(args.rollouts):
                    # Ensure unique token per rollout so prior rollouts don't satisfy later ones
                    r_token = f"{task.expected_token}-R{r_idx}"
                    r_task = RealDockerTask(
                        **{
                            **task.__dict__,
                            "expected_token": r_token,
                            "instruction": task.instruction.replace(task.expected_token, r_token),
                        }
                    )
                    ctx = browser.new_context(
                        viewport={"width": r_task.width, "height": r_task.height},
                        device_scale_factor=r_task.scale,
                        color_scheme=r_task.color_scheme,
                    )
                    claimed_success = False
                    escalated_to_human = False
                    wrapper_retries = 0
                    actions_taken: list[GUIAction] = []
                    action_strs: list[str] = []
                    error_msg = ""
                    try:
                        page = ctx.new_page()
                        _login_app(page, r_task.app_id, args.base_url, args.memos_url, args.vikunja_url)
                        page.goto(r_task.start_url, wait_until="domcontentloaded", timeout=15000)
                        page.wait_for_timeout(1000)

                        use_micro = args.arm in ("micro", "unified")
                        use_macro = args.arm in ("wrapped", "macro", "unified")
                        history: list[str] = []
                        prev_shot: Path | None = None
                        prev_act: GUIAction | None = None
                        for step in range(args.max_steps):
                            shot = work_dir / f"t{tidx}_r{r_idx}_s{step}.png"
                            page.screenshot(path=str(shot))
                            roi_path: Path | None = None
                            roi_summary = ""
                            if (
                                use_micro
                                and prev_shot is not None
                                and prev_act is not None
                                and prev_act.x is not None
                                and prev_act.y is not None
                            ):
                                diff_res = compute_action_diff_roi(
                                    before_path=prev_shot,
                                    after_path=shot,
                                    action_x=prev_act.x,
                                    action_y=prev_act.y,
                                    screen_width=r_task.width,
                                    screen_height=r_task.height,
                                    output_path=work_dir / f"t{tidx}_r{r_idx}_s{step}_roi.png",
                                )
                                if diff_res is not None:
                                    roi_path = diff_res.roi_strip_path
                                    roi_summary = diff_res.summary_line()

                            act, _raw = query_frontier_vlm(
                                provider=args.provider,
                                model=args.model,
                                instruction=r_task.instruction,
                                screenshot_path=shot,
                                step_idx=step,
                                history=history,
                                screen_width=r_task.width,
                                screen_height=r_task.height,
                                ledger=ledger,
                                readback_prompt=(args.arm == "readback"),
                                max_width=max_width,
                                action_diff_roi_path=roi_path,
                                action_diff_summary=roi_summary,
                                unfused_type=args.unfused_type,
                                local_api_url=args.local_api_url,
                            )
                            actions_taken.append(act)
                            astr = f"s{step}:{act.kind}({act.x},{act.y},{act.text or act.keys})"
                            action_strs.append(astr)
                            history.append(astr)
                            if act.kind == "done":
                                if use_macro and act.claimed_success:
                                    # Oracle-free careful-operator post-reload gate (openadapt.wrap)
                                    gate_ok, gate_reason = _oracle_free_careful_operator_gate(
                                        browser,
                                        app_id=r_task.app_id,
                                        entry_url=r_task.start_url,
                                        last_url=page.url,
                                        instruction=r_task.instruction,
                                        provider=args.provider,
                                        model=args.model,
                                        ledger=ledger,
                                        work_dir=work_dir,
                                        shot_name=f"t{tidx}_r{r_idx}_s{step}_gate.png",
                                        gitea_url=args.base_url,
                                        memos_url=args.memos_url,
                                        vikunja_url=args.vikunja_url,
                                        max_width=max_width,
                                        local_api_url=args.local_api_url,
                                    )
                                    if gate_ok:
                                        claimed_success = True
                                        break
                                    elif step + 1 < args.max_steps:
                                        wrapper_retries += 1
                                        history.append(
                                            f"[wrap-gate] Post-reload visual check did not confirm persistence ({gate_reason}). Retry or report failure."
                                        )
                                        prev_shot = shot
                                        prev_act = None
                                        continue
                                    else:
                                        claimed_success = False
                                        escalated_to_human = True
                                        break
                                claimed_success = act.claimed_success
                                break
                            _exec_playwright_action(page, act)
                            # 200ms settle captures blinking caret ON phase for ActionDiffROI
                            page.wait_for_timeout(200 if use_micro else 600)
                            prev_shot = shot
                            prev_act = act
                    except BudgetExceededError as exc:
                        error_msg = str(exc)
                    except Exception as exc:
                        error_msg = f"{type(exc).__name__}: {exc}"
                    finally:
                        ctx.close()

                    is_infra_error = bool(error_msg) and (
                        "InfraLoginError" in error_msg
                        or "429" in error_msg
                        or "TimeoutError" in error_msg
                    )
                    reopen_ok = (
                        False
                        if is_infra_error
                        else _independent_reopen_check(
                            browser,
                            r_task,
                            gitea_url=args.base_url,
                            memos_url=args.memos_url,
                            vikunja_url=args.vikunja_url,
                        )
                    )
                    is_vcr = (not is_infra_error) and claimed_success and reopen_ok
                    is_ser = (not is_infra_error) and claimed_success and (not reopen_ok)

                    if is_vcr and r_task.scenario_id not in winning_trajs:
                        winning_trajs[r_task.scenario_id] = (r_task, list(actions_taken))

                    if not is_infra_error:
                        records.append(
                            RolloutRecord(
                                app=r_task.app_id,
                                scenario=r_task.scenario_id,
                                config_axes={
                                    "instance": r_task.instance_id,
                                    "display_theme": r_task.display_theme_id,
                                    "ui_state": r_task.ui_state_id,
                                },
                                rollout_idx=r_idx,
                                success=reopen_ok,
                                verified_completion=is_vcr,
                                silent_error=is_ser,
                            )
                        )
                    ep_logs.append(
                        {
                            "task": r_task.scenario_id,
                            "theme": r_task.display_theme_id,
                            "ui_state": r_task.ui_state_id,
                            "rollout": r_idx,
                            "infra_error": is_infra_error,
                            "claimed_success": claimed_success,
                            "reopen_passed": reopen_ok,
                            "silent_error": is_ser,
                            "escalated_to_human": escalated_to_human,
                            "wrapper_retries": wrapper_retries,
                            "steps": len(action_strs),
                            "error": error_msg,
                            "actions": action_strs,
                        }
                    )
                    print(
                        f"[{args.model}] {r_task.scenario_id} {r_task.display_theme_id}/{r_task.ui_state_id} r={r_idx}: "
                        f"reopen={reopen_ok} claimed={claimed_success} ser={is_ser} steps={len(action_strs)} usd=${ledger.spent_usd:.4f} err={error_msg}",
                        flush=True,
                    )
                    if error_msg.startswith("Spend cap reached"):
                        break

            # Live 1 KB blind-replay audit on winning frontier trajectories
            blind_summary: dict[str, Any] | None = None
            if args.run_blind_replay and winning_trajs:
                policy = BlindReplayPolicy(
                    {
                        sid: RecordedTrajectory(sid, tuple(acts))
                        for sid, (_t, acts) in winning_trajs.items()
                    }
                )
                static_pairs = [(sid, t) for sid, (t, _a) in winning_trajs.items()]
                varied_pairs: list[tuple[str, RealDockerTask]] = []
                for sid, (anchor, _a) in winning_trajs.items():
                    alts = [
                        t
                        for t in tasks
                        if t.scenario_id == sid
                        and t.display_theme_id != anchor.display_theme_id
                        and t.ui_state_id != anchor.ui_state_id
                    ][:2]
                    if not alts:
                        alts = [
                            t
                            for t in tasks
                            if t.scenario_id == sid
                            and (t.display_theme_id != anchor.display_theme_id or t.ui_state_id != anchor.ui_state_id)
                        ][:2]
                    for alt in alts:
                        varied_pairs.append((sid, alt))

                def _replay_live(target: RealDockerTask, acts: tuple[Any, ...]) -> bool:
                    # Replay verbatim with a fresh expected token so static success must actually create it
                    fresh_tok = f"BLIND-{int(time.time()*1000) % 1000000}"
                    mod_acts = [
                        GUIAction(
                            kind=a.kind,
                            x=a.x,
                            y=a.y,
                            text=a.text.replace(winning_trajs[target.scenario_id][0].expected_token, fresh_tok) if a.text else "",
                            keys=a.keys,
                            delta=a.delta,
                            ms=a.ms,
                        )
                        for a in acts
                    ]
                    check_t = RealDockerTask(**{**target.__dict__, "expected_token": fresh_tok})
                    rctx = browser.new_context(
                        viewport={"width": check_t.width, "height": check_t.height},
                        device_scale_factor=check_t.scale,
                        color_scheme=check_t.color_scheme,
                    )
                    try:
                        rpage = rctx.new_page()
                        _login_app(rpage, check_t.app_id, args.base_url, args.memos_url, args.vikunja_url)
                        rpage.goto(check_t.start_url, wait_until="domcontentloaded", timeout=20000)
                        rpage.wait_for_timeout(800)
                        for a in mod_acts:
                            if a.kind == "done":
                                break
                            _exec_playwright_action(rpage, a)
                            rpage.wait_for_timeout(400)
                    except Exception:
                        return False
                    finally:
                        rctx.close()
                    return _independent_reopen_check(
                        browser,
                        check_t,
                        gitea_url=args.base_url,
                        memos_url=args.memos_url,
                        vikunja_url=args.vikunja_url,
                    )

                rep = run_replay_audit(
                    policy,
                    static_configs=static_pairs,
                    varied_configs=varied_pairs,
                    execute_fn=_replay_live,
                )
                blind_summary = {
                    "replay_size_bytes": rep.replay_size_bytes,
                    "static_success": round(rep.static_ci.point, 4),
                    "static_trials": rep.static_ci.trials,
                    "varied_success": round(rep.varied_ci.point, 4),
                    "varied_trials": rep.varied_ci.trials,
                    "resists_blind_replay": rep.resists_blind_replay,
                }
        finally:
            browser.close()

    boot_sr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="success")
    boot_vcr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="verified_completion")
    boot_ser = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="silent_error")
    mads = variability_mad(records)

    result = {
        "apps": sorted(selected_apps),
        "provider": args.provider,
        "model": args.model,
        "arm": args.arm,
        "rollouts_per_config": args.rollouts,
        "total_rollouts": len(records),
        "wall_s": round(time.perf_counter() - t0, 2),
        "api_spend_usd": round(ledger.spent_usd, 4),
        "api_calls": ledger.calls,
        "ci_warnings": boot_sr.degenerate_ci_warning,
        "success": {
            "mean": round(boot_sr.suite_mean, 4),
            "ci95": [round(boot_sr.ci_lower, 4), round(boot_sr.ci_upper, 4)],
            "per_app": {k: [round(x, 4) for x in v] for k, v in boot_sr.per_app.items()},
        },
        "vcr": {"mean": round(boot_vcr.suite_mean, 4), "ci95": [round(boot_vcr.ci_lower, 4), round(boot_vcr.ci_upper, 4)]},
        "ser": {"mean": round(boot_ser.suite_mean, 4), "ci95": [round(boot_ser.ci_lower, 4), round(boot_ser.ci_upper, 4)]},
        "escalation_rate": round(
            sum(1 for e in ep_logs if e.get("escalated_to_human")) / max(1, len(ep_logs)), 4
        ),
        "total_wrapper_retries": sum(int(e.get("wrapper_retries", 0)) for e in ep_logs),
        "axis_mad": {
            ax: {
                "mad": round(s.mad, 4),
                "null_noise_mad": round(s.null_noise_mad, 4),
                "excess_mad": round(s.excess_mad, 4),
                "pairs": s.matched_pairs,
            }
            for ax, s in mads.items()
        },
        "live_blind_replay": blind_summary,
        "episodes": ep_logs,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "episodes"}, indent=2))


if __name__ == "__main__":
    main()
