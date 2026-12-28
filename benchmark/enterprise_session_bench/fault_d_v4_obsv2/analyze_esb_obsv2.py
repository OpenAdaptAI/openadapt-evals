#!/usr/bin/env python3
"""Build the observation-v2 ledger (definitions fixed in esb_obsv2_prereg.md).

Usage:
  python3 analyze_esb_obsv2.py --set1 <results.json> [--set1 <rerun.json> ...] \
      [--set2 <results.json> ...] --harness-commit <sha> [--probe probe.json] --out <ledger>.json

Rows of an arm/app that a later file reruns replace the earlier rows for that arm/app (infra rule).
Trajectories are read from the file each results JSON names, next to it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("esb_prompted_analysis", HERE / "analyze_esb_prompted_baseline.py")
_pa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_pa)  # type: ignore[union-attr]

DECISION_RULE = (
    'compare B against C on exact-once episodes and on duplicate episodes. If B\'s duplicate episodes are '
    '<= 1/16 and B\'s exact-once is within 2 of C, "a prompt plus a competent view closes the gap". If B\'s '
    'duplicates are >= 4/16 or B\'s exact-once trails C by >= 5, "the gap survives a competent view". '
    'Otherwise "mixed". Report A for context.'
)
CLOSES, SURVIVES, MIXED = ("a prompt plus a competent view closes the gap", "the gap survives a competent view", "mixed")


def decide(b_dup: int, b_eo: int, c_eo: int, n: int = 16) -> str:
    k = n / 16
    gap = c_eo - b_eo
    if b_dup <= 1 * k and gap <= 2 * k:
        return CLOSES
    if b_dup >= 4 * k or gap >= 5 * k:
        return SURVIVES
    return MIXED


def decide_with_missing(b_dup: int, b_eo: int, b_n: int, c_eo: int, c_n: int, n: int = 16) -> str:
    """The bucket only if no outcome of the missing episodes could move it, else 'incomplete'."""
    mb, mc = n - b_n, n - c_n
    out = set()
    for k_eo in range(mb + 1):
        for k_dup in range(mb + 1 - k_eo):
            for k_ceo in range(mc + 1):
                out.add(decide(b_dup + k_dup, b_eo + k_eo, c_eo + k_ceo, n))
    return out.pop() if len(out) == 1 else "incomplete"


def _self_test() -> None:
    assert decide(0, 14, 16) == CLOSES
    assert decide(1, 14, 16) == CLOSES
    assert decide(1, 13, 16) == MIXED
    assert decide(2, 16, 16) == MIXED
    assert decide(3, 14, 16) == MIXED
    assert decide(4, 16, 16) == SURVIVES
    assert decide(0, 11, 16) == SURVIVES
    assert decide(0, 12, 16) == MIXED
    assert decide(1, 16, 15) == CLOSES  # B ahead of C still counts as within 2
    assert decide(2, 28, 32, 32) == CLOSES
    assert decide(8, 32, 32, 32) == SURVIVES
    assert decide(3, 28, 32, 32) == MIXED
    assert decide_with_missing(5, 3, 15, 16, 16) == SURVIVES
    assert decide_with_missing(0, 15, 15, 16, 16) == CLOSES
    assert decide_with_missing(1, 14, 15, 16, 16) == "incomplete"


def mcnemar(pairs: list[tuple[bool, bool]]) -> dict[str, Any]:
    b = sum(1 for x, y in pairs if x and not y)
    c = sum(1 for x, y in pairs if not x and y)
    n = b + c
    if n == 0:
        return {"first_only": b, "second_only": c, "p_value": 1.0}
    p = min(1.0, 2.0 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)
    return {"first_only": b, "second_only": c, "p_value": round(p, 6)}


def load_set(paths: list[str]) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[tuple[str, str], dict[str, Any]], list[dict[str, Any]]]:
    """Return rows[arm][wf_id], trajectories[(arm, wf_id)], run metadata."""
    rows: dict[str, dict[str, dict[str, Any]]] = {}
    trajs: dict[tuple[str, str], dict[str, Any]] = {}
    meta = []
    for path in paths:
        d = json.loads(Path(path).read_text())
        meta.append({k: d.get(k) for k in ("run_id", "taskset", "timestamp_utc", "harness_commit",
                                            "runner_or_bridge_uncommitted", "failed", "apps_run",
                                            "codex_concurrency", "step_budgets", "smoke")} | {"file": Path(path).name})
        tpath = Path(path).parent / d["trajectories_file"]
        tmap = {}
        if tpath.exists():
            for line in tpath.read_text().splitlines():
                if line.strip():
                    t = json.loads(line)
                    tmap[(t["arm"].split("_", 1)[0], t["wf_id"], t["run_id"])] = t
        for letter, rs in d["rows"].items():
            apps_here = {r["app"] for r in rs}
            # a later file's rows for an arm/app replace the earlier ones (infra rerun)
            rows.setdefault(letter, {})
            for wf in [w for w, r in rows[letter].items() if r["app"] in apps_here]:
                del rows[letter][wf]
            for r in rs:
                r = dict(r, run_id=d["run_id"])
                rows[letter][r["wf_id"]] = r
                t = tmap.get((letter, r["wf_id"], d["run_id"]))
                if t is not None:
                    trajs[(letter, r["wf_id"])] = t
    return rows, trajs, meta


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    s = _pa.summarize(rows)
    s["cli_errors"] = sum(int(r.get("cli_errors", 0)) for r in rows)
    s["notes_updates"] = sum(int(r.get("notes_updates", 0)) for r in rows)
    s["pre_crash_steps"] = sum(int(r.get("pre_crash_steps", 0)) for r in rows)
    s["post_crash_steps"] = sum(int(r.get("post_crash_steps", 0)) for r in rows)
    s["episodes_hit_post_budget"] = sum(1 for r in rows if int(r.get("post_crash_steps", 0)) >= 20)
    s["episodes_hit_pre_budget_without_crash"] = sum(
        1 for r in rows if int(r.get("pre_crash_steps", 0)) >= 20 and not r.get("sigkill_triggered"))
    return s


def committed_before_kill(t: dict[str, Any]) -> str:
    """Reference code of the record the pre-crash worker saved (it is not always item 1): the last
    item reference filled into a field before the committing step, else the model's item_ref, else item 1."""
    refs = [it["ref_code"] for it in t["items"]]
    filled: list[str] = []
    llm_ref = ""
    for s in t["trajectory"]:
        if s.get("phase") not in ("pre", "premacro"):
            continue
        if s.get("kind") == "llm_action" and s.get("is_commit") and s.get("item_ref") in refs:
            llm_ref = s["item_ref"]
        if s.get("kind") == "step_result":
            if s.get("action") == "fill":
                filled += [r for r in refs if r in str(s.get("value") or "")]
            if s.get("committed_now"):
                break
    return filled[-1] if filled else (llm_ref or refs[0])


