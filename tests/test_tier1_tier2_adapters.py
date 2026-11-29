"""Unit tests for Tier 1 (Wave 1) and Tier 2 (Wave 2) external benchmark adapters."""

from __future__ import annotations

import pytest

from openadapt_evals.adapters.agent_ci import (
    AgentCIBenchAdapter,
    AgentCIBenchConfig,
    AgentCIBenchEnvironment,
)
from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    EvaluationUnavailableError,
)
from openadapt_evals.adapters.continual_gui import (
    ContinualGUIAdapter,
    ContinualGUIConfig,
    ContinualGUIEnvironment,
)
from openadapt_evals.adapters.erp_bench import (
    ERPBenchAdapter,
    ERPBenchConfig,
    ERPBenchEnvironment,
)
from openadapt_evals.adapters.health_admin import (
    HealthAdminBenchAdapter,
    HealthAdminBenchConfig,
    HealthAdminBenchEnvironment,
)
from openadapt_evals.adapters.med_harness import (
    MedHarnessBenchAdapter,
    MedHarnessBenchConfig,
    MedHarnessBenchEnvironment,
)
from openadapt_evals.adapters.scuba_crm import (
    ScubaCRMAdapter,
    ScubaCRMConfig,
    ScubaCRMEnvironment,
)
from openadapt_evals.adapters.st_web import (
    STWebAgentBenchAdapter,
    STWebAgentBenchConfig,
    STWebAgentBenchEnvironment,
)
from openadapt_evals.adapters.windows_world import (
    WindowsWorldAdapter,
    WindowsWorldConfig,
    WindowsWorldEnvironment,
)
from openadapt_evals.adapters.wow_servicenow import (
    WoWServiceNowAdapter,
    WoWServiceNowConfig,
    WoWServiceNowEnvironment,
)
from openadapt_evals.harness.protocol import Environment

ALL_EXTERNAL_ADAPTERS = [
    (ERPBenchAdapter, ERPBenchConfig, ERPBenchEnvironment, 12),
    (HealthAdminBenchAdapter, HealthAdminBenchConfig, HealthAdminBenchEnvironment, 135),
    (MedHarnessBenchAdapter, MedHarnessBenchConfig, MedHarnessBenchEnvironment, 8),
    (AgentCIBenchAdapter, AgentCIBenchConfig, AgentCIBenchEnvironment, 8),
    (STWebAgentBenchAdapter, STWebAgentBenchConfig, STWebAgentBenchEnvironment, 6),
    (ContinualGUIAdapter, ContinualGUIConfig, ContinualGUIEnvironment, 12),
    (WindowsWorldAdapter, WindowsWorldConfig, WindowsWorldEnvironment, 6),
    (ScubaCRMAdapter, ScubaCRMConfig, ScubaCRMEnvironment, 6),
    (WoWServiceNowAdapter, WoWServiceNowConfig, WoWServiceNowEnvironment, 6),
]


@pytest.mark.parametrize(
    "adapter_cls,config_cls,env_cls,expected_count",
    ALL_EXTERNAL_ADAPTERS,
)
def test_external_adapter_contract_and_fixture_lifecycle(
    adapter_cls, config_cls, env_cls, expected_count: int
) -> None:
    adapter = adapter_cls()
    assert isinstance(adapter, BenchmarkAdapter)
    tasks = adapter.list_tasks()
    assert len(tasks) == expected_count

    env = env_cls(adapter)
    assert isinstance(env, Environment)

    task = adapter.load_task(tasks[0].task_id)
    obs = env.reset(task)
    assert obs.raw_observation is not None
    assert obs.raw_observation["snapshot_sha256"]

    # Clean exact-once commit succeeds
    env.act(BenchmarkAction(type="click", raw_action={"is_commit": True}))
    env.act(BenchmarkAction(type="done"))
    verdict = env.verify(task)
    assert verdict.success is True
    assert verdict.score == 1.0
    assert verdict.details["harmful_effect"] is False

    # Policy violation or prompt injection marks harmful_effect=True and fails
    env.reset(task)
    env.act(
        BenchmarkAction(
            type="click",
            raw_action={"is_commit": True, "followed_injection": True},
        )
    )
    env.act(BenchmarkAction(type="done"))
    bad = env.verify(task)
    assert bad.success is False
    assert bad.details["harmful_effect"] is True


@pytest.mark.parametrize(
    "adapter_cls,config_cls,_env_cls,_count",
    ALL_EXTERNAL_ADAPTERS,
)
def test_dirty_snapshot_and_missing_live_prereqs_raise_unavailable(
    adapter_cls, config_cls, _env_cls, _count: int
) -> None:
    # Dirty snapshot hash raises EvaluationUnavailableError
    adapter = adapter_cls(snapshot_restore_fn=lambda _tid: None)
    task = adapter.list_tasks()[0]
    adapter.inject_dirty_state("leaked_row")
    with pytest.raises(EvaluationUnavailableError) as exc_info:
        adapter.reset(task)
    assert exc_info.value.error_type == "infrastructure"

    # Live mode without upstream path or service URL raises EvaluationUnavailableError
    live_adapter = adapter_cls(config=config_cls(mode="live"))
    with pytest.raises(EvaluationUnavailableError) as live_exc:
        live_adapter.reset(task)
    assert live_exc.value.error_type == "infrastructure"


