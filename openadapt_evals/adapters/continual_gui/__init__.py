"""OpenAdapt 4-App Docker Software-Upgrade Drift benchmark (v1 -> v2).

An OpenAdapt-authored suite hosted in this repository (not an external paper
or upstream benchmark repo). Each of four self-hosted web apps is run from a
pinned v1 Docker release and a pinned v2 Docker release; the same task goal is
attempted on v1 (baseline), on v2 zero-shot, and on v2 under a
continual-learning isolation slice.

Pinned Docker release pairs (v1 -> v2):

- Gitea:   ``gitea/gitea:1.21.11`` -> ``gitea/gitea:1.23.6``
- Vikunja: ``vikunja/vikunja:0.23.0`` -> ``vikunja/vikunja:0.24.6``
- Memos:   ``neosmemo/memos:0.18.2`` -> ``neosmemo/memos:0.24.0``
- Mealie:  ``ghcr.io/mealie-recipes/mealie:v1.12.0`` -> ``ghcr.io/mealie-recipes/mealie:v2.8.0``

Without live hooks (``mode="live"`` plus both ``live_step_fn`` and
``live_evaluate_fn``) the adapter runs in fixture mode only: steps and verdicts
come from the deterministic offline fixture, and every observation and verdict
is labeled ``fixture_only=True``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openadapt_evals.adapters.base import (
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
)
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    LiveEvaluateFn,
    LiveStepFn,
    SnapshotVerifiedExternalAdapter,
)

# The suite is hosted in this repository; there is no separate upstream repo.
UPSTREAM_REPO = "OpenAdaptAI/openadapt-evals"

BENCHMARK_TITLE = "OpenAdapt 4-App Docker Software-Upgrade Drift (v1 -> v2)"


@dataclass(frozen=True)
class DriftReleasePair:
    """A pinned v1 -> v2 Docker release pair for one app."""

    app: str
    image: str
    from_version: str
    to_version: str

    @property
    def docker_image_v1(self) -> str:
        return f"{self.image}:{self.from_version}"

    @property
    def docker_image_v2(self) -> str:
        return f"{self.image}:{self.to_version}"


# Order is load-bearing: task IDs and expected tokens derive from the index.
DRIFT_RELEASE_PAIRS: tuple[DriftReleasePair, ...] = (
    DriftReleasePair("gitea", "gitea/gitea", "1.21.11", "1.23.6"),
    DriftReleasePair("mealie", "ghcr.io/mealie-recipes/mealie", "v1.12.0", "v2.8.0"),
    DriftReleasePair("vikunja", "vikunja/vikunja", "0.23.0", "0.24.6"),
    DriftReleasePair("memos", "neosmemo/memos", "0.18.2", "0.24.0"),
)

_DRIFT_GOALS: dict[str, str] = {
    "gitea": "Create an issue in a repository",
    "mealie": "Create a recipe",
    "vikunja": "Create a task in a project",
    "memos": "Publish a tagged memo",
}

DRIFT_STAGES: tuple[str, ...] = ("v1_baseline", "v2_drift_zero_shot", "v2_drift_continual")


def build_continual_gui_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, pair in enumerate(DRIFT_RELEASE_PAIRS, start=1):
        app, v1, v2 = pair.app, pair.from_version, pair.to_version
        goal = _DRIFT_GOALS[app]
        for stage in DRIFT_STAGES:
            tid = f"cgui_{app}_{stage}_{idx:02d}"
            is_v1 = stage == "v1_baseline"
            tasks.append(
                BenchmarkTask(
                    task_id=tid,
                    instruction=f"[UpgradeDrift/{app} {v1}->{v2} ({stage})] {goal}.",
                    domain=f"continual_gui:{app}",
                    initial_state_ref=f"{app}:{v1 if is_v1 else v2}",
                    time_limit_steps=20,
                    raw_config={
                        "app": app,
                        "from_version": v1,
                        "to_version": v2,
                        "docker_image_v1": pair.docker_image_v1,
                        "docker_image_v2": pair.docker_image_v2,
                        "docker_image": pair.docker_image_v1 if is_v1 else pair.docker_image_v2,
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
    """BenchmarkAdapter for the OpenAdapt 4-App Docker Software-Upgrade Drift benchmark.

    Fixture-only unless ``config.mode == "live"`` and both ``live_step_fn`` and
    ``live_evaluate_fn`` are attached. In particular, live mode with only a
    ``service_url`` still verifies against the offline fixture and is labeled
    ``fixture_only=True``.
    """

    benchmark_name = "continual_gui"

    def __init__(
        self,
        config: ContinualGUIConfig | None = None,
        *,
        live_step_fn: LiveStepFn | None = None,
        live_evaluate_fn: LiveEvaluateFn | None = None,
        **kwargs,
    ) -> None:
        super().__init__(
            tasks=build_continual_gui_tasks(),
            config=config or ContinualGUIConfig(),
            live_step_fn=live_step_fn,
            live_evaluate_fn=live_evaluate_fn,
            **kwargs,
        )

    @property
    def fixture_only(self) -> bool:
        return not (
            self.config.mode == "live"
            and self._live_step_fn is not None
            and self._live_evaluate_fn is not None
        )

    def _build_observation(
        self, task: BenchmarkTask, info: dict[str, Any] | None = None
    ) -> BenchmarkObservation:
        obs = super()._build_observation(task, info)
        obs.raw_observation["benchmark_title"] = BENCHMARK_TITLE
        obs.raw_observation["fixture_only"] = self.fixture_only
        return obs

    def evaluate_with_details(
        self, task: BenchmarkTask
    ) -> tuple[BenchmarkResult, dict[str, Any]]:
        result, details = super().evaluate_with_details(task)
        live_verdict = self.config.mode == "live" and self._live_evaluate_fn is not None
        details = dict(details)
        details["fixture_only"] = self.fixture_only
        details["verification_source"] = "live" if live_verdict else "fixture"
        return result, details


class ContinualGUIEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: ContinualGUIAdapter | None = None) -> None:
        super().__init__(adapter or ContinualGUIAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "BENCHMARK_TITLE",
    "DRIFT_RELEASE_PAIRS",
    "DRIFT_STAGES",
    "DriftReleasePair",
    "build_continual_gui_tasks",
    "ContinualGUIConfig",
    "ContinualGUIAdapter",
    "ContinualGUIEnvironment",
]
