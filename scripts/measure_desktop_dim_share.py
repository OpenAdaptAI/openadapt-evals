#!/usr/bin/env python3
"""Measure how much of each desktop frame the 2-frame verifier's dimming darkens.

The desktop verifier in arXiv:2611.39728 (Veto-4B-r6) is shown a
[Dim(first frame) | Dim(last frame)] pair. ``dim_the_chrome`` below is copied
unchanged from the evaluation runner. On the last ("after") frame it keeps a box
around the final click at full brightness and dims everything else. On the first
("before") frame it keeps everything but a thin border. This script replays that
dimming on the exact frames the verifier saw for the 160 held-out OSWorld-Verified
runs, and reports the dimmed share of each frame.

Inputs, passed as paths:
  --archives DIR   the three xlangai/ubuntu_osworld_verified_trajs archives
                   (results_opus4p5_single_agent.zip, autoglm_15steps.zip,
                   results_agent_s2_o3_15steps.zip)
  --runs FILE      veto4b_r6_desktop_results.json, whose per_item_predictions
                   name the 160 runs by archive, app and task id
  --output FILE    per-run measurement JSON

Archives are read in place. Only each run's first and last screenshot,
result.txt and traj.jsonl are read, and nothing from an archive is executed or
written to disk. The output holds per-run shares and frame sizes, no pixels.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance

SCHEMA = "openadapt-evals.desktop-dim-share-runs.v1"

# --- copied unchanged from the evaluation runner --------------------------------

_COORD_RE = re.compile(
    r"(?:click|moveTo|doubleClick|rightClick|dragTo)\s*\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def _extract_last_xy(action_text: str, width: int, height: int) -> tuple[int, int] | None:
    m = _COORD_RE.search(action_text or "")
    if not m:
        return None
    x, y = float(m.group(1)), float(m.group(2))
    if x <= 1.0 and y <= 1.0:
        x, y = x * width, y * height
    return int(max(0, min(width - 1, x))), int(max(0, min(height - 1, y)))


def dim_the_chrome(img: Image.Image, last_xy: tuple[int, int] | None = None) -> Image.Image:
    rgb = img.convert("RGB")
    w, h = rgb.size
    dimmed = ImageEnhance.Brightness(rgb).enhance(0.25)
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    if last_xy is not None:
        cx, cy = last_xy
        hw, hh = max(320, int(w * 0.24)), max(240, int(h * 0.26))
        draw.rectangle(
            [max(72, cx - hw), max(32, cy - hh), min(w - 16, cx + hw), min(h - 16, cy + hh)],
            fill=255,
        )
    else:
        draw.rectangle([72, 32, max(73, w - 24), max(33, h - 24)], fill=255)
    return Image.composite(rgb, dimmed, mask)


# --------------------------------------------------------------------------------

_STEP_NUM_RE = re.compile(r"(\d+)")


def dimmed_share(img: Image.Image, last_xy: tuple[int, int] | None) -> float:
    """Fraction of pixels dim_the_chrome darkens, read from its own output.

    A pixel is dimmed when the output differs from the input, or when it is a
    pixel the output would have darkened but that is already black. To count
    both, the frame is replaced by a constant white image of the same size,
    which every dimmed pixel changes.
    """
    white = Image.new("RGB", img.size, (255, 255, 255))
    out = np.asarray(dim_the_chrome(white, last_xy))
    return float(np.mean(np.any(out != 255, axis=2)))


def index_archive(zf: zipfile.ZipFile) -> dict[str, dict]:
    """Same episode grouping as the runner's _load_strict_app_split."""
    episodes: dict[str, dict] = {}
    for name in zf.namelist():
        if name.endswith("/"):
            continue
        parts = name.split("/")
        if len(parts) < 3:
            continue
        base = parts[-1]
        ep_dir = "/".join(parts[:-1])
        slot = episodes.setdefault(ep_dir, {"pngs": [], "traj": None, "result": None})
        if base == "result.txt":
            slot["result"] = name
        elif base == "traj.jsonl":
            slot["traj"] = name
        elif base.endswith(".png") and ("step_" in base or base[0].isdigit()):
            slot["pngs"].append(name)
    # The runner keeps only folders with a result.txt whose first line parses as
    # a float and at least 3 frames. This drops macOS resource-fork copies
    # (__MACOSX/...) that mirror real folders.
    kept = {}
    for ep_dir, info in episodes.items():
        if not info["result"] or len(info["pngs"]) < 3:
            continue
        try:
            first = zf.read(info["result"]).decode("utf-8", errors="ignore").strip().splitlines()[0]
            float(first.strip())
        except (ValueError, IndexError):
            continue
        kept[ep_dir] = info
    return kept


