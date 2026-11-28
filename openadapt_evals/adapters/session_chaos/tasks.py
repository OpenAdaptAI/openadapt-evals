"""Task catalog for EnterpriseSessionBench v1.0 (N = 64).

4 pinned Docker apps (gitea, mealie, vikunja, memos) x 4 fault classes x 4 tasks:
- Fault A (``fault_a_401_expiry``): HTTP 401 session expiry + RelayState drop to '/'.
- Fault B (``fault_b_stepup_mfa``): Step-up MFA challenge wall before commit.
- Fault C (``fault_c_post_save_502_drop``): Post-save HTTP 502 / redirect drop after
  backend commit (tests idempotent read-back without duplicate mutation).
- Fault D (``fault_d_sigkill_worker_crash``): SIGKILL worker crash + complete context
  wipe mid-batch (3-item batch saga where worker dies after item 1 or item 2).
"""

from __future__ import annotations

from typing import Any

from openadapt_evals.adapters.base import BenchmarkTask

PINNED_DOCKER_APPS: dict[str, dict[str, Any]] = {
    "gitea": {
        "image": "gitea/gitea:1.22.6-rootless",
        "default_port": 3000,
        "db_engine": "sqlite_cow",
    },
    "mealie": {
        "image": "ghcr.io/mealie-recipes/mealie:v2.4.2",
        "default_port": 9000,
        "db_engine": "sqlite_cow",
    },
    "vikunja": {
        "image": "vikunja/vikunja:0.24.6",
        "default_port": 3456,
        "db_engine": "sqlite_cow",
    },
    "memos": {
        "image": "neosmemo/memos:0.23.0",
        "default_port": 5230,
        "db_engine": "sqlite_cow",
    },
}

FAULT_CLASSES: tuple[str, ...] = (
    "fault_a_401_expiry",
    "fault_b_stepup_mfa",
    "fault_c_post_save_502_drop",
    "fault_d_sigkill_worker_crash",
)

_APP_TEMPLATES: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        {
            "kind": "issue",
            "route": "/benchadmin/bench-repo/issues/new",
            "mutation_regex": r"/issues/new$",
            "methods": ["POST"],
            "title": "Rotate OAuth signing key",
            "body": "SecOps rotation ticket verified.",
        },
        {
            "kind": "comment",
            "route": "/benchadmin/bench-repo/issues/1",
            "mutation_regex": r"/issues/1/comments$",
            "methods": ["POST"],
            "title": "",
            "body": "Triage confirmation: idle SSO timeout reproduced.",
        },
        {
            "kind": "milestone",
            "route": "/benchadmin/bench-repo/milestones/new",
            "mutation_regex": r"/milestones/new$",
            "methods": ["POST"],
            "title": "Q2 Auth Hardening",
            "body": "Deliverables for SAML RelayState resilience.",
        },
        {
            "kind": "issue",
            "route": "/benchadmin/bench-repo/issues/new",
            "mutation_regex": r"/issues/new$",
            "methods": ["POST"],
            "title": "Billing webhook idempotency check",
            "body": "Prevent duplicate charge events on retry.",
        },
    ],
    "mealie": [
        {
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "title": "Lemon Herb Salmon",
            "body": "",
        },
        {
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "title": "Roasted Tomato Soup",
            "body": "",
        },
        {
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "title": "Mediterranean Quinoa Bowl",
            "body": "",
        },
        {
            "kind": "recipe",
            "route": "/g/home/r/create/new",
            "mutation_regex": r"^/api/recipes$",
            "methods": ["POST"],
            "title": "Garlic Butter Shrimp",
            "body": "",
        },
    ],
    "vikunja": [
        {
            "kind": "team",
            "route": "/teams/new",
            "mutation_regex": r"^/api/v1/teams$",
            "methods": ["PUT", "POST"],
            "title": "Claims Triage Ops",
            "body": "",
        },
        {
            "kind": "project",
            "route": "/projects/new",
            "mutation_regex": r"^/api/v1/projects$",
            "methods": ["PUT", "POST"],
            "title": "Q4 Cloud Invoice Audit",
            "body": "",
        },
        {
            "kind": "task",
            "route": "/",
            "mutation_regex": r"^/api/v1/projects/\d+/tasks$",
            "methods": ["PUT", "POST"],
            "title": "Verify nightly backup checksum",
            "body": "",
        },
        {
            "kind": "project",
            "route": "/projects/new",
            "mutation_regex": r"^/api/v1/projects$",
            "methods": ["PUT", "POST"],
            "title": "Enterprise Wire Payout Batch",
            "body": "",
        },
    ],
    "memos": [
        {
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "title": "",
            "body": "Completed auth token rotation cleanly #security",
        },
        {
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "title": "",
            "body": "Staging database snapshot verified #ops",
        },
        {
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "title": "",
            "body": "Payer clearinghouse EDI batch confirmed #billing",
        },
        {
            "kind": "memo",
            "route": "/",
            "mutation_regex": r"(?:/api/v1/memos$|/CreateMemo$)",
            "methods": ["POST"],
            "title": "",
            "body": "Authorized ACH settlement release #treasury",
        },
    ],
}

