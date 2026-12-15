"""Experiment 2: live dose-response over p_commit in {0.2,0.5,0.8,1.0}; N=20/regime (5/app); 5 policies; every submit is 502'd.
p_commit = fraction of 502'd saves the backend actually commits (late or immediately); the rest never reach the app."""
import argparse, json, random
import commitlib as K
from commitlib import C, L

POLICIES = {"Never-Retry": "arm0_never_retry", "Always-Retry": "arm1_unwrapped_retry",
            "Never-Retry+Read-Back+Escalate": "arm2_never_retry_readback_escalate",
            "Static CommitJIT": "arm5_static_commitjit", "AdaptiveCommitJIT": "arm6_adaptive_commitjit"}

def make_items(p, n=20, seed=20261210):
    rng = random.Random(seed + int(p * 100))
    items = C.make_schedule(f"D{int(round(p*100))}", n, rng_seed=seed)
    k = int(round(p * n))
    idx = list(range(n)); rng.shuffle(idx)
    commit = set(idx[:k])
    delays = [0.5, 4.0, 6.0, 8.0]; j = 0
    for i, it in enumerate(items):
        if i in commit:
            it["kind"] = "commit"; it["fault"] = {"mode": "fault_c_async", "delay_s": delays[j % 4]}; j += 1
        else:
            it["kind"] = "drop"; it["fault"] = {"mode": "fault_c_drop", "delay_s": 0.0}
    return items

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--p", type=float, required=True); ap.add_argument("--stack", type=int, required=True)
    ap.add_argument("--limit", type=int, default=0); ap.add_argument("--policies", default=",".join(POLICIES))
    a = ap.parse_args()
    items = make_items(a.p)
    if a.limit: items = items[:a.limit]
    tag = f"exp2_p{int(round(a.p*100))}"
    (K.OUT / "lab" / f"{tag}_schedule.json").write_text(json.dumps(items, indent=1))
    for name in a.policies.split(","):
        out = K.OUT / "lab" / f"{tag}_{POLICIES[name]}.json"
        if out.exists():
            print("skip", name); continue
        for attempt in range(3):   # harness (not policy) errors such as a failed form load => rerun the whole arm on a fresh stack
            res = K.run_arm(POLICIES[name], items, a.stack, tag, ckpt=K.OUT / "lab" / f"{tag}_{POLICIES[name]}.partial.json")
            res["attempts"] = attempt + 1
            if res["infra_errors"] == 0:
                break
            print(f"INFRA ERRORS {res['infra_errors']} in {name}; rerunning arm (attempt {attempt+2})", flush=True)
        res["policy"] = name
        out.write_text(json.dumps(res, indent=1))
        print("SUMMARY", tag, name, json.dumps(res["summary"]), flush=True)
