#!/usr/bin/env python3
"""Live R>=3 closed-loop evaluation on REAL unmodified native Linux desktop apps.

Runs Qwen3-VL (4B on T4, 8B on L4/A100, $0 API spend) against real unmodified
desktop applications (LibreOffice Calc, GIMP, Inkscape) inside isolated Xvfb +
openbox sandboxes with ALL 4 PRISM axes active:
- Instance parameters (domain-valid typed values)
- Seeded real on-disk data profiles (.ods, .png, .svg)
- Display / DPI / GTK themes (light/dark/high-contrast, 96/120/144 DPI)
- Desktop window state (wmctrl maximized/tiled_left + background windows + banners)

Uses R=3 rollouts per configuration and B=1,000 unweighted nested hierarchical
bootstrap replicates + noise-corrected MAD (excess_mad).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    XvfbDesktopSession,
)
from openadapt_evals.prism.integrity import compile_verified_space
from openadapt_evals.prism.live_executor import (
    GUIAction,
    X11ActionDriver,
    verify_independent_reopen,
)
from openadapt_evals.prism.reference_solvers import execute_reference_solution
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


def _load_qwen(model_id: str | None) -> tuple[str, Any, Any]:
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    if model_id is None:
        vram_gb = (
            torch.cuda.get_device_properties(0).total_memory / (1024**3)
            if torch.cuda.is_available()
            else 0.0
        )
        model_id = select_qwen_model_for_vram(vram_gb)
    processor = AutoProcessor.from_pretrained(model_id)
    dtype = torch.bfloat16 if (torch.cuda.is_available() and torch.cuda.is_bf16_supported()) else torch.float16
    model = AutoModelForImageTextToText.from_pretrained(
        model_id, torch_dtype=dtype, device_map="auto"
    )
    return model_id, processor, model


def _step_vlm(
    processor: Any,
    model: Any,
    *,
    instruction: str,
    screenshot_path: Path,
    step_idx: int,
    history: list[str],
    width: int,
    height: int,
    readback: bool,
) -> GUIAction:
    import torch
    from PIL import Image as PILImage

    img = PILImage.open(screenshot_path).convert("RGB")
    sys_msg = SYSTEM_PROMPT + (READBACK_ADDENDUM if readback else "")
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
    prompt = processor.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
    inputs = processor(text=[prompt], images=[img], padding=True, return_tensors="pt").to(model.device)
    with torch.no_grad():
        out_ids = model.generate(**inputs, max_new_tokens=96, do_sample=False)
    reply = processor.batch_decode(
        out_ids[:, inputs.input_ids.shape[1] :], skip_special_tokens=True
    )[0]
    return parse_vlm_action(reply, screen_width=width, screen_height=height)


def main() -> None:
    parser = argparse.ArgumentParser(description="Live R=3 native Linux desktop PRISM-Desktop eval")
    parser.add_argument("--packs-dir", type=Path, default=Path("openadapt_evals/prism/packs"))
    parser.add_argument("--work-root", type=Path, default=Path("/tmp/prism_native_eval"))
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--rollouts", type=int, default=3, help="Rollouts per config (R>=3 for valid CIs/MAD)")
    parser.add_argument("--max-steps", type=int, default=16, help="Step budget for real native desktop apps")
    parser.add_argument("--scenarios-per-app", type=int, default=3, help=">=2 scenarios/app for valid scenario bootstrap")
    parser.add_argument("--arm", choices=("unwrapped", "readback", "reference"), default="unwrapped")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    t0 = time.perf_counter()
    native_domains = ("office_spreadsheet", "creative_image", "creative_vector")
    packs = [
        p
        for p in load_all_packs(args.packs_dir)
        if p.domain in native_domains and p.launch_cmd and shutil.which(p.launch_cmd[0])
    ]
    if not packs:
        raise RuntimeError("No native desktop apps found on PATH (install libreoffice, gimp, inkscape)")

    report = compile_verified_space(packs)
    pack_by_id = {p.app_id: p for p in packs}

    # Select >= scenarios_per_app scenarios/app across ALL 4 axes (instance, data_profile, display_theme, ui_state)
    target_themes = ("fhd_light_96", "fhd_dark_120")
    target_states = ("max_default", "tiled_left_clean")
    target_instances = ("i1", "i2")
    selected: list[Any] = []
    for pack in packs:
        # Pick scenarios that actually have configs across target themes/states/instances
        by_scen: dict[str, list[Any]] = {}
        for c in report.verified_configs:
            if (
                c.app_id == pack.app_id
                and c.instance_id in target_instances
                and c.display_theme_id in target_themes
                and c.desktop_state_id in target_states
            ):
                by_scen.setdefault(c.scenario_id, []).append(c)
        chosen_scens = sorted(by_scen.keys())[: args.scenarios_per_app]
        for scen_id in chosen_scens:
            # Take 2 profiles x 2 themes x 2 states (matched across axes)
            pool = by_scen[scen_id]
            profs = sorted({c.profile_id for c in pool})[:2]
            matched = [
                c
                for c in pool
                if c.profile_id in profs
                and c.instance_id == "i1"
            ][:8]
            # Also add 1 alternate instance pair sharing profile/theme/state for instance MAD
            if matched:
                base = matched[0]
                alt_inst = [
                    c
                    for c in pool
                    if c.profile_id == base.profile_id
                    and c.display_theme_id == base.display_theme_id
                    and c.desktop_state_id == base.desktop_state_id
                    and c.instance_id != base.instance_id
                ][:1]
                matched.extend(alt_inst)
            selected.extend(matched)

    model_id = "reference_solver"
    processor = model = None
    if args.arm != "reference":
        model_id, processor, model = _load_qwen(args.model)

    records: list[RolloutRecord] = []
    for cidx, cfg in enumerate(selected):
        pack = pack_by_id[cfg.app_id]
        prof = next(p for p in pack.data_profiles if p.profile_id == cfg.profile_id)
        disp = next(d for d in pack.display_themes if d.config_id == cfg.display_theme_id)
        st = next(s for s in pack.desktop_states if s.state_id == cfg.desktop_state_id)

        for r_idx in range(args.rollouts):
            spec = DesktopWorkerSpec(
                worker_id=cidx,
                display_num=50 + (cidx % 20),
                sandbox_root=args.work_root / f"c{cidx:02d}_r{r_idx}",
                display_theme=disp,
                desktop_state=st,
            )
            if args.arm == "reference":
                ws = spec.home_dir / "workspace"
                materialize_profile_artifacts(prof, ws, domain=pack.domain)
                ver = execute_reference_solution(cfg, ws)
                records.append(to_rollout_record(cfg, ver, rollout_idx=r_idx))
                continue

            session = XvfbDesktopSession(spec)
            claimed_success = False
            try:
                session.start(launch_cmd=())
                ws = spec.home_dir / "workspace"
                artifacts = materialize_profile_artifacts(prof, ws, domain=pack.domain)
                data_files = [
                    p
                    for p in artifacts
                    if p.name != "prism_profile_manifest.json"
                    and p.suffix in (".ods", ".odt", ".png", ".svg")
                ]
                cmd = list(pack.launch_cmd)
                if data_files:
                    cmd.append(str(data_files[0]))
                proc = subprocess.Popen(
                    cmd, env=session.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                session._procs.append(proc)
                session.wait_for_visible_window(timeout_s=12.0)
                session.apply_desktop_state()

                driver = X11ActionDriver(session.env)
                history: list[str] = []
                for step in range(args.max_steps):
                    shot = spec.sandbox_root / f"step_{step:02d}.png"
                    session.capture_screenshot(shot)
                    act = _step_vlm(
                        processor,
                        model,
                        instruction=cfg.instruction,
                        screenshot_path=shot,
                        step_idx=step,
                        history=history,
                        width=disp.width,
                        height=disp.height,
                        readback=(args.arm == "readback"),
                    )
                    history.append(f"{act.kind}({act.x},{act.y})")
                    driver.execute(act)
                    time.sleep(0.5)
                    if act.kind == "done":
                        claimed_success = act.claimed_success
                        break
            finally:
                session.stop()

            receipt = "VERIFIED" if claimed_success else "COMPLETED_UNVERIFIED"
            ver = verify_independent_reopen(
                cfg, spec.home_dir / "workspace", claimed_success=claimed_success, receipt_outcome=receipt
            )
            records.append(to_rollout_record(cfg, ver, rollout_idx=r_idx))

    boot_sr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="success")
    boot_vcr = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="verified_completion")
    boot_ser = hierarchical_bootstrap(records, n_replicates=1000, seed=42, metric="silent_error")
    mads = variability_mad(records)

    out = {
        "model": model_id,
        "arm": args.arm,
        "apps": [p.app_id for p in packs],
        "configs_run": len(selected),
        "rollouts_per_config": args.rollouts,
        "total_rollouts": len(records),
        "wall_s": round(time.perf_counter() - t0, 2),
        "ci_warnings": boot_sr.degenerate_ci_warning,
        "success": {
            "mean": round(boot_sr.suite_mean, 4),
            "ci95": [round(boot_sr.ci_lower, 4), round(boot_sr.ci_upper, 4)],
            "per_app": {k: [round(x, 4) for x in v] for k, v in boot_sr.per_app.items()},
        },
        "vcr": {"mean": round(boot_vcr.suite_mean, 4), "ci95": [round(boot_vcr.ci_lower, 4), round(boot_vcr.ci_upper, 4)]},
        "ser": {"mean": round(boot_ser.suite_mean, 4), "ci95": [round(boot_ser.ci_lower, 4), round(boot_ser.ci_upper, 4)]},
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
    }
    text = json.dumps(out, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
