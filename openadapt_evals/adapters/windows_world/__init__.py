"""WindowsWorld + WorldGUI adapter targeting local winlab."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "WindowsWorld+WorldGUI"

_WINDOWS_TASKS: tuple[tuple[str, str, str], ...] = (
    ("windows_world", "excel", "Compute quarterly revenue sum in Excel and save workbook"),
    ("windows_world", "word", "Format executive summary header in Word and export PDF"),
    ("windows_world", "edge", "Download compliance CSV in Edge and move to reports folder"),
    ("world_gui", "vscode", "Configure Python formatter setting in VS Code and save"),
    ("world_gui", "gimp", "Resize banner PNG to 800x600 in GIMP and export"),
    ("world_gui", "powershell", "Archive Windows event logs via PowerShell script"),
)


def build_windows_world_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (suite, app, desc) in enumerate(_WINDOWS_TASKS, start=1):
        tid = f"{suite}_{app}_{idx:02d}"
        tasks.append(
            BenchmarkTask(
                task_id=tid,
                instruction=f"[{suite}/{app}] {desc}.",
                domain=f"windows_world:{suite}",
                initial_state_ref=f"winlab_snapshot:{app}",
                time_limit_steps=25,
                raw_config={"suite": suite, "app": app},
                evaluation_spec={"expected_token": f"WINW-{idx:02d}", "suite": suite},
            )
        )
    return tasks


@dataclass
class WindowsWorldConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO
    winlab_path: Path = field(default_factory=lambda: Path.home() / "oa" / "scratch" / "winlab")


class WindowsWorldAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for WindowsWorld + WorldGUI on winlab."""

    benchmark_name = "windows_world"

    def __init__(self, config: WindowsWorldConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_windows_world_tasks(),
            config=config or WindowsWorldConfig(),
            **kwargs,
        )


class WindowsWorldEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: WindowsWorldAdapter | None = None) -> None:
        super().__init__(adapter or WindowsWorldAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_windows_world_tasks",
    "WindowsWorldConfig",
    "WindowsWorldAdapter",
    "WindowsWorldEnvironment",
]
