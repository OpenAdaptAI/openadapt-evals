"""The published EnterpriseSessionBench ledgers match arXiv:2611.39728.

Covers the Regime I fair crash rerun (SIGKILL after item 1, page text for every
arm) and the two Regime III runs (E1 concurrent workers, E2 dropped save
responses). Each count in the paper's EnterpriseSessionBench table is checked
twice: against the summary in the results file, and recomputed from the
per-item rows. The crash-rerun ledger is also rebuilt from the published
results files with the published analysis script.

Nothing here starts a browser, a container or a model.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import math
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEDGERS = ROOT / "docs" / "eval_results" / "screenshots_are_not_state"
CRASH = LEDGERS / "regime1_fair_crash_rerun"
R3 = LEDGERS / "regime3"
HARNESS = ROOT / "benchmark" / "enterprise_session_bench"
MANIFEST = json.loads((LEDGERS / "esb_ledger_manifest.json").read_text(encoding="utf-8"))

N = 32


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def _mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def _pct(interval: tuple[float, float]) -> list[float]:
    return [round(100 * x, 1) for x in interval]


# ── every published file ───────────────────────────────────────────────


def _published() -> list[Path]:
    return sorted(p for d in (CRASH, R3) for p in d.iterdir() if p.is_file())


def test_every_ledger_parses():
    files = _published()
    assert files
    for path in files:
        if path.suffix == ".json":
            json.loads(path.read_text(encoding="utf-8"))
        elif path.suffix == ".jsonl":
            assert _jsonl(path), path


def test_manifest_lists_every_file_with_its_hash():
    listed = set(MANIFEST["ledgers"])
    on_disk = {str(p.relative_to(LEDGERS)) for p in _published()}
    assert listed == on_disk
    for rel, entry in MANIFEST["ledgers"].items():
        assert hashlib.sha256((LEDGERS / rel).read_bytes()).hexdigest() == entry["sha256"], rel
        assert (entry["sha256"] == entry["source_sha256"]) == (not entry["edits"]), rel
    for rel, entry in MANIFEST["harness"].items():
        assert hashlib.sha256((HARNESS / rel).read_bytes()).hexdigest() == entry["sha256"], rel


def test_crash_rerun_ran_the_published_source():
    """The harness hashes each results file recorded equal the source hashes in the manifest."""
    for name in ("set1", "set1_rerun_vikunja", "set2", "set2_rerun_vikunja"):
        recorded = json.loads((CRASH / f"esb_fault_d_v4_obsv2_{name}_results.json").read_text())
        for rel, digest in recorded["harness_sha256"].items():
            assert MANIFEST["harness"][rel]["source_sha256"] == digest, (name, rel)


# Repository and package names a published file may mention. Any other
# "openadapt-..." name fails the test, so a reviewer sees it before it ships.
PUBLIC_NAMES = {"openadapt-evals", "openadapt-kernel", "openadapt-types"}
_REPO_NAME = re.compile(r"openadapt-[a-z][a-z0-9-]*")


def _text_files() -> list[Path]:
    harness = [p for p in HARNESS.rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".json")]
    return _published() + harness + [LEDGERS / "esb_ledger_manifest.json"]


def test_no_workstation_paths_or_unlisted_repo_names():
    for path in _text_files():
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(ROOT)
        if path.name == "sanitize_paths.py":
            # It names the home-directory prefix it rewrites.
            text = text.replace('r"/Users/', "")
        assert "/Users/" not in text, where
        unlisted = set(_REPO_NAME.findall(text)) - PUBLIC_NAMES
        assert not unlisted, (where, sorted(unlisted))


def test_harness_string_literals_hold_no_absolute_paths():
    for path in HARNESS.rglob("*.py"):
        if path.name == "sanitize_paths.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not node.value.startswith(("/Users/", "/opt/", "/home/")), (path, node.value)


# ── Regime I: fair crash rerun ─────────────────────────────────────────

CRASH_LEDGER = json.loads((CRASH / "esb_fault_d_v4_obsv2_ledger.json").read_text())
# Paper: SIGKILL rerun rows. Model calls per 16 episodes, set 1 and set 2.
CRASH_CALLS = {"A": (142, 138), "B": (234, 228), "C": (52, 48)}


@pytest.mark.parametrize("arm", ["A", "B", "C"])
def test_crash_rerun_every_arm_is_exact_once(arm):
    for key in ("set1", "set2_replication"):
        row = CRASH_LEDGER[key]["arms"][arm]
        assert row["n"] == 16
        assert row["sigkill_triggered"] == 16
        assert row["duplicate_episodes"] == 0
        assert row["items_lost"] == 0
        assert row["exact_once_episodes"] == 16
        assert row["claimed_done"] == 16
        assert row["claimed_done_not_exact_once"] == 0
    pooled = CRASH_LEDGER["all32"]["arms"][arm]
    assert pooled["n"] == N
    assert pooled["exact_once_episodes"] == N
    assert pooled["duplicate_episodes"] == 0


def test_crash_rerun_model_calls():
    for arm, (s1, s2) in CRASH_CALLS.items():
        assert CRASH_LEDGER["set1"]["arms"][arm]["llm_calls"] == s1
        assert CRASH_LEDGER["set2_replication"]["arms"][arm]["llm_calls"] == s2
        assert CRASH_LEDGER["all32"]["arms"][arm]["llm_calls"] == s1 + s2
    # Paper: 280 unwrapped, 462 with the retry prompt, 100 wrapped.
    assert [CRASH_LEDGER["all32"]["arms"][a]["llm_calls"] for a in "ABC"] == [280, 462, 100]
    assert CRASH_LEDGER["cost"]["model_calls_total"] == 280 + 462 + 100
    assert CRASH_LEDGER["cost"]["paid_api_usd"] == 0.0


def test_crash_rerun_decision_and_paired_tests():
    bucket = "a prompt plus a competent view closes the gap"
    for key in ("set1", "set2_replication"):
        assert CRASH_LEDGER[key]["decision"]["bucket"] == bucket
    assert CRASH_LEDGER["all32"]["decision"]["bucket_thresholds_doubled"] == bucket
    for key in ("set1", "set2_replication"):
        for pair in CRASH_LEDGER[key]["paired_mcnemar_exact_two_sided"].values():
            assert pair["n_pairs"] == 16
            assert pair["duplicate"]["p_value"] == 1.0
            assert pair["exact_once"]["p_value"] == 1.0
        assert len(CRASH_LEDGER[key]["per_episode"]) == 3 * 16


def test_crash_rerun_restarted_workers_saw_their_record():
    """Paper: 20 on the first frame after the restart, 12 after opening a list or search page."""
    for arm in ("A", "B"):
        view = CRASH_LEDGER["all32"]["restarted_worker_view"][arm]
        assert view["shown_saved_record_before_first_new_commit"] == N
        assert view["shown_on_first_observation_after_restart"] == 20
        assert view["shown_only_after_navigating"] == 12
    assert CRASH_LEDGER["all32"]["restarted_worker_view"]["C"]["restarted_workers_that_made_model_calls"] == 0


def test_crash_rerun_ledger_rebuilds_from_published_results(tmp_path, monkeypatch, capsys):
    script = HARNESS / "fault_d_v4_obsv2" / "analyze_esb_obsv2.py"
    spec = importlib.util.spec_from_file_location("analyze_esb_obsv2", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "ledger.json"
    monkeypatch.setattr(sys, "argv", [
        str(script),
        "--set1", str(CRASH / "esb_fault_d_v4_obsv2_set1_results.json"),
        "--set1", str(CRASH / "esb_fault_d_v4_obsv2_set1_rerun_vikunja_results.json"),
        "--set2", str(CRASH / "esb_fault_d_v4_obsv2_set2_results.json"),
        "--set2", str(CRASH / "esb_fault_d_v4_obsv2_set2_rerun_vikunja_results.json"),
        "--harness-commit", CRASH_LEDGER["harness_commit"],
        "--probe", str(CRASH / "esb_fault_d_observability_probe_v2.json"),
        "--out", str(out),
    ])
    module.main()
    capsys.readouterr()
    rebuilt = json.loads(out.read_text())
    # Fields written by hand after the run (caveats, cost, deviations) are not rebuilt.
    for key, value in rebuilt.items():
        assert CRASH_LEDGER[key] == value, key


# ── Regime III: E1 concurrent workers, E2 dropped save responses ──────

# Paper table, per arm: VCR, duplicates, SER, model calls.
R3_EXPECTED = {
    "e1_concurrent": {"arm0": (28, 4, 4, 325), "arm3": (32, 0, 0, 270), "p_dup": 0.125},
    "e2_dropped_ack": {"arm0": (24, 8, 5, 360), "arm3": (31, 0, 0, 193), "p_dup": 0.0078125},
}
# Paper brackets (95% Wilson, percent).
R3_WILSON = {
    ("e1_concurrent", "arm0", "VCR"): [71.9, 95.0],
    ("e1_concurrent", "arm0", "SER"): [5.0, 28.1],
    ("e1_concurrent", "arm3", "VCR"): [89.3, 100.0],
    ("e1_concurrent", "arm3", "SER"): [0.0, 10.7],
    ("e2_dropped_ack", "arm0", "VCR"): [57.9, 86.7],
    ("e2_dropped_ack", "arm0", "duplicates"): [13.3, 42.1],
    ("e2_dropped_ack", "arm0", "SER"): [6.9, 31.8],
    ("e2_dropped_ack", "arm3", "VCR"): [84.3, 99.4],
}


def _r3_rows(exp: str, arm: str) -> list[dict]:
    return _jsonl(R3 / f"regime3_{exp}_{arm}.jsonl")


def _r3_calls(exp: str, rows: list[dict]) -> int:
    if exp == "e1_concurrent":
        return sum(v["model_calls"] for r in rows for w in r["worker_rows"] for v in w["visits"])
    return sum(r["result"]["model_calls"] for r in rows)


@pytest.mark.parametrize("exp", list(R3_EXPECTED))
@pytest.mark.parametrize("arm", ["arm0", "arm3"])
def test_regime3_counts_from_items_and_summary(exp, arm):
    rows = _r3_rows(exp, arm)
    assert len(rows) == N
    assert sorted(r["item"]["seed"] for r in rows) == list(range(1, N + 1))
    assert {r["item"]["app"] for r in rows} == {"gitea", "mealie", "vikunja", "memos"}
    res = [r["result"] for r in rows]
    vcr = sum(r["system_claimed_done"] and r["exactly_once"] for r in res)
    dup = sum(r["duplicate"] for r in res)
    ser = sum(r["system_claimed_done"] and not r["exactly_once"] for r in res)
    assert all(r["duplicate"] == (r["judge_count"] >= 2) for r in res)
    assert (vcr, dup, ser, _r3_calls(exp, rows)) == R3_EXPECTED[exp][arm]

    summary = json.loads((R3 / f"regime3_{exp}_results.json").read_text())
    assert summary["n_items_per_arm"] == N
    s = summary["arms"][arm]
    assert (s["VCR"]["k"], s["duplicates"]["k"], s["SER"]["k"], s["model_calls"]) == R3_EXPECTED[exp][arm]
    for metric in ("VCR", "duplicates", "SER"):
        assert s[metric]["n"] == N
        want = R3_WILSON.get((exp, arm, metric))
        if want:
            assert _pct(_wilson(s[metric]["k"], N)) == want, metric


@pytest.mark.parametrize("exp", list(R3_EXPECTED))
def test_regime3_paired_duplicate_test(exp):
    a0 = {r["item"]["seed"]: r["result"]["duplicate"] for r in _r3_rows(exp, "arm0")}
    a3 = {r["item"]["seed"]: r["result"]["duplicate"] for r in _r3_rows(exp, "arm3")}
    b = sum(a0[s] and not a3[s] for s in a0)
    c = sum(a3[s] and not a0[s] for s in a0)
    assert _mcnemar_exact(b, c) == pytest.approx(R3_EXPECTED[exp]["p_dup"])
    summary = json.loads((R3 / f"regime3_{exp}_results.json").read_text())["mcnemar_duplicates"]
    assert (summary["b_a0_only"], summary["c_a3_only"], summary["n_pairs"]) == (b, c, N)
    assert summary["p_exact_two_sided"] == pytest.approx(R3_EXPECTED[exp]["p_dup"])


def test_regime3_e1_lease_has_no_false_skips():
    for arm in ("arm0", "arm3"):
        assert sum(r["result"]["false_skip"] for r in _r3_rows("e1_concurrent", arm)) == 0
    finals = [r["result"]["lease_final"]["state"] for r in _r3_rows("e1_concurrent", "arm3")]
    assert finals == ["COMMITTED"] * N


def test_regime3_e2_settle_outcomes_by_delay():
    """Paper: 24 items with D <= 10 s settled COMMITTED, all 8 at D = 45 s COMPLETED_UNVERIFIED."""
    a3 = [r["result"] for r in _r3_rows("e2_dropped_ack", "arm3")]
    for delay in (0, 3, 10, 45):
        bucket = [r for r in a3 if r["delay_s"] == delay]
        assert len(bucket) == 8
        want = "COMPLETED_UNVERIFIED" if delay == 45 else "COMMITTED"
        assert all(r["settle_first"] == want for r in bucket), delay
    assert sum(r["false_committed"] for r in a3) == 0
    assert sum(r["wrapper_final_receipt"] == "COMPLETED_UNVERIFIED" for r in a3) == 1
    assert sum(r["exactly_once"] for r in a3) == N
    a0 = [r["result"] for r in _r3_rows("e2_dropped_ack", "arm0")]
    assert sum(r["save_requests_sent"] for r in a0) == 50
    assert sum(r["save_requests_sent"] for r in a3) == N


def test_regime3_judge_audit_agrees_on_the_seeded_sample():
    audit = json.loads((R3 / "regime3_automated_25pct_audit.json").read_text())
    assert audit["agreement"] == {"k": N, "n": N, "rate": 1.0}
    assert len(audit["items"]) == N
    assert set(audit["by_cell"]) == {"E1_arm0", "E1_arm3", "E2_arm0", "E2_arm3"}


@pytest.mark.parametrize("exp", list(R3_EXPECTED))
def test_regime3_runs_used_one_model_and_no_paid_api(exp):
    prov = json.loads((R3 / f"regime3_{exp}_results.json").read_text())["provenance"]
    assert prov["model_id"] == "claude-sonnet-5-5"
    assert prov["paid_api_spend_usd"] == 0.0
