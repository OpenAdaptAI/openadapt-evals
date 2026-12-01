"""The published paper headline counts stay internally consistent.

The ledgers the counts come from are not all public, so this test cannot
rebuild the file. It checks what a reader can check without them: every
percentage equals its own count over its own denominator, and the file carries
no paths, URLs or per-run rows.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_paper_headline_counts as builder  # noqa: E402

SUMMARY = builder.OUTPUT


def _ratios(node, where=""):
    if isinstance(node, dict):
        if set(node) == {"k", "n", "pct"}:
            yield where, node
            return
        for key, value in node.items():
            yield from _ratios(value, f"{where}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _ratios(value, f"{where}/{index}")


def test_every_percentage_matches_its_counts():
    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    ratios = list(_ratios(summary["results"]))
    assert ratios, "no {k, n, pct} ratios found"
    for where, ratio in ratios:
        assert 0 <= ratio["k"] <= ratio["n"], where
        assert ratio["pct"] == builder.pct(ratio["k"], ratio["n"]), where


def test_half_up_rounding():
    assert builder.pct(9, 16) == 56.3
    assert builder.pct(3, 16) == 18.8
    assert builder.pct(42, 64) == 65.6


def test_exact_mcnemar():
    assert builder.mcnemar_p(30, 0) == 1.86e-09
    assert builder.mcnemar_p(0, 0) == 1.0


def test_file_is_canonical_and_carries_no_paths():
    text = SUMMARY.read_text(encoding="utf-8")
    assert text == builder.render(json.loads(text))
    for marker in ("/Users/", "/home/", "http://", "https://", "C:\\"):
        assert marker not in text
    summary = json.loads(text)
    assert sorted(summary["inputs"]) == sorted(builder.LEDGERS)
    for entry in summary["inputs"].values():
        assert len(entry["sha256"]) == 64


def test_desktop_dimming_geometry():
    import measure_desktop_dim_share as dim
    from PIL import Image

    frame = Image.new("RGB", (1920, 1080), (0, 0, 0))
    # No click: only a border is dimmed.
    assert round(dim.dimmed_share(frame, None), 4) == 0.0979
    # A click in the middle keeps a 921 x 561 box bright.
    assert round(dim.dimmed_share(frame, (960, 540)), 4) == round(1 - 921 * 561 / (1920 * 1080), 4)
