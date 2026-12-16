"""A same-report pair on 8,000 CIFAR rows, with an exact feasible witness."""

# Private exploratory replay. No model calls, network, resampling or file outputs.
# Run from /Users/abrichr/oa. See README.md for the shared CPU wrapper.
import os

for key in (
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "OMP_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[key] = "1"
import numpy as np, time

start = time.perf_counter()


def read(t, k):
    return np.load(
        "scratch/v9_cifar10_data/cifar10_" + t + "__" + k + ".npy",
        mmap_mode="r",
        allow_pickle=False,
    )


y = read("4070", "oracle").reshape(-1)
P = read("4070", "predictions")
if P.shape == (80, 10000):
    P = P.T
assert (
    P.shape == (10000, 80)
    and P.min() >= 0
    and P.max() <= 9
    and np.all(y == read("5592", "oracle").reshape(-1))
)
print(P.shape, P.dtype, y.dtype)
C = (P == y[:, None]).astype(np.int8)
from scipy.optimize import linprog, OptimizeWarning
import warnings

warnings.filterwarnings(
    "ignore", category=OptimizeWarning, message="Unrecognized options.*"
)
i = 27
y = y[2000:]
h = P[2000:, i]
C = C[2000:].astype(float)
N = len(y)
H = np.eye(10)[h]
den = H.sum(0)


def router(w, alt=0):
    g = (H.T @ (w[:, None] * (C - C[:, i, None]))) / den[:, None]
    g[:, i] = -np.inf
    best = np.argsort(-g, axis=1, kind="stable")[:, alt]
    s = g.max(1)
    order = np.argsort(-s, kind="stable")
    q = np.zeros(10)
    q[order] = np.clip((N / 2 + den[order] - den[order].cumsum()) / den[order], 0, 1)
    score = C[:, i] + q[h] * (C[np.arange(N), best[h]] - C[:, i])
    return score, best, q


one = np.ones(N)
base, j, q = router(one)
alt, j2, _ = router(one, 1)
v = base - alt
print("best", j, "second", j2, "q", q, "quota", q @ den)
print("base", base.mean(), "runner", alt.mean(), "gap", 100 * v.mean())
from scipy.linalg import qr
from fractions import Fraction as F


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


# All 4,000 calls use the same cell schedule for these two policies.
# Verify the original optimum (quotas and rankings) using integer counts.
den_int = den.astype(int)
counts = (H.T @ C).astype(int)
order = sorted(
    range(10), key=lambda h: -F(int(counts[h, j[h]] - counts[h, i]), int(den_int[h]))
)
rem = N // 2
qq = []
for cell in range(10):
    ranking = sorted((r for r in range(80) if r != i), key=lambda r: -counts[cell, r])
    assert [j[cell], j2[cell]] == ranking[:2]
    qq.append(F(0))
for cell in order:
    n = int(den_int[cell])
    take = min(n, rem)
    rem -= take
    qq[cell] = F(take, n)
assert not rem and np.allclose(np.array(list(map(float, qq))), q)
vv = [qq[k] * int(row[j[k]] - row[j2[k]]) for k, row in zip(h, C)]
assert max(abs(float(t) - s) for t, s in zip(vv, v)) < 1e-12
center = sum(vv, F(0)) / N
radius = F(0)
z = np.zeros(N)
err = 0
dual = 0
t = time.perf_counter()
for g in range(10):
    a = (y == g) & (C[:, i] == 0)
    A = np.column_stack([H[a], C[a]])
    r = linprog(
        -v[a],
        A_eq=A.T,
        b_eq=np.zeros(A.shape[1]),
        bounds=(-1, 1),
        method="highs-ds",
        options={"threads": 1},
    )
    assert r.success
    coef, denom = certify(A, r.x)
    radius += sum(vv[k] * num for k, num in zip(np.flatnonzero(a), coef)) / (
        2 * denom * N
    )
    z[a] = r.x
    err = max(err, abs(A.T @ z[a]).max())
    dual += abs(v[a] + A @ r.eqlin.marginals).sum()
assert abs(v @ z - dual) < 1e-5
assert center - radius < F(-888, 100000) and center + radius > F(3406, 100000)
print(
    "Exact certificate on real rows, in pp",
    float(100 * (center - radius)),
    float(100 * (center + radius)),
    "any shared policy worst regret strictly above",
    0.444,
    "pp",
)
print(
    "max constraints err",
    err,
    "primal",
    v @ z,
    "dual",
    dual,
    "time",
    time.perf_counter() - t,
)
for delta in [0.1, 0.25, 0.5, 1.0]:
    vlist = []
    for sign in [1, -1]:
        w = one + sign * delta * z
        assert abs(H.T @ w - den).max() < 1e-6
        a, ja, qa = router(w)
        vlist.append(w @ a / N)
    print(
        delta,
        "interval",
        100 * np.array([v @ (one - delta * z), v @ (one + delta * z)]) / N,
        "optima",
        np.array(vlist) * 100,
        "Jensen pp",
        100 * (np.mean(vlist) - base.mean()),
    )
