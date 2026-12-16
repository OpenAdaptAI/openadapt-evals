"""Private five-fold replication of the reader. See plan.md. From ~/oa run with python3 -B."""

import os

for key in (
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "OMP_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[key] = "1"
import numpy as np
from verify_v12_nine_count_reader import route
from fractions import Fraction
import json
import sys
from pathlib import Path

DATA_DIR = Path(os.environ.get("CIFAR10_DATA_DIR", "scratch/v9_cifar10_data"))


def read(pool, name):
    a = np.load(
        DATA_DIR / f"cifar10_{pool}__{name}.npy",
        mmap_mode="r",
        allow_pickle=False,
    )
    assert a.dtype.kind in "iu" and a.min() >= 0 and a.max() < 10
    return a


P = read("4070", "predictions")
E = read("5592", "predictions")
Y = read("4070", "oracle").ravel()
assert np.array_equal(Y, read("5592", "oracle").ravel())
assert P.shape == E.shape == (10000, 80)


# Independent verification uses every assigned action vs all unfilled destinations.
def verify(g, err, n, who, used):
    # Only the extra partner may be used by this reader. Its counts are fixed.
    # For each other partner, perturb its rate by at most 0.5 * err / n.
    pos = np.flatnonzero(used > 0)
    unfilled = np.flatnonzero(used < n)
    for a in pos:
        if who[a] != 80 or g[a, 80] < 0 or np.any(2 * g[a, 80] < 2 * g[a] + err[a]):
            return False
        for b in unfilled:
            if b != a and np.any(2 * g[a, 80] * n[b] < (2 * g[b] + err[b]) * n[a]):
                return False
    return used.sum() == 4000


def reference(g, n, capacity):
    best = g.argmax(axis=1)
    scores = [Fraction(int(g[h, best[h]]), int(n[h])) for h in range(10)]
    rem = sum(capacity) // 2
    used = np.zeros(10, dtype=int)
    for h in sorted(range(10), key=lambda h: -scores[h]):
        if scores[h] <= 0:
            break
        used[h] = min(rem, capacity[h])
        rem -= used[h]
    return best, used


for f in range(5):
    test = np.arange(len(Y)) // 2000 == f
    train = ~test
    extra = int(np.argmax((E[train] == Y[train, None]).sum(axis=0)))
    c = np.column_stack([P[train], E[train, extra]]) == Y[train, None]
    summary = dict(
        fold=f,
        extra=extra,
        train_mismatch=[],
        test_mismatch=[],
        uncertified=[],
        accuracy_full=[],
        accuracy_reader=[],
    )
    for i in range(80):
        pred = P[train, i]
        tab = np.zeros((10, 10), dtype=np.int64)
        np.add.at(tab, (pred, Y[train]), 1)
        n = tab.sum(axis=1)
        joint = np.zeros((10, 10, 81), dtype=np.int64)
        np.add.at(joint, (pred, Y[train]), c)
        successes = joint.sum(axis=1)
        g = successes - tab.diagonal()[:, None]
        g[:, i] = -n * 2
        uncertain = np.minimum(joint, tab[:, :, None] - joint)
        uncertain[np.arange(10), np.arange(10)] = 0
        err = uncertain.sum(axis=1)
        err[:, 80] = 0
        report = dict(
            incumbent=i,
            partner="5592/" + str(extra),
            confusion_by_prediction=tab.tolist(),
            partner_total_correct=int(c[:, 80].sum()),
            partner_correct_first_nine=successes[:9, 80].tolist(),
        )
        hits = route(json.loads(json.dumps(report)))
        used = np.array(hits["expected_calls_by_class"])
        who, full = reference(g, n, n)
        if not (np.array_equal(full, used) and np.all(who[full > 0] == 80)):
            summary["train_mismatch"].append(i)
        if not verify(g, err, n, who, used):
            summary["uncertified"].append(i)
        if i == 14 and f == 0:
            print(json.dumps({"report": report, "decoded": hits}))
        held = P[test, i]
        freq = np.bincount(held, minlength=10)
        report["batch_counts"] = freq.tolist()
        used = np.array(
            route(json.loads(json.dumps(report)))["expected_calls_by_class"]
        )
        who, full = reference(g, n, freq)
        if not (np.array_equal(full, used) and np.all(who[full > 0] == 80)):
            summary["test_mismatch"].append(i)
        # Scores use held-out outcomes only after both plans have been fixed.
        out = np.column_stack([P[test], E[test, extra]]) == Y[test, None]
        for name, plan, choice in [
            ("full", full, who),
            ("reader", used, np.full(10, 80, dtype=int)),
        ]:
            prob = plan[held] / freq[held]
            summary["accuracy_" + name].append(
                float(
                    np.mean(
                        (1 - prob) * out[:, i]
                        + prob * out[np.arange(len(held)), choice[held]]
                    )
                )
            )
    for name in ("accuracy_full", "accuracy_reader"):
        summary[name] = float(np.mean(summary[name]))
    print(json.dumps(summary), flush=True)
    if summary["train_mismatch"] or summary["test_mismatch"] or summary["uncertified"]:
        sys.exit(1)
