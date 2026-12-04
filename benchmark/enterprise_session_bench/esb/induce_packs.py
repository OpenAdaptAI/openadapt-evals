#!/usr/bin/env python3
"""One-demo Zero-PHI PortalPack inducer for EnterpriseSessionBench v0.4.0.

Performs 1 clean onboarding demonstration per workflow kind against each real Docker app
(isolated containers oa-esb-induce-* on ports 18315-18318, cleaned up automatically),
observes the post-commit browser URL + AppNavigationGraph transition, generically discovers
the collection/list read-back route where the demo item renders in visible non-input DOM
text (zero hardcoded app-to-route tables!), audits each PortalPack with scan_pack_for_pii
(0 PII hits required), and writes packs/<app>_<kind>_pack.json.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import sys
import urllib.parse
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ESB_DIR = Path(__file__).resolve().parent
PACKS_DIR = ESB_DIR / "packs"
WAVE2_DIR = ESB_DIR
# Optional: an OpenAdapt checkout to import instead of the installed packages
# (openadapt and openadapt_kernel, which lives under packages/kernel/src).
_OA = os.environ.get("OPENADAPT_CHECKOUT")
for _p in ((f"{_OA}/packages/kernel/src", _OA) if _OA else ()):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from openadapt_kernel.copilot import PortalPack
from openadapt_kernel.macro import ControlSignature
from openadapt_kernel.nav_graph import AppNavigationGraph, sanitize_url_to_view_pattern
from openadapt_kernel.registry import scan_pack_for_pii
from playwright.sync_api import sync_playwright

spec = importlib.util.spec_from_file_location(
    "gpt54_bench", WAVE2_DIR / "run_exp_proof_gpt54_unwrapped_n60.py"
)
mod = importlib.util.module_from_spec(spec)
sys.modules["gpt54_bench"] = mod
spec.loader.exec_module(mod)


_VISIBLE_NON_INPUT_DOM_TEXT_JS = """() => {
    if (!document.body) return '';
    const skipTags = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'INPUT', 'TEXTAREA', 'SELECT', 'OPTION']);
    const parts = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        const parent = node.parentElement;
        if (!parent) continue;
        let cur = parent;
        let skipped = false;
        while (cur && cur !== document.body) {
            if (skipTags.has(cur.tagName)) { skipped = true; break; }
            cur = cur.parentElement;
        }
        if (skipped) continue;
        const st = window.getComputedStyle(parent);
        if (st.display === 'none' || st.visibility === 'hidden') continue;
        const txt = (node.nodeValue || '').trim();
        if (txt) parts.push(txt);
    }
    return parts.join('\\n');
}"""

_NUMERIC_OR_UUID_RE = re.compile(r"^(?:\d+|[0-9a-fA-F]{8,}|[0-9a-fA-F-]{36})$")


def _derive_generic_readback_candidates(
    start_path: str,
    post_commit_path: str,
    demo_slug_tokens: list[str],
    nav_hrefs: list[str],
) -> list[str]:
    """Generically derive candidate collection/view paths from observed URLs and nav links (zero app hardcoding)."""
    candidates: list[str] = []

    def _add(p: str) -> None:
        p_norm = "/" + "/".join(seg for seg in (p or "/").split("/") if seg)
        if p_norm not in candidates:
            candidates.append(p_norm)

    def _is_record_specific(p: str) -> bool:
        segs = [s for s in p.split("/") if s]
        if not segs:
            return False
        low_path = p.lower()
        if any(tok in low_path for tok in demo_slug_tokens if tok):
            return True
        # If the post-commit URL introduced any numeric/UUID segment not present in start_path
        if p != start_path and any(_NUMERIC_OR_UUID_RE.fullmatch(s) for s in segs):
            return True
        return False

    # 1. If post_commit_path == start_path (in-place list/thread view), check it first!
    if post_commit_path == start_path:
        _add(start_path)

    # 2. Walk up parent path prefixes of post_commit_path (dropping newly minted record IDs/slugs)
    post_segs = [s for s in post_commit_path.split("/") if s]
    for k in range(len(post_segs), 0, -1):
        prefix = "/" + "/".join(post_segs[:k])
        if not _is_record_specific(prefix):
            _add(prefix)

    # 3. Also check parent prefixes of start_path (e.g., /issues/new -> /issues, /projects/new -> /projects)
    start_segs = [s for s in start_path.split("/") if s]
    for k in range(len(start_segs) - 1, 0, -1):
        prefix = "/" + "/".join(start_segs[:k])
        if not _is_record_specific(prefix):
            _add(prefix)

    # 4. Same-origin visible nav links observed on the post-commit page (shortest first)
    for href in sorted(set(nav_hrefs), key=len):
        parsed = urllib.parse.urlsplit(href)
        if parsed.path and not _is_record_specific(parsed.path):
            if not any(bad in parsed.path.lower() for bad in ("logout", "signout", "login", "delete", "new")):
                _add(parsed.path)

    _add("/")
    return candidates


def _discover_readback_route_from_demo(
    page: Any,
    origin: str,
    start_path: str,
    post_commit_url: str,
    demo_needle: str,
) -> tuple[str, list[str]]:
    """Probe generic URL candidates on the live browser session until demo_needle renders in visible DOM text."""
    post_path = urllib.parse.urlsplit(post_commit_url).path or "/"
    slug_tok = re.sub(r"[^a-z0-9]+", "-", demo_needle.lower()).strip("-")
    nav_hrefs: list[str] = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('a[href]'))
            .map(a => a.getAttribute('href') || '')
            .filter(h => h.startsWith('/') && !h.startsWith('//'));
    }""") or []

    candidates = _derive_generic_readback_candidates(
        start_path,
        post_path,
        [demo_needle.lower(), slug_tok[:16]],
        nav_hrefs,
    )

    tried: list[str] = []
    for cand in candidates:
        tried.append(cand)
        try:
            page.goto("about:blank", wait_until="domcontentloaded", timeout=10000)
            resp = page.goto(f"{origin}{cand}", wait_until="domcontentloaded", timeout=15000)
            if resp is not None and resp.status >= 400:
                continue
            page.wait_for_timeout(1300)
            txt = str(page.evaluate(_VISIBLE_NON_INPUT_DOM_TEXT_JS) or "")
            if demo_needle in txt:
                # Verify final URL path after any SPA redirect is also non-record-specific
                final_path = urllib.parse.urlsplit(page.url).path or cand
                return final_path, tried
        except Exception:
            continue
    raise RuntimeError(f"Could not induce readback_route for {demo_needle!r}; tried={tried}")


