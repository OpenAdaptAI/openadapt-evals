"""Small exact checks for the mathematical proposals. Standard library only."""

from fractions import Fraction as F
from itertools import permutations, combinations
from math import factorial
import time

t0 = time.perf_counter()


def adaptive():
    # Divide all risks and charges by rho. Then 0 <= t <= 1.
    charges = [F(x, 12) for x in [1, 2, 3, 6, 12]]
    n = 0
    for size in range(1, 6):
        for seq in permutations(charges, size):
            for j in range(13):
                t = F(j, 12)
                v = t
                cost = 0
                for k, c in enumerate(seq):
                    cost += c * (v if k else 1)
                    v = min(v, max(0, t - c))
                gap = t - cost - v
                a, b = min(seq), max(seq)
                assert gap <= (1 - t) * max(0, min(t, b) - a) <= F(1, 4) * (1 - a / b)
                assert sum(seq) + v >= t
                n += 1
    for k in [F(1), F(3, 2), F(2), F(4), F(10), F(1000)]:
        d = F(1, 2)
        c = d / k
        e = d - c
        B = c + e * d
        assert B == (c + d) / 2 and d - B == (1 - 1 / k) / 4 == e / 2
    print(n, "penalized paths and six equality cases")


def word(gains, S):
    edges = []
    cost = [1, 2, 1, 2]
    for h, row in enumerate(gains):
        x, y = 0, 0
        while True:
            choices = [
                (F(row[j] - y, cost[j] - x), j) for j in S if cost[j] > x and row[j] > y
            ]
            if not choices:
                break
            slope, j = max(choices)
            assert sum(s == slope for s, k in choices) == 1
            x, y = cost[j], row[j]
            edges.append((slope, h, j))
    assert len(set(s for s, h, j in edges)) == len(edges)
    return [(h, j) for s, h, j in sorted(edges, reverse=True)]


def policies():
    # Each row is divided by 200. Scaling leaves the path unchanged.
    a = [[32, 39, 2, 3], [1, 5, 24, 32]]
    b = [[32, 41, 2, 3], [1, 5, 24, 32]]
    for size in [1, 2, 3]:
        for S in combinations(range(4), size):
            assert word(a, S) == word(b, S)
    p = word(a, range(4))
    q = word(b, range(4))
    assert p[:2] == q[:2] and p[2:] != q[2:]
    print("14 proper submenus identical. Full paths in zero-based indices", p, q)
    count = sum(factorial(10) // factorial(10 - k) * 79**k for k in range(11))
    assert (count - 1).bit_length() == 85
    print(count, "unit-price paths, 85 bits")


if __name__ == "__main__":
    adaptive()
    policies()
    print("seconds", time.perf_counter() - t0)
