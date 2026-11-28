"""4-App v1->v2 UI Drift + Continual GUI Agents adapter."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "OpenAdaptAI/continual-gui-drift"

_DRIFT_APPS: tuple[tuple[str, str, str, str], ...] = (
    ("gitea", "1.21.11", "1.22.6", "Create repository issue after navigation bar upgrade"),
    ("mealie", "v1.12.0", "v2.4.2", "Create recipe after Vuetify v2->v3 form migration"),
    ("vikunja", "0.23.0", "0.24.6", "Create project task after Vue modal layout change"),
    ("memos", "0.21.0", "0.23.0", "Publish tagged memo after editor toolbar redesign"),
)


def build_continual_gui_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (app, v1, v2, goal) in enumerate(_DRIFT_APPS, start=1):
        for stage in ("v1_baseline", "v2_drift_zero_shot", "v2_drift_continual"):
            tid = f"cgui_{app}_{stage}_{idx:02d}"
            tasks.append(
                BenchmarkTask(
                    task_id=tid,
                    instruction=f"[ContinualGUI/{app} {v1}->{v2} ({stage})] {goal}.",
                    domain=f"continual_gui:{app}",
                    initial_state_ref=f"{app}:{v1 if stage == 'v1_baseline' else v2}",
                    time_limit_steps=20,
                    raw_config={
                        "app": app,
                        "from_version": v1,
                        "to_version": v2,
                        "stage": stage,
                        "isolation_mode": (
                            "continual_learning" if stage == "v2_drift_continual" else "iid_ephemeral"
                        ),
                    },
                    evaluation_spec={
                        "expected_token": f"CGUI-{idx:02d}-{stage}",
                        "stage": stage,
                    },
                )
            )
    return tasks


@dataclass
class ContinualGUIConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO


class ContinualGUIAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for 4-App v1->v2 UI Drift + Continual GUI Agents."""

    benchmark_name = "continual_gui"

    def __init__(self, config: ContinualGUIConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_continual_gui_tasks(),
            config=config or ContinualGUIConfig(),
            **kwargs,
        )


class ContinualGUIEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: ContinualGUIAdapter | None = None) -> None:
        super().__init__(adapter or ContinualGUIAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_continual_gui_tasks",
    "ContinualGUIConfig",
    "ContinualGUIAdapter",
    "ContinualGUIEnvironment",
]
