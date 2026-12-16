"""Exploratory private replay. From ~/oa run via scratch/cpu-slots/run.sh python3 -B.
No network, resampling, training, worker pool, image data or model calls.
Use normal Python, as assertions check every LP witness. Prints one JSON record per line.
"""

from fractions import Fraction as F
import json
from pathlib import Path
import hashlib

if not __debug__:
    raise RuntimeError("Run without -O")
import os

for k in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "BLIS_NUM_THREADS",
):
    os.environ[k] = "1"
import numpy as np, warnings
from scipy.optimize import linprog, OptimizeWarning

warnings.filterwarnings(
    "ignore", category=OptimizeWarning, message="Unrecognized options.*"
)


def load(m, t):
    return np.load(
        "scratch/v9_cifar10_data/cifar10_" + m + "__" + t + ".npy",
        allow_pickle=False,
        mmap_mode="r",
    )[2000:]


y = load("4070", "oracle").ravel()
assert np.all(y == load("5592", "oracle").ravel())
P = load("4070", "predictions")
C = (P == y[:, None]).astype(np.int8)
Ce = (load("5592", "predictions") == y[:, None]).astype(np.int8)
extra = Ce.sum(0).argmax()
Cext = np.column_stack((C, Ce[:, extra]))
N = len(y)
assert P.shape == (8000, 80) and extra == 79 and Ce.shape == P.shape
assert np.all((P >= 0) & (P < 10)) and P.dtype.kind in "iu"
assert np.all((y >= 0) & (y < 10)) and y.dtype.kind in "iu"
from scipy.linalg import qr


def setup(i):
    c = Cext
    h = P[:, i]
    D = c - c[:, [i]]
    n = np.bincount(h)
    count = np.array([D[h == k].sum(0) for k in range(10)])
    g = count / n[:, None]
    g[:, i] = -2.0
    j = g.argmax(1)
    s = g[np.arange(10), j]
    order = np.argsort(-s, kind="stable")
    q = np.zeros(10)
    q[order] = np.clip((4000 + n[order] - n[order].cumsum()) / n[order], 0, 1)
    assert abs(q @ n - 4000) < 1e-8
    used = np.rint(n * q).astype(int)
    assert np.max(abs(n * q - used)) < 1e-6 and np.all(j[used > 0] == 80)
    assert used.sum() == 4000 and np.all(n > 0)
    # Reconstruct the center plan solely from the nine numbers and overlap report.
    ncorrect = np.bincount(h, weights=C[:, i], minlength=10).astype(int)
    nine = np.bincount(h, weights=c[:, 80], minlength=10).astype(int)[:9].tolist()
    strong_correct = np.array(nine + [int(c[:, 80].sum()) - sum(nine)])
    gains = strong_correct - ncorrect
    assert np.array_equal(gains, count[:, 80])
    remaining = 4000
    decoded = np.zeros(10, dtype=int)
    for a in sorted(range(10), key=lambda k: -F(int(gains[k]), int(n[k]))):
        decoded[a] = min(remaining, n[a])
        remaining -= decoded[a]
    assert np.array_equal(used, decoded)
    return c, h, D, n, count, j, used


def candidates(i, aug=False):
    c, h, D, n, count, j, used = setup(i)
    filled = np.where(used == n)[0].tolist()
    part = np.where((used > 0) & (used < n))[0].tolist()
    empty = np.where(used == 0)[0].tolist()
    assert len(part) <= 1
    strong = 80
    assert np.all(count[used > 0, strong] > 0)
    # upper bound in each cell using only Y, H and C0. Error rows have fixed total by (Y,H).
    e = C[:, i] == 0
    U = np.zeros_like(count)
    for k in range(10):
        Nk = np.bincount(y[e & (h == k)], minlength=10)
        S = np.zeros((10, 81), dtype=int)
        np.add.at(S, y[e & (h == k)], c[e & (h == k)])
        U[k] = np.minimum(S, Nk[:, None] - S).sum(0)
    if aug:
        U[:, strong] = 0
    # test p* against all actions at positive mass cells, plus quota transfers
    entries = []

    def add(a, b, t, typ):
        gap = count[a, strong] * n[b] - count[b, t] * n[a]
        bound = U[a, strong] * n[b] + U[b, t] * n[a]
        assert gap >= 0
        if bound and gap <= bound:
            entries.append((float(gap / bound), typ, a, b, t, int(gap), int(bound)))

    for a in filled + part:
        for t in range(80):
            if t != i:
                add(a, a, t, "who")
    if part:
        for a in filled:
            add(a, part[0], strong, "where")
    for a in part or filled:
        for b in empty:
            for t in range(81):
                if t != i:
                    add(a, b, t, "where" if t == strong else "both")
    # under at-most quota allow dropping the marginal call. Incumbent itself means gain zero.
    for a in part or filled:
        add(a, a, i, "drop")
    return sorted(entries), n, count, used, h


