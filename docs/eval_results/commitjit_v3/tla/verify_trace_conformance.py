#!/opt/homebrew/anaconda3/bin/python3
"""Validate every recorded real trace against CommitJIT.tla with official Java TLC2, plus mutated negative controls.

usage: verify_trace_conformance.py raw_traces.json out_dir
"""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
JAR = "/tmp/tla2tools_j8.jar"
STATE_KEYS = ["leaseState", "leaseHolder", "leaseFence", "leaseUncertain", "leaseExpired", "pc", "myFence",
              "dbWrites", "visible", "reportedDone"]


def tla(v) -> str:
    if isinstance(v, bool): return "TRUE" if v else "FALSE"
    if isinstance(v, int): return str(v)
    if isinstance(v, str): return json.dumps(v)
    if isinstance(v, dict): return "[" + ", ".join(f"{k} |-> {tla(x)}" for k, x in v.items()) + "]"
    raise TypeError(v)


def module_text(name: str, steps: list[dict]) -> str:
    recs = ",\n  ".join("[" + ", ".join(f"{k} |-> {tla(s[k])}" for k in ["action", "w"] + STATE_KEYS) + "]" for s in steps)
    return (f"---- MODULE {name} ----\nEXTENDS TraceCommitJIT\n\nconst_Trace == <<\n  {recs}\n>>\n====\n")


def cfg_text() -> str:
    return ('SPECIFICATION TSpec\nCONSTANTS\n    Workers = {"w1", "w2", "w3"}\n    MaxFence = 10\n'
            '    Trace <- const_Trace\nINVARIANT Safety\n')


def run_tlc(work: Path, name: str, steps: list[dict]) -> dict:
    (work / f"{name}.tla").write_text(module_text(name, steps))
    (work / f"{name}.cfg").write_text(cfg_text())
    tmp = work / "tmp" / name; tmp.mkdir(parents=True, exist_ok=True)  # TLC unpacks stdlib modules to java.io.tmpdir; per-run dir avoids a race
    p = subprocess.run(["java", f"-Djava.io.tmpdir={tmp}", "-XX:+UseParallelGC", "-cp", JAR, "tlc2.TLC", "-workers", "1", "-metadir", f"states/{name}", "-config",
                        f"{name}.cfg", f"{name}.tla"], cwd=work, capture_output=True, text=True, timeout=300)
    out = p.stdout + p.stderr
    (work / f"{name}.out").write_text(out)
    m = re.search(r"(\d+) states generated, (\d+) distinct states found", out)
    ok = "Model checking completed. No error has been found." in out
    err = next((l for l in out.splitlines() if l.startswith("Error:")), None)
    kind = ("deadlock" if "Deadlock reached" in out else "invariant" if "is violated" in out else
            "other_error" if err else None)
    return {"name": name, "steps": len(steps), "tlc_ok": ok, "rejection_kind": kind, "states_generated": int(m.group(1)) if m else None,
            "distinct_states": int(m.group(2)) if m else None, "error": err,
            "walked_full_trace": ok and m is not None and int(m.group(2)) == len(steps) + 1}


# ---- negative controls: each takes a conforming trace, returns a corrupted copy (or None if not applicable)
def _find(steps, action):
    return next((k for k, s in enumerate(steps) if s["action"] == action), None)


def mut_double_write(steps):
    """Replay the SubmitCommits step: a second write by the same worker (dbWrites = 2)."""
    k = _find(steps, "SubmitCommits")
    if k is None: return None
    dup = copy.deepcopy(steps[k]); dup["dbWrites"] += 1
    return steps[: k + 1] + [dup] + steps[k + 1:]


def mut_no_fence_bump(steps):
    """A takeover Claim that keeps the old fence token instead of bumping it."""
    idx = [k for k, s in enumerate(steps) if s["action"] == "Claim"]
    if len(idx) < 2: return None
    out = copy.deepcopy(steps); k = idx[1]
    for s in out[k:]:
        s["leaseFence"] -= 1
    out[k]["myFence"][out[k]["w"]] -= 1
    return out


def mut_zombie_commits(steps):
    """The zombie that should be fenced out instead reserves and writes (stale fence honoured)."""
    k = _find(steps, "ZombieFencedOut")
    if k is None: return None
    out = copy.deepcopy(steps); z = out[k]["w"]
    out[k]["action"] = "ReserveBeforeSubmit"; out[k]["pc"][z] = "RESERVED"; out[k]["leaseUncertain"] = True
    return out[: k + 1]


def mut_skip_visibility(steps):
    """Verify a record before the read-back could see it (drop the BecomeVisible step)."""
    k = _find(steps, "BecomeVisible")
    if k is None: return None
    out = steps[:k] + steps[k + 1:]
    return out


def mut_retry_after_uncertain(steps):
    """A second worker takes over a HELD_UNCERTAIN record (blind retry) instead of refusing."""
    k = _find(steps, "ReserveBeforeSubmit")
    if k is None: return None
    out = copy.deepcopy(steps[: k + 1]); last = out[-1]
    w2 = "w2" if last["w"] != "w2" else "w3"
    s = copy.deepcopy(last); s.update(action="Claim", w=w2); s["leaseHolder"] = w2; s["leaseFence"] += 1
    s["leaseUncertain"] = False; s["myFence"][w2] = s["leaseFence"]; s["pc"][w2] = "CLAIMED"
    return out + [s]


MUTATIONS = {"double_write": mut_double_write, "claim_without_fence_bump": mut_no_fence_bump,
             "zombie_not_fenced": mut_zombie_commits, "verify_before_visible": mut_skip_visibility,
             "blind_retry_over_uncertain": mut_retry_after_uncertain}


def main():
    raw = json.loads(Path(sys.argv[1]).read_text())
    out_dir = Path(sys.argv[2]).resolve(); work = out_dir / "tlc_traces"; work.mkdir(parents=True, exist_ok=True)
    for dep in ("CommitJIT.tla", "TraceCommitJIT.tla"):
        (work / dep).write_text((HERE / dep).read_text())
    good = [r for r in raw if r["scenario_error"] is None]
    jobs = [(f"Real_{r['trace_id']:03d}", r["steps"]) for r in good]
    negs = []
    for r in good:
        for mname, fn in MUTATIONS.items():
            m = fn(r["steps"])
            if m is not None:
                negs.append((f"Neg_{mname}_{r['trace_id']:03d}", m, mname, r["trace_id"]))
    with ThreadPoolExecutor(max_workers=8) as ex:
        real_res = list(ex.map(lambda j: run_tlc(work, *j), jobs))
        neg_res = list(ex.map(lambda j: {**run_tlc(work, j[0], j[1]), "mutation": j[2], "base_trace": j[3]}, negs))
    (out_dir / "tlc_trace_results.json").write_text(json.dumps({"real": real_res, "negative": neg_res}, indent=1))
    print("real:", sum(r["walked_full_trace"] for r in real_res), "/", len(real_res), "conform")
    print("negative:", sum(r["rejection_kind"] in ("deadlock", "invariant") for r in neg_res), "/", len(neg_res), "rejected by TLC (deadlock/invariant)")
    print("infrastructure errors:", sum(r["rejection_kind"] == "other_error" or (not r["tlc_ok"] and r["rejection_kind"] is None) for r in real_res + neg_res))


if __name__ == "__main__":
    main()
