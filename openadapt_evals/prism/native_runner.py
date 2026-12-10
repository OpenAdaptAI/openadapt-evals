"""Native desktop closed-loop runner and cross-OS lab adapter for PRISM-Desktop.

Runs real native desktop applications (spreadsheets, documents, raster/vector
editors, email clients) inside isolated Linux ``Xvfb`` sandboxes or cross-OS
lab hosts (``windows_lab``, ``macos_lab``), executes multi-step GUI episodes,
closes the application cleanly, and verifies persisted file changes via
independent-session disk reopen (``verify_independent_reopen``).

Zero per-app code lives in this module; all commands and expected effects come
from declarative :class:`AppPack` JSON packs.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    XvfbDesktopSession,
)
from openadapt_evals.prism.live_executor import (
    GUIAction,
    X11ActionDriver,
    verify_independent_reopen,
)
from openadapt_evals.prism.schema import AppPack, ResolvedConfig
from openadapt_evals.prism.seeders import materialize_profile_artifacts
from openadapt_evals.prism.verifier import DualVerificationResult

NATIVE_ARTIFACT_SUFFIXES: tuple[str, ...] = (".ods", ".odt", ".png", ".svg", ".mbox", ".csv")


@dataclass(frozen=True)
class NativeEpisodeResult:
    """Result of one closed-loop native desktop application episode."""

    config_id: str
    app_id: str
    os_target: str
    launched_cmd: tuple[str, ...]
    artifact_path: str | None
    steps: int
    verification: DualVerificationResult
    wall_s: float


def build_native_launch_command(
    pack: AppPack,
    artifacts: list[Path],
    *,
    os_target: str = "linux_xvfb",
) -> tuple[list[str], Path | None]:
    """Attach the primary seeded artifact to a declarative pack's launch command."""
    data_files = [
        p
        for p in artifacts
        if p.name != "prism_profile_manifest.json"
        and p.suffix.lower() in NATIVE_ARTIFACT_SUFFIXES
    ]
    primary = data_files[0] if data_files else None
    cmd = list(pack.launch_cmd)
    if os_target == "macos_lab" and primary is not None:
        return ["open", "-W", str(primary)], primary
    if os_target == "windows_lab" and primary is not None:
        return ["cmd", "/c", "start", "", str(primary)], primary
    if cmd and primary is not None:
        cmd.append(str(primary))
    return cmd, primary


def run_native_desktop_episode(
    pack: AppPack,
    config: ResolvedConfig,
    *,
    worker_spec: DesktopWorkerSpec,
    step_policy: Callable[[ResolvedConfig, Path, int, list[str]], GUIAction],
    max_steps: int = 8,
    os_target: str = "linux_xvfb",
) -> NativeEpisodeResult:
    """Run one closed-loop native desktop episode and verify persisted reopen."""
    t0 = time.perf_counter()
    profile = next(p for p in pack.data_profiles if p.profile_id == config.profile_id)
    session = XvfbDesktopSession(worker_spec)
    actions_log: list[str] = []
    claimed_success = False
    cmd: list[str] = []
    primary: Path | None = None

    try:
        session.start(launch_cmd=())
        ws = worker_spec.home_dir / "workspace"
        artifacts = materialize_profile_artifacts(profile, ws, domain=pack.domain)
        cmd, primary = build_native_launch_command(pack, artifacts, os_target=os_target)

        if cmd and shutil.which(cmd[0]):
            proc = subprocess.Popen(
                cmd,
                env=session.env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            session._procs.append(proc)
            session.wait_for_visible_window(timeout_s=12.0)

        driver = X11ActionDriver(session.env)
        for step in range(max_steps):
            shot = worker_spec.sandbox_root / f"native_step_{step:02d}.png"
            if shutil.which("scrot") or shutil.which("import"):
                session.capture_screenshot(shot)
            act = step_policy(config, shot, step, actions_log)
            actions_log.append(f"s{step}:{act.kind}({act.x},{act.y},{act.text or act.keys})")
            driver.execute(act)
            if act.kind == "done":
                claimed_success = act.claimed_success
                break
    finally:
        # Terminate native app cleanly before independent-session disk reopen check
        session.stop()

    receipt = "VERIFIED" if claimed_success else "COMPLETED_UNVERIFIED"
    ver = verify_independent_reopen(
        config,
        worker_spec.home_dir / "workspace",
        claimed_success=claimed_success,
        receipt_outcome=receipt,
    )
    return NativeEpisodeResult(
        config_id=config.config_id,
        app_id=pack.app_id,
        os_target=os_target,
        launched_cmd=tuple(cmd),
        artifact_path=str(primary) if primary else None,
        steps=len(actions_log),
        verification=ver,
        wall_s=round(time.perf_counter() - t0, 2),
    )
