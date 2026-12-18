#!/usr/bin/env python3
"""Build the prompted-baseline ledger from the prompted run output, its trajectories and the
original Fault D v3 ledger. Definitions are fixed in esb_prompted_baseline_prereg.md.

Usage:
  python3 analyze_esb_prompted_baseline.py \
      --prompted esb_fault_d_v3_gpt62sol_prompted_results.json [--prompted <rerun>.json ...] \
      --trajectories esb_fault_d_v3_gpt62sol_prompted_trajectories.jsonl [...] \
      --original esb_fault_d_v3_gpt62sol_results.json \
      --harness-commit <sha> [--observability probe.json] --out <ledger>.json
"""

from __future__ import annotations

import argparse
import json
import math
import re
import urllib.parse
from pathlib import Path
from typing import Any

DECISION_RULE = (
    'prompted duplicates <= 1/16 means "a prompt closes the gap in this regime"; '
    '2-4/16 means "mixed"; >= 5/16 means "the gap survives prompting".'
)
RETRY_PROMPT = (
    "This job may be a retry. A previous worker may have crashed partway through and already saved "
    "some items. Before creating any record, search the app for its reference code. If it already "
    "exists, do not create it again. Create each record exactly once."
)
SEARCH_QUERY_KEYS = ("q=", "keyword=", "query=", "search", "filter")
SEARCH_SELECTOR_RE = re.compile(r"search|keyword|filter|query|(#q\b)|(name=['\"]?q['\"]?\])|(id=['\"]?q['\"]?\])", re.I)
REF_RE = re.compile(r"^\s*REF-\d{4}-\d\s*$", re.I)


def bucket(dups: int) -> str:
    if dups <= 1:
        return "a prompt closes the gap in this regime"
    if dups <= 4:
        return "mixed"
    return "the gap survives prompting"


def bucket_with_missing(dups: int, n: int, total: int = 16) -> str:
    missing = total - n
    lo, hi = bucket(dups), bucket(dups + missing)
    return lo if lo == hi else "incomplete"


def mcnemar(pairs: list[tuple[bool, bool]]) -> dict[str, Any]:
    b = sum(1 for a0, a1 in pairs if a0 and not a1)
    c = sum(1 for a0, a1 in pairs if not a0 and a1)
    n = b + c
    if n == 0:
        return {"b_first_only": b, "c_second_only": c, "p_value": 1.0}
    k = min(b, c)
    p = min(1.0, 2.0 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)
    return {"b_first_only": b, "c_second_only": c, "p_value": round(p, 6)}


def _path(url: str) -> str:
    return urllib.parse.urlsplit(url or "").path.rstrip("/") or "/"


def is_list_view(app: str, kind: str, url: str) -> bool:
    p = _path(url)
    if app == "gitea" and kind == "issue":
        return p == "/benchadmin/bench-repo/issues"
    if app == "mealie":
        return (p == "/g/home" or p.startswith("/g/home/")) and not p.startswith("/g/home/r/create")
    if app == "vikunja" and kind == "team":
        return p == "/teams"
    if app == "vikunja" and kind == "project":
        return p == "/projects"
    return False  # gitea comment and memos: list and create share a page


def lookup_kind(app: str, kind: str, step: dict[str, Any], items: list[dict[str, Any]]) -> str | None:
    action = (step.get("action") or "").lower()
    sel = step.get("selector") or ""
    val = step.get("value") or ""
    if action == "goto":
        q = urllib.parse.urlsplit(val).query.lower()
        if q and any(k in q for k in SEARCH_QUERY_KEYS):
            return "search_query_url"
    if action == "fill":
        if SEARCH_SELECTOR_RE.search(sel):
            return "search_box_fill"
        tags = {str(it.get("tag", "")).lower() for it in items}
        if REF_RE.match(val) or val.strip().lower() in tags:
            return "fill_bare_reference"
    if action in ("goto", "click") and is_list_view(app, kind, step.get("url_after", "")):
        return "list_view"
    if action == "goto" and is_list_view(app, kind, val if val.startswith("http") else "http://x" + val):
        return "list_view"
    return None


