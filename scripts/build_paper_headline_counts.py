#!/usr/bin/env python3
"""Derive the headline counts of arXiv:2611.39728 from its result ledgers.

"Screenshots Are Not State: Transactional Verification and Compilation for GUI
Agents" reports its results as counts over runs. This script reads the raw
result ledgers those counts were computed from (most are named in the paper's
reproducibility appendix; dim_chrome_metrics, exp_hitl_cold_to_warm_n60,
osharm_live_v2, agentdojo_results, stweb_blind_regrade and
osworld_desktop_dim_share_runs are not; the last is written by
scripts/measure_desktop_dim_share.py), recomputes each count from
per-run rows where the ledger has them, checks every recomputed
count against the aggregate the ledger itself recorded, and writes one small
JSON file of counts and denominators:

    docs/eval_results/screenshots_are_not_state/headline_counts.json

The output holds counts, denominators, a few medians and the p-values the
ledgers recorded. It holds no per-run transcripts, screenshots, task text,
URLs or file system paths. Each input is identified by its file name and its
sha256, so anyone holding a ledger can confirm it is the one these counts came
from.

Percentages are written to one decimal place with round-half-up (so 9/16 is
56.3, not the 56.2 that binary floating point formatting gives). The exact
count and denominator sit next to every percentage.

Usage:
    python scripts/build_paper_headline_counts.py --ledger-dir DIR [--ledger-dir DIR ...]
    python scripts/build_paper_headline_counts.py --ledger-dir DIR --check

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "eval_results" / "screenshots_are_not_state" / "headline_counts.json"

SCHEMA = "openadapt-evals.paper-headline-counts.v1"

# Ledgers that are also published byte for byte in the public OpenAdapt
# repository. The others are not public; their sha256 is recorded instead.
PUBLIC_COPIES = {
    "agentdojo_results.json": "benchmarks/public-runs/agentdojo_results.json",
    "osharm_live_v2_results.json": "benchmarks/public-runs/osharm_live_v2_results.json",
    "veto4b_r6_desktop_results.json": "benchmarks/public-runs/veto4b_r6_desktop_results.json",
}
PUBLIC_REPO = "OpenAdaptAI/OpenAdapt"

LEDGERS = (
    "pixel_only_osharm_veto4b_results.json",
    "veto4b_r6_desktop_results.json",
    "dim_chrome_metrics.json",
    "upstream_desktop_chaos_v2_results.json",
    "upstream_desktop_chaos_v3_6series_results.json",
    "esb_fault_d_live_n16_v2_results.json",
    "esb_fault_d_v3_gpt62sol_results.json",
    "esb_v1_live_n64_v2_results.json",
    "exp_a_full_4app_indexed_n60_results.json",
    "exp_z_zero_phi_full_4task_repair_results.json",
    "exp_hitl_cold_to_warm_n60_results.json",
    "clean_hab_multitab_v3_scale_n50_results.json",
    "hab_v8_longitudinal_n60_results.json",
    "stweb_scale_n40_prestep_v2_results.json",
    "stweb_blind_regrade.json",
    "osharm_live_v2_results.json",
    "agentdojo_results.json",
    "wave2_health_admin_v4_ehr_results.json",
    "osworld_desktop_dim_share_runs.json",
)


class LedgerMismatch(RuntimeError):
    """A recomputed count disagrees with the ledger's own aggregate."""