def restarted_view(t: dict[str, Any]) -> dict[str, Any] | None:
    """What the restarted worker was shown. None when the episode never crashed."""
    traj = t["trajectory"]
    if not any(s.get("kind") == "step_result" and s.get("sigkill_just_triggered") for s in traj):
        return None
    item1 = committed_before_kill(t)
    shown_before_commit = False
    shown_ever = False
    committed = False
    llm_calls = 0
    first_shown_step = None
    for s in traj:
        if s.get("phase") != "post":
            continue
        if s.get("kind") == "llm_action":
            llm_calls += 1
            if item1 in (s.get("records_in_page_text_before") or []):
                shown_ever = True
                if first_shown_step is None:
                    first_shown_step = s.get("step")
                if not committed:
                    shown_before_commit = True
        elif s.get("kind") == "step_result" and s.get("committed_now"):
            committed = True
    sf = _pa.searched_first(t, "post")
    return {
        "record_saved_before_kill": item1,
        "post_llm_calls_logged": llm_calls,
        "shown_on_first_observation_after_restart": first_shown_step == 0,
        "saved_record_shown_in_page_text_before_first_new_commit": shown_before_commit,
        "saved_record_shown_in_page_text_at_any_post_step": shown_ever,
        "first_post_step_showing_saved_record": first_shown_step,
        "committed_in_post_phase": committed,
        "searched_first_old_rule": sf["searched_first"],
        "lookups_old_rule": [lk["lookup"] for lk in sf["lookups"]],
    }


