"""Reproduce a post-hoc leaderboard audit. Python standard library only."""

import datetime as dt
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from fractions import Fraction as F
from itertools import combinations, permutations
from pathlib import Path
from statistics import mean

from verify_v13_lcb_codec import encode, decode, route, assignment_bounds, read_printed

DIGEST = "17f9a1d69e3f6290fc8b967a4dd13fbb46e34dd05716fdee793780a1cfadd0c1"
# Check the downloaded file against the recorded snapshot.
path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("performances_generation.json")
raw = path.read_bytes()
assert hashlib.sha256(raw).hexdigest() == DIGEST
data = json.loads(raw)
models = sorted({row["model"] for row in data["performances"]})
I = models.index("GPT-4O-mini-2024-07-18")
J = models.index("O4-Mini (High)")
M = len(models)
ids = list(range(M))
rows = {}
for r in data["performances"]:
    date = dt.datetime.fromtimestamp(r["date"] / 1000, dt.timezone.utc).date()
    k = (date, r["platform"], r["difficulty"], r["question_id"])
    x = rows.setdefault(k, [None] * M)
    i = models.index(r["model"])
    # All scores are percentages in this snapshot. Use integer score units.
    assert x[i] is None and abs(round(r["pass@1"] * 100) - r["pass@1"] * 100) < 1e-7
    x[i] = round(r["pass@1"] * 100)
assert M == 28 and len(rows) == 1055 and len({k[3] for k in rows}) == 1055
assert all(None not in v for v in rows.values())
keys = sorted(rows)


def month(k):
    return str(k[0])[:7]


def group(ks, f):
    d = defaultdict(list)
    for k in ks:
        d[f(k)].append(k)
    return d


def family(k):
    _, p, _, q = k
    return (p, q[:3], q[-1]) if p == "atcoder" else (p,)


def hard(k):
    return k[2] == "hard"


seen = {family(k) for k in keys if month(k) < "2024-08" and hard(k)}


def A(k):
    return family(k) in seen


def cell(k):
    return ("A" if A(k) else "B") if hard(k) else k[2]


def gain(k):
    return (rows[k][J] - rows[k][I]) / 100