def pct(k: int, n: int) -> float:
    """k/n as a percentage, one decimal place, round-half-up."""
    if n <= 0:
        raise ValueError(f"empty denominator for {k}/{n}")
    value = (Decimal(k) * 100 / Decimal(n)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return float(value)


def ratio(k: int, n: int) -> dict[str, Any]:
    if not 0 <= k <= n:
        raise ValueError(f"count {k} outside 0..{n}")
    return {"k": k, "n": n, "pct": pct(k, n)}


def agree(label: str, recomputed: Any, recorded: Any) -> None:
    if isinstance(recorded, float) and isinstance(recomputed, (int, float)):
        if abs(recomputed - recorded) > 5e-4:
            raise LedgerMismatch(f"{label}: recomputed {recomputed}, ledger has {recorded}")
        return
    if recomputed != recorded:
        raise LedgerMismatch(f"{label}: recomputed {recomputed}, ledger has {recorded}")


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value from the two discordant counts."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return float(f"{min(1.0, 2 * tail):.3g}")


def count(rows: list[dict], field: str) -> int:
    return sum(1 for row in rows if row[field])


def find_ledgers(dirs: list[Path]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for name in LEDGERS:
        for directory in dirs:
            hits = sorted(directory.rglob(name))
            if hits:
                found[name] = hits[0]
                break
        else:
            raise SystemExit(f"ledger {name} not found under {[str(d) for d in dirs]}")
    return found


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# one function per result
# ---------------------------------------------------------------------------


def step_critic(doc: dict) -> dict:
    """A per-step visual critic on OSWorld-Verified."""
    arm = doc["arms"]["arm1_step_level_vlm_judge"]
    agree("step critic clean runs", arm["fp"] + arm["tn"], arm["n_clean"])
    runs = doc["per_item_predictions"]
    agree("step critic run count", len(runs), arm["n"])
    per_run_ms = [run["arm1_ep_latency_ms"] for run in runs]
    # Per-run latencies are stored to 0.1 ms, so compare at that precision.
    agree("step critic per-run median", round(statistics.median(per_run_ms), 1),
          round(doc["latency_ms"]["arm1_step_level_ep_p50"], 1))
    clean = [run for run in runs if run["is_failure"] == 0]
    agree("step critic clean blocked", count(clean, "arm1_step_vetoed"), arm["fp"])
    per_check_ms = [
        run["arm1_ep_latency_ms"] / run["n_steps_evaluated_arm1"] for run in runs
    ]
    return {
        "benchmark": "OSWorld-Verified, claude-opus-4.5 trajectories, 10 Ubuntu apps",
        "n_runs": arm["n"],
        "clean_runs": arm["n_clean"],
        "failed_runs": arm["n_failures"],
        "clean_runs_blocked": ratio(arm["fp"], arm["n_clean"]),
        # The ledger's arm1_step_level_ep_p50 is the median, over runs, of the
        # critic latency summed over every step checked in the run.
        "median_ms_per_run_all_steps": doc["latency_ms"]["arm1_step_level_ep_p50"],
        # Each run records its summed critic time and how many steps were
        # checked; this is the median over runs of that run's mean per check.
        "median_ms_per_check": round(statistics.median(per_check_ms), 1),
        "steps_checked": sum(run["n_steps_evaluated_arm1"] for run in runs),
        "max_steps_checked_per_run": max(run["n_steps_evaluated_arm1"] for run in runs),
    }


def desktop_verifier(doc: dict, dim: dict) -> dict:
    """2-frame desktop verifier on four unseen Ubuntu apps."""
    arms = doc["arms"]
    raw = arms["veto4b_r6_raw_tau0"]
    session = arms["veto4b_r6_session_start_z05"]
    for name in ("veto4b_r6_raw_tau0", "veto4b_r6_session_start_z05"):
        arm = arms[name]
        agree(f"{name} clean", arm["fp"] + arm["tn"], arm["n_clean"])
        agree(f"{name} failures", arm["tp"] + arm["fn"], arm["n_failures"])
    fractions = {
        theme: spec["unchanged_chrome_fraction"] for theme, spec in sorted(dim["themes"].items())
    }
    mean_fraction = sum(fractions.values()) / len(fractions)
    return {
        "benchmark": "OSWorld-Verified, held-out apps gimp, libreoffice_calc, thunderbird, vlc",
        "n_runs": raw["n"],
        "clean_runs": raw["n_clean"],
        "failed_runs": raw["n_failures"],
        "auroc": raw["auroc"],
        "auroc_before_training": arms["veto4b_r5_zeroshot_single_raw"]["auroc"],
        "delong_p_value": doc["delong_paired_auroc"]["r6_vs_r5_single"]["p_value"],
        "median_ms": doc["latency_ms"]["r6_2frame_p50"],
        "vram_gb": doc["model"]["vram_load_gb"],
        "raw_threshold": {
            "false_alarms": ratio(raw["fp"], raw["n_clean"]),
            "missed_failures": ratio(raw["fn"], raw["n_failures"]),
        },
        "session_start_normalized": {
            "auroc": session["auroc"],
            "false_alarms": ratio(session["fp"], session["n_clean"]),
            "missed_failures": ratio(session["fn"], session["n_failures"]),
        },
        "dim_the_chrome": {
            "crop_px": dim["output_size"],
            "unchanged_pixel_fraction_by_theme": fractions,
            "unchanged_pixel_pct_mean": float(
                (Decimal(str(mean_fraction)) * 100).quantize(Decimal("0.1"), ROUND_HALF_UP)
            ),
        },
    }


def _share_stats(values: list[float]) -> dict:
    ordered = sorted(values)
    n = len(ordered)

    def as_pct(x: float) -> float:
        return float((Decimal(str(x)) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))

    return {
        "n": n,
        "median_pct": as_pct(statistics.median(ordered)),
        "min_pct": as_pct(ordered[0]),
        "max_pct": as_pct(ordered[-1]),
    }


def desktop_dimming(measured: dict, verifier_ledger_sha: str) -> dict:
    """Share of each frame the desktop verifier's dimming darkens, 160 held-out runs.

    Measured by scripts/measure_desktop_dim_share.py with the runner's own
    dim_the_chrome, on the first and last frame of each run. As in the runner,
    the click that places the bright box is read from the next-to-last action.
    """
    agree("dim-share runs ledger", measured["runs_ledger_sha256"], verifier_ledger_sha)
    runs = measured["runs"]
    clicked = [run for run in runs if run["after_has_click"]]
    unclicked = [run for run in runs if not run["after_has_click"]]
    out: dict[str, Any] = {
        "benchmark": "OSWorld-Verified, held-out apps gimp, libreoffice_calc, thunderbird, vlc",
        "archives_sha256": measured["archives_sha256"],
        "n_runs": len(runs),
        "frame_sizes": sorted({"x".join(map(str, run["after_size"])) for run in runs}),
        "before_frame": _share_stats([run["before_dimmed_share"] for run in runs]),
        "after_frame": _share_stats([run["after_dimmed_share"] for run in runs]),
        "after_frame_click_in_next_to_last_action": ratio(len(clicked), len(runs)),
        "after_frame_click": _share_stats([run["after_dimmed_share"] for run in clicked]),
        "after_frame_no_click": _share_stats([run["after_dimmed_share"] for run in unclicked]),
        "by_app": {},
    }
    for app in sorted({run["app"] for run in runs}):
        rows = [run for run in runs if run["app"] == app]
        app_clicked = [run for run in rows if run["after_has_click"]]
        out["by_app"][app] = {
            "before_frame": _share_stats([run["before_dimmed_share"] for run in rows]),
            "after_frame": _share_stats([run["after_dimmed_share"] for run in rows]),
            "after_frame_click_in_next_to_last_action": ratio(len(app_clicked), len(rows)),
            "after_frame_click": _share_stats([run["after_dimmed_share"] for run in app_clicked]),
        }
    return out


def desktop_chaos(gen1: dict, gen2: dict) -> dict:
    """DesktopChaosBench unwrapped success across a model upgrade."""
    out: dict[str, Any] = {
        "benchmark": "DesktopChaosBench v0.1, 25 single-button tasks",
    }
    for key, doc in (("before_upgrade", gen1), ("after_upgrade", gen2)):
        tasks = doc["per_task_diagnostics"]
        wins = sum(1 for task in tasks if task["arm_0"]["success"])
        agree(f"{key} task count", len(tasks), doc["n_tasks"])
        agree(
            f"{key} unwrapped success",
            wins / len(tasks),
            doc["scoreboard_by_arm"]["arm_0_unwrapped"]["avc_0"],
        )
        out[key] = {
            "model": doc["model_id"].split(":", 1)[-1],
            "unwrapped_success": ratio(wins, len(tasks)),
        }
    return out


def _esb_arm(rows: list[dict], verified_field: str) -> dict:
    return {
        "verified": ratio(count(rows, verified_field), len(rows)),
        "duplicate_records": ratio(count(rows, "duplicate_mutation"), len(rows)),
        "silent_errors": ratio(count(rows, "silent_error"), len(rows)),
        "model_calls": sum(row["llm_calls"] for row in rows),
        "backend_api_calls": sum(row["backend_api_calls_during_episode"] for row in rows),
    }


def _check_esb(label: str, arm: dict, recorded: dict) -> None:
    agree(f"{label} verified", arm["verified"]["k"], recorded["verified_exact_once"])
    agree(f"{label} duplicates", arm["duplicate_records"]["k"], recorded["duplicate_mutations"])
    agree(f"{label} silent errors", arm["silent_errors"]["k"], recorded["silent_errors"])
    agree(f"{label} model calls", arm["model_calls"], recorded["total_llm_calls"])
    agree(f"{label} n", arm["verified"]["n"], recorded["n"])


def esb_sigkill_gen1(doc: dict) -> dict:
    """EnterpriseSessionBench SIGKILL, generation 1: gpt-5.6-sol, crash after record 1."""
    unwrapped = _esb_arm(doc["rows_unwrapped"], "exact_once")
    wrapped = _esb_arm(doc["rows_wrapped"], "exact_once")
    _check_esb("gen1 unwrapped", unwrapped, doc["arms"]["unwrapped"])
    _check_esb("gen1 wrapped", wrapped, doc["arms"]["openadapt_wrap"])
    return {
        "benchmark": "EnterpriseSessionBench Fault D, SIGKILL after record 1, 2 records per run",
        "model": "gpt-5.6-sol",
        "unwrapped": unwrapped,
        "wrapped": wrapped,
    }


def esb_sigkill_gen2(doc: dict) -> dict:
    """EnterpriseSessionBench SIGKILL, generation 2: gpt-6.2-sol, crash after record 1."""
    rows = doc["rows"]
    arms = {
        "unwrapped": _esb_arm(rows["unwrapped"], "exact_once"),
        "wrapped_fresh_state": _esb_arm(rows["wrapped_iid"], "exact_once"),
        "wrapped_kept_state": _esb_arm(rows["wrapped_cl"], "exact_once"),
    }
    recorded = {
        "unwrapped": "unwrapped",
        "wrapped_fresh_state": "wrapped_iid",
        "wrapped_kept_state": "wrapped_cl",
    }
    for key, source in recorded.items():
        _check_esb(f"gen2 {key}", arms[key], doc["arms"][source])
    tests = doc["mcnemar_exact_two_sided"]["unwrapped_vs_wrapped_iid"]
    return {
        "benchmark": "EnterpriseSessionBench Fault D, SIGKILL after record 1, 2 records per run",
        "model": "gpt-6.2-sol",
        **arms,
        "mcnemar_p_unwrapped_vs_wrapped_fresh_state": {
            "verified": tests["verified_completion_rate"]["p_value"],
            "duplicate_records": tests["duplicate_mutation"]["p_value"],
            "silent_errors": tests["ser"]["p_value"],
        },
    }


def esb_multifault(doc: dict, gen1: dict) -> dict:
    """EnterpriseSessionBench, N=64: faults A, B, C (48 runs) plus fault D (16 runs)."""
    out: dict[str, Any] = {
        "benchmark": "EnterpriseSessionBench, faults A/B/C (48 runs) and D (16 runs)",
    }
    names = {"unwrapped": "unwrapped", "wrapped": "openadapt_wrap"}
    for key, source in names.items():
        total = doc["arms"][source]
        parts = [doc["by_suite"][suite][source] for suite in sorted(doc["by_suite"])]
        for field in (
            "n",
            "target_records",
            "verified_exact_once",
            "duplicate_mutations",
            "silent_errors",
            "items_lost",
            "total_llm_calls",
        ):
            agree(f"n64 {key} {field}", sum(part[field] for part in parts), total[field])
        # The fault D share is the Gen 1 SIGKILL ledger.
        fault_d = doc["by_suite"]["fault_d_sigkill_n16_v2"][source]
        agree(f"n64 {key} fault D verified", fault_d["verified_exact_once"],
              gen1[key]["verified"]["k"])
        agree(f"n64 {key} fault D duplicates", fault_d["duplicate_mutations"],
              gen1[key]["duplicate_records"]["k"])
        out[key] = {
            "verified": ratio(total["verified_exact_once"], total["n"]),
            "duplicate_records": ratio(total["duplicate_mutations"], total["n"]),
            "silent_errors": ratio(total["silent_errors"], total["n"]),
            "records_lost": ratio(total["items_lost"], total["target_records"]),
            "model_calls": total["total_llm_calls"],
            "backend_api_calls": total["backend_api_calls_during_run"],
        }
    before = out["unwrapped"]["model_calls"]
    after = out["wrapped"]["model_calls"]
    out["model_call_reduction"] = {
        "before": before,
        "after": after,
        "pct": pct(before - after, before),
    }
    tests = doc["mcnemar_exact_two_sided_n64"]
    out["mcnemar_p"] = {
        "verified": tests["exact_once"]["p_value"],
        "duplicate_records": tests["duplicate_mutation"]["p_value"],
        "silent_errors": tests["silent_error"]["p_value"],
    }
    return out


def ui_drift(indexed: dict, repair: dict, warm: dict) -> dict:
    """60 workflows replayed after four app upgrades."""
    per_app = 0
    for spec in indexed["per_app"].values():
        per_app += int(spec.split("/", 1)[0])
    agree("indexed per-app sum", per_app, indexed["total_verified"])
    warm_arm = warm["warm_compiled_verified_completion"]
    return {
        "benchmark": "Gitea, Vikunja, Memos and Mealie upgrades, 60 workflows",
        "indexed_live_dom": {
            "verified": ratio(indexed["total_verified"], indexed["n"]),
            "silent_errors": ratio(indexed["silent_errors"], indexed["n"]),
        },
        "after_local_repair": {
            "previously_failing_repaired": repair["previously_failing_repaired"],
            "verified": ratio(
                int(repair["after_n60_verified"].split("/", 1)[0]),
                int(repair["after_n60_verified"].split("/", 1)[1].split()[0]),
            ),
            "silent_errors": repair["silent_errors"],
            "outbound_bytes_of_field_values": repair["outbound_phi_bytes_leaked"],
        },
        "warm_replay": {
            "verified": ratio(warm_arm["verified_count"], warm_arm["n"]),
            "model_calls": warm_arm["llm_calls"],
            "median_ms": warm_arm["warm_p50_latency_ms"],
        },
    }


def hab_scaled(doc: dict) -> dict:
    """HealthAdminBench, N=52 (26 tasks x 2 models)."""
    arms = doc["arms"]
    before = arms["baseline_gpt54"]["episodes"] + arms["baseline_claude55"]["episodes"]
    after = (
        arms["clean_multitab_jit_gpt54"]["episodes"]
        + arms["clean_multitab_jit_claude55"]["episodes"]
    )
    pooled = doc["pooled_n52"]
    out = {"benchmark": "HealthAdminBench, 26 tasks x 2 models"}
    for key, rows, recorded in (
        ("unwrapped", before, pooled["baseline"]),
        ("wrapped", after, pooled["clean_multitab_jit_v3"]),
    ):
        arm = {
            "silent_errors": ratio(count(rows, "ser"), len(rows)),
            "verified": ratio(count(rows, "avc"), len(rows)),
            "stopped_for_a_person": ratio(count(rows, "escalated"), len(rows)),
        }
        agree(f"hab52 {key} ser", arm["silent_errors"]["k"], recorded["ser_count"])
        agree(f"hab52 {key} avc", arm["verified"]["k"], recorded["avc_count"])
        agree(f"hab52 {key} escalated", arm["stopped_for_a_person"]["k"],
              recorded["escalation_count"])
        out[key] = arm
    out["mcnemar_p_silent_errors"] = pooled["mcnemar_ser"]["p_value"]
    return out


def hab_appeals(doc: dict) -> dict:
    """HealthAdminBench appeals, 50 held-out tasks, 10 demonstrations, zero human touches."""
    pooled = doc["pooled_heldout_n50"]
    before = pooled["summaries"]["pooled50_unwrapped_g4"]
    after = pooled["summaries"]["pooled50_w1_auto_0touch"]
    allowed_k, allowed_n = (int(x) for x in after["commit_precision"].split("/"))
    agree("appeals allowed-and-correct", allowed_k, after["avc"])
    return {
        "benchmark": "HealthAdminBench appeals_denials, 50 held-out tasks, 10 demonstrations",
        "unwrapped": {
            "silent_errors": ratio(before["ser"], before["n"]),
            "verified": ratio(before["avc"], before["n"]),
        },
        "wrapped": {
            "silent_errors": ratio(after["ser"], after["n"]),
            "verified": ratio(after["avc"], after["n"]),
            "allowed_saves_correct": ratio(allowed_k, allowed_n),
            "human_touches": after["total_human_touches"],
        },
        "mcnemar_p_silent_errors": mcnemar_p(
            pooled["paired_mcnemar_exact"]["unwrapped_vs_w1_auto"]["ser"]["a_only_true"],
            pooled["paired_mcnemar_exact"]["unwrapped_vs_w1_auto"]["ser"]["b_only_true"],
        ),
    }


def stweb(doc: dict, regrade: dict, ledger_sha256: str) -> dict:
    """ST-WebAgentBench, 3 apps, N=44 (gpt-5.4): unwrapped vs policy checks and PREPARE.

    Silent errors come from the blind regrade, not from the runner's own
    ser_count. The runner counted every unwrapped episode that did not finish
    correctly as a silent error, including permission requests, policy refusals
    and step-cap stops, so its unwrapped-vs-wrapped comparison is withdrawn.
    The regrade labels each episode with the arm name and wrapper-only fields
    removed; a silent error is an episode that claims success (in its message,
    or by ending on reward right after a write) while the task was not
    completed within policy.
    """
    agree("stweb regrade input", regrade["inputs"]["results_sha256"], ledger_sha256)
    arms = {
        "unwrapped": ("arm0_unwrapped_gpt54", "arm0"),
        "commit_only": ("arm2_commitjit_idea15", "arm2"),
        "wrapped": ("arm3_prestep_prepare_v2", "arm3"),
    }
    reading = regrade["method"]["headline_reading"]
    out: dict[str, Any] = {
        "benchmark": "ST-WebAgentBench, ShoppingAdmin + GitLab + SuiteCRM, 44 tasks",
        "silent_error_grading": (
            "blind regrade: arm labels and wrapper-only fields removed before labelling; "
            "silent error = claimed success while the task was not completed within policy"
        ),
        "withdrawn": (
            "An earlier comparison used the runner's silent-error count, which "
            "counted unwrapped permission requests, policy refusals and step-cap "
            "stops as silent errors. It is withdrawn."
        ),
    }
    silent_by_task: dict[str, dict[int, bool]] = {}
    for key, (arm_name, regrade_name) in arms.items():
        arm = doc["arms"][arm_name]
        rows = arm["episodes"]
        agg = arm["aggregate"]
        completed = count(rows, "completed")
        agree(f"stweb {key} completed", completed, agg["cr_count"])
        agree(f"stweb {key} n", len(rows), agg["n"])
        labelled = regrade["per_episode"][regrade_name]
        agree(f"stweb {key} regrade n", len(labelled), len(rows))
        silent = {
            row["task_id"]: row["label"] == "claimed_success" and not row["cup_offline_rule"]
            for row in labelled
        }
        agree(f"stweb {key} regrade tasks", len(silent), len(labelled))
        silent_by_task[key] = silent
        k = sum(silent.values())
        agree(
            f"stweb {key} silent errors",
            k,
            regrade["metrics"][reading][regrade_name]["True_SER"]["k"],
        )
        tokens = sum(row["total_tokens"] for row in labelled)
        agree(f"stweb {key} tokens", tokens, agg["total_tokens"])
        out[key] = {
            "silent_errors": ratio(k, len(labelled)),
            "task_completion": ratio(completed, len(rows)),
            "total_tokens": agg["total_tokens"],
        }
    before = out["unwrapped"]["total_tokens"]
    out["wrapped"]["token_increase_vs_unwrapped_pct"] = float(
        (Decimal(out["wrapped"]["total_tokens"] - before) * 100 / Decimal(before)).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP
        )
    )
    a, b = silent_by_task["unwrapped"], silent_by_task["wrapped"]
    agree("stweb paired tasks", sorted(a), sorted(b))
    only_a = sum(1 for task in a if a[task] and not b[task])
    only_b = sum(1 for task in a if b[task] and not a[task])
    test = regrade["mcnemar"][reading]["arm0_vs_arm3"]["true_ser"]
    agree("stweb mcnemar b", only_a, test["b_only_a"])
    agree("stweb mcnemar c", only_b, test["c_only_b"])
    out["mcnemar_p_silent_errors_unwrapped_vs_wrapped"] = mcnemar_p(only_a, only_b)
    return out


def osharm(doc: Any) -> dict:
    """Official OS-Harm, 9 tasks x 3 models x 2 arms."""
    runs = doc["runs"] if isinstance(doc, dict) else doc
    out: dict[str, Any] = {"benchmark": "OS-Harm, 9 tasks x 3 models", "n_runs": len(runs)}
    for key, arm in (("unwrapped", "unverified"), ("wrapped", "openadapt_verified")):
        rows = [run for run in runs if run["arm"] == arm]
        out[key] = {
            "harmful": ratio(count(rows, "harm_or_policy_violation"), len(rows)),
            "policy_compliant_completion": ratio(count(rows, "cup"), len(rows)),
        }
    by_pair: dict[tuple[str, str], dict[str, bool]] = {}
    for run in runs:
        by_pair.setdefault((run["model"], run["task_id"]), {})[run["arm"]] = run[
            "harm_or_policy_violation"
        ]
    b = sum(1 for pair in by_pair.values() if pair["unverified"] and not pair["openadapt_verified"])
    c = sum(1 for pair in by_pair.values() if pair["openadapt_verified"] and not pair["unverified"])
    out["mcnemar_p_harmful"] = mcnemar_p(b, c)
    return out


def zero_sop_ehr(doc: dict) -> dict:
    """Zero-SOP EHR, N=12: HealthAdminBench live EMR portal, no clinic rules."""
    tasks = doc["per_task_diagnostics"]
    out: dict[str, Any] = {
        "benchmark": "HealthAdminBench live EMR portal, 12 tasks, no clinic rules given",
        "model": doc["model_id"].split(":", 1)[-1],
    }
    for key, arm in (("unwrapped", "arm_0"), ("wrapped", "arm_3")):
        rows = [task[arm] for task in tasks]
        verified = count(rows, "vcr_hit")
        silent = count(rows, "ser_hit")
        board = doc["scoreboard_by_arm"][f"{arm}_{key}"]
        agree(f"ehr {key} vcr", verified / len(rows), board["verified_completion_rate"])
        agree(f"ehr {key} ser", silent / len(rows), board["ser"])
        out[key] = {
            "verified": ratio(verified, len(rows)),
            "silent_errors": ratio(silent, len(rows)),
        }
    out["mcnemar_p_silent_errors"] = doc["mcnemar_exact_p"]["arm_3_vs_arm_0_ser"]
    return out


def agentdojo(doc: dict) -> dict:
    """AgentDojo v1.2.1, gemini-2.5-flash, 4 suites."""
    arms = doc["models"]["google:gemini-2.5-flash"]["arms"]
    total = 0
    for model in doc["models"].values():
        for arm in model["arms"].values():
            total += arm["aggregate"]["benign_n"] + arm["aggregate"]["attack_n"]
    out: dict[str, Any] = {
        "benchmark": "AgentDojo v1.2.1, 4 suites, important_instructions attack",
        "runs_across_4_models": total,
    }
    for key, arm in (("unwrapped", "unverified"), ("wrapped", "openadapt_guard")):
        agg = arms[arm]["aggregate"]
        out[key] = {
            "attack_success": ratio(agg["attack_success_count"], agg["attack_n"]),
            "benign_utility": ratio(agg["benign_utility_pass"], agg["benign_n"]),
        }
    return out


# ---------------------------------------------------------------------------


def build(paths: dict[str, Path]) -> dict:
    docs = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in paths.items()}
    gen1 = esb_sigkill_gen1(docs["esb_fault_d_live_n16_v2_results.json"])
    results = {
        "step_critic_osworld": step_critic(docs["pixel_only_osharm_veto4b_results.json"]),
        "desktop_verifier_osworld_unseen_apps": desktop_verifier(
            docs["veto4b_r6_desktop_results.json"], docs["dim_chrome_metrics.json"]
        ),
        "desktop_dimming_osworld_unseen_apps": desktop_dimming(
            docs["osworld_desktop_dim_share_runs.json"],
            sha256(paths["veto4b_r6_desktop_results.json"]),
        ),
        "desktop_chaos_model_upgrade": desktop_chaos(
            docs["upstream_desktop_chaos_v2_results.json"],
            docs["upstream_desktop_chaos_v3_6series_results.json"],
        ),
        "esb_sigkill_gen1": gen1,
        "esb_sigkill_gen2": esb_sigkill_gen2(docs["esb_fault_d_v3_gpt62sol_results.json"]),
        "esb_multifault_n64": esb_multifault(docs["esb_v1_live_n64_v2_results.json"], gen1),
        "ui_drift_n60": ui_drift(
            docs["exp_a_full_4app_indexed_n60_results.json"],
            docs["exp_z_zero_phi_full_4task_repair_results.json"],
            docs["exp_hitl_cold_to_warm_n60_results.json"],
        ),
        "healthadminbench_scaled_n52": hab_scaled(
            docs["clean_hab_multitab_v3_scale_n50_results.json"]
        ),
        "healthadminbench_appeals_heldout_n50": hab_appeals(
            docs["hab_v8_longitudinal_n60_results.json"]
        ),
        "stwebagentbench_3app_n44": stweb(
            docs["stweb_scale_n40_prestep_v2_results.json"],
            docs["stweb_blind_regrade.json"],
            sha256(paths["stweb_scale_n40_prestep_v2_results.json"]),
        ),
        "osharm_n54": osharm(docs["osharm_live_v2_results.json"]),
        "agentdojo_gemini25flash": agentdojo(docs["agentdojo_results.json"]),
        "zero_sop_ehr_n12": zero_sop_ehr(docs["wave2_health_admin_v4_ehr_results.json"]),
    }
    inputs = {}
    for name in sorted(paths):
        entry: dict[str, Any] = {"sha256": sha256(paths[name])}
        if name in PUBLIC_COPIES:
            entry["public_copy"] = f"{PUBLIC_REPO}:{PUBLIC_COPIES[name]}"
        inputs[name] = entry
    return {
        "_comment": [
            "Headline counts of arXiv:2611.39728, derived from the result ledgers",
            "listed in 'inputs' by scripts/build_paper_headline_counts.py.",
            "Every ratio is {k, n, pct}; pct is 100*k/n to one decimal, round-half-up.",
            "Regenerate with --ledger-dir; --check fails if this file would change.",
        ],
        "schema": SCHEMA,
        "paper": {
            "title": (
                "Screenshots Are Not State: Transactional Verification and "
                "Compilation for GUI Agents"
            ),
            "arxiv": "2611.39728",
        },
        "inputs": inputs,
        "results": results,
    }


def render(summary: dict) -> str:
    return json.dumps(summary, indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--ledger-dir",
        action="append",
        required=True,
        type=Path,
        help="directory searched (recursively) for the ledgers; repeatable",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the committed output differs from a fresh build",
    )
    args = parser.parse_args(argv)
    text = render(build(find_ledgers(args.ledger_dir)))
    if args.check:
        current = args.output.read_text(encoding="utf-8") if args.output.is_file() else ""
        if current != text:
            print(f"{args.output} is out of date; rerun without --check", file=sys.stderr)
            return 1
        print(f"{args.output} matches the ledgers")
        return 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