def read_actions(zf: zipfile.ZipFile, traj: str | None) -> list[str]:
    """Same action parsing as the runner (actions truncated to 220 chars)."""
    actions: list[str] = []
    if not traj:
        return actions
    for line in zf.read(traj).decode("utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        act = rec.get("action") or rec.get("response") or ""
        if isinstance(act, (list, dict)):
            act = json.dumps(act)
        actions.append(str(act)[:220])
    return actions


def measure(archives: Path, runs_path: Path) -> dict:
    runs = json.loads(runs_path.read_text(encoding="utf-8"))["per_item_predictions"]
    zips: dict[str, zipfile.ZipFile] = {}
    indexes: dict[str, dict[str, dict]] = {}
    archive_sha: dict[str, str] = {}
    for name in sorted({run["archive"] for run in runs}):
        path = archives / name
        archive_sha[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        zips[name] = zipfile.ZipFile(path, "r")
        indexes[name] = index_archive(zips[name])

    rows = []
    for run in sorted(runs, key=lambda r: r["idx"]):
        zf = zips[run["archive"]]
        matches = [
            ep_dir
            for ep_dir in indexes[run["archive"]]
            if ep_dir.split("/")[-1] == run["task_id"]
            and ep_dir.split("/")[-2] == run["app_domain"]
        ]
        if len(matches) != 1:
            raise SystemExit(f"run {run['idx']}: {len(matches)} episode folders match")
        info = indexes[run["archive"]][matches[0]]
        pngs = sorted(
            info["pngs"],
            key=lambda p: [int(x) for x in _STEP_NUM_RE.findall(p.split("/")[-1])] or [0],
        )
        if len(pngs) != run["n_steps"]:
            raise SystemExit(f"run {run['idx']}: {len(pngs)} frames, ledger says {run['n_steps']}")
        score = float(
            zf.read(info["result"]).decode("utf-8", errors="ignore").strip().splitlines()[0]
        )
        if score != run["ground_truth_score"]:
            raise SystemExit(f"run {run['idx']}: score {score} != {run['ground_truth_score']}")
        actions = read_actions(zf, info["traj"])
        before = Image.open(BytesIO(zf.read(pngs[0])))
        after = Image.open(BytesIO(zf.read(pngs[-1])))
        last_act = actions[-1] if actions else "DONE"
        click_text = actions[-2] if len(actions) >= 2 else last_act
        last_xy = _extract_last_xy(click_text, after.width, after.height)
        rows.append(
            {
                "idx": run["idx"],
                "archive": run["archive"],
                "app": run["app_domain"],
                "task_id": run["task_id"],
                "is_failure": run["is_failure"],
                "before_size": list(before.size),
                "after_size": list(after.size),
                "after_has_click": last_xy is not None,
                "before_dimmed_share": round(dimmed_share(before, None), 6),
                "after_dimmed_share": round(dimmed_share(after, last_xy), 6),
            }
        )
    return {
        "schema": SCHEMA,
        "dataset": "xlangai/ubuntu_osworld_verified_trajs",
        "archives_sha256": archive_sha,
        "runs_ledger": runs_path.name,
        "runs_ledger_sha256": hashlib.sha256(runs_path.read_bytes()).hexdigest(),
        "runs": rows,
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = measure(args.archives, args.runs)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(result['runs'])} runs to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
