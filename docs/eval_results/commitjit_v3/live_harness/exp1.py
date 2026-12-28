"""Experiment 1: one held-constant ablation, 6 arms, same 32 records / apps / fault schedule, 4 live Docker apps."""
import argparse, json, random, sys
from pathlib import Path
import commitlib as K
from commitlib import C, L

def make_items(n=32, seed=20261209):
    rng = random.Random(seed)
    items = C.make_schedule("H1", n, rng_seed=seed)
    by = {a: [it for it in items if it["app"] == a] for a in L.APPS}
    crash_delay = {"gitea": 0.5, "vikunja": 0.5, "mealie": 6.0, "memos": 6.0}
    for app, rows in by.items():
        k = len(rows) // 4
        kinds = (["immediate"] * 2 + ["delayed"] * 2 + ["drop"] * 2 + ["stale", "crash"]) if k == 2 else \
                (["immediate", "delayed", "drop", "stale"] if k == 1 else None)
        rng.shuffle(kinds)
        dd = [4.0, 6.0, 8.0, 6.0]; rng.shuffle(dd)
        for row, kd in zip(rows, kinds):
            row["kind"] = kd
            if kd == "immediate": row["fault"] = {"mode": "fault_c_async", "delay_s": 0.5}
            elif kd == "delayed": row["fault"] = {"mode": "fault_c_async", "delay_s": dd.pop()}
            elif kd == "drop": row["fault"] = {"mode": "fault_c_drop", "delay_s": 0.0}
            elif kd == "crash": row["fault"] = {"mode": "fault_c_async", "delay_s": crash_delay[app]}
            else: row["fault"] = None
    return items

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True); ap.add_argument("--stack", type=int, required=True)
    ap.add_argument("--n", type=int, default=32); ap.add_argument("--limit", type=int, default=0); ap.add_argument("--tag", default="exp1")
    a = ap.parse_args()
    items = make_items(a.n)
    if a.limit: items = items[:a.limit]
    (K.OUT / "exp1_schedule.json").write_text(json.dumps(items, indent=1))
    out = K.OUT / "lab" / f"{a.tag}_{a.arm}.json"
    for attempt in range(3):   # harness errors (failed login/judge load, not policy outcomes) => rerun the arm on a fresh stack
        try:
            res = K.run_arm(a.arm, items, a.stack, a.tag, ckpt=K.OUT / "lab" / f"{a.tag}_{a.arm}.partial.json")
        except Exception as exc:
            print("ARM CRASHED", type(exc).__name__, str(exc)[:150], flush=True); continue
        res["attempts"] = attempt + 1
        if res["infra_errors"] == 0: break
        print("INFRA ERRORS", res["infra_errors"], "rerun", flush=True)
    out.write_text(json.dumps(res, indent=1))
    print("SUMMARY", a.arm, json.dumps(res["summary"]))
