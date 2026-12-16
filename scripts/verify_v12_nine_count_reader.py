"""Read one JSON report per line. Pure Python. No access to labels or paired outcomes."""

from fractions import Fraction
import json
import sys


def route(report):
    cells = report["confusion_by_prediction"]
    n = [sum(row) for row in cells]
    successes = report["partner_correct_first_nine"]
    if len(cells) != 10 or len(successes) != 9 or not all(n):
        raise ValueError("Expected ten positive-mass predicted classes and nine counts")
    successes = successes + [report["partner_total_correct"] - sum(successes)]
    if any(not 0 <= s <= m for s, m in zip(successes, n)):
        raise ValueError("Partner counts are inconsistent")
    gains = [Fraction(s - cells[h][h], n[h]) for h, s in enumerate(successes)]
    capacity = report.get("batch_counts", n)
    left = Fraction(sum(capacity), 2)
    allocation = [0] * len(n)
    for h in sorted(range(10), key=lambda h: -gains[h]):
        if gains[h] <= 0 or left == 0:
            break
        take = min(left, capacity[h])
        allocation[h] = int(take) if take == int(take) else float(take)
        left -= take
    return dict(partner=report["partner"], expected_calls_by_class=allocation)


if __name__ == "__main__":
    for line in sys.stdin:
        print(json.dumps(route(json.loads(line))))
