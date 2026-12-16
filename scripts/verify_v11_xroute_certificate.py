"""Upper certificate for every admissible reweighting of the specified training support."""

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
import time, re, json, hashlib, warnings
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.optimize import linprog, OptimizeWarning
from pathlib import Path

warnings.filterwarnings(
    "ignore", category=OptimizeWarning, message="Unrecognized options.*"
)
pa.set_cpu_count(1)
pa.set_io_thread_count(1)
start = time.perf_counter()
root = Path("worktrees/openadapt-evals--prism-desktop/docs/eval_results")


def arc(s):
    return json.loads(
        (
            root / ("icml2027_second_opinion_v8_xroutebench_" + s + "_dec2026.json")
        ).read_text()
    )


a = arc("release")
p = arc("verified_policies")
models = [a["incumbent"]] + a["partners"]
inds = {m: i for i, m in enumerate(models)}
prices = {
    r["model_name"]: (r["input_price_per_1m"], r["output_price_per_1m"])
    for r in a["prices"]
}
clusters = a["cluster_manifest"]
tasks = a["tasks"]
ids = sorted(clusters)
m = len(ids)
idx = {d: i for i, d in enumerate(ids)}


def flag(t, s):
    if not s.strip():
        return 0
    if t in ["human_eval", "mbpp"]:
        u = "[Done]" in s and "```" not in s
    elif t == "gsm8k":
        u = any(k in s[-100:].lower() for k in ("**", "answer", "\\boxed", "therefore"))
    elif t in ["math", "aime_2020_2024"]:
        u = "\\boxed" in s
    else:
        u = bool(re.search(r"\([A-J]\)", s))
    return 1 + int(u)


h = np.full(m, -1, dtype=int)
C = np.full((m, 18), -1.0)
cost = np.zeros_like(C)
from fractions import Fraction

tariff = {
    key: tuple(Fraction(str(value)) * 100 for value in vals)
    for key, vals in prices.items()
}
assert all(x.denominator == 1 for vals in tariff.values() for x in vals)
tariff = {key: tuple(map(int, vals)) for key, vals in tariff.items()}
rawcent = np.zeros_like(C, dtype=np.int64)
pf = pq.ParquetFile(
    "scratch/second_opinion_empirical_20261215/data/train.parquet", pre_buffer=False
)
for batch in pf.iter_batches(
    batch_size=512,
    columns=[
        "task_name",
        "query",
        "model_name",
        "response",
        "performance",
        "input_tokens",
        "output_tokens",
    ],
    use_threads=False,
):
    for row in batch.to_pylist():
        d = hashlib.sha256(row["query"].encode()).hexdigest()
        if d not in idx:
            continue
        i = idx[d]
        name = row["model_name"]
        j = inds[name]
        pin, pout = prices[name]
        assert C[i, j] == -1
        C[i, j] = row["performance"]
        cost[i, j] = row["input_tokens"] * pin + row["output_tokens"] * pout
        ci, co = tariff[name]
        ti, to = row["input_tokens"], row["output_tokens"]
        assert ti == int(ti) and to == int(to) and 0 <= ti < 10**7 and 0 <= to < 10**7
        rawcent[i, j] = ci * int(ti) + co * int(to)
        if j == 0:
            h[i] = 3 * tasks.index(row["task_name"]) + flag(
                row["task_name"], row["response"]
            )
H = np.eye(36)[h]
D = C[:, 1:] - C[:, 0:1]
n = H.sum(0)
assert (
    np.array_equal(n, a["counts"])
    and np.array_equal(H.T @ C, a["correct"])
    and np.isin(C, [0, 1]).all()
)
c = H.T @ cost[:, 1:]
assert np.max(abs(c - n[:, None] * a["price"])) < 1e-6
group = np.array([clusters[d] for d in ids])
freeze = np.bincount(group)[group] > 1
print(
    "rows",
    m,
    "duplicates frozen",
    freeze.sum(),
    "data verified",
    time.perf_counter() - start,
)


def lp(*args, **kw):
    r = linprog(*args, **kw, method="highs-ds", options={"threads": 1})
    assert r.success, r.message
    return r


M = np.kron(np.eye(36), np.ones((1, 17)))


def frontier(w, b):
    return (
        -lp(
            -(H.T @ (D * w[:, None])).ravel(),
            A_ub=np.vstack((M, c.ravel())),
            b_ub=np.r_[np.ones(36), m * b],
        ).fun
        / m
    )


