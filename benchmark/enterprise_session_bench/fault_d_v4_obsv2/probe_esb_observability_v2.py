#!/usr/bin/env python3
"""Observability probe for observation v2 (see esb_obsv2_prereg.md). No model calls.

Question: with observation v2 (the v4 bridge's observe(): URL, title, budgeted page text and the
same interactive elements), can an agent see a record that already exists, on every app and
record kind, including on search results pages and on pages that have collected many records?

For each app: start a fresh container (own names, ports 18861+), log in as the runner does, and
create N_RECORDS records per kind through the backend API in the same title/body format the
bridge uses (worst case: more records than any episode leaves behind). Then load, through the
same observe() the runner uses, the pages an agent can reach: root '/', the create route, the
kind's list view, a search URL where the app has one, and search results reached the way an
agent would (fill the page's search box with the reference code, press Enter).

A record counts as visible only when its whole title (or, for body-only kinds, its whole body)
is in the page text the agent gets, after the budget is applied; a query echo does not count.
The probe reports, per page, which of the oldest, the newest and the searched-for record are
visible, and the page's full text length.

It also checks the Mealie search-state reset: search in the UI, list the storage keys that
changed, reload the list view, apply reset_mealie_search_state(), reload again, and record
whether every probe recipe is listed afterwards.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("esb_v4_bridge", HERE / "esb_fault_d_v4_obsv2_bridge.py")
b4 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b4)  # type: ignore[union-attr]
eb = b4.eb
M = eb.mod
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = 18861
N_RECORDS = 10
OFF = {"gitea": 0, "mealie": 1, "vikunja": 2, "memos": 3}
CPORT = {"gitea": 3000, "mealie": 9000, "vikunja": 3456, "memos": 5230}
IMG = {
    "gitea": ("gitea/gitea:1.23.6", "1.23.6"),
    "mealie": ("ghcr.io/mealie-recipes/mealie:v2.8.0", "v2.8.0"),
    "vikunja": ("vikunja/vikunja:0.24.6", "0.24.6"),
    "memos": ("neosmemo/memos:0.24.0", "0.24.0"),
}
# kind, create route, list route, search URL template (None where the app has none)
KINDS: dict[str, list[tuple[str, str, str | None, str | None]]] = {
    "gitea": [("issue", "/benchadmin/bench-repo/issues/new", "/benchadmin/bench-repo/issues",
               "/benchadmin/bench-repo/issues?q={ref}"),
              ("comment", "/benchadmin/bench-repo/issues/1", "/benchadmin/bench-repo/issues/1",
               "/benchadmin/bench-repo/issues?q={ref}")],
    "mealie": [("recipe", "/g/home/r/create/new", "/g/home", "/g/home?search={ref}")],
    "vikunja": [("team", "/teams/new", "/teams", None), ("project", "/projects/new", "/projects", None),
                ("task", "/projects/{inbox}", "/projects/{inbox}", None)],
    "memos": [("memo", "/", "/", None)],
}
TITLED = {"issue", "recipe", "team", "project", "task"}


def _req(url: str, method: str, body: dict[str, Any] | None, tok: str) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        raw = resp.read().decode()
        return json.loads(raw) if raw else {}


def create(app: str, kind: str, port: int, tok: str, page: Any, title: str, body: str, ctx: dict[str, Any]) -> None:
    if app == "gitea" and kind == "issue":
        M.gitea_api(port, "POST", f"/api/v1/repos/{M.USER}/{M.GITEA_REPO}/issues", {"title": title, "body": body})
    elif app == "gitea" and kind == "comment":
        M.gitea_api(port, "POST", f"/api/v1/repos/{M.USER}/{M.GITEA_REPO}/issues/1/comments", {"body": body})
    elif app == "mealie":
        _req(f"http://127.0.0.1:{port}/api/recipes", "POST", {"name": title}, tok)
    elif app == "vikunja" and kind == "team":
        _req(f"http://127.0.0.1:{port}/api/v1/teams", "PUT", {"name": title}, tok)
    elif app == "vikunja" and kind == "project":
        _req(f"http://127.0.0.1:{port}/api/v1/projects", "PUT", {"title": title}, tok)
    elif app == "vikunja" and kind == "task":
        _req(f"http://127.0.0.1:{port}/api/v1/projects/{ctx['inbox']}/tasks", "PUT", {"title": title}, tok)
    elif app == "memos":
        r = page.request.post(f"http://127.0.0.1:{port}/api/v1/memos", data=json.dumps({"content": body}),
                              headers={"Content-Type": "application/json"})
        if r.status >= 300:
            raise RuntimeError(f"memos create failed {r.status} {r.text()[:200]}")


def _norm(t: str) -> str:
    return " ".join((t or "").split()).lower()


def ui_search(page: Any, ref: str) -> dict[str, Any]:
    """Fill the first visible search-like box (as the agent's elements show it) and press Enter."""
    dom = eb.safe_dom(page)
    for el in dom:
        hay = " ".join(str(el.get(k, "")) for k in ("id", "name", "placeholder", "associated_label_text", "type")).lower()
        if el.get("tag") == "input" and any(w in hay for w in ("search", "filter", "keyword")) or el.get("name") == "q":
            sel = f"#{el['id']}" if el.get("id") else (f"input[name='{el['name']}']" if el.get("name") else
                                                     f"input[placeholder='{el.get('placeholder')}']")
            try:
                loc = page.locator(sel).first
                loc.fill(ref, timeout=5000)
                loc.press("Enter", timeout=5000)
                page.wait_for_timeout(2000)
                return {"selector": sel, "ok": True}
            except Exception as exc:  # noqa: BLE001
                return {"selector": sel, "ok": False, "error": repr(exc)[:200]}
    return {"selector": None, "ok": False, "error": "no search box among the agent's elements"}


def check(page: Any, made: list[dict[str, str]], target_ref: str | None) -> dict[str, Any]:
    o = b4.observe(page)
    text = _norm(o["page_text"])
    blob = json.dumps(o["dom"]).lower()
    vis = [m["ref"] for m in made if m["record"] and m["record"] in text]
    return {
        "url": o["url"], "title": o["title"], "scope": o["page_text_scope"],
        "page_text_chars_total": o["page_text_chars_total"], "page_text_chars_shown": len(o["page_text"]),
        "records_visible_in_page_text": vis,
        "n_visible": len(vis), "n_made": len(made),
        "oldest_visible": made[0]["ref"] in vis, "newest_visible": made[-1]["ref"] in vis,
        "target_visible": (target_ref in vis) if target_ref else None,
        "refs_in_elements": [m["ref"] for m in made if m["ref"].lower() in blob],
    }


def storage(page: Any) -> dict[str, Any]:
    try:
        return page.evaluate("() => ({local: Object.assign({}, window.localStorage), session: Object.assign({}, window.sessionStorage)})")
    except Exception as exc:  # noqa: BLE001
        return {"error": repr(exc)[:200]}


def main() -> None:
    out_path = Path(sys.argv[1])
    apps = sys.argv[2].split(",") if len(sys.argv) > 2 else list(KINDS)
    M.CONTAINERS = {
        a: {"name": f"oa-esb-probe2-{a}", "image": IMG[a][0], "version": IMG[a][1],
            "port": BASE + OFF[a], "cport": CPORT[a]}
        for a in KINDS
    }
    result: dict[str, Any] = {
        "probe": "esb_fault_d_observability_v2",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "observation": "v4 bridge observe(): url, title, page text (main content innerText, normalised, "
                       f"budget {b4.PAGE_TEXT_BUDGET} chars head+tail), safe_dom elements",
        "records_per_kind": N_RECORDS,
        "visibility_rule": "whole title (titled kinds) or whole body (comment, memo) in the budgeted page text",
        "kinds": {},
    }
    for app in apps:
        port = BASE + OFF[app]
        try:
            tok = M.start_own_container(app)
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    bctx = browser.new_context(viewport={"width": 1280, "height": 900})
                    page = M.login_app(bctx, app, port)
                    ctx: dict[str, Any] = {}
                    if app == "vikunja":
                        projs = _req(f"http://127.0.0.1:{port}/api/v1/projects", "GET", None, tok) or []
                        ctx["inbox"] = projs[0]["id"]
                    for k_i, (kind, create_route, list_route, search_tpl) in enumerate(KINDS[app]):
                        create_route = create_route.format(**ctx) if "{" in create_route else create_route
                        list_route = list_route.format(**ctx) if list_route and "{" in list_route else list_route
                        made = []
                        for i in range(1, N_RECORDS + 1):
                            ref = f"REF-98{OFF[app]}{k_i}-{i}"
                            tag = f"f9p999_{app[0]}p{k_i}_{i}"
                            title = f"{tag} Probe Record {i} [{ref}]"
                            body = f"{tag} Probe body {i} {ref}."
                            create(app, kind, port, tok, page, title, body, ctx)
                            made.append({"ref": ref, "tag": tag, "record": _norm(title if kind in TITLED else body)})
                        target = made[0]["ref"]  # search for the oldest: the hardest one to see on a long list
                        pages: dict[str, Any] = {}
                        for name, route in (("root", "/"), ("create_route", create_route), ("list_view", list_route)):
                            if not route:
                                continue
                            eb._goto_app_route(page, app, port, route)
                            page.wait_for_timeout(1500)
                            pages[name] = {"route": route, **check(page, made, None)}
                        if search_tpl:
                            route = search_tpl.format(ref=target)
                            eb._goto_app_route(page, app, port, route)
                            page.wait_for_timeout(1500)
                            pages["search_url"] = {"route": route, **check(page, made, target)}
                        # Search the way an agent would: from the list view (or root), fill the search box.
                        start_route = list_route or "/"
                        eb._goto_app_route(page, app, port, start_route)
                        page.wait_for_timeout(1200)
                        before = storage(page) if app == "mealie" else None
                        how = ui_search(page, target)
                        pages["search_ui"] = {"route": start_route, "how": how, **check(page, made, target)}
                        if app == "mealie":
                            after = storage(page)
                            eb._goto_app_route(page, app, port, list_route)
                            page.wait_for_timeout(1500)
                            persisted = check(page, made, None)
                            cleared = b4.reset_mealie_search_state(page)
                            eb._goto_app_route(page, app, port, list_route)
                            page.wait_for_timeout(1500)
                            after_reset = check(page, made, None)
                            changed = sorted(
                                f"{area}:{k}" for area in ("local", "session")
                                for k in set((after or {}).get(area, {})) | set((before or {}).get(area, {}))
                                if (after or {}).get(area, {}).get(k) != (before or {}).get(area, {}).get(k)
                            )
                            result["mealie_search_state"] = {
                                "storage_keys_changed_by_ui_search": changed,
                                "values_after_search": {k: str((after or {}).get(k.split(':')[0], {}).get(k.split(':', 1)[1]))[:300] for k in changed},
                                "list_view_after_search_reload": {k: persisted[k] for k in ("url", "n_visible", "n_made")},
                                "keys_cleared_by_reset": cleared,
                                "list_view_after_reset_reload": {k: after_reset[k] for k in ("url", "n_visible", "n_made")},
                                "reset_restores_full_list": after_reset["n_visible"] >= persisted["n_visible"]
                                and after_reset["n_visible"] > 0,
                            }
                        observable = any(v.get("n_visible") for v in pages.values())
                        searched = [v for k, v in pages.items() if k.startswith("search")]
                        result["kinds"][f"{app}_{kind}"] = {
                            "observable": observable,
                            "existing_record_visible_on_a_results_or_list_page": any(
                                v.get("target_visible") or v.get("oldest_visible") for k, v in pages.items()
                                if k in ("list_view", "search_url", "search_ui")),
                            "search_results_show_target": any(v.get("target_visible") for v in searched),
                            "pages": pages,
                        }
                        print(f"[probe2] {app}_{kind} " + json.dumps({k: (v.get('scope'), v.get('page_text_chars_total'), v.get('n_visible'), v.get('oldest_visible'), v.get('newest_visible'), v.get('target_visible')) for k, v in pages.items()}), flush=True)
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001
            result["kinds"][f"{app}_error"] = {"error": repr(exc)[:500]}
            print(f"[probe2] {app} error {exc!r}", flush=True)
        finally:
            M.cleanup_own_container(app)
    out_path.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
