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
from openadapt_evals.prism.schema import AppPack, load_all_packs
from openadapt_evals.prism.seeders import materialize_profile_artifacts


def _run_slot(
    worker_id: int,
    base_display: int,
    work_root: Path,
    pack: AppPack,
    profile_id: str,
    cfg_display_id: str,
    cfg_state_id: str,
    *,
    dry_run: bool,
    launch_app: bool = False,
) -> dict[str, Any]:
    disp = next(d for d in pack.display_themes if d.config_id == cfg_display_id)
    state = next(s for s in pack.desktop_states if s.state_id == cfg_state_id)
    profile = next(p for p in pack.data_profiles if p.profile_id == profile_id)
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
        # Stage sandbox + real seeded artifacts before launching the target app
        launch_cmd: tuple[str, ...] = ()
        if launch_app and pack.launch_cmd and shutil.which(pack.launch_cmd[0]):
            launch_cmd = pack.launch_cmd
        reset_ms = session.start(launch_cmd=())
        artifacts = materialize_profile_artifacts(
            profile, spec.home_dir / "workspace", domain=pack.domain
        )
        if launch_cmd:
            # Attach first real seeded artifact if appropriate (non-manifest file)
            data_files = [
                p
                for p in artifacts
                if p.name != "prism_profile_manifest.json"
                and p.suffix in (".ods", ".odt", ".png", ".svg")
            ]
            cmd = list(launch_cmd)
            if data_files:
                cmd.append(str(data_files[0]))
            import subprocess as _sp

            proc = _sp.Popen(
                cmd,
                env=session.env,
                stdout=_sp.DEVNULL,
                stderr=_sp.DEVNULL,
            )
            session._procs.append(proc)
            session.wait_for_visible_window(timeout_s=12.0)
        shot_path = work_root / "screenshots" / f"worker_{worker_id:02d}_{pack.app_id}_{disp.config_id}.png"
        captured = False
        if shutil.which("scrot") or shutil.which("import"):
            session.capture_screenshot(shot_path)
            captured = shot_path.exists()
        return {
            "worker_id": worker_id,
            "app_id": pack.app_id,
            "display": spec.display,
            "mode": "live_xvfb",
            "app_launched": bool(launch_cmd),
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
    parser.add_argument(
        "--launch-apps",
        type=int,
        default=4,
        help="Number of initial worker slots to launch their real GUI application",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    packs = load_all_packs(args.packs_dir)
    pack_by_id = {p.app_id: p for p in packs}
    report = compile_verified_space(packs)
    sampled = sample_configurations(report.verified_configs, per_scenario=2, seed=42)
    # Spread selected workers across distinct apps first
    by_app: dict[str, list[Any]] = {}
    for cfg in sampled:
        by_app.setdefault(cfg.app_id, []).append(cfg)
    selected: list[Any] = []
    round_idx = 0
    while len(selected) < args.workers:
        added = False
        for app_id in sorted(by_app.keys()):
            if round_idx < len(by_app[app_id]) and len(selected) < args.workers:
                selected.append(by_app[app_id][round_idx])
                added = True
        if not added:
            break
        round_idx += 1

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [
            pool.submit(
                _run_slot,
                idx,
                args.base_display,
                args.work_root,
                pack_by_id[cfg.app_id],
                cfg.profile_id,
                cfg.display_theme_id,
                cfg.desktop_state_id,
                dry_run=args.dry_run,
                launch_app=(idx < args.launch_apps),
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
