"""Tests for task-instruction observations (#77) and rollout health/recovery (#78).

No VM or network: adapters are mocks, HTTP is patched.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests

from openadapt_evals.adapters import (
    BenchmarkAction,
    BenchmarkObservation,
    BenchmarkTask,
    WAAMockAdapter,
)
from openadapt_evals.adapters.base import BenchmarkResult, EvaluationUnavailableError
from openadapt_evals.adapters.rl_env import (
    HealthStatus,
    ResetConfig,
    RLEnvironment,
    RolloutCollectionError,
)
from openadapt_evals.adapters.waa.live import (
    AdapterInfrastructureError,
    SetupReadinessError,
    SyntheticTaskError,
    WAALiveAdapter,
    WAALiveConfig,
)
from openadapt_evals.infrastructure.vm_monitor import PoolWorker, worker_health

INSTRUCTION = "Open Notepad"


def _task(task_id: str = "notepad_1", instruction: str = INSTRUCTION) -> BenchmarkTask:
    return BenchmarkTask(task_id=task_id, instruction=instruction, domain="notepad")


def _adapter(
    obs: BenchmarkObservation | None = None,
    *,
    instruction: str = INSTRUCTION,
    check_connection: bool | None = None,
) -> MagicMock:
    """A spec'd adapter mock; ``check_connection`` is only present if given."""
    spec = ["load_task", "reset", "step", "evaluate", "observe"]
    if check_connection is not None:
        spec.append("check_connection")
    adapter = MagicMock(spec=spec)
    obs = obs or BenchmarkObservation(viewport=(640, 480))
    adapter.load_task.side_effect = lambda task_id: _task(task_id, instruction)
    adapter.reset.return_value = obs
    adapter.step.return_value = (obs, False, {})
    adapter.observe.return_value = obs
    adapter.evaluate.side_effect = lambda task: BenchmarkResult(
        task_id=task.task_id, success=True, score=1.0
    )
    if check_connection is not None:
        adapter.check_connection.return_value = check_connection
    return adapter


def _done_agent(_obs: BenchmarkObservation) -> BenchmarkAction:
    return BenchmarkAction(type="done")


# ---------------------------------------------------------------------------
# #77: RLEnvironment instruction
# ---------------------------------------------------------------------------


class TestCurrentInstruction:
    def test_none_before_reset(self) -> None:
        env = RLEnvironment(_adapter(), default_task_id="notepad_1")

        assert env.current_instruction is None
        assert env.instruction is None

    def test_set_by_reset_and_aliased(self) -> None:
        env = RLEnvironment(_adapter(), default_task_id="notepad_1")

        env.reset()

        assert env.current_instruction == INSTRUCTION
        assert env.instruction == env.current_instruction

    def test_empty_task_instruction_is_none(self) -> None:
        env = RLEnvironment(_adapter(instruction=""), default_task_id="notepad_1")

        obs = env.reset()

        assert env.current_instruction is None
        assert obs.raw_observation is None

    def test_failed_reset_clears_it(self) -> None:
        adapter = _adapter()
        env = RLEnvironment(adapter, default_task_id="notepad_1")
        env.reset()
        adapter.reset.side_effect = ConnectionError("gone")

        with pytest.raises(ConnectionError):
            env.reset()

        assert env.current_instruction is None


