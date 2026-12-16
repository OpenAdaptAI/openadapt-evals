"""A two-group exact-quota report for fixed model pairs. No item log at decode."""

from math import factorial
from fractions import Fraction as F


def encode(contrasts):
    """Return the rank of one compatible permutation. IDs must have a shared order."""
    pool = list(range(len(contrasts)))
    code = 0
    for m in sorted(pool, key=contrasts.__getitem__):
        code = code * len(pool) + pool.index(m)
        pool.remove(m)
    return code


def decode(code, n):
    if not 0 <= code < factorial(n):
        raise ValueError("invalid permutation")
    pool = list(range(n))
    rank = [None] * n
    for t in range(n):
        i, code = divmod(code, factorial(len(pool) - 1))
        rank[pool.pop(i)] = t
    return rank


def route(rank, incumbent, partner, a, b, budget):
    """Expected numbers of replacements. First group gets priority iff contrast rises."""
    if not (a > 0 and b > 0 and 0 <= budget <= a + b):
        raise ValueError("invalid group sizes or quota")
    first = min(a, budget) if rank[partner] > rank[incumbent] else max(0, budget - b)
    return first, budget - first


def assignment_bounds(strata, budget):
    """Each stratum contains (number of A slots, list of row gains).
    Return exact endpoints of A minus B mean gain, minimax regret and
    optimal number of calls to A. Strata can fix individual incumbent scores.
    """
    a = n = lo = hi = total = 0
    for count, gains in strata:
        v = sorted(map(F, gains))
        if not 0 <= count <= len(v):
            raise ValueError("invalid A count")
        a += count
        n += len(v)
        total += sum(v)
        lo += sum(v[:count])
        hi += sum(v[len(v) - count :])
    b = n - a
    if not (a > 0 and b > 0 and 0 <= budget <= n):
        raise ValueError("invalid groups or quota")

    def gap(s):
        return F(s, a) - F(total - s, b)

    low, high = gap(lo), gap(hi)
    left, right = max(0, budget - b), min(budget, a)
    l, u = max(0, -low), max(0, high)
    x = left if not u else left + (right - left) * u / (l + u)
    regret = max(l * (x - left), u * (right - x)) / n
    return low, high, regret, x


def read_printed(counts, shown, b_total):
    """Turn only the two printed rows, metadata counts and one signed sum into priorities.
    Scores use pp. The signed total is an integer in hundredths of a point.
    """
    coarse = {d: pair[1] - pair[0] for d, pair in shown.items()}
    g = {
        "easy": coarse["easy"],
        "medium": coarse["medium"],
        "B": b_total / 100 / counts["B"],
    }
    n = counts["A"] + counts["B"]
    g["A"] = (coarse["hard"] * n - b_total / 100) / counts["A"]
    # Each displayed difference has rounding error at most 0.10 pp.
    err = {"A": 0.10 * n / counts["A"], "B": 0, "easy": 0.1, "medium": 0.1}

    def certified_order(x, r):
        order = sorted(x, key=x.get, reverse=True)
        if any(x[h] - r[h] <= x[j] + r[j] for h, j in zip(order, order[1:])):
            raise ValueError("printed precision does not fix the order")
        return order

    return certified_order(coarse, dict.fromkeys(coarse, 0.1)), certified_order(g, err)
