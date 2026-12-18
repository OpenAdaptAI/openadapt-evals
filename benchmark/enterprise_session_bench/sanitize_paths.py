"""Rewrite workstation paths in run ledgers to paths relative to this folder.

The ledgers were written on one workstation and record absolute paths: judge
screenshots, harness file hashes keyed by path, and the checkout the wrapper was
imported from. This script rewrites those prefixes and nothing else, so every
count, hash value and commit SHA in a ledger is unchanged.

    python sanitize_paths.py FILE [FILE ...]          # rewrite in place
    python sanitize_paths.py --check FILE [FILE ...]  # exit 1 if any file would change

The sha256 of each published file before and after rewriting is listed in
``docs/eval_results/screenshots_are_not_state/esb_ledger_manifest.json``.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_HOME = r"/Users/[^/\s\"']+"

# Ordered: the more specific prefix must be rewritten before the general one.
RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(_HOME + r"/oa/scratch/live-benchmarks/unified-v11-campaign/regime3/runs/"),
     "regime3/runs/"),
    (re.compile(_HOME + r"/oa/scratch/live-benchmarks/unified-v11-campaign/"), ""),
    (re.compile(_HOME + r"/oa/scratch/live-benchmarks/(enterprise-session-bench|icml-2027-wave2)/"),
     "esb/"),
    (re.compile(_HOME + r"/oa/worktrees/[^/\s\"']+/experiments/unified-v11-campaign-2026-11/"),
     "fault_d_v4_obsv2/"),
    (re.compile(_HOME + r"/oa/worktrees/"), "worktrees/"),
    (re.compile(_HOME + r"/oa/scratch/live-benchmarks"), "."),
    (re.compile(_HOME + r"/\.local/bin/"), ""),
    (re.compile(r"experiments/unified-v11-campaign-2026-11/"), ""),
]


def sanitize(text: str) -> str:
    for pattern, replacement in RULES:
        text = pattern.sub(replacement, text)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    changed = []
    for path in args.files:
        before = path.read_text(encoding="utf-8")
        after = sanitize(before)
        if after != before:
            changed.append(path)
            if not args.check:
                path.write_text(after, encoding="utf-8")
    for path in changed:
        print(f"{'would rewrite' if args.check else 'rewrote'} {path}")
    return 1 if (args.check and changed) else 0


if __name__ == "__main__":
    sys.exit(main())