class TestObservationInstruction:
    def test_reset_step_observe_carry_instruction_when_raw_is_none(self) -> None:
        adapter_obs = BenchmarkObservation(viewport=(640, 480), raw_observation=None)
        env = RLEnvironment(_adapter(adapter_obs), default_task_id="notepad_1")

        assert env.reset().raw_observation == {"instruction": INSTRUCTION}
        assert env.observe().raw_observation == {"instruction": INSTRUCTION}
        step = env.step(BenchmarkAction(type="wait"))
        assert step.observation.raw_observation == {"instruction": INSTRUCTION}
        assert adapter_obs.raw_observation is None

    def test_caller_dict_is_not_mutated(self) -> None:
        raw = {"source": "adapter"}
        adapter_obs = BenchmarkObservation(viewport=(640, 480), raw_observation=raw)
        env = RLEnvironment(_adapter(adapter_obs), default_task_id="notepad_1")

        obs = env.reset()

        assert obs.raw_observation == {"source": "adapter", "instruction": INSTRUCTION}
        assert obs.raw_observation is not raw
        assert raw == {"source": "adapter"}

    def test_explicit_non_empty_instruction_is_preserved(self) -> None:
        adapter_obs = BenchmarkObservation(
            viewport=(640, 480), raw_observation={"instruction": "Adapter phrasing"}
        )
        env = RLEnvironment(_adapter(adapter_obs), default_task_id="notepad_1")

        assert env.reset().raw_observation["instruction"] == "Adapter phrasing"
        assert env.observe().raw_observation["instruction"] == "Adapter phrasing"

    @pytest.mark.parametrize("empty", ["", None])
    def test_empty_explicit_instruction_is_filled(self, empty: str | None) -> None:
        raw = {"instruction": empty, "k": 1}
        adapter_obs = BenchmarkObservation(viewport=(640, 480), raw_observation=raw)
        env = RLEnvironment(_adapter(adapter_obs), default_task_id="notepad_1")

        obs = env.reset()

        assert obs.raw_observation == {"instruction": INSTRUCTION, "k": 1}
        assert raw == {"instruction": empty, "k": 1}

    def test_observe_before_reset_is_passed_through(self) -> None:
        adapter_obs = BenchmarkObservation(viewport=(640, 480))
        env = RLEnvironment(_adapter(adapter_obs))

        assert env.observe() is adapter_obs
        assert adapter_obs.raw_observation is None

    def test_rollout_agent_sees_instruction_every_step(self) -> None:
        env = RLEnvironment(_adapter(), default_task_id="notepad_1")
        seen: list[str | None] = []

        def agent(obs: BenchmarkObservation) -> BenchmarkAction:
            seen.append((obs.raw_observation or {}).get("instruction"))
            return BenchmarkAction(type="done" if len(seen) == 3 else "wait")

        env.collect_rollout(agent, max_steps=5, stuck_window=0)

        assert seen == [INSTRUCTION] * 3

    def test_mock_adapter_end_to_end(self) -> None:
        adapter = WAAMockAdapter(num_tasks=2, domains=["notepad"])
        task = adapter.list_tasks()[0]
        env = RLEnvironment(adapter, default_task_id=task.task_id)

        obs = env.reset(ResetConfig(task_id=task.task_id))

        assert env.current_instruction == task.instruction
        assert obs.raw_observation["instruction"] == task.instruction


# ---------------------------------------------------------------------------
# #77: WAALiveAdapter._get_observation
# ---------------------------------------------------------------------------


def _response(status: int, *, content: bytes = b"", payload: object = None) -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.content = content
    response.json.return_value = payload
    return response


def _live_adapter() -> WAALiveAdapter:
    with patch.object(WAALiveAdapter, "_auto_detect_waa_examples_path"):
        return WAALiveAdapter(WAALiveConfig(server_url="http://waa.invalid"))


def _observation_responses() -> list[MagicMock]:
    return [
        _response(200, content=b"screenshot-bytes"),
        _response(200, payload={"AT": {"name": "Desktop"}}),
    ]


class TestWAALiveObservationInstruction:
    def test_no_task_leaves_raw_observation_none(self) -> None:
        adapter = _live_adapter()

        with patch("requests.get", side_effect=_observation_responses()):
            obs = adapter._get_observation()

        assert obs.raw_observation is None

    def test_current_task_instruction_is_included(self) -> None:
        adapter = _live_adapter()
        adapter._current_task = _task()

        with patch("requests.get", side_effect=_observation_responses()):
            obs = adapter.observe()

        assert obs.raw_observation == {"instruction": INSTRUCTION}

    def test_explicit_task_overrides_current_task(self) -> None:
        adapter = _live_adapter()
        adapter._current_task = _task(instruction="old")

        with patch("requests.get", side_effect=_observation_responses()):
            obs = adapter._get_observation(_task(instruction="new"))

        assert obs.raw_observation == {"instruction": "new"}

    def test_empty_instruction_leaves_raw_observation_none(self) -> None:
        adapter = _live_adapter()
        adapter._current_task = _task(instruction="")

        with patch("requests.get", side_effect=_observation_responses()):
            obs = adapter.observe()

        assert obs.raw_observation is None

    def test_reset_observation_carries_the_task_being_loaded(self) -> None:
        adapter = _live_adapter()
        task = _task()

        with (
            patch.object(WAALiveAdapter, "check_connection", return_value=True),
            patch("requests.get", side_effect=_observation_responses()),
        ):
            obs = adapter.reset(task)

        assert obs.raw_observation == {"instruction": INSTRUCTION}
        assert adapter._current_task is task

    def test_unreachable_server_reset_is_an_infrastructure_error(self) -> None:
        adapter = _live_adapter()

        with (
            patch.object(WAALiveAdapter, "check_connection", return_value=False),
            pytest.raises(AdapterInfrastructureError, match="Cannot connect"),
        ):
            adapter.reset(_task())

        assert adapter._current_task is None


