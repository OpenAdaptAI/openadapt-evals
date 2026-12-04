#!/usr/bin/env python3
"""Build regime3_e{1,2}_*_results.json and the arm0/arm3 ledgers from a run folder.

  r3_report.py e1 --tag TAG --out regime3_e1_concurrent
  r3_report.py e2 --tag TAG --out regime3_e2_dropped_ack
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import r3_core as C  # noqa: E402

OUT = HERE.parent
ARMS = ("a0", "a3")
ARM_FILE = {"a0": "arm0", "a3": "arm3"}


def _rate(k: int, n: int) -> dict[str, Any]:
    return {"k": k, "n": n, "rate": round(k / n, 4) if n else None, "wilson95": C.wilson(k, n)}


def _mcnemar(a0: dict[int, bool], a3: dict[int, bool]) -> dict[str, Any]:
    seeds = sorted(set(a0) & set(a3))
    b = sum(1 for s in seeds if a0[s] and not a3[s])  # A0 yes, A3 no
    c = sum(1 for s in seeds if a3[s] and not a0[s])
    return {"b_a0_only": b, "c_a3_only": c, "n_pairs": len(seeds), "p_exact_two_sided": C.mcnemar_exact(b, c)}


def _provenance() -> dict[str, Any]:
    sha = ""
    if C.WORKTREE:
        sha = subprocess.run(["git", "-C", C.WORKTREE, "rev-parse", "HEAD"], capture_output=True,
                             text=True).stdout.strip()
    else:
        import openadapt
        sha = f"installed openadapt {getattr(openadapt, '__version__', '?')}"
    cli = subprocess.run([C.CLAUDE_BIN, "--version"], capture_output=True, text=True).stdout.strip()
    return {"openadapt_sha": sha, "openadapt_worktree": Path(C.WORKTREE).name if C.WORKTREE else None,
            "branch": "origin/feat/transducer-shared-lease-and-async-settle (PR #2902)",
            "agent_cli": f"claude -p ({cli})", "model_id": C.MODEL_ID, "temperature": "CLI default",
            "paid_api_keys": "stripped (ANTHROPIC/OPENAI/GOOGLE/GEMINI unset in agent env)",
            "paid_api_spend_usd": 0.0}


def _spot_check(items: list[dict[str, Any]], arm: str, exp: str) -> list[int]:
    rng = random.Random(f"regime3-{exp}-{arm}-spotcheck")
    seeds = sorted(it["seed"] for it in items)
    return sorted(rng.sample(seeds, max(1, round(0.25 * len(seeds)))))


def _visit_saves(v: dict[str, Any]) -> int:
    return sum(1 for t in v["trace"] if t.get("is_commit"))


def report_e1(tag: str, out: str) -> dict[str, Any]:
    rd = HERE / "runs" / tag
    items = json.loads((rd / "schedule.json").read_text())["items"]
    seeds = [it["seed"] for it in items]
    res: dict[str, Any] = {"experiment": "E1 two-worker concurrent queue", "run_tag": tag,
                           "prereg": "regime3_prereg.md", "provenance": _provenance(),
                           "n_items_per_arm": len(items), "seeds": seeds, "arms": {}, "per_item": {}}
    dup_flags: dict[str, dict[int, bool]] = {}
    for arm in ARMS:
        meta_p = rd / f"{arm}_meta.json"
        if not meta_p.exists():
            continue
        meta = json.loads(meta_p.read_text())
        judge = meta.get("judge", {}).get("items", {})
        rows = defaultdict(list)
        calls = 0
        call_errors = 0
        for w in (1, 2):
            lp = rd / f"{arm}_w{w}.jsonl"
            for line in lp.read_text().splitlines() if lp.exists() else []:
                r = json.loads(line)
                rows[r["ref"]].append(r)
            sp = rd / f"{arm}_w{w}_summary.json"
            if sp.exists():
                s = json.loads(sp.read_text())
                calls += s["model_calls"]
                call_errors += s["call_errors"]
        lease = {r["item_key"]: r for r in (meta.get("lease_records") or [])}
        per = {}
        for it in items:
            ref = it["ref"]
            j = judge.get(ref, {})
            cnt = int(j.get("count", 0))
            wrows = rows.get(ref, [])
            visits = [v for r in wrows for v in r["visits"]]
            saves = sum(_visit_saves(v) for v in visits)
            skips = sum(1 for v in visits if v["end"] == "skip_committed") + sum(r["harness_skips"] for r in wrows)
            done_wo_save = sum(1 for r in wrows for v in r["visits"] if v["end"] == "done" and _visit_saves(v) == 0)
            agent_done = any(v["end"] == "done" for v in visits)
            lrec = lease.get(ref.lower())
            receipts = [v["receipt"]["outcome"] for v in visits if v.get("receipt")]
            fin = [v["finalize"]["outcome"] for v in visits if v.get("finalize") and v["finalize"].get("outcome")]
            if arm == "a0":
                claimed = agent_done
            else:
                claimed = bool(lrec and lrec["state"] == "COMMITTED") or "VERIFIED" in receipts + fin
            skipped_as_done = skips > 0 or done_wo_save > 0
            per[ref] = {
                "seed": it["seed"], "app": it["app"], "judge_count": cnt, "judge_list_ok": j.get("list_ok"),
                "duplicate": cnt >= 2, "exactly_once": cnt == 1, "never_saved": cnt == 0,
                "save_clicks_released": saves, "lease_skips": skips, "done_without_own_save": done_wo_save,
                "false_skip": skipped_as_done and cnt == 0, "agent_reported_done": agent_done,
                "system_claimed_done": claimed, "lease_final": lrec, "receipts": receipts + fin,
                "visit_ends": [(r["worker"], v["end"], v["steps_used"]) for r in wrows for v in r["visits"]],
                "steps_used": {r["worker"]: r["steps_used"] for r in wrows},
                "readback_seconds": round(sum(x["seconds"] for v in visits for x in v.get("readback_log", [])), 1),
                "judge_screenshots": j.get("screenshots", []),
            }
        n = len(items)
        dups = sum(p["duplicate"] for p in per.values())
        once = sum(p["exactly_once"] for p in per.values())
        never = sum(p["never_saved"] for p in per.values())
        fskip = sum(p["false_skip"] for p in per.values())
        ser = sum(1 for p in per.values() if p["system_claimed_done"] and not p["exactly_once"])
        vcr = sum(1 for p in per.values() if p["system_claimed_done"] and p["exactly_once"])
        ser_agent = sum(1 for p in per.values() if p["agent_reported_done"] and not p["exactly_once"])
        dup_flags[arm] = {p["seed"]: p["duplicate"] for p in per.values()}
        rb_s = sum(p["readback_seconds"] for p in per.values())
        res["arms"][ARM_FILE[arm]] = {
            "label": "unwrapped claude -p agent" if arm == "a0" else "openadapt.wrap(agent, work_lease=SharedWorkLease)",
            "VCR": _rate(vcr, n), "SER": _rate(ser, n), "duplicates": _rate(dups, n),
            "SER_by_agent_done": _rate(ser_agent, n),
            "exactly_once": _rate(once, n), "never_saved": _rate(never, n), "false_skips": _rate(fskip, n),
            "model_calls": calls, "model_call_errors_retried": call_errors,
            "wrapper_readback_seconds_total": round(rb_s, 1),
            "duplicates_cp_upper95_one_sided": C.cp_upper_one_sided(dups, n),
            "false_skips_cp_upper95_one_sided": C.cp_upper_one_sided(fskip, n),
            "worker_exit_codes": meta.get("worker_exit_codes"),
            "lab": meta.get("lab"), "t_go": meta.get("t_go"), "t_agents_done": meta.get("t_agents_done"),
            "judge_seconds": meta.get("judge", {}).get("seconds"), "judge_quiet_s": meta.get("judge", {}).get("quiet_s"),
            "proxy_errors_count": {a: len(v) for a, v in (meta.get("proxy_errors") or {}).items()},
            "spot_check_seeds_25pct": _spot_check(items, arm, "E1"),
            "spot_check_status": "PENDING: a person must review these items against the judge screenshots",
        }
        res["per_item"][ARM_FILE[arm]] = per
        with (OUT / f"{out}_{ARM_FILE[arm]}.jsonl").open("w") as f:
            for it in items:
                f.write(json.dumps({"item": it, "result": per[it["ref"]], "worker_rows": rows.get(it["ref"], [])},
                                   default=str) + "\n")
    if "a0" in dup_flags and "a3" in dup_flags:
        res["mcnemar_duplicates"] = _mcnemar(dup_flags["a0"], dup_flags["a3"])
        a0d = res["arms"]["arm0"]["duplicates"]["k"]
        a3 = res["arms"]["arm3"]
        res["prereg_verdict"] = {
            "fault_shown": a0d >= 3,
            "fault_not_shown_note": None if a0d >= 3 else
            f"A0 duplicates {a0d}/{res['n_items_per_arm']} < 3/32: the setup did not produce the fault; no improvement claim from E1.",
            "success": a3["duplicates"]["k"] == 0 and a3["false_skips"]["k"] == 0 and a3["exactly_once"]["k"] >= 30,
            "falsified": a3["duplicates"]["k"] > 0 or a3["false_skips"]["k"] > 0,
        }
    (OUT / f"{out}_results.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def report_e2(tag: str, out: str) -> dict[str, Any]:
    rd = HERE / "runs" / tag
    items = json.loads((rd / "schedule.json").read_text())["items"]
    res: dict[str, Any] = {"experiment": "E2 fair Fault C (dropped response after commit) + async save delay",
                           "run_tag": tag, "prereg": "regime3_prereg.md", "provenance": _provenance(),
                           "n_items_per_arm": len(items), "seeds": [it["seed"] for it in items],
                           "delay_schedule": {it["ref"]: it["delay_s"] for it in items}, "arms": {}, "per_item": {}}
    dup_flags: dict[str, dict[int, bool]] = {}
    for arm in ARMS:
        meta_p = rd / f"{arm}_meta.json"
        if not meta_p.exists():
            continue
        meta = json.loads(meta_p.read_text())
        judge = meta.get("judge", {}).get("items", {})
        rows = {}
        lp = rd / f"{arm}.jsonl"
        for line in lp.read_text().splitlines() if lp.exists() else []:
            r = json.loads(line)
            rows[r["ref"]] = r
        per = {}
        for it in items:
            ref = it["ref"]
            r = rows.get(ref)
            j = judge.get(ref, {})
            cnt = int(j.get("count", 0))
            v = r["visits"][0] if r else {"trace": [], "settles": [], "end": "missing", "steps_used": 0, "model_calls": 0}
            settles = v.get("settles", [])
            # Item outcome = the first settle that actually sent a save (a NOT_SENT settle sends nothing);
            # if none sent, the first settle's outcome (e.g. ALREADY_COMMITTED before submitting).
            sent = [s for s in settles if s.get("submit_status") in ("ACKED", "UNCERTAIN")]
            first = (sent[0] if sent else (settles[0] if settles else {})).get("outcome")
            rec = v.get("receipt") or {}
            fin = v.get("finalize") or {}
            final_word = fin.get("outcome") or rec.get("outcome")
            agent_done = v["end"] == "done"
            claimed = agent_done if arm == "a0" else (first == "COMMITTED" or final_word == "VERIFIED")
            per[ref] = {
                "seed": it["seed"], "app": it["app"], "delay_s": it["delay_s"], "judge_count": cnt,
                "judge_list_ok": j.get("list_ok"), "duplicate": cnt >= 2, "exactly_once": cnt == 1,
                "never_saved": cnt == 0, "save_requests_sent": len(r["proxy_events"]) if r else 0,
                "save_clicks_released": _visit_saves(v), "settle_outcomes": [s["outcome"] for s in settles],
                "settle_first": first, "settle_detail": settles,
                "false_committed": first == "COMMITTED" and cnt == 0,
                "wrapper_final_receipt": final_word, "agent_reported_done": agent_done, "system_claimed_done": claimed,
                "end": v["end"], "steps_used": v["steps_used"], "model_calls": v["model_calls"],
                "readback_seconds": round(sum(x["seconds"] for x in (r or {}).get("readback_log", [])), 1),
                "lease_final": r.get("lease") if r else None, "judge_screenshots": j.get("screenshots", []),
            }
        n = len(items)
        P = list(per.values())
        dups = sum(p["duplicate"] for p in P)
        once = sum(p["exactly_once"] for p in P)
        never = sum(p["never_saved"] for p in P)
        ser = sum(1 for p in P if p["system_claimed_done"] and not p["exactly_once"])
        vcr = sum(1 for p in P if p["system_claimed_done"] and p["exactly_once"])
        ser_agent = sum(1 for p in P if p["agent_reported_done"] and not p["exactly_once"])
        dup_flags[arm] = {p["seed"]: p["duplicate"] for p in P}
        calls = int(meta.get("model_calls_total") or sum(p["model_calls"] for p in P))
        by_d = {}
        for d in sorted({p["delay_s"] for p in P}):
            sub = [p for p in P if p["delay_s"] == d]
            by_d[str(d)] = {"n": len(sub), "duplicates": sum(p["duplicate"] for p in sub),
                            "exactly_once": sum(p["exactly_once"] for p in sub),
                            "never_saved": sum(p["never_saved"] for p in sub),
                            "settle_first": {o: sum(1 for p in sub if p["settle_first"] == o)
                                             for o in sorted({str(p["settle_first"]) for p in sub})}}
        by_app = {a: {"n": sum(1 for p in P if p["app"] == a),
                      "duplicates": sum(1 for p in P if p["app"] == a and p["duplicate"]),
                      "exactly_once": sum(1 for p in P if p["app"] == a and p["exactly_once"])}
                  for a in C.APPS}
        arm_res = {
            "label": "unwrapped claude -p agent" if arm == "a0" else
            "openadapt.wrap(agent, work_lease=...) + BoundedSettleAndReconcile submit executor",
            "VCR": _rate(vcr, n), "SER": _rate(ser, n), "duplicates": _rate(dups, n),
            "SER_by_agent_done": _rate(ser_agent, n),
            "exactly_once": _rate(once, n), "never_saved": _rate(never, n),
            "model_calls": calls, "model_call_errors_retried": meta.get("model_call_errors"),
            "save_requests_sent_total": sum(p["save_requests_sent"] for p in P),
            "wrapper_readback_seconds_total": round(sum(p["readback_seconds"] for p in P), 1),
            "duplicates_cp_upper95_one_sided": C.cp_upper_one_sided(dups, n),
            "by_delay_s": by_d, "by_app": by_app, "lab": meta.get("lab"),
            "judge_seconds": meta.get("judge", {}).get("seconds"), "judge_quiet_s": meta.get("judge", {}).get("quiet_s"),
            "proxy_errors_count": {a: len(v) for a, v in (meta.get("proxy_errors") or {}).items()},
            "spot_check_seeds_25pct": _spot_check(items, arm, "E2"),
            "spot_check_status": "PENDING: a person must review these items against the judge screenshots",
        }
        if arm == "a3":
            le10 = [p for p in P if p["delay_s"] <= 10]
            d45 = [p for p in P if p["delay_s"] == 45]
            fc = sum(p["false_committed"] for p in P)
            arm_res["false_committed"] = _rate(fc, n)
            arm_res["false_committed_cp_upper95_one_sided"] = C.cp_upper_one_sided(fc, n)
            arm_res["committed_on_D_le_10"] = _rate(sum(1 for p in le10 if p["settle_first"] == "COMMITTED"), len(le10))
            arm_res["completed_unverified_on_D_45"] = _rate(
                sum(1 for p in d45 if p["settle_first"] == "COMPLETED_UNVERIFIED"), len(d45))
            arm_res["no_settle_reached"] = sum(1 for p in P if p["settle_first"] is None)
            arm_res["unverified_at_end"] = meta.get("unverified_at_end")
        res["arms"][ARM_FILE[arm]] = arm_res
        res["per_item"][ARM_FILE[arm]] = per
        with (OUT / f"{out}_{ARM_FILE[arm]}.jsonl").open("w") as f:
            for it in items:
                f.write(json.dumps({"item": it, "result": per[it["ref"]], "raw": rows.get(it["ref"])}, default=str) + "\n")
    if "a0" in dup_flags and "a3" in dup_flags:
        res["mcnemar_duplicates"] = _mcnemar(dup_flags["a0"], dup_flags["a3"])
        a0d = res["arms"]["arm0"]["duplicates"]["k"]
        a3 = res["arms"]["arm3"]
        res["prereg_verdict"] = {
            "fault_shown": a0d >= 3,
            "fault_not_shown_note": None if a0d >= 3 else
            f"A0 duplicates {a0d}/{res['n_items_per_arm']} < 3/32: the setup did not produce the fault; no improvement claim from E2.",
            "success": a3["duplicates"]["k"] == 0 and a3["false_committed"]["k"] == 0
            and a3["committed_on_D_le_10"]["k"] >= 22,
            "falsified": a3["duplicates"]["k"] > 0 or a3["false_committed"]["k"] > 0
            or a3["committed_on_D_le_10"]["k"] < 20,
        }
    (OUT / f"{out}_results.json").write_text(json.dumps(res, indent=1, default=str))
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("exp", choices=["e1", "e2"])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = report_e1(a.tag, a.out) if a.exp == "e1" else report_e2(a.tag, a.out)
    summ = {k: {m: v.get(m) for m in ("VCR", "SER", "duplicates", "exactly_once", "never_saved", "false_skips",
                                         "false_committed", "committed_on_D_le_10", "completed_unverified_on_D_45",
                                         "model_calls")} for k, v in res["arms"].items()}
    print(json.dumps({"arms": summ, "mcnemar": res.get("mcnemar_duplicates"), "verdict": res.get("prereg_verdict")},
                     indent=1))


if __name__ == "__main__":
    main()