# Rigorous upper bound for these fixed training rows and published price decimals.
# Convert to hundredths of a microdollar. The only randomization is in cell 25.
import math

Cint = C.astype(np.int64)
cent = rawcent
assert abs(cent - 100 * cost).max() < 1e-6
for name, pr in prices.items():
    assert all(float(t) * 100 == round(t * 100) for t in pr)
b = 20
tot = np.zeros((36, 18), dtype=np.int64)
np.add.at(tot, h, cent)
tot[:, 0] = 0
cap = 100 * b * m
qarchive = np.array(p["20"]["policies"]["aligned"])
q = np.column_stack([1 - qarchive.sum(1), qarchive])
assert np.flatnonzero(((q > 1e-6) & (q < 0.999999)).any(1)).tolist() == [25]
row = 25
j1, j2 = sorted(np.where(q[row] > 1e-6)[0].tolist(), key=lambda j: tot[row, j])
base = np.rint(q).astype(np.int64)
base[row] = 0
base[row, j1] = 1
den = int(tot[row, j2] - tot[row, j1])
left = cap - int((tot * base).sum())
assert 0 < left < den
Q = base * den
Q[row, j1] -= left
Q[row, j2] += left
assert den * cap < 2**60 and int(tot.sum()) * den < 2**60
assert (
    (Q >= 0).all()
    and (Q.sum(1) == den).all()
    and (Q * tot).sum() == cap * den
    and abs(Q / den - q).max() < 1e-10
)
scale = den * ((10**10 + den - 1) // den)
assert scale < 10**11
ref = (Q[h] * Cint).sum(1)
V = (den * Cint - ref[:, None]) * (scale // den)
assert abs(V).max() <= scale
U2 = np.zeros((36, 18), dtype=np.int64)
np.add.at(U2, h, 2 * V)
runs = 0
for g in range(12):
    sel = (h // 3 == g) & ~freeze
    U = H[sel, 3 * g : 3 * g + 3].astype(np.int64)
    A = np.column_stack(
        (
            U,
            Cint[sel],
            U * Cint[sel, :1],
            (U[:, :, None] * cent[sel, None, :]).reshape(len(U), -1),
            Cint[sel] * Cint[sel, :1],
        )
    )
    norm = np.maximum(np.max(abs(A), axis=0), 1)
    for cell in range(3 * g, 3 * g + 3):
        loc = h[sel] == cell
        if loc.sum() <= 1:
            continue  # Cell count alone fixes this row.
        T = loc[:, None] * V[sel]
        for j in range(18):
            if not np.any(T[:, j]):
                continue
            r = lp(
                -T[:, j] / scale,
                A_eq=(A / norm).T,
                b_eq=np.zeros(A.shape[1]),
                bounds=(-1, 1),
            )
            runs += 1
            # LP supplies a candidate vector. Every vector gives a valid upper bound.
            beta = np.rint(r.eqlin.marginals * scale / norm).astype(np.int64)
            bound = sum(int(t) * abs(int(w)) for t, w in zip(norm, beta)) + scale
            if bound * len(A) < 2**61:
                radius = int(abs(T[:, j] + A @ beta).sum())
            else:
                radius = sum(
                    abs(int(t) + sum(a * w for a, w in zip(row, beta.tolist())))
                    for row, t in zip(A.tolist(), T[:, j])
                )
            assert radius < 2**60
            U2[cell, j] += radius
u = U2 / (2 * scale)
ub = lp(
    -(u[:, 1:] - u[:, :1]).ravel(),
    A_ub=np.vstack((M, c.ravel())),
    b_ub=np.r_[np.ones(36), m * b],
)
# Any nonnegative shadow price bounds every feasible challenger, including stop.
L = max(0, round(-float(ub.ineqlin.marginals[-1]) * 2 * scale / 100))
num = L * cap + sum(
    max(int(z) - L * int(price) for z, price in zip(row, costrow))
    for row, costrow in zip(U2, tot)
)
div = 2 * scale * m
assert 0 <= 100000 * num < 338 * div
print(
    "integer upper certificate",
    num,
    "/",
    div,
    "=",
    100 * num / div,
    "pp, price",
    L,
    "scale",
    scale,
    "LPs",
    runs,
    "time",
    time.perf_counter() - start,
)
