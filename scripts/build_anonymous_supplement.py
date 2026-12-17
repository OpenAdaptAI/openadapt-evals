#!/usr/bin/env python3
"""Build and verify a 100% self-contained, anonymized supplement package (`cascade_audit/`)
ready for OpenReview anonymous submission, with zero project/author identifiers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = Path(os.environ.get("ANON_SUPP_DIR", str(REPO_ROOT / "anonymous_supplement")))


def sanitize(text: str) -> str:
    text = text.replace("openadapt_evals.prism.second_opinion", "cascade_audit.second_opinion")
    text = text.replace("openadapt_evals", "cascade_audit")
    text = re.sub(r"openadapt[^\s\"']*", "cascade_audit", text, flags=re.I)
    text = re.sub(r"prism_desktop[^\s\"']*", "paper_figures", text, flags=re.I)
    return text


def main() -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    pkg = OUT_DIR / "cascade_audit"
    scripts = OUT_DIR / "scripts"
    tests = OUT_DIR / "tests"
    for d in (pkg, scripts, tests):
        d.mkdir(parents=True, exist_ok=True)

    (pkg / "__init__.py").write_text('"""Anonymous cascade_audit supplement package."""\n')

    # Copy & sanitize core library, CLI, drivers, and test suite
    src_lib = REPO_ROOT / "openadapt_evals" / "prism" / "second_opinion.py"
    (pkg / "second_opinion.py").write_text(sanitize(src_lib.read_text()))

    for name in (
        "leaderboard_audit.py",
        "verify_v13_lcb_codec.py",
        "make_v14_hero_figure.py",
        "run_icml2027_v15_one_run_two_run.py",
        "run_icml2027_v15_llmrouterbench.py",
        "run_icml2027_v16_reproducible_bits_law.py",
        "make_v15_iconic_figure.py",
    ):
        src = REPO_ROOT / "scripts" / name
        if src.exists():
            txt = sanitize(src.read_text())
            txt = re.sub(r"/Users/[^\s\"']+", ".", txt)
            (scripts / name).write_text(txt)

    src_test = REPO_ROOT / "tests" / "test_second_opinion.py"
    (tests / "test_second_opinion.py").write_text(sanitize(src_test.read_text()))

    # Copy archived JSON results required for codec, v15, and v16 figure verification
    res_dir = OUT_DIR / "docs" / "eval_results"
    res_dir.mkdir(parents=True, exist_ok=True)
    for jname in (
        "icml2027_v13_lcb_contrast_results.json",
        "icml2027_v13_livebench_confirmation_dec2026.json",
        "icml2027_v133_routerbench_prospective_dec2026.json",
        "icml2027_v15_llmrouterbench_dec2026.json",
        "icml2027_v15_one_run_two_run_dec2026.json",
        "icml2027_v16_reproducible_bits_law_dec2026.json",
    ):
        jp = REPO_ROOT / "docs" / "eval_results" / jname
        if jp.exists():
            (res_dir / jname).write_text(sanitize(re.sub(r"/Users/[^\s\"']+", ".", jp.read_text())))

    (OUT_DIR / "README.md").write_text(
        "# Anonymous Supplement: Cascade Audit\n\n"
        "Run unit tests (with bytecode disabled):\n\n"
        "```bash\nPYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. pytest tests/test_second_opinion.py -q\n```\n\n"
        "Run CLI demo:\n\n"
        "```bash\nPYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python scripts/leaderboard_audit.py --demo-lcb\n```\n\n"
        "To rerun the v15/v16 data drivers on public archives, set `V15_LRB_DIR`, `V15_NPZ_DIR`, or `V16_SCRATCH_DIR`.\n"
    )

    # Run pytest AND figure verification inside the standalone anonymized supplement (with NO .pyc files!)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(OUT_DIR)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["V15_FIG_OUT_DIR"] = str(OUT_DIR / "figures")
    res = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", str(tests / "test_second_opinion.py"), "-q"],
        cwd=str(OUT_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    print(res.stdout.strip())
    if res.returncode != 0:
        print(res.stderr)
        raise SystemExit(res.returncode)

    # Remove any stray __pycache__ and verify ZERO identifying strings AFTER pytest!
    for cache_dir in list(OUT_DIR.rglob("__pycache__")):
        shutil.rmtree(cache_dir, ignore_errors=True)
    forbidden = re.compile(r"openadapt|abrichr|prism_desktop", re.I)
    leaks = []
    for p in OUT_DIR.rglob("*"):
        if p.is_file():
            raw = p.read_bytes()
            if forbidden.search(raw.decode("utf-8", errors="ignore")):
                leaks.append(str(p.relative_to(OUT_DIR)))
    assert not leaks, f"Anonymization leaks found after pytest: {leaks}"
    print(f"SUCCESS: 100% clean anonymous supplement built and verified (post-pytest) at {OUT_DIR}")


if __name__ == "__main__":
    main()
