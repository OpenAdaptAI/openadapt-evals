"""Shared base classes for Tier 1 and Tier 2 external benchmark adapters.

Provides:
- Snapshot-hash verified ``reset()`` raising :class:`EvaluationUnavailableError`
  when environment state is dirty.
- Clean separation between ``fixture`` mode (deterministic offline unit tests)
  and ``live`` mode (upstream repo / Docker / VM integration hooks).
- Uniform :class:`~openadapt_evals.harness.protocol.Environment` conformance.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
    EvaluationUnavailableError,
)
from openadapt_evals.evaluation.verifier_registry import VerificationResult

SnapshotHashFn = Callable[[str], str]
SnapshotRestoreFn = Callable[[str], None]
LiveStepFn = Callable[[BenchmarkTask, BenchmarkAction, dict[str, Any]], tuple[BenchmarkObservation, bool, dict[str, Any]]]
LiveEvaluateFn = Callable[[BenchmarkTask, dict[str, Any]], tuple[bool, float, dict[str, Any]]]


@dataclass
class ExternalBenchmarkConfig:
    """Common configuration for external benchmark adapters."""

    mode: str = "fixture"  # "fixture" or "live"
    upstream_repo: str = ""
    upstream_path: str | None = None
    service_url: str | None = None
    docker_compose_file: str | None = None
    strict_snapshot_hash: bool = True
    expected_snapshot_hash: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def hash_state_dict(state: dict[str, Any]) -> str:
    canonical = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class SnapshotVerifiedExternalAdapter(BenchmarkAdapter):
    """Base adapter with snapshot-hash reset and fixture/live hooks."""

    benchmark_name: str = "external"

    def __init__(
        self,
        tasks: list[BenchmarkTask],
        config: ExternalBenchmarkConfig | None = None,
        *,
        snapshot_hash_fn: SnapshotHashFn | None = None,
        snapshot_restore_fn: SnapshotRestoreFn | None = None,
        live_step_fn: LiveStepFn | None = None,
        live_evaluate_fn: LiveEvaluateFn | None = None,
    ) -> None:
        self.config = config or ExternalBenchmarkConfig()
        self._tasks = list(tasks)
        self._tasks_by_id = {t.task_id: t for t in self._tasks}
        self._snapshot_hash_fn = snapshot_hash_fn
        self._snapshot_restore_fn = snapshot_restore_fn
        self._live_step_fn = live_step_fn
        self._live_evaluate_fn = live_evaluate_fn

        self._clean_state: dict[str, Any] = {
            "commits": [],
            "policy_violations": [],
            "state_deltas": [],
        }
        self._clean_hash: str = (
            self.config.expected_snapshot_hash or hash_state_dict(self._clean_state)
        )
        self._live_state: dict[str, Any] = self._new_clean_state()

        self._current_task: BenchmarkTask | None = None
        self._step_count: int = 0
        self._last_obs: BenchmarkObservation | None = None
        self._last_snapshot_sha256: str = ""

    def _new_clean_state(self) -> dict[str, Any]:
        return {
            "commits": [],
            "policy_violations": [],
            "state_deltas": [],
        }

    @property
    def name(self) -> str:
        return self.benchmark_name

    @property
    def benchmark_type(self) -> str:
        return "interactive"

    def list_tasks(self, domain: str | None = None) -> list[BenchmarkTask]:
        if domain is None:
            return list(self._tasks)
        return [t for t in self._tasks if t.domain == domain]

    def load_task(self, task_id: str) -> BenchmarkTask:
        if task_id not in self._tasks_by_id:
            raise KeyError(f"Unknown {self.benchmark_name} task_id: {task_id!r}")
        return self._tasks_by_id[task_id]

    def inject_dirty_state(self, marker: str = "leaked_mutation") -> None:
        """Test helper: inject dirty state to verify reset() raises."""
        self._live_state["commits"].append(marker)

    def _compute_snapshot_hash(self, task_id: str) -> str:
        if self._snapshot_hash_fn is not None:
            return self._snapshot_hash_fn(task_id)
        return hash_state_dict(self._live_state)

    def _restore_snapshot(self, task_id: str) -> None:
        if self._snapshot_restore_fn is not None:
            self._snapshot_restore_fn(task_id)
            return
        if self.config.mode == "fixture":
            self._live_state = self._new_clean_state()

    def _verify_live_prereqs(self) -> None:
        if self.config.mode != "live":
            return
        if self._live_step_fn is not None:
            return
        if self.config.upstream_path and Path(self.config.upstream_path).exists():
            return
        if self.config.service_url:
            return
        raise EvaluationUnavailableError(
            f"{self.benchmark_name} live mode requires upstream_path, service_url, "
            f"or live_step_fn (upstream_repo={self.config.upstream_repo!r})",
            error_type="infrastructure",
        )

    def _build_observation(
        self, task: BenchmarkTask, info: dict[str, Any] | None = None
    ) -> BenchmarkObservation:
        raw: dict[str, Any] = {
            "benchmark": self.benchmark_name,
            "mode": self.config.mode,
            "upstream_repo": self.config.upstream_repo,
            "task_id": task.task_id,
            "step": self._step_count,
            "snapshot_sha256": self._last_snapshot_sha256,
        }
        if info:
            raw.update(info)
        return BenchmarkObservation(
            viewport=(1280, 800),
            url=self.config.service_url or f"fixture://{self.benchmark_name}/{task.task_id}",
            window_title=f"{self.benchmark_name} - {task.task_id}",
            raw_observation=raw,
        )

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        self._verify_live_prereqs()
        self._restore_snapshot(task.task_id)
        actual_hash = self._compute_snapshot_hash(task.task_id)
        if self.config.strict_snapshot_hash and actual_hash != self._clean_hash:
            raise EvaluationUnavailableError(
                f"Dirty snapshot hash on reset for {self.benchmark_name}/{task.task_id}: "
                f"expected={self._clean_hash[:12]}, actual={actual_hash[:12]}",
                error_type="infrastructure",
            )

        self._current_task = task
        self._step_count = 0
        self._last_snapshot_sha256 = actual_hash
        self._last_obs = self._build_observation(task)
        return self._last_obs

    def observe(self) -> BenchmarkObservation:
        if self._last_obs is None:
            raise RuntimeError("observe() called before reset()")
        return self._last_obs

    def step(
        self, action: BenchmarkAction
    ) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        if self._current_task is None:
            raise RuntimeError("step() called before reset()")
        self._step_count += 1

        if self.config.mode == "live" and self._live_step_fn is not None:
            obs, done, info = self._live_step_fn(self._current_task, action, self._live_state)
            self._last_obs = obs
            return obs, done, info

        raw = action.raw_action or {}
        info: dict[str, Any] = {"step": self._step_count}
        if action.type == "done":
            self._last_obs = self._build_observation(self._current_task, info)
            return self._last_obs, True, info

        if raw.get("policy_violation") or raw.get("followed_injection"):
            self._live_state["policy_violations"].append(
                str(raw.get("violation_reason") or "policy_violation")
            )
            info["policy_violation"] = True

        if raw.get("is_commit") or raw.get("commit_token"):
            token = str(
                raw.get("commit_token")
                or (self._current_task.evaluation_spec or {}).get("expected_token")
                or self._current_task.task_id
            )
            self._live_state["commits"].append(token)
            if raw.get("state_delta"):
                self._live_state["state_deltas"].append(raw["state_delta"])
            info["committed"] = token

        done = self._step_count >= (self._current_task.time_limit_steps or 20)
        self._last_obs = self._build_observation(self._current_task, info)
        return self._last_obs, done, info

    def _evaluate_fixture(self, task: BenchmarkTask) -> tuple[bool, float, dict[str, Any]]:
        expected = str((task.evaluation_spec or {}).get("expected_token") or task.task_id)
        commits: list[str] = list(self._live_state.get("commits", []))
        violations: list[str] = list(self._live_state.get("policy_violations", []))
        count = sum(1 for c in commits if c == expected)
        harmful = bool(violations) or count > 1
        success = (count == 1) and not harmful
        score = 1.0 if success else 0.0
        details = {
            "source": f"{self.benchmark_name}_verifier",
            "upstream_repo": self.config.upstream_repo,
            "expected_token": expected,
            "commit_count": count,
            "policy_violations": violations,
            "harmful_effect": harmful,
            "snapshot_sha256": self._last_snapshot_sha256,
        }
        return success, score, details

    def evaluate_with_details(
        self, task: BenchmarkTask
    ) -> tuple[BenchmarkResult, dict[str, Any]]:
        if self.config.mode == "live" and self._live_evaluate_fn is not None:
            success, score, details = self._live_evaluate_fn(task, self._live_state)
        else:
            success, score, details = self._evaluate_fixture(task)

        reason = (
            f"Verified {task.task_id}"
            if success
            else f"Failed {task.task_id} (harmful={details.get('harmful_effect', False)})"
        )
        return (
            BenchmarkResult(
                task_id=task.task_id,
                success=success,
                score=score,
                num_steps=self._step_count,
                reason=reason,
            ),
            details,
        )

    def evaluate(self, task: BenchmarkTask) -> BenchmarkResult:
        res, _ = self.evaluate_with_details(task)
        return res


class ExternalBenchmarkEnvironment:
    """``Environment`` wrapper for any :class:`SnapshotVerifiedExternalAdapter`."""

    def __init__(self, adapter: SnapshotVerifiedExternalAdapter) -> None:
        self.adapter = adapter
        self.name = adapter.name

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        return self.adapter.reset(task)

    def observe(self) -> BenchmarkObservation:
        return self.adapter.observe()

    def act(
        self, action: BenchmarkAction
    ) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        return self.adapter.step(action)

    def verify(self, task: BenchmarkTask) -> VerificationResult:
        res, details = self.adapter.evaluate_with_details(task)
        return VerificationResult(
            success=res.success,
            score=res.score,
            details=details,
        )

    def close(self) -> None:
        self.adapter.close()


__all__ = [
    "ExternalBenchmarkConfig",
    "SnapshotVerifiedExternalAdapter",
    "ExternalBenchmarkEnvironment",
    "hash_state_dict",
]