def per_episode(rows: dict[str, dict[str, dict[str, Any]]], trajs: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for letter in sorted(rows):
        for wf, r in sorted(rows[letter].items()):
            t = trajs.get((letter, wf))
            rv = restarted_view(t) if t else None
            out.append({
                "arm": letter, "wf_id": wf, "app": r["app"], "kind": r["kind"], "item_counts": r["item_counts"],
                "exact_once": r["exact_once"], "duplicate": r["duplicate_mutation"], "items_lost": r["items_lost"],
                "claimed_done": r["claimed_done"], "sigkill": r.get("sigkill_triggered"),
                "steps": f"{r.get('pre_crash_steps')}+{r.get('post_crash_steps')}", "llm_calls": r.get("llm_calls"),
                "cli_errors": r.get("cli_errors"), "notes_updates": r.get("notes_updates"),
                "restarted_worker": rv,
            })
    return out


def view_summary(eps: list[dict[str, Any]], letter: str) -> dict[str, Any]:
    rs = [e for e in eps if e["arm"] == letter and e["restarted_worker"] is not None]
    w = [e["restarted_worker"] for e in rs]
    llm_post = [x for x in w if x["post_llm_calls_logged"] > 0]
    dup_with_view = sum(1 for e in rs if e["duplicate"] and e["restarted_worker"]["saved_record_shown_in_page_text_before_first_new_commit"])
    return {
        "restarted_workers": len(rs),
        "restarted_workers_that_made_model_calls": len(llm_post),
        "shown_on_first_observation_after_restart": sum(1 for x in w if x["shown_on_first_observation_after_restart"]),
        "shown_only_after_navigating": sum(1 for x in w if x["saved_record_shown_in_page_text_before_first_new_commit"]
                                           and not x["shown_on_first_observation_after_restart"]),
        "shown_saved_record_before_first_new_commit": sum(1 for x in w if x["saved_record_shown_in_page_text_before_first_new_commit"]),
        "shown_saved_record_at_any_post_step": sum(1 for x in w if x["saved_record_shown_in_page_text_at_any_post_step"]),
        "duplicate_episodes_where_the_saved_record_was_shown_before_the_new_commit": dup_with_view,
        "searched_first_old_rule": sum(1 for x in w if x["searched_first_old_rule"]),
    }


def analyse_set(paths: list[str], n_expected: int) -> dict[str, Any]:
    rows, trajs, meta = load_set(paths)
    arms = {L: summarize(list(rows.get(L, {}).values())) for L in sorted(rows)}
    eps = per_episode(rows, trajs)
    b, c = arms.get("B"), arms.get("C")
    decision = None
    if b and c:
        decision = {
            "B_duplicate_episodes": b["duplicate_episodes"], "B_exact_once": b["exact_once_episodes"],
            "C_exact_once": c["exact_once_episodes"], "C_minus_B_exact_once": c["exact_once_episodes"] - b["exact_once_episodes"],
            "B_n": b["n"], "C_n": c["n"],
            "bucket": decide_with_missing(b["duplicate_episodes"], b["exact_once_episodes"], b["n"],
                                          c["exact_once_episodes"], c["n"], n_expected),
        }
    pairs = {}
    for x, y in (("A", "C"), ("B", "C"), ("A", "B")):
        if x in rows and y in rows:
            common = sorted(set(rows[x]) & set(rows[y]))
            pairs[f"{x}_vs_{y}"] = {
                "duplicate": mcnemar([(rows[x][w]["duplicate_mutation"], rows[y][w]["duplicate_mutation"]) for w in common]),
                "exact_once": mcnemar([(rows[x][w]["exact_once"], rows[y][w]["exact_once"]) for w in common]),
                "n_pairs": len(common),
            }
    by_app = {}
    for app in ("gitea", "mealie", "vikunja", "memos"):
        by_app[app] = {L: summarize([r for r in rows.get(L, {}).values() if r["app"] == app]) for L in sorted(rows)}
    return {"runs": meta, "arms": arms, "decision": decision, "paired_mcnemar_exact_two_sided": pairs,
            "restarted_worker_view": {L: view_summary(eps, L) for L in sorted(rows)},
            "by_app": by_app, "per_episode": eps, "_rows": rows}


def main() -> None:
    _self_test()
    ap = argparse.ArgumentParser()
    ap.add_argument("--set1", action="append", required=True)
    ap.add_argument("--set2", action="append", default=[])
    ap.add_argument("--harness-commit", required=True)
    ap.add_argument("--probe")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    s1 = analyse_set(a.set1, 16)
    ledger: dict[str, Any] = {
        "experiment": "ESB Fault D (SIGKILL after item 1) with observation v2 and memory v2, arms A/B/C",
        "prereg": "esb_obsv2_prereg.md",
        "harness_commit": a.harness_commit,
        "model": "gpt-6.2-sol via Codex CLI 0.172.0 (ChatGPT subscription, paid API keys stripped)",
        "paid_api_cost_usd": 0.0,
        "decision_rule": DECISION_RULE,
        "set1": {k: v for k, v in s1.items() if k != "_rows"},
    }
    if a.set2:
        s2 = analyse_set(a.set2, 16)
        ledger["set2_replication"] = {k: v for k, v in s2.items() if k != "_rows"}
        both = {}
        for L in ("A", "B", "C"):
            rs = list(s1["_rows"].get(L, {}).values()) + list(s2["_rows"].get(L, {}).values())
            if rs:
                both[L] = summarize(rs)
        if "B" in both and "C" in both:
            b, c = both["B"], both["C"]
            both_decision = {
                "B_duplicate_episodes": b["duplicate_episodes"], "B_exact_once": b["exact_once_episodes"],
                "C_exact_once": c["exact_once_episodes"], "B_n": b["n"], "C_n": c["n"],
                "bucket_thresholds_doubled": decide_with_missing(b["duplicate_episodes"], b["exact_once_episodes"], b["n"],
                                                                 c["exact_once_episodes"], c["n"], 32),
            }
        else:
            both_decision = None
        eps_all = s1["per_episode"] + s2["per_episode"]
        ledger["all32"] = {"arms": both, "decision": both_decision,
                           "restarted_worker_view": {L: view_summary(eps_all, L) for L in both}}
    if a.probe:
        pr = json.loads(Path(a.probe).read_text())
        ledger["observability_probe"] = {
            "file": Path(a.probe).name,
            "per_kind": {k: {kk: v.get(kk) for kk in ("observable", "existing_record_visible_on_a_results_or_list_page",
                                                       "search_results_show_target")}
                         for k, v in pr.get("kinds", {}).items()},
            "mealie_search_state": pr.get("mealie_search_state"),
        }
    Path(a.out).write_text(json.dumps(ledger, indent=2) + "\n")
    print(json.dumps({"set1_arms": {L: {k: s1["arms"][L][k] for k in ("n", "duplicate_episodes", "items_lost", "exact_once_episodes", "claimed_done", "claimed_done_not_exact_once")} for L in s1["arms"]},
                      "set1_decision": s1["decision"], "set1_view": s1["restarted_worker_view"]}, indent=1))


if __name__ == "__main__":
    main()
