"""Independently verify the incumbent 14 example using only the standard library.
Read archived integer NPY arrays in their original order. No optimizer imports.
"""

import ast
import json
import struct
import sys
from collections import Counter
from fractions import Fraction as F
from pathlib import Path

if not __debug__:
    raise RuntimeError("Please run without -O")


def column(pool, kind, j):
    path = Path("scratch/v9_cifar10_data") / ("cifar10_" + pool + "__" + kind + ".npy")
    with path.open("rb") as f:
        assert f.read(8) == b"\x93NUMPY\x01\x00"
        size = struct.unpack("<H", f.read(2))[0]
        header = ast.literal_eval(f.read(size).decode("latin1"))
        assert header["descr"] == "<i8"
        if kind == "predictions":
            assert (
                header["fortran_order"]
                and header["shape"] == (10000, 80)
                and 0 <= j < 80
            )
        else:
            assert j == 0 and header["shape"] == (10000, 1)
        f.seek((j * 10000 + 2000) * 8, 1)
        data = struct.unpack("<8000q", f.read(8000 * 8))
        assert min(data) >= 0 and max(data) <= 9
        return data


spec = json.loads(Path(sys.argv[1]).read_text())
assert (spec["incumbent"], spec["extra"], spec["start"], spec["delta"]) == (
    14,
    79,
    2000,
    "1/2",
)
y = column("4070", "oracle", 0)
assert y == column("5592", "oracle", 0)
h = column("4070", "predictions", 14)
right = [int(x == t) for x, t in zip(h, y)]
n = Counter(h)
assert len(n) == 10
# One signed vector on the incumbent errors for each true class, in archive order.
blocks = spec["by_true_class_on_errors"]
assert len(blocks) == 10
rows = [[k for k in range(8000) if y[k] == a and not right[k]] for a in range(10)]
z = [F(0)] * 8000
for block, ids in zip(blocks, rows):
    num, den = block["numerator"], block["denominator"]
    assert type(den) is int and den > 0 and len(num) == len(ids)
    assert all(type(v) is int and abs(v) <= den for v in num)
    total = Counter()
    for k, v in zip(ids, num):
        total[h[k]] += v
        z[k] = F(v, den)
    assert not any(total.values())
# Each (true class, predicted class) total is unchanged, including correct rows.
assert sum(z) == 0 and max(map(abs, z)) <= 1
# The training accuracy winner from the additional archive must be column 79.
rank = [
    sum(x == t for x, t in zip(column("5592", "predictions", j), y)) for j in range(80)
]
assert rank.index(max(rank)) == 79
gains = []
for j in range(81):
    if j == 14:
        continue
    p = (
        column("4070", "predictions", j)
        if j < 80
        else column("5592", "predictions", 79)
    )
    c = [int(x == t) for x, t in zip(p, y)]
    for block, ids in zip(blocks, rows):
        assert sum(v * c[k] for v, k in zip(block["numerator"], ids)) == 0
    # Every incumbent-partner correctness overlap by true class agrees at both signs.
    g = Counter()
    for k in range(8000):
        g[h[k]] += c[k] - right[k]
    gains.append([F(g[a], n[a]) for a in range(10)])
strong = c
A = [0, 0, 458, 818, 1019, 382, 0, 1323, 0, 0]
B = A.copy()
B[7] -= 617
B[5] += 617
for calls in (A, B):
    assert sum(calls) == 4000 and all(0 <= calls[a] <= n[a] for a in range(10))
# Directly prove A optimal at the midpoint against all partners and reallocations.
cut = gains[-1][5]
assert cut > 0
for a in range(10):
    if A[a] > 0:
        assert gains[-1][a] == max(g[a] for g in gains) and gains[-1][a] >= cut
    if A[a] < n[a]:
        assert max(g[a] for g in gains) <= cut
# Directly score A minus B. Cell masses and hence spend do not change.
diff = [F((A[h[k]] - B[h[k]]) * (strong[k] - right[k]), n[h[k]]) for k in range(8000)]
gap = [
    sum((1 + sign * zz / 2) * v for zz, v in zip(z, diff)) / 80 for sign in (-1, 0, 1)
]
assert gap[0] < F(-6247, 10000) and gap[2] > F(626, 1000) and sum(gap) == 3 * gap[1]
assert -gap[0] / 2 > F(31239, 100000)
print("All report moments and both expected call counts verified.")
print("A minus B, in percentage points", *[float(x) for x in gap])
print("Any one policy has worst-case regret at least", float(-gap[0] / 2), "pp")