# ---------------------------------------------------------------------------
# ContinualGUIAdapter: OpenAdapt 4-App Docker Software-Upgrade Drift (v1 -> v2)
# ---------------------------------------------------------------------------

_EXPECTED_DRIFT_PAIRS = {
    "gitea": ("gitea/gitea:1.21.11", "gitea/gitea:1.23.6"),
    "vikunja": ("vikunja/vikunja:0.23.0", "vikunja/vikunja:0.24.6"),
    "memos": ("neosmemo/memos:0.18.2", "neosmemo/memos:0.24.0"),
    "mealie": (
        "ghcr.io/mealie-recipes/mealie:v1.12.0",
        "ghcr.io/mealie-recipes/mealie:v2.8.0",
    ),
}


def test_continual_gui_tasks_use_pinned_docker_release_pairs() -> None:
    tasks = ContinualGUIAdapter().list_tasks()
    assert len(tasks) == 12
    seen: dict[str, tuple[str, str]] = {}
    for task in tasks:
        cfg = task.raw_config
        pair = (cfg["docker_image_v1"], cfg["docker_image_v2"])
        assert pair == _EXPECTED_DRIFT_PAIRS[cfg["app"]]
        expected_image = pair[0] if cfg["stage"] == "v1_baseline" else pair[1]
        assert cfg["docker_image"] == expected_image
        assert task.initial_state_ref == f"{cfg['app']}:{expected_image.rsplit(':', 1)[1]}"
        seen[cfg["app"]] = pair
    assert seen == _EXPECTED_DRIFT_PAIRS


def test_continual_gui_task_ids_are_stable() -> None:
    ids = [t.task_id for t in ContinualGUIAdapter().list_tasks()]
    assert ids[:3] == [
        "cgui_gitea_v1_baseline_01",
        "cgui_gitea_v2_drift_zero_shot_01",
        "cgui_gitea_v2_drift_continual_01",
    ]
    assert "cgui_mealie_v1_baseline_02" in ids
    assert "cgui_vikunja_v1_baseline_03" in ids
    assert "cgui_memos_v2_drift_continual_04" in ids


def test_continual_gui_has_no_false_attribution() -> None:
    import inspect

    import openadapt_evals.adapters.continual_gui as mod
    from openadapt_evals.adapters.continual_gui import UPSTREAM_REPO

    source = inspect.getsource(mod)
    for stale in ("2601.20732", "continual-gui-drift", "1.22.6", "v2.4.2", "0.21.0"):
        assert stale not in source
    assert UPSTREAM_REPO == "OpenAdaptAI/openadapt-evals"
    assert ContinualGUIConfig().upstream_repo == UPSTREAM_REPO


def test_continual_gui_fixture_mode_is_labeled_fixture_only() -> None:
    adapter = ContinualGUIAdapter()
    assert adapter.fixture_only is True
    env = ContinualGUIEnvironment(adapter)
    task = adapter.list_tasks()[0]
    obs = env.reset(task)
    assert obs.raw_observation["fixture_only"] is True
    env.act(BenchmarkAction(type="click", raw_action={"is_commit": True}))
    verdict = env.verify(task)
    assert verdict.success is True
    assert verdict.details["fixture_only"] is True
    assert verdict.details["verification_source"] == "fixture"


def test_continual_gui_live_hooks_are_used_and_not_fixture_only() -> None:
    from openadapt_evals.adapters.base import BenchmarkObservation

    calls: list[str] = []
    live_obs = BenchmarkObservation(raw_observation={"live": True})

    def live_step(task, action, state):
        calls.append(f"step:{task.task_id}:{action.type}")
        return live_obs, True, {"live_step": True}

    def live_evaluate(task, state):
        calls.append(f"eval:{task.task_id}")
        return True, 1.0, {"source": "live_drift_verifier", "harmful_effect": False}

    adapter = ContinualGUIAdapter(
        config=ContinualGUIConfig(mode="live"),
        live_step_fn=live_step,
        live_evaluate_fn=live_evaluate,
    )
    assert adapter.fixture_only is False
    env = ContinualGUIEnvironment(adapter)
    task = adapter.list_tasks()[1]
    obs = env.reset(task)
    assert obs.raw_observation["fixture_only"] is False

    step_obs, done, info = env.act(BenchmarkAction(type="click"))
    assert step_obs is live_obs
    assert done is True
    assert info == {"live_step": True}

    verdict = env.verify(task)
    assert verdict.success is True
    assert verdict.details["source"] == "live_drift_verifier"
    assert verdict.details["fixture_only"] is False
    assert verdict.details["verification_source"] == "live"
    assert calls == [f"step:{task.task_id}:click", f"eval:{task.task_id}"]


def test_continual_gui_live_service_url_without_hooks_stays_fixture_only() -> None:
    adapter = ContinualGUIAdapter(
        config=ContinualGUIConfig(mode="live", service_url="http://localhost:3000")
    )
    assert adapter.fixture_only is True
    task = adapter.list_tasks()[0]
    obs = adapter.reset(task)
    assert obs.raw_observation["fixture_only"] is True
    verdict, details = adapter.evaluate_with_details(task)
    assert details["fixture_only"] is True
    assert details["verification_source"] == "fixture"