# Rational recovery adapted from the private incumbent 27 checker.
def certify(A, zz):
    """Recover the exact rational LP vertex and check every equality using integers."""
    from math import lcm

    frac = np.flatnonzero(abs(zz) < 1 - 1e-7)
    M = A.T.astype(np.int64)
    b = np.rint(zz).astype(np.int64)
    b[frac] = 0
    sz = len(frac)
    if not sz:
        assert not (M @ b).any()
        return b.tolist(), 1
    pivot = qr(M[:, frac].T, pivoting=True, mode="economic")[2][:sz]
    B = np.column_stack([M[pivot][:, frac], -M[pivot] @ b]).tolist()
    den = 1
    for k in range(sz - 1):
        s = next(j for j in range(k, sz) if B[j][k])
        B[k], B[s] = B[s], B[k]
        row = B[k]
        p = row[k]
        for j in range(k + 1, sz):
            r = B[j]
            q = r[k]
            r[k + 1 :] = [
                (p * x - q * y) // den for x, y in zip(r[k + 1 :], row[k + 1 :])
            ]
        den = p
    sol = [F(0)] * sz
    for k in reversed(range(sz)):
        sol[k] = (F(B[k][-1]) - sum(B[k][l] * sol[l] for l in range(k + 1, sz))) / B[k][
            k
        ]
    d = lcm(*(u.denominator for u in sol))
    z = [d * k for k in b.tolist()]
    for j, u in zip(frac, sol):
        z[j] = int(u * d)
    assert max(map(abs, z)) <= d
    assert (
        all(sum(t for t, coef in zip(z, row) if coef) == 0 for row in M.tolist())
        and np.isin(M, [0, 1]).all()
    )
    assert np.max(np.abs(zz - [t / d for t in z])) < 1e-7
    return z, d


def bounds(i, h, n, a, b):
    # The objective is the loss of shifting one expected query from a to b,
    # multiplied by n_a n_b. Evaluate only incumbent errors since other weights are fixed.
    low = F(0)
    high = F(0)
    for label in range(10):
        mask = (y == label) & (C[:, i] == 0)
        hh = h[mask]
        A = np.column_stack((np.eye(10, dtype=np.int64)[hh], Cext[mask]))
        v = ((hh == a) * n[b] - (hh == b) * n[a]) * Cext[mask, 80]
        if not np.any(v):
            continue
        r = linprog(
            -v.astype(float) / N,
            A_eq=A.T,
            b_eq=np.zeros(A.shape[1]),
            bounds=(-1, 1),
            method="highs-ds",
            options={"threads": 1},
        )
        assert r.success and max(abs(A.T @ r.x)) < 1e-7
        numer, denom = certify(A, r.x)
        low += F(sum(z * t for z, t in zip(numer, v.tolist())), denom)
        # Any rational dual coefficients give an exact upper bound by L1 residual.
        scale = 10**8
        beta = np.rint(-r.eqlin.marginals * N * scale)
        if max(abs(beta)) < 10**14:
            residual = v * scale - A @ beta.astype(np.int64)
        else:
            # Large dual coefficients can occur for nearly dependent active columns.
            residual = v * scale - A @ np.array([int(t) for t in beta], dtype=object)
        high += F(sum(map(abs, residual.tolist())), scale)
    assert 0 <= low <= high and high - low < F(1, 100)
    return low, high


def audit(i):
    rows, n, count, used, h = candidates(i)
    enriched = candidates(i, True)[0]
    # Every direction has a nonnegative worst-case margin with the nine counts.
    after_nine_unstable = any(
        2 * gap <= bound for _, typ, a, b, t, gap, bound in enriched
    )
    assert not after_nine_unstable, "Insufficient bound for the nine-count release"
    grid = [F(1, 10), F(1, 4), F(1, 2)]
    failures = [False] * len(grid)
    best = F(0)
    example = None
    tests = 0
    for _, typ, a, b, t, gap, box in rows:
        if 2 * gap >= box:
            continue
        assert typ == "where" and t == 80
        lo, hi = bounds(i, h, n, a, b)
        tests += 1
        for k, delta in enumerate(grid):
            if gap < delta * lo:
                failures[k] = True
            else:
                assert gap >= delta * hi, "inconclusive, inspect before reporting"
        m = min(int(used[a]), int(n[b] - used[b]))
        pp_factor = F(100 * m, int(n[a]) * int(n[b]) * N)
        center = pp_factor * gap
        radius = pp_factor * lo / 2
        # This is a lower bound against ANY common policy, not the exact regret.
        lb = (radius - center) / 2
        if lb > best:
            best = lb
            example = dict(
                source=int(a),
                target=int(b),
                calls=m,
                center_pp=float(center),
                minus_pp=float(center - radius),
                plus_pp=float(center + radius),
            )
    assert failures[-1] == (best > 0)
    return dict(
        incumbent=i,
        tests=tests,
        unstable=failures,
        lb_pp=float(best),
        example=example,
        after_nine_unstable=after_nine_unstable,
    )


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "data": {
                    p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in sorted(Path("scratch/v9_cifar10_data").glob("*.npy"))
                },
                "expanded_partner_index": int(extra),
                "delta": [0.10, 0.25, 0.50],
            }
        ),
        flush=True,
    )
    results = []
    import sys

    if len(sys.argv) > 1:
        # Resume a partial copy, reusing only a contiguous, verified prefix.
        head, *data = map(json.loads, Path(sys.argv[1]).read_text().splitlines())
        assert head["data"] == {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path("scratch/v9_cifar10_data").glob("*.npy"))
        }
        assert [row["incumbent"] for row in data] == list(range(len(data)))
        for row in data:
            print(json.dumps(row), flush=True)
        results.extend(data)
    for i in range(len(results), 80):
        record = audit(i)
        print(json.dumps(record), flush=True)
        results.append(record)
    print(
        json.dumps(
            dict(
                total_tests=sum(r["tests"] for r in results),
                counts=np.array([r["unstable"] for r in results]).sum(0).tolist(),
                common_at_half=[
                    r["incumbent"] for r in results if not r["unstable"][-1]
                ],
                mean_lb_pp=float(np.mean([r["lb_pp"] for r in results])),
                after_nine_count=sum(r["after_nine_unstable"] for r in results),
            )
        )
    )