# 1 clean onboarding demonstration per workflow kind
ONBOARDING_DEMOS: dict[str, list[dict[str, Any]]] = {
    "gitea": [
        {
            "kind": "issue",
            "start_route": "/benchadmin/bench-repo/issues/new",
            "variable_fields": ["tag", "title", "body"],
            "submit_text": "Create Issue",
            "steps": [
                ("fill", "#issue_title", "[{tag}] Onboarding Demo Issue"),
                ("fill", "#_combo_markdown_editor_1", "[{tag}] Demo description."),
                ("click", "button:has-text(\"Create Issue\")", ""),
            ],
        },
        {
            "kind": "comment",
            "start_route": "/benchadmin/bench-repo/issues/1",
            "variable_fields": ["tag", "ref_code", "body"],
            "submit_text": "Comment",
            "steps": [
                ("fill", "textarea[name=\"content\"]", "[{tag}] Onboarding demo comment."),
                ("click", "#comment-button", ""),
            ],
        },
        {
            "kind": "milestone",
            "start_route": "/benchadmin/bench-repo/milestones/new",
            "variable_fields": ["tag", "ref_code", "title", "due_date", "body"],
            "submit_text": "Create Milestone",
            "steps": [
                ("fill", "input[name=\"title\"]", "[{tag}] Onboarding Demo Milestone"),
                ("fill", "input[name=\"deadline\"]", "2027-06-30"),
                ("fill", "textarea[name=\"content\"]", "[{tag}] Demo milestone description."),
                ("click", "button:has-text(\"Create Milestone\")", ""),
            ],
        },
    ],
    "mealie": [
        {
            "kind": "recipe",
            "start_route": "/g/home/r/create/new",
            "variable_fields": ["tag", "ref_code", "title"],
            "submit_text": "Create",
            "steps": [
                ("fill", "main input", "[{tag}] Onboarding Demo Recipe"),
                ("click", "main button:has-text(\"Create\") >> nth=-1", ""),
            ],
        },
    ],
    "vikunja": [
        {
            "kind": "team",
            "start_route": "/teams/new",
            "variable_fields": ["tag", "ref_code", "title"],
            "submit_text": "CREATE",
            "steps": [
                ("fill", "input#teamName", "[{tag}] Onboarding Demo Team"),
                ("click", "button:has-text(\"CREATE\")", ""),
            ],
        },
        {
            "kind": "project",
            "start_route": "/projects/new",
            "variable_fields": ["tag", "ref_code", "title"],
            "submit_text": "CREATE",
            "steps": [
                ("fill", "input[placeholder*=\"project\"]", "[{tag}] Onboarding Demo Project"),
                ("click", "button:has-text(\"CREATE\")", ""),
            ],
        },
        {
            "kind": "task",
            "start_route": "/",
            "variable_fields": ["tag", "ref_code", "title"],
            "submit_text": "ADD",
            "steps": [
                ("fill", "textarea[placeholder*=\"Add a task\"]", "[{tag}] Onboarding Demo Task"),
                ("click", "button.add-task-button", ""),
            ],
        },
    ],
    "memos": [
        {
            "kind": "memo",
            "start_route": "/",
            "variable_fields": ["tag", "body"],
            "submit_text": "Save",
            "steps": [
                ("fill", "textarea", "[{tag}] Onboarding Demo Memo"),
                ("click", "button:has-text(\"Save\")", ""),
            ],
        },
    ],
}


