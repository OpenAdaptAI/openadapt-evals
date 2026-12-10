#!/usr/bin/env python3
"""Live multi-step Qwen3-VL evaluation sweep on Google Colab GPU ($0 API spend).

Runs the latest Qwen3-VL Instruct model (auto-selected by GPU VRAM:
Qwen3-VL-4B-Instruct on T4 15GB, Qwen3-VL-8B-Instruct on L4/A100 >=22GB)
against live isolated Xvfb desktops running real seeded apps + LocalSQLiteWebApp
in non-snap Playwright Chromium across varied display/theme/window/data axes.

For each configuration:
1. Stages isolated Xvfb sandbox + seeds SQLite/files + boots LocalSQLiteWebApp.
2. Launches real browser inside Xvfb and runs a closed-loop multi-step VLM
   episode (screenshot -> Qwen3-VL -> X11ActionDriver xdotool -> next screenshot).
3. Terminates the agent's browser session completely.
4. Runs independent-session reopen verification (verify_independent_reopen).
5. Emits hierarchical bootstrap CIs (success, VCR, SER) + matched-pair axis MADs.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    XvfbDesktopSession,
    resolve_browser_binary,
)
from openadapt_evals.prism.integrity import compile_verified_space
from openadapt_evals.prism.live_executor import (
    GUIAction,
    X11ActionDriver,
    verify_independent_reopen,
)
from openadapt_evals.prism.local_webapp import LocalSQLiteWebApp
from openadapt_evals.prism.replay import (
    BlindReplayPolicy,
    RecordedTrajectory,
    run_replay_audit,
)
from openadapt_evals.prism.schema import load_all_packs
from openadapt_evals.prism.seeders import materialize_profile_artifacts
from openadapt_evals.prism.stats import (
    RolloutRecord,
    hierarchical_bootstrap,
    variability_mad,
)
from openadapt_evals.prism.verifier import to_rollout_record
from openadapt_evals.prism.vlm_runner import (
    READBACK_ADDENDUM,
    SYSTEM_PROMPT,
    parse_vlm_action,
    select_qwen_model_for_vram,
)


def _load_qwen_model(model_id: str | None) -> tuple[str, Any, Any]:
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    if model_id is None:
        vram_gb = (
            torch.cuda.get_device_properties(0).total_memory / (1024**3)
            if torch.cuda.is_available()
            else 0.0
        )
        model_id = select_qwen_model_for_vram(vram_gb)

    gpu_name = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu"
    print(f"Loading {model_id} on {gpu_name}...")
    processor = AutoProcessor.from_pretrained(model_id)
    dtype = torch.bfloat16 if (torch.cuda.is_available() and torch.cuda.is_bf16_supported()) else torch.float16
    model = AutoModelForImageTextToText.from_pretrained(
        model_id,
        torch_dtype=dtype,
        device_map="auto",
    )
    return model_id, processor, model


def _infer_action(
    processor: Any,
    model: Any,
    *,
    instruction: str,
    screenshot_path: Path,
    step_idx: int,
    history: list[str],
    screen_width: int,
    screen_height: int,
    readback_prompt: bool = False,
) -> tuple[GUIAction, str]:
    import torch
    from PIL import Image as PILImage

    img = PILImage.open(screenshot_path).convert("RGB")
    sys_msg = SYSTEM_PROMPT + (READBACK_ADDENDUM if readback_prompt else "")
    msgs = [
        {"role": "system", "content": sys_msg},
        {
            "role": "user",
            "content": [
                {"type": "image", "image": img},
                {
                    "type": "text",
                    "text": f"Task: {instruction}\nStep: {step_idx}\nHistory: {history[-4:]}\nReturn ONE JSON action.",
                },
            ],
        },
    ]
    text_prompt = processor.apply_chat_template(
        msgs, tokenize=False, add_generation_prompt=True
    )
    inputs = processor(
        text=[text_prompt], images=[img], padding=True, return_tensors="pt"
    ).to(model.device)
    with torch.no_grad():
        out_ids = model.generate(**inputs, max_new_tokens=96, do_sample=False)
    reply = processor.batch_decode(
        out_ids[:, inputs.input_ids.shape[1] :], skip_special_tokens=True
    )[0]
    action = parse_vlm_action(
        reply, screen_width=screen_width, screen_height=screen_height
    )
    return action, reply.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Live multi-step Qwen3-VL PRISM-Desktop eval")
    parser.add_argument("--packs-dir", type=Path, default=Path("openadapt_evals/prism/packs"))
    parser.add_argument("--work-root", type=Path, default=Path("/tmp/prism_qwen3_eval"))
    parser.add_argument("--model", type=str, default=None, help="Override HF model ID (default: auto Qwen3-VL)")
    parser.add_argument("--max-steps", type=int, default=10, help="Max GUI steps per episode")
    parser.add_argument("--episodes", type=int, default=12, help="Matched-pair episodes across apps and axes")
    parser.add_argument(
        "--arm",
        choices=("unwrapped", "readback"),
        default="unwrapped",
        help="Prompting arm: unwrapped baseline vs careful-operator readback",
    )
    parser.add_argument("--out", type=Path, default=None, help="Optional path to save JSON results")
    parser.add_argument(
        "--run-blind-replay",
        action="store_true",
        help="Replay winning VLM trajectories blindly on static vs varied PRISM configs",
    )
    args = parser.parse_args()

    t0 = time.perf_counter()
    browser_bin = resolve_browser_binary()
    if not browser_bin:
        raise RuntimeError("No Chromium/Chrome binary found. Run: playwright install chromium")

    packs = [
        p
        for p in load_all_packs(args.packs_dir)
        if p.domain in ("enterprise_ehr", "enterprise_billing", "enterprise_files")
    ]
    report = compile_verified_space(packs)

    # Build balanced matched-pair grid across all 3 enterprise apps x 2 profiles x 2 themes x 2 UI states
    target_themes = ("fhd_light_96", "fhd_dark_120")
    target_states = ("max_default", "tiled_left_clean")
    by_app: dict[str, list[Any]] = {}
    for c in report.verified_configs:
        if (
            c.display_theme_id in target_themes
            and c.desktop_state_id in target_states
            and c.instance_id == "i1"
            and c.profile_id.endswith(("_p03", "_p06"))
        ):
            by_app.setdefault(c.app_id, []).append(c)

    # Interleave 4 matched configs (2 themes x 2 states) per app round-robin
    selected: list[Any] = []
    app_names = sorted(by_app.keys())
    per_app_quota = max(4, (args.episodes + len(app_names) - 1) // max(1, len(app_names)))
    for app_id in app_names:
        # Take first scenario's matched 2x2 grid for clean axis MAD estimation
        pool = by_app[app_id]
        if not pool:
            continue
        first_scen = pool[0].scenario_id
        scen_pool = [c for c in pool if c.scenario_id == first_scen]
        selected.extend(scen_pool[:per_app_quota])
    selected = selected[: args.episodes]

    model_id, processor, model = _load_qwen_model(args.model)

    pack_by_id = {p.app_id: p for p in packs}
    records: list[RolloutRecord] = []
    episode_logs: list[dict[str, Any]] = []
    winning_trajs: dict[str, tuple[Any, list[GUIAction]]] = {}

    for idx, cfg in enumerate(selected):
        pack = pack_by_id[cfg.app_id]
        profile = next(p for p in pack.data_profiles if p.profile_id == cfg.profile_id)
        disp = next(d for d in pack.display_themes if d.config_id == cfg.display_theme_id)
        state = next(s for s in pack.desktop_states if s.state_id == cfg.desktop_state_id)

        spec = DesktopWorkerSpec(
            worker_id=idx,
            display_num=40 + idx,
            sandbox_root=args.work_root / f"ep_{idx:02d}",
            display_theme=disp,
            desktop_state=state,
        )
        session = XvfbDesktopSession(spec)
        webapp: LocalSQLiteWebApp | None = None
        actions_log: list[str] = []
        raw_actions: list[GUIAction] = []
        claimed_success = False
        try:
            session.start(launch_cmd=())
            ws = spec.home_dir / "workspace"
            materialize_profile_artifacts(profile, ws, domain=pack.domain)
            webapp = LocalSQLiteWebApp(
                ws / "app_state.sqlite",
                title=f"Local Sandbox ({pack.app_id})",
                color_scheme=disp.color_scheme,
                font_scale=disp.font_scale,
            )
            url = webapp.start()

            import subprocess as _sp

            chrome_profile = spec.sandbox_root / "chrome_profile"
            chrome_profile.mkdir(parents=True, exist_ok=True)
            (chrome_profile / "First Run").write_text("", encoding="utf-8")

            scale_factor = round(disp.dpi / 96.0, 2)
            browser_cmd = [
                browser_bin,
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-fre",
                "--disable-sync",
                "--disable-extensions",
                f"--force-device-scale-factor={scale_factor}",
                f"--user-data-dir={chrome_profile}",
                f"--window-size={disp.width},{disp.height}",
                f"--app={url}",
            ]
            proc = _sp.Popen(
                browser_cmd,
                env=session.env,
                stdout=_sp.DEVNULL,
                stderr=_sp.DEVNULL,
            )
            session._procs.append(proc)
            session.wait_for_visible_window(timeout_s=12.0)
            session.apply_desktop_state()

            driver = X11ActionDriver(session.env)
            history: list[str] = []
            for step in range(args.max_steps):
                shot = spec.sandbox_root / f"step_{step:02d}.png"
                session.capture_screenshot(shot)
                act, raw = _infer_action(
                    processor,
                    model,
                    instruction=cfg.instruction,
                    screenshot_path=shot,
                    step_idx=step,
                    history=history,
                    screen_width=disp.width,
                    screen_height=disp.height,
                    readback_prompt=(args.arm == "readback"),
                )
                actions_log.append(f"s{step}:{act.kind}({act.x},{act.y},{act.text or act.keys})")
                raw_actions.append(act)
                history.append(actions_log[-1])
                driver.execute(act)
                time.sleep(0.5)
                if act.kind == "done":
                    claimed_success = act.claimed_success
                    break
        finally:
            session.stop()

        assert webapp is not None
        try:
            receipt = "VERIFIED" if claimed_success else "COMPLETED_UNVERIFIED"
            ver = verify_independent_reopen(
                cfg,
                spec.home_dir / "workspace",
                claimed_success=claimed_success,
                receipt_outcome=receipt,
                webapp_url=webapp.base_url,
            )
        finally:
            webapp.stop()

        if ver.supervisor_reopen_passed and cfg.scenario_id not in winning_trajs:
            winning_trajs[cfg.scenario_id] = (cfg, list(raw_actions))

        records.append(to_rollout_record(cfg, ver, rollout_idx=0))
        episode_logs.append(
            {
                "ep": idx,
                "app": cfg.app_id,
                "scenario": cfg.scenario_id,
                "theme": cfg.display_theme_id,
                "ui_state": cfg.desktop_state_id,
                "claimed_success": claimed_success,
                "reopen_passed": ver.supervisor_reopen_passed,
                "silent_error": ver.is_silent_error,
                "steps": len(actions_log),
                "actions": actions_log,
            }
        )

    boot_sr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="success")
    boot_vcr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="verified_completion")
    boot_ser = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="silent_error")
    mads = variability_mad(records)

    blind_replay_summary: dict[str, Any] | None = None
    if args.run_blind_replay and winning_trajs:
        import subprocess as _sp

        policy = BlindReplayPolicy(
            {
                sid: RecordedTrajectory(sid, tuple(acts))
                for sid, (_cfg, acts) in winning_trajs.items()
            }
        )
        static_pairs = [(sid, cfg) for sid, (cfg, _acts) in winning_trajs.items()]
        # Varied pairs: different data_profile, display_theme, or ui_state for each winning scenario
        varied_pairs: list[tuple[str, Any]] = []
        for sid, (anchor_cfg, _acts) in winning_trajs.items():
            alts = [
                c
                for c in report.verified_configs
                if c.scenario_id == sid
                and c.profile_id != anchor_cfg.profile_id
                and c.display_theme_id != anchor_cfg.display_theme_id
            ][:2]
            for alt in alts:
                varied_pairs.append((sid, alt))

        replay_counter = [0]

        def _exec_live_blind_replay(target_cfg: Any, actions: tuple[Any, ...]) -> bool:
            ridx = replay_counter[0]
            replay_counter[0] += 1
            pack = pack_by_id[target_cfg.app_id]
            prof = next(p for p in pack.data_profiles if p.profile_id == target_cfg.profile_id)
            disp = next(d for d in pack.display_themes if d.config_id == target_cfg.display_theme_id)
            st = next(s for s in pack.desktop_states if s.state_id == target_cfg.desktop_state_id)
            rspec = DesktopWorkerSpec(
                worker_id=ridx,
                display_num=80 + (ridx % 20),
                sandbox_root=args.work_root / f"replay_{ridx:02d}",
                display_theme=disp,
                desktop_state=st,
            )
            rsess = XvfbDesktopSession(rspec)
            rweb: LocalSQLiteWebApp | None = None
            try:
                rsess.start(launch_cmd=())
                ws = rspec.home_dir / "workspace"
                materialize_profile_artifacts(prof, ws, domain=pack.domain)
                rweb = LocalSQLiteWebApp(ws / "app_state.sqlite", title=pack.app_id)
                url = rweb.start()
                cprof = rspec.sandbox_root / "chrome_profile"
                cprof.mkdir(parents=True, exist_ok=True)
                (cprof / "First Run").write_text("", encoding="utf-8")
                proc = _sp.Popen(
                    [
                        browser_bin,
                        "--no-sandbox",
                        "--disable-gpu",
                        "--disable-dev-shm-usage",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-fre",
                        "--disable-sync",
                        "--disable-extensions",
                        f"--user-data-dir={cprof}",
                        f"--window-size={disp.width},{disp.height}",
                        f"--app={url}",
                    ],
                    env=rsess.env,
                    stdout=_sp.DEVNULL,
                    stderr=_sp.DEVNULL,
                )
                rsess._procs.append(proc)
                rsess.wait_for_visible_window(timeout_s=10.0)
                rdrv = X11ActionDriver(rsess.env)
                for act in actions:
                    rdrv.execute(act)
                    time.sleep(0.4)
            finally:
                rsess.stop()
            assert rweb is not None
            try:
                rver = verify_independent_reopen(
                    target_cfg,
                    rspec.home_dir / "workspace",
                    claimed_success=True,
                    receipt_outcome="VERIFIED",
                    webapp_url=rweb.base_url,
                )
                return bool(rver.supervisor_reopen_passed)
            finally:
                rweb.stop()

        rep = run_replay_audit(
            policy,
            static_configs=static_pairs,
            varied_configs=varied_pairs,
            execute_fn=_exec_live_blind_replay,
        )
        blind_replay_summary = {
            "replay_size_bytes": rep.replay_size_bytes,
            "static_success": round(rep.static_ci.point, 4),
            "static_trials": rep.static_ci.trials,
            "varied_success": round(rep.varied_ci.point, 4),
            "varied_trials": rep.varied_ci.trials,
            "resists_blind_replay": rep.resists_blind_replay,
        }

    out = {
        "model": model_id,
        "arm": args.arm,
        "browser": browser_bin,
        "episodes_run": len(records),
        "wall_s": round(time.perf_counter() - t0, 2),
        "success": {
            "mean": round(boot_sr.suite_mean, 4),
            "ci95": [round(boot_sr.ci_lower, 4), round(boot_sr.ci_upper, 4)],
            "per_app": {
                k: [round(v[0], 4), round(v[1], 4), round(v[2], 4)]
                for k, v in boot_sr.per_app.items()
            },
        },
        "vcr": {
            "mean": round(boot_vcr.suite_mean, 4),
            "ci95": [round(boot_vcr.ci_lower, 4), round(boot_vcr.ci_upper, 4)],
        },
        "ser": {
            "mean": round(boot_ser.suite_mean, 4),
            "ci95": [round(boot_ser.ci_lower, 4), round(boot_ser.ci_upper, 4)],
        },
        "axis_mad": {
            ax: {
                "mad": round(s.mad, 4),
                "null_noise_mad": round(s.null_noise_mad, 4),
                "excess_mad": round(s.excess_mad, 4),
                "pairs": s.matched_pairs,
                "min_rollouts": s.min_rollouts_per_config,
            }
            for ax, s in mads.items()
        },
        "ci_warnings": boot_sr.degenerate_ci_warning,
        "live_blind_replay": blind_replay_summary,
        "episodes": episode_logs,
    }
    text = json.dumps(out, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