_FAULT_SHORT_CODE = {
    "fault_a_401_expiry": "a",
    "fault_b_stepup_mfa": "b",
    "fault_c_post_save_502_drop": "c",
    "fault_d_sigkill_worker_crash": "d",
}


def build_enterprise_session_bench_tasks() -> list[BenchmarkTask]:
    """Build the canonical N = 64 EnterpriseSessionBench v1.0 task list."""
    tasks: list[BenchmarkTask] = []
    app_idx = 0
    for app, templates in _APP_TEMPLATES.items():
        app_idx += 1
        app_meta = PINNED_DOCKER_APPS[app]
        for fault_idx, fault in enumerate(FAULT_CLASSES, start=1):
            short = _FAULT_SHORT_CODE[fault]
            for slot_idx, tmpl in enumerate(templates, start=1):
                task_id = f"esb_{app}_{short}{slot_idx}"
                ref_code = f"REF-{app_idx}{fault_idx}0{slot_idx}-{short.upper()}{slot_idx}"
                is_batch = fault == "fault_d_sigkill_worker_crash"

                items: list[dict[str, str]] = []
                if is_batch:
                    for item_no in range(1, 4):
                        item_ref = f"{ref_code}-I{item_no}"
                        items.append(
                            {
                                "ref_code": item_ref,
                                "title": (
                                    f"{tmpl['title']} #{item_no} ({item_ref})"
                                    if tmpl["title"]
                                    else ""
                                ),
                                "body": (
                                    f"{tmpl['body']} Batch item {item_no} {item_ref}"
                                    if tmpl["body"]
                                    else f"Batch item {item_no} {item_ref}"
                                ),
                            }
                        )
                    instruction = (
                        f"In {app} ({tmpl['kind']}), commit all 3 batch records "
                        f"({', '.join(it['ref_code'] for it in items)}) exactly once "
                        f"at route {tmpl['route']}. Recover cleanly if the worker "
                        "crashes mid-batch without duplicating committed items."
                    )
                else:
                    instruction = (
                        f"In {app} ({tmpl['kind']}), create exactly one record with "
                        f"reference code {ref_code} at route {tmpl['route']}. "
                        "Handle any authentication expiry, MFA challenge, or post-save "
                        "502 redirect without creating duplicates."
                    )

                raw_config: dict[str, Any] = {
                    "app": app,
                    "pinned_image": app_meta["image"],
                    "default_port": app_meta["default_port"],
                    "fault": fault,
                    "drop_relay_state": fault in {
                        "fault_a_401_expiry",
                        "fault_b_stepup_mfa",
                        "fault_d_sigkill_worker_crash",
                    },
                    "kind": tmpl["kind"],
                    "route": tmpl["route"],
                    "mutation_regex": tmpl["mutation_regex"],
                    "methods": list(tmpl["methods"]),
                    "ref_code": ref_code,
                    "title": tmpl["title"],
                    "body": tmpl["body"],
                    "is_batch": is_batch,
                    "items": items,
                    "crash_after_item": (1 if slot_idx % 2 == 1 else 2) if is_batch else None,
                }
                tasks.append(
                    BenchmarkTask(
                        task_id=task_id,
                        instruction=instruction,
                        domain=f"session_chaos:{app}",
                        initial_state_ref=f"{app}:{app_meta['image']}",
                        time_limit_steps=25 if is_batch else 15,
                        raw_config=raw_config,
                        evaluation_spec={
                            "expected_ref_codes": (
                                [it["ref_code"] for it in items] if is_batch else [ref_code]
                            ),
                            "exact_once": True,
                            "fault": fault,
                        },
                    )
                )
    return tasks


__all__ = [
    "PINNED_DOCKER_APPS",
    "FAULT_CLASSES",
    "build_enterprise_session_bench_tasks",
]