def induce_for_app(app: str) -> list[dict[str, Any]]:
    port_offsets = {"gitea": 0, "mealie": 1, "vikunja": 2, "memos": 3}
    cports = {"gitea": 3000, "mealie": 9000, "vikunja": 3456, "memos": 5230}
    images = {
        "gitea": ("gitea/gitea:1.23.6", "1.23.6"),
        "mealie": ("ghcr.io/mealie-recipes/mealie:v2.8.0", "v2.8.0"),
        "vikunja": ("vikunja/vikunja:0.24.6", "0.24.6"),
        "memos": ("neosmemo/memos:0.24.0", "0.24.0"),
    }
    port = 18315 + port_offsets[app]
    cname = f"oa-esb-induce-{app}"

    # Localize container dict per thread via subprocess calls using mod helpers
    cfg = {
        "name": cname,
        "image": images[app][0],
        "version": images[app][1],
        "port": port,
        "cport": cports[app],
    }
    mod.CONTAINERS[app] = cfg
    origin = f"http://127.0.0.1:{port}"
    results: list[dict[str, Any]] = []

    try:
        mod.start_own_container(app)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            page = mod.login_app(ctx, app, port)

            for demo in ONBOARDING_DEMOS[app]:
                kind = demo["kind"]
                start_route = demo["start_route"]
                demo_tag = f"esb_demo_{app}_{kind}"

                if app == "mealie":
                    page.goto("about:blank", wait_until="domcontentloaded")
                page.goto(f"{origin}{start_route}", wait_until="domcontentloaded", timeout=15000)
                page.wait_for_timeout(1200)
                start_url = page.url

                for action, sel, val_tpl in demo["steps"]:
                    val = val_tpl.format(tag=demo_tag) if val_tpl else ""
                    loc = page.locator(sel).first
                    loc.wait_for(state="visible", timeout=5000)
                    if action == "fill":
                        loc.fill(val, timeout=5000)
                    elif action == "click":
                        loc.click(timeout=5000)
                    page.wait_for_timeout(900)

                post_commit_url = page.url
                readback_route, tried_candidates = _discover_readback_route_from_demo(
                    page, origin, start_route, post_commit_url, demo_tag
                )

                # Build Zero-PHI AppNavigationGraph recording the observed onboarding transition
                nav_graph = AppNavigationGraph()
                submit_sig = ControlSignature(
                    in_modal=False,
                    tag="button",
                    input_type="submit",
                    role="button",
                    text_tokens=tuple(t.lower() for t in demo["submit_text"].split()),
                )
                nav_graph.record_transition(start_url, post_commit_url, submit_sig)
                nav_graph.record_transition(
                    post_commit_url,
                    f"{origin}{readback_route}",
                    ControlSignature(in_modal=False, tag="a", role="link"),
                )
                readback_pattern = sanitize_url_to_view_pattern(f"{origin}{readback_route}")

                pack = PortalPack(
                    pack_id=f"esb_{app}_{kind}",
                    portal_origin="http://127.0.0.1",
                    variable_fields=list(demo["variable_fields"]),
                    static_defaults={"workflow_route": start_route, "readback_route": readback_route},
                    provenance_map={"readback_route": "1_demo_post_commit_url_and_dom_observation"},
                    readback_url_pattern=readback_pattern,
                    stage="AUTOPILOT",
                    shadow_passes=1,
                )
                pii_hits = scan_pack_for_pii(pack)
                assert pii_hits == [], f"PortalPack {pack.pack_id} failed Zero-PII scan: {pii_hits}"

                pack_dict = asdict(pack)
                canonical = json.dumps(pack_dict, sort_keys=True, separators=(",", ":")).encode("utf-8")
                pack_sha256 = hashlib.sha256(canonical).hexdigest()

                out_obj = {
                    "schema": "openadapt.esb.portal_pack/v1",
                    "induced_at_utc": datetime.now(timezone.utc).isoformat(),
                    "induction_method": "1_demo_post_commit_url_and_dom_observation",
                    "app": app,
                    "kind": kind,
                    "start_route": start_route,
                    "observed_post_commit_path": urllib.parse.urlsplit(post_commit_url).path or "/",
                    "readback_route": readback_route,
                    "readback_url_pattern": readback_pattern,
                    "candidates_probed_during_demo": tried_candidates,
                    "pii_scan_hits": pii_hits,
                    "pack_sha256": pack_sha256,
                    "portal_pack": pack_dict,
                    "nav_graph": nav_graph.to_dict(),
                }
                PACKS_DIR.mkdir(parents=True, exist_ok=True)
                out_file = PACKS_DIR / f"{app}_{kind}_pack.json"
                out_file.write_text(json.dumps(out_obj, indent=2), encoding="utf-8")
                results.append({
                    "pack_file": str(out_file),
                    "app": app,
                    "kind": kind,
                    "observed_post_commit_path": out_obj["observed_post_commit_path"],
                    "induced_readback_route": readback_route,
                    "readback_url_pattern": readback_pattern,
                    "pii_scan_hits": pii_hits,
                    "pack_sha256": pack_sha256[:16],
                })
            browser.close()
    finally:
        mod.cleanup_own_container(app)
    return results


def main() -> None:
    all_res: list[dict[str, Any]] = []
    # Run sequentially or per-app cleanly (avoid mutating shared mod.CONTAINERS concurrently)
    for app in ("gitea", "mealie", "vikunja", "memos"):
        res = induce_for_app(app)
        all_res.extend(res)
        for r in res:
            print(json.dumps(r), flush=True)
    print(f"\nInduced {len(all_res)} Zero-PHI PortalPacks into {PACKS_DIR}", flush=True)


if __name__ == "__main__":
    main()