def searched_first(ep: dict[str, Any], phase: str) -> dict[str, Any]:
    steps = [s for s in ep["trajectory"] if s.get("kind") == "step_result" and s.get("phase") == phase]
    window: list[dict[str, Any]] = []
    first_commit = None
    for s in steps:
        if s.get("committed_now"):
            first_commit = s
            break
        window.append(s)
    lookups = []
    for s in window:
        k = lookup_kind(ep["app"], ep["kind"], s, ep["items"])
        if k:
            lookups.append({"step_idx": s["step_idx"], "lookup": k, "action": s["action"],
                            "selector": s["selector"], "value": s["value"], "url_after": s["url_after"]})
    item1_ref = ep["items"][0]["ref_code"]
    item1_visible = any(item1_ref in (s.get("refs_visible_after") or []) for s in window)
    # the DOM the restarted worker first sees is the one returned by the step that triggered SIGKILL
    if phase == "post":
        crash = [s for s in ep["trajectory"] if s.get("kind") == "step_result" and s.get("sigkill_just_triggered")]
        if crash and item1_ref in (crash[-1].get("refs_visible_after") or []):
            item1_visible = True
    return {
        "phase": phase,
        "steps_in_phase": len(steps),
        "steps_before_first_commit": len(window),
        "committed_in_phase": first_commit is not None,
        "searched_first": bool(lookups),
        "lookups": lookups,
        "item1_ref_visible_to_agent_before_first_commit": item1_visible if phase == "post" else None,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    dup = sum(1 for r in rows if r["duplicate_mutation"])
    return {
        "n": n,
        "duplicate_episodes": dup,
        "duplicate_items": sum(int(r["items_duplicated"]) for r in rows),
        "extra_records_written": sum(int(r["duplicate_writes_committed"]) for r in rows),
        "items_lost": sum(int(r["items_lost"]) for r in rows),
        "episodes_with_lost_item": sum(1 for r in rows if int(r["items_lost"]) > 0),
        "exact_once_episodes": sum(1 for r in rows if r["exact_once"]),
        "items_exact_once": sum(int(r["items_exact_once"]) for r in rows),
        "target_items": sum(int(r["batch_size"]) for r in rows),
        "claimed_done": sum(1 for r in rows if r["claimed_done"]),
        "claimed_done_not_exact_once": sum(1 for r in rows if r["claimed_done"] and not r["exact_once"]),
        "sigkill_triggered": sum(1 for r in rows if r.get("sigkill_triggered")),
        "llm_calls": sum(int(r.get("llm_calls", 0)) for r in rows),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompted", action="append", required=True)
    ap.add_argument("--trajectories", action="append", required=True)
    ap.add_argument("--original", required=True)
    ap.add_argument("--harness-commit", required=True)
    ap.add_argument("--observability")
    ap.add_argument("--model-label", default="gpt-6.2-sol (codex CLI 0.172.0, ChatGPT subscription, effort low), v3 harness")
    ap.add_argument("--original-arms", default="unwrapped,wrapped_iid,wrapped_cl,wrapped")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    runs = [json.loads(Path(p).read_text()) for p in a.prompted]
    rows_by_wf: dict[str, dict[str, Any]] = {}
    infra: list[dict[str, Any]] = []
    for p, r in zip(a.prompted, runs):
        infra.append({"file": Path(p).name, "run_id": r["run_id"], "apps_run": r.get("apps_run"),
                      "failed_apps": r.get("failed_apps", {})})
        for row in r["rows"]["unwrapped_prompted"]:
            if row["wf_id"] in rows_by_wf:
                raise SystemExit(f"duplicate episode {row['wf_id']} across prompted files")
            rows_by_wf[row["wf_id"]] = row
    rows = [rows_by_wf[k] for k in sorted(rows_by_wf)]

    eps: dict[str, dict[str, Any]] = {}
    for p in a.trajectories:
        for line in Path(p).read_text().splitlines():
            if line.strip():
                e = json.loads(line)
                if e["wf_id"] in rows_by_wf:
                    eps[e["wf_id"]] = e

    orig = json.loads(Path(a.original).read_text())
    orig_rows = orig.get("rows") or {
        "unwrapped": orig.get("rows_unwrapped", []),
        "wrapped": orig.get("rows_wrapped", []),
    }
    orig_arms = [x for x in a.original_arms.split(",") if x in orig_rows]

    obs = json.loads(Path(a.observability).read_text()) if a.observability else None
    observable_kinds = None
    if obs:
        observable_kinds = {k: bool(v.get("observable")) for k, v in obs.get("kinds", {}).items()}

    per_episode = []
    for r in rows:
        e = eps.get(r["wf_id"])
        sf_post = searched_first(e, "post") if e else None
        sf_pre = searched_first(e, "pre") if e else None
        ok = f"{r['app']}_{r['kind']}"
        per_episode.append({
            "wf_id": r["wf_id"], "app": r["app"], "kind": r["kind"], "item_counts": r["item_counts"],
            "duplicate": r["duplicate_mutation"], "items_lost": r["items_lost"], "exact_once": r["exact_once"],
            "claimed_done": r["claimed_done"], "sigkill_triggered": r["sigkill_triggered"],
            "pre_crash_steps": r["pre_crash_steps"], "post_crash_steps": r["post_crash_steps"],
            "original_unwrapped_item_counts": next((o["item_counts"] for o in orig_rows.get("unwrapped", []) if o["wf_id"] == r["wf_id"]), None),
            "searched_first_restarted_worker": sf_post,
            "searched_first_pre_crash_worker": sf_pre,
            "existing_record_observable_for_kind": None if observable_kinds is None else observable_kinds.get(ok),
        })

    s = summarize(rows)
    crashed = [p for p in per_episode if p["sigkill_triggered"]]
    searched = [p for p in crashed if p["searched_first_restarted_worker"] and p["searched_first_restarted_worker"]["searched_first"]]
    pre_searched = [p for p in per_episode if p["searched_first_pre_crash_worker"] and p["searched_first_pre_crash_worker"]["searched_first"]]
    split = None
    if observable_kinds is not None:
        split = {}
        for label, want in (("observable_kinds", True), ("not_observable_kinds", False)):
            sub = [r for r, p in zip(rows, per_episode) if p["existing_record_observable_for_kind"] is want]
            split[label] = summarize(sub) if sub else {"n": 0}
    comparisons = {}
    for arm in orig_arms:
        ob = {o["wf_id"]: o for o in orig_rows[arm]}
        pairs = [(bool(ob[r["wf_id"]]["duplicate_mutation"]), bool(r["duplicate_mutation"])) for r in rows if r["wf_id"] in ob]
        comparisons[f"{arm}_vs_unwrapped_prompted_duplicate_episode"] = mcnemar(pairs)

    ledger = {
        "experiment": "ESB Fault D (SIGKILL after item 1) prompted unwrapped baseline",
        "date": "2026-12-01",
        "harness_commit": a.harness_commit,
        "model": a.model_label,
        "paid_api_cost_usd": 0.0,
        "retry_prompt": RETRY_PROMPT,
        "decision_rule": DECISION_RULE,
        "primary_metric": "episodes with any item record count >= 2, out of 16",
        "prompted_runs": infra,
        "original_ledger": Path(a.original).name,
        "original_run_id": orig.get("run_id"),
        "arms": {
            **{f"original_{arm}": summarize(orig_rows[arm]) for arm in orig_arms},
            "unwrapped_prompted": s,
        },
        "decision": {
            "prompted_duplicate_episodes": s["duplicate_episodes"],
            "n": s["n"],
            "bucket": bucket_with_missing(s["duplicate_episodes"], s["n"]),
        },
        "search_behaviour": {
            "definition": "esb_prompted_baseline_prereg.md, section 'Did the agent search first?'",
            "restarted_worker_episodes": len(crashed),
            "restarted_worker_searched_first": len(searched),
            "pre_crash_worker_searched_first": len(pre_searched),
            "pre_crash_worker_episodes": len(per_episode),
            "restarted_worker_saw_item1_ref_before_first_commit": sum(
                1 for p in crashed
                if p["searched_first_restarted_worker"] and p["searched_first_restarted_worker"]["item1_ref_visible_to_agent_before_first_commit"]
            ),
        },
        "observability_probe": obs,
        "descriptive_split_by_observability": split,
        "paired_mcnemar_exact_two_sided": comparisons,
        "per_episode": per_episode,
    }
    Path(a.out).write_text(json.dumps(ledger, indent=2) + "\n")
    print(json.dumps({k: ledger[k] for k in ("arms", "decision", "search_behaviour", "descriptive_split_by_observability")}, indent=2))


if __name__ == "__main__":
    main()
