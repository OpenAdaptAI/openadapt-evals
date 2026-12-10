#!/usr/bin/env python3
"""Parallel Xvfb PRISM-Desktop worker pool for Google Colab / Ubuntu hosts.

Spawns N isolated Linux desktop workers concurrently without KVM or Docker,
stages varied display/theme/UI-state sandboxes, measures deterministic reset
latency, and optionally captures verification screenshots for each slot.

Usage (on Google Colab or Ubuntu):
    python scripts/colab_prism_worker.py --workers 20 --packs-dir openadapt_evals/prism/packs
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import shutil
import statistics
import time
from pathlib import Path
from typing import Any

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    XvfbDesktopSession,
    stage_worker_sandbox,
)
from openadapt_evals.prism.integrity import compile_verified_space, sample_configurations
from openadapt_evals.prism.schema import AppPack


def load_all_packs(packs_dir: Path) -> list[AppPack]:
    shared_axes = packs_dir / "desktop_axes.json"
    packs: list[AppPack] = []
    for path in sorted(packs_dir.glob("*.json")):
        if path.name == "desktop_axes.json":
            continue
        packs.append(AppPack.from_json(path, shared_axes_path=shared_axes))
    return packs


def _run_slot(
    worker_id: int,
    base_display: int,
    work_root: Path,
    pack: AppPack,
    cfg_display_id: str,
    cfg_state_id: str,
    *,
    dry_run: bool,
) -> dict[str, Any]:
    disp = next(d for d in pack.display_themes if d.config_id == cfg_display_id)
    state = next(s for s in pack.desktop_states if s.state_id == cfg_state_id)
    spec = DesktopWorkerSpec(
        worker_id=worker_id,
        display_num=base_display + worker_id,
        sandbox_root=work_root / f"worker_{worker_id:02d}",
        display_theme=disp,
        desktop_state=state,
    )
    if dry_run or not shutil.which("Xvfb"):
        reset_ms = stage_worker_sandbox(spec)
        return {
            "worker_id": worker_id,
            "display": spec.display,
            "mode": "sandbox_stage_only",
            "reset_ms": round(reset_ms, 2),
            "resolution": f"{disp.width}x{disp.height}@{disp.dpi}dpi",
            "theme": disp.gtk_theme,
            "window_mode": state.window_mode,
        }

    session = XvfbDesktopSession(spec)
    try:
        reset_ms = session.start()
        shot_path = work_root / "screenshots" / f"worker_{worker_id:02d}_{disp.config_id}.png"
        captured = False
        if shutil.which("scrot") or shutil.which("import"):
            session.capture_screenshot(shot_path)
            captured = shot_path.exists()
        return {
            "worker_id": worker_id,
            "display": spec.display,
            "mode": "live_xvfb",
            "reset_ms": round(reset_ms, 2),
            "resolution": f"{disp.width}x{disp.height}@{disp.dpi}dpi",
            "theme": disp.gtk_theme,
            "window_mode": state.window_mode,
            "screenshot_captured": captured,
        }
    finally:
        session.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="PRISM-Desktop Colab parallel Xvfb worker pool")
    parser.add_argument("--workers", type=int, default=20, help="Parallel Xvfb desktop slots")
    parser.add_argument("--base-display", type=int, default=10, help="Starting X11 display number")
    parser.add_argument(
        "--packs-dir",
        type=Path,
        default=Path("openadapt_evals/prism/packs"),
        help="Directory containing declarative PRISM app packs",
    )
    parser.add_argument(
        "--work-root",
        type=Path,
        default=Path("/tmp/prism_colab_pool"),
        help="Root directory for isolated worker sandboxes",
    )
    parser.add_argument("--dry-run", action="store_true", help="Stage sandboxes without booting Xvfb")
    args = parser.parse_args()

    t0 = time.perf_counter()
    packs = load_all_packs(args.packs_dir)
    pack_by_id = {p.app_id: p for p in packs}
    report = compile_verified_space(packs)
    sampled = sample_configurations(report.verified_configs, per_scenario=2, seed=42)
    selected = sampled[: args.workers]

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [
            pool.submit(
                _run_slot,
                idx,
                args.base_display,
                args.work_root,
                pack_by_id[cfg.app_id],
                cfg.display_theme_id,
                cfg.desktop_state_id,
                dry_run=args.dry_run,
            )
            for idx, cfg in enumerate(selected)
        ]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())

    results.sort(key=lambda r: r["worker_id"])
    reset_times = [r["reset_ms"] for r in results]
    summary = {
        "packs_loaded": len(packs),
        "total_candidate_configs": report.total_candidates,
        "verified_configs": report.verified_count,
        "rejected_infeasible": report.rejected_infeasible,
        "rejected_incoherent": report.rejected_incoherent,
        "rejected_trivial": report.rejected_trivial,
        "parallel_workers_run": len(results),
        "median_reset_ms": round(statistics.median(reset_times), 2) if reset_times else 0.0,
        "total_wall_s": round(time.perf_counter() - t0, 2),
        "workers": results,
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