# ---------------------------------------------------------------------------
# #78: health_check
# ---------------------------------------------------------------------------


class TestHealthCheck:
    def test_reachable_adapter_is_healthy(self) -> None:
        env = RLEnvironment(_adapter(check_connection=True))

        status = env.health_check()

        assert status == HealthStatus(healthy=True, message="adapter is reachable")
        assert status.known

    def test_unreachable_adapter_is_unhealthy(self) -> None:
        status = RLEnvironment(_adapter(check_connection=False)).health_check()

        assert status.healthy is False
        assert "not reachable" in status.message

    def test_raising_check_is_unhealthy(self) -> None:
        adapter = _adapter(check_connection=True)
        adapter.check_connection.side_effect = OSError("tunnel down")

        status = RLEnvironment(adapter).health_check()

        assert status.healthy is False
        assert "tunnel down" in status.message

    def test_adapter_without_probe_is_unknown(self) -> None:
        status = RLEnvironment(_adapter()).health_check()

        assert status.healthy is None
        assert not status.known

    def test_non_boolean_probe_result_is_unknown(self) -> None:
        adapter = MagicMock()  # check_connection() returns a MagicMock

        assert RLEnvironment(adapter).health_check().healthy is None

    def test_mock_adapter_is_unknown(self) -> None:
        env = RLEnvironment(WAAMockAdapter(num_tasks=1))

        assert env.health_check().healthy is None

    def test_live_adapter_probe_is_used(self) -> None:
        env = RLEnvironment(_live_adapter())

        with patch("requests.get", return_value=_response(200)) as get:
            assert env.health_check().healthy is True
        assert get.call_args.args[0] == "http://waa.invalid/probe"

        with patch("requests.get", side_effect=requests.ConnectionError("refused")):
            assert env.health_check().healthy is False


# ---------------------------------------------------------------------------
# #78: collect_rollout retries
# ---------------------------------------------------------------------------


@pytest.fixture
def no_sleep():
    with patch("openadapt_evals.adapters.rl_env.time.sleep") as sleep:
        yield sleep