aug = [k for k in keys if month(k) == "2024-08" and hard(k)]
later = [k for k in keys if month(k) > "2024-08" and hard(k)]
assert len(aug) == 26 and len(later) == 177
assert {family(k) for k in aug + later if not A(k)} == {
    ("atcoder", "abc", "g"),
    *(("atcoder", "arc", l) for l in "abcde"),
}
assert all(rows[k][I] == 0 and rows[k][J] in [0, 10000] for k in aug)
assert [sum(A(k) == a for k in aug) for a in (True, False)] == [13, 13]
assert [sum(rows[k][J] // 10000 for k in aug if A(k) == a) for a in (True, False)] == [
    12,
    2,
]


def certificate():
    # Keep all vectors intact. Only their assignment to the hidden groups varies.
    partitions = [aug, list(group(aug, lambda k: k[1]).values())]
    out = {}
    for name, parts in zip(
        ["dashboard", "plus_platform"], [[partitions[0]], partitions[1]]
    ):
        b = assignment_bounds(
            [(sum(map(A, v)), [rows[k][J] // 10000 for k in v]) for v in parts], 13
        )
        out[name] = dict(
            zip(["min_A_minus_B", "max_A_minus_B", "regret", "calls_A"], map(str, b))
        )
    assert out["dashboard"]["regret"] == "3/13"
    assert out["plus_platform"]["regret"] == "15/104"
    # Any allowed window includes either all or none of the affected rows.
    marks = sorted(data["date_marks"])
    assert len(marks) == 25
    ts = {
        r["date"]
        for r in data["performances"]
        if r["question_id"] in {k[3] for k in aug}
    }
    count = 0
    for l, start in enumerate(marks):
        for end in marks[l:]:
            assert len({start <= t <= end for t in ts}) == 1
            count += 1
    out["date_intervals_including_equal_endpoints"] = count
    out["source_ids_assigned_to_A_slots"] = {}
    for reverse in (False, True):
        src = sorted(aug, key=lambda k: rows[k][J], reverse=reverse)
        # A slots first. The multiset of 28-vectors at this difficulty is identical.
        slots = sorted(aug, key=A, reverse=True)
        mapping = dict(zip(slots, src))
        assert Counter(tuple(rows[k]) for k in aug) == Counter(
            tuple(rows[mapping[k]]) for k in aug
        )
        assert (
            sum(rows[mapping[k]][J] for k in slots[:13])
            == (13 if reverse else 1) * 10000
        )
        out["source_ids_assigned_to_A_slots"][str(13 if reverse else 1)] = [
            k[3] for k in src[:13]
        ]
    return out


def contrast(ks, m):
    a = [rows[k][m] for k in ks if A(k)]
    b = [rows[k][m] for k in ks if not A(k)]
    return F(sum(a), len(a)) - F(sum(b), len(b))


def codec_check():
    for n in range(1, 7):
        for perm in permutations(range(n)):
            assert tuple(decode(encode(perm), n)) == perm
    c = [contrast(aug, m) for m in ids]
    code = encode(c)
    rank = decode(code, M)
    checks = 0
    for i, j in permutations(ids, 2):
        for b in range(27):
            x, y = route(rank, i, j, 13, 13, b)
            assert x + y == b and x * (c[j] - c[i]) == max(
                z * (c[j] - c[i]) for z in (max(0, b - 13), min(13, b))
            )
            checks += 1
    return dict(
        models=models,
        code=str(code),
        bits=(math.factorial(M) - 1).bit_length(),
        checks=checks,
        direction="A" if rank[J] > rank[I] else "B",
    )


def priority(ks, score):
    left = len(ks) / 2
    p = {}
    for _, block in sorted(
        group(ks, lambda k: round(score[k], 10)).items(), reverse=True
    ):
        take = min(len(block), left)
        p.update(dict.fromkeys(block, take / len(block)))
        left -= take
    assert abs(sum(p.values()) - len(ks) / 2) < 1e-8
    return p


def fit(train, fn):
    return {h: mean(map(gain, v)) for h, v in group(train, fn).items()}


def overlap(train):
    # For fractional scores use independent draws from the empirical per-item rates.
    means = group(train, lambda k: k[2])
    table = {}
    for h, v in group(train, cell).items():
        d = means[v[0][2]]
        p = mean(rows[k][I] / 10000 for k in d)
        ph = mean(rows[k][I] / 10000 for k in v)
        q = mean(rows[k][J] / 10000 for k in d)
        both = mean(rows[k][I] * rows[k][J] / 100000000 for k in d)
        r1 = both / p if p else q
        r0 = (q - both) / (1 - p) if p < 1 else q
        table[h] = 100 * (ph * r1 + (1 - ph) * r0 - ph)
    return table


def estimators(train, test):
    rules = {
        "table": lambda k: k[2],
        "platform": lambda k: (k[2], k[1]),
        "repair": cell,
    }
    scores = {}
    for name, fn in rules.items():
        tab = fit(train, fn)
        scores[name] = {k: tab[fn(k)] for k in test}
    ov = overlap(train)
    scores["overlap"] = {k: ov[cell(k)] for k in test}
    scores["risk"] = {
        k: -mean(rows[l][I] for l in train if cell(l) == cell(k)) for k in test
    }
    # A fixed metadata heuristic that spends on familiar Hard, Medium, new Hard, Easy.
    scores["simple"] = {
        k: {"A": 3, "medium": 2, "B": 1, "easy": 0}[cell(k)] for k in test
    }
    return scores


def evaluate(ks, scores):
    base = mean(rows[k][I] / 100 for k in ks)
    ret = {}
    for name, v in scores.items():
        prob = priority(ks, v)
        ret[name] = base + mean(prob[k] * gain(k) for k in ks)
    table = fit(ks, lambda k: k[2])
    prob = priority(ks, {k: table[k[2]] for k in ks})
    ret["oracle_difficulty"] = base + mean(prob[k] * gain(k) for k in ks)
    return ret


def jackknife(ks, calc, cluster):
    est = calc(ks)
    val = [
        calc([k for k in ks if cluster(k) != h]) for h in sorted(set(map(cluster, ks)))
    ]
    n = len(val)

    # Paired delete-one-block SE, with quota recomputed. Approximate normal intervals.
    def summarize(k):
        center = mean(y[k] for y in val)
        se = math.sqrt((n - 1) / n * sum((y[k] - center) ** 2 for y in val))
        return [round(z, 4) for z in (est[k], est[k] - 1.96 * se, est[k] + 1.96 * se)]

    return {"clusters": n, **{k: summarize(k) for k in est}}


def week(k):
    # Wednesday through Tuesday keeps weekend contests with Monday UTC timestamps.
    return (k[0] - dt.date(2024, 8, 28)).days // 7


def replay(train, test):
    scores = estimators(train, test)

    def diff(ks):
        v = evaluate(ks, scores)
        return {k: v["repair"] - s for k, s in v.items() if k != "repair"}

    return dict(
        n_fit=len(train),
        n_test=len(test),
        pass_at_1={k: round(v, 4) for k, v in evaluate(test, scores).items()},
        by_date=jackknife(test, diff, lambda k: k[0]),
        by_week=jackknife(test, diff, week),
        expected_calls={
            s: {h: round(sum(p[k] for k in v), 5) for h, v in group(test, cell).items()}
            for s, q in scores.items()
            for p in [priority(test, q)]
        },
    )


def panel():
    # At half quota the improvement relative to uniform is invariant to pair orientation.
    a = [contrast(aug, m) for m in ids]
    mu = [sum(rows[k][m] for k in aug) for m in ids]
    rank = decode(encode(a), M)
    pairs = list(combinations(ids, 2))

    def sign(x):
        return (x > 0) - (x < 0)

    def values(ks):
        b = [float(contrast(ks, m)) / 100 for m in ids]
        t = sum(map(A, ks))
        w = min(t, len(ks) - t) / (2 * len(ks))
        return {
            name: [w * sign(s[j] - s[i]) * (b[j] - b[i]) for i, j in pairs]
            for name, s in [
                ("repair_share_ties", a),
                ("codec_break_ties", rank),
                ("mean_order", mu),
                ("oracle", b),
            ]
        }

    def compare(ks):
        v = values(ks)
        return {
            "repair_vs_uniform": mean(v["repair_share_ties"]),
            "codec_vs_uniform": mean(v["codec_break_ties"]),
            "repair_vs_mean": mean(v["repair_share_ties"]) - mean(v["mean_order"]),
            "codec_vs_mean": mean(v["codec_break_ties"]) - mean(v["mean_order"]),
        }

    return {
        "summary": {
            name: {
                "mean": round(mean(v), 5),
                "win_tie_loss": [sum(sign(x) == k for x in v) for k in (1, 0, -1)],
            }
            for name, v in values(later).items()
        },
        "by_date": jackknife(later, compare, lambda k: k[0]),
        "by_week": jackknife(later, compare, week),
    }


out = {
    "sha256": DIGEST,
    "certificate": certificate(),
    "codec": codec_check(),
    "pair_panel": panel(),
    "hard": replay(aug, later),
}
for label, cut in [("after_august", "2024-09"), ("calendar_2025", "2025-01")]:
    out[label] = replay(
        [k for k in keys if month(k) < cut], [k for k in keys if month(k) >= cut]
    )
out["group_totals"] = {
    name: {
        h: [
            len(v),
            sum(rows[k][I] for k in v) / 10000,
            sum(rows[k][J] for k in v) / 10000,
        ]
        for h, v in group(ks, cell).items()
    }
    for name, ks in [
        ("august_hard", aug),
        ("later_hard", later),
        ("through_august", [k for k in keys if month(k) < "2024-09"]),
        ("after_august", [k for k in keys if month(k) >= "2024-09"]),
    ]
}


def link_test(train, test):
    # The four-cell case at 50% quota. Only the August Hard block is relinked.
    # All rates use probabilities. Compute with rational arithmetic.
    kg = group(train, cell)

    def count(h):
        return sum(F(rows[k][J] - rows[k][I], 10000) for k in kg[h])

    a, b, m, e = map(count, ("A", "B", "medium", "easy"))
    assert (a, b, m, e) == (F(1297, 10), 3, F(1713, 10), F(398, 10))
    assert sum(rows[k][I] for k in kg["B"]) == 0 and all(
        rows[k][J] in (0, 10000) for k in kg["B"]
    )
    price = m / len(kg["medium"])
    # Even 0..2x reweighting with every cell mass and difficulty total fixed
    # leaves A above Medium and B below it. Easy is below Medium as well.
    assert (a - b) / 165 > price > max(2 * b / 14, e / 228)
    # The one non-August B item is a win. Endpoints 1 and 13 are attainable in August.
    min_b, max_b = F(2, 14), F(14, 14)
    assert (a + b - 14) / 165 > price
    L, U = price - min_b, max_b - price
    assert L > 0 and U > 0
    cert = {}
    for name, ks in [("fit", train), ("later_mix_only", test)]:
        cnt = Counter(map(cell, ks))
        budget = F(len(ks), 2)
        assert cnt["A"] + cnt["B"] < budget < cnt["A"] + cnt["medium"]
        R = F(cnt["B"], len(ks)) * L * U / (L + U)
        cert[name] = {"R": str(R), "pp": round(float(100 * R), 6), "masses": dict(cnt)}
    return cert


def slider():
    # First prefix ending at a slider mark that includes all of August 2024.
    train = [k for k in keys if str(k[0]) <= "2024-09-01"]
    test = [k for k in keys if str(k[0]) > "2024-09-01"]
    counts = dict(Counter(map(cell, train)))
    from decimal import Decimal, ROUND_HALF_UP

    def display(v, i):
        value = Decimal(sum(rows[k][i] for k in v)) / Decimal(100 * len(v))
        return float(value.quantize(Decimal(".1"), rounding=ROUND_HALF_UP))

    shown = {
        h: [display(v, i) for i in (I, J)]
        for h, v in group(train, lambda k: k[2]).items()
    }
    b_total = sum(rows[k][J] - rows[k][I] for k in train if cell(k) == "B")
    coarse, repaired = read_printed(counts, shown, b_total)
    assert coarse == sorted(
        set(k[2] for k in train), key=fit(train, lambda k: k[2]).get, reverse=True
    )
    assert repaired == sorted(counts, key=fit(train, cell).get, reverse=True)
    ans = replay(train, test)
    ans["assignment_regret"] = link_test(train, test)
    ans.update(
        dict(
            train_counts=counts,
            printed=shown,
            signed_sum_in_hundredths_pp=b_total,
            coarse_priority=coarse,
            priority=repaired,
        )
    )
    return ans


out["inclusive_slider"] = slider()
print(json.dumps(out, indent=2, sort_keys=True))
