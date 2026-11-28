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