class TestCollectRolloutRecovery:
    def test_health_check_runs_before_rollout(self, no_sleep: MagicMock) -> None:
        adapter = _adapter(check_connection=True)
        order: list[str] = []
        adapter.check_connection.side_effect = lambda: order.append("health") or True
        adapter.reset.side_effect = lambda task: (
            order.append("reset") or BenchmarkObservation(viewport=(640, 480))
        )
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        env.collect_rollout(_done_agent)

        assert order == ["health", "reset"]
        no_sleep.assert_not_called()

    def test_unhealthy_without_retries_raises_before_reset(self, no_sleep: MagicMock) -> None:
        adapter = _adapter(check_connection=False)
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        with pytest.raises(RolloutCollectionError, match="1 attempt.*health check failed"):
            env.collect_rollout(_done_agent)

        adapter.reset.assert_not_called()

    def test_unhealthy_then_healthy_recovers(self, no_sleep: MagicMock) -> None:
        adapter = _adapter(check_connection=True)
        adapter.check_connection.side_effect = [False, True]
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        rollout = env.collect_rollout(_done_agent, max_retries=1, retry_delay=2.5)

        assert rollout[-1].reward == 1.0
        assert adapter.reset.call_count == 1
        no_sleep.assert_called_once_with(2.5)

    @pytest.mark.parametrize(
        "error",
        [
            ConnectionError("reset dropped"),
            TimeoutError("timed out"),
            requests.ConnectionError("refused"),
            requests.Timeout("read timeout"),
            AdapterInfrastructureError("server crashed"),
            SetupReadinessError("app not focused"),
            EvaluationUnavailableError("evaluator unreachable"),
        ],
        ids=lambda e: type(e).__name__,
    )
    def test_transient_reset_failure_retries_then_succeeds(
        self, no_sleep: MagicMock, error: Exception
    ) -> None:
        adapter = _adapter()
        good = adapter.reset.return_value
        adapter.reset.side_effect = [error, good]
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        rollout = env.collect_rollout(_done_agent, max_retries=2, retry_delay=0)

        assert adapter.reset.call_count == 2
        assert len(rollout) == 1
        assert rollout[-1].reward == 1.0
        no_sleep.assert_called_once_with(0)

    def test_mid_episode_step_failure_restarts_episode(self, no_sleep: MagicMock) -> None:
        adapter = _adapter()
        obs = adapter.reset.return_value
        adapter.step.side_effect = [
            (obs, False, {}),
            ConnectionError("WAA died mid-rollout"),
            (obs, False, {}),
            (obs, False, {}),
        ]
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        def wait_then_done(_obs: BenchmarkObservation) -> BenchmarkAction:
            return BenchmarkAction(type="done" if env.step_count == 1 else "wait")

        rollout = env.collect_rollout(wait_then_done, max_retries=1, retry_delay=0, stuck_window=0)

        assert adapter.reset.call_count == 2
        assert adapter.step.call_count == 4
        # The returned trajectory is the clean second episode only.
        assert [s.info["step"] for s in rollout] == [1, 2]
        assert rollout[-1].reward == 1.0

    def test_infrastructure_evaluation_failure_is_retried(self, no_sleep: MagicMock) -> None:
        adapter = _adapter()
        adapter.evaluate.side_effect = [
            BenchmarkResult(
                task_id="notepad_1",
                success=False,
                score=0.0,
                error_type="infrastructure",
                reason="VM unreachable",
            ),
            BenchmarkResult(task_id="notepad_1", success=True, score=1.0),
        ]
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        rollout = env.collect_rollout(_done_agent, max_retries=1, retry_delay=0)

        assert rollout[-1].reward == 1.0
        assert adapter.reset.call_count == 2

    def test_retries_exhausted_raises_with_cause(self, no_sleep: MagicMock) -> None:
        adapter = _adapter()
        last = ConnectionError("still down")
        adapter.reset.side_effect = [ConnectionError("down"), ConnectionError("down"), last]
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        with pytest.raises(RolloutCollectionError, match="after 3 attempt") as raised:
            env.collect_rollout(_done_agent, max_retries=2, retry_delay=1.0)

        assert raised.value.__cause__ is last
        assert raised.value.error_type == "infrastructure"
        assert isinstance(raised.value, RuntimeError)
        assert adapter.reset.call_count == 3
        assert no_sleep.call_count == 2
        assert env.current_task is None

    def test_default_is_fail_fast(self, no_sleep: MagicMock) -> None:
        adapter = _adapter()
        adapter.reset.side_effect = ConnectionError("down")
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        with pytest.raises(RolloutCollectionError, match="after 1 attempt"):
            env.collect_rollout(_done_agent)

        assert adapter.reset.call_count == 1
        no_sleep.assert_not_called()

    @pytest.mark.parametrize(
        "error",
        [
            ValueError("bad config"),
            TypeError("bug"),
            KeyError("missing"),
            AttributeError("bug"),
            RuntimeError("Call reset() first"),
            SyntheticTaskError("notepad_1"),
            EvaluationUnavailableError("bad score", error_type="evaluation"),
        ],
        ids=lambda e: f"{type(e).__name__}-{getattr(e, 'error_type', '')}",
    )
    def test_fatal_errors_are_not_retried(self, no_sleep: MagicMock, error: Exception) -> None:
        adapter = _adapter()
        adapter.reset.side_effect = error
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        with pytest.raises(type(error)) as raised:
            env.collect_rollout(_done_agent, max_retries=3, retry_delay=0)

        assert raised.value is error
        assert adapter.reset.call_count == 1
        no_sleep.assert_not_called()

    def test_agent_bug_is_not_retried(self, no_sleep: MagicMock) -> None:
        adapter = _adapter()
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        def broken_agent(_obs: BenchmarkObservation) -> BenchmarkAction:
            raise ZeroDivisionError("policy bug")

        with pytest.raises(ZeroDivisionError):
            env.collect_rollout(broken_agent, max_retries=3, retry_delay=0)

        assert adapter.reset.call_count == 1

    @pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
    def test_interrupts_propagate(self, no_sleep: MagicMock, interrupt: type) -> None:
        adapter = _adapter()
        adapter.reset.side_effect = interrupt()
        env = RLEnvironment(adapter, default_task_id="notepad_1")

        with pytest.raises(interrupt):
            env.collect_rollout(_done_agent, max_retries=3, retry_delay=0)

        assert adapter.reset.call_count == 1

    def test_missing_task_id_is_not_retried(self, no_sleep: MagicMock) -> None:
        env = RLEnvironment(_adapter())

        with pytest.raises(ValueError, match="No task_id"):
            env.collect_rollout(_done_agent, max_retries=3, retry_delay=0)

        no_sleep.assert_not_called()

    @pytest.mark.parametrize("max_retries", [-1, True, 1.5, "2"])
    def test_invalid_max_retries(self, max_retries: object) -> None:
        env = RLEnvironment(_adapter(), default_task_id="notepad_1")

        with pytest.raises(ValueError, match="max_retries"):
            env.collect_rollout(_done_agent, max_retries=max_retries)

    @pytest.mark.parametrize("retry_delay", [-0.1, float("nan"), float("inf"), True, "1"])
    def test_invalid_retry_delay(self, retry_delay: object) -> None:
        env = RLEnvironment(_adapter(), default_task_id="notepad_1")

        with pytest.raises(ValueError, match="retry_delay"):
            env.collect_rollout(_done_agent, retry_delay=retry_delay)


# ---------------------------------------------------------------------------
# #78: pool worker health
# ---------------------------------------------------------------------------


class TestWorkerHealth:
    @pytest.mark.parametrize(
        ("status", "waa_ready", "expected"),
        [
            ("ready", True, "ready"),
            ("qualified-ready", True, "ready"),
            ("ready", False, "needs_recovery"),
            ("qualified-ready", False, "needs_recovery"),
            ("qualified-dispatched", False, "busy"),
            ("creating", False, "needs_recovery"),
            ("starting", False, "needs_recovery"),
            ("qualified-starting", True, "needs_recovery"),
            ("reset", False, "needs_recovery"),
            ("deallocated", False, "needs_recovery"),
            ("failed", False, "needs_recovery"),
        ],
    )
    def test_status_mapping(self, status: str, waa_ready: bool, expected: str) -> None:
        worker = PoolWorker(name="w0", ip="10.0.0.1", status=status, waa_ready=waa_ready)

        assert worker_health(worker) == expected

    def test_error_needs_recovery_even_when_ready(self) -> None:
        worker = PoolWorker(
            name="w0", ip="10.0.0.1", status="ready", waa_ready=True, error="docker died"
        )

        assert worker_health(worker) == "needs_recovery"

    def test_error_needs_recovery_even_when_dispatched(self) -> None:
        worker = PoolWorker(name="w0", ip="10.0.0.1", status="qualified-dispatched", error="lost")

        assert worker_health(worker) == "needs_recovery"

    def test_stale_current_task_does_not_mark_requalified_worker_busy(self) -> None:
        worker = PoolWorker(
            name="w0",
            ip="10.0.0.1",
            status="qualified-ready",
            waa_ready=True,
            current_task="previous-task",
        )

        assert worker_health(worker) == "ready"

    def test_pool_status_cli_shows_health_column(self, capsys) -> None:
        from openadapt_evals.benchmarks import vm_cli
        from openadapt_evals.infrastructure.vm_monitor import VMPool

        pool = VMPool(
            pool_id="p1",
            created_at="2026-12-13T00:00:00",
            resource_group="rg",
            location="eastus",
            vm_size="Standard_D4s_v5",
            workers=[
                PoolWorker(name="w-ready", ip="10.0.0.1", status="ready", waa_ready=True),
                PoolWorker(name="w-busy", ip="10.0.0.2", status="qualified-dispatched"),
                PoolWorker(name="w-down", ip="10.0.0.3", status="deallocated"),
            ],
        )
        args = MagicMock(cloud=None, probe=False)

        with (
            patch.object(vm_cli, "_create_vm_manager"),
            patch("openadapt_evals.infrastructure.pool.PoolManager") as manager_cls,
        ):
            manager_cls.return_value.status.return_value = pool
            assert vm_cli.cmd_pool_status(args) in (0, None)

        lines = capsys.readouterr().out.splitlines()
        assert any("Health" in line for line in lines)
        rows = {line.split()[0]: line.split()[-1] for line in lines if line.startswith("w-")}
        assert rows == {"w-ready": "ready", "w-busy": "busy", "w-down": "needs_recovery"}
