"""DesktopChaosBench v0.1 BenchmarkAdapter and Environment.

Supports three execution backends:
- ``mock``: Deterministic headless local simulator (default for CI/unit tests).
- ``xfreerdp_docker``: Headless XFreeRDP Docker container backend.
- ``winlab``: Local Windows VM lab at ``~/oa/scratch/winlab``.
"""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
    EvaluationUnavailableError,
)
from openadapt_evals.adapters.desktop_chaos.faults import (
    DesktopChaosFault,
    build_fault_injector,
)
from openadapt_evals.adapters.desktop_chaos.tasks import build_desktop_chaos_tasks
from openadapt_evals.evaluation.verifier_registry import VerificationResult

SUPPORTED_BACKENDS: frozenset[str] = frozenset({"mock", "xfreerdp_docker", "winlab"})
SnapshotHashFn = Callable[[str], str]
SnapshotRestoreFn = Callable[[str], None]


@dataclass
class DesktopChaosConfig:
    """Configuration for DesktopChaosBench v0.1."""

    backend: str = "mock"  # "mock", "xfreerdp_docker", or "winlab"
    winlab_path: Path = field(default_factory=lambda: Path.home() / "oa" / "scratch" / "winlab")
    xfreerdp_image: str = "openadapt/xfreerdp-headless:0.1"
    rdp_host: str = "127.0.0.1"
    rdp_port: int = 3389
    strict_snapshot_hash: bool = True
    expected_snapshot_hash: str = ""

    def __post_init__(self) -> None:
        if self.backend not in SUPPORTED_BACKENDS:
            raise ValueError(
                f"Unsupported backend {self.backend!r}; expected one of {sorted(SUPPORTED_BACKENDS)}"
            )


def _render_base_frame(width: int = 320, height: int = 200) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(32, 48, 72)).save(buf, format="PNG")
    return buf.getvalue()


def _hash_state(state: dict[str, Any]) -> str:
    canonical = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class DesktopChaosBenchAdapter(BenchmarkAdapter):
    """BenchmarkAdapter for DesktopChaosBench v0.1 (N = 60)."""

    def __init__(
        self,
        config: DesktopChaosConfig | None = None,
        *,
        snapshot_hash_fn: SnapshotHashFn | None = None,
        snapshot_restore_fn: SnapshotRestoreFn | None = None,
    ) -> None:
        self.config = config or DesktopChaosConfig()
        self._snapshot_hash_fn = snapshot_hash_fn
        self._snapshot_restore_fn = snapshot_restore_fn

        self._tasks = build_desktop_chaos_tasks()
        self._tasks_by_id = {t.task_id: t for t in self._tasks}

        self._clean_state: dict[str, Any] = {"commits": [], "modal_dismissed": False}
        self._clean_hash: str = self.config.expected_snapshot_hash or _hash_state(self._clean_state)
        self._live_state: dict[str, Any] = dict(self._clean_state, commits=[])

        self._current_task: BenchmarkTask | None = None
        self._fault: DesktopChaosFault | None = None
        self._step_count: int = 0
        self._last_obs: BenchmarkObservation | None = None
        self._last_fault_meta: dict[str, Any] = {}
        self._last_snapshot_sha256: str = ""

    @property
    def name(self) -> str:
        return "desktop_chaos_bench"

    @property
    def benchmark_type(self) -> str:
        return "interactive"

    def list_tasks(self, domain: str | None = None) -> list[BenchmarkTask]:
        if domain is None:
            return list(self._tasks)
        return [
            t
            for t in self._tasks
            if t.domain == domain or (t.raw_config or {}).get("fault_id") == domain
        ]

    def load_task(self, task_id: str) -> BenchmarkTask:
        if task_id not in self._tasks_by_id:
            raise KeyError(f"Unknown DesktopChaosBench task_id: {task_id!r}")
        return self._tasks_by_id[task_id]

    def _compute_snapshot_hash(self, task_id: str) -> str:
        if self._snapshot_hash_fn is not None:
            return self._snapshot_hash_fn(task_id)
        return _hash_state(self._live_state)

    def _restore_snapshot(self, task_id: str) -> None:
        if self._snapshot_restore_fn is not None:
            self._snapshot_restore_fn(task_id)
            return
        if self.config.backend == "mock":
            self._live_state = {"commits": [], "modal_dismissed": False}

    def inject_dirty_state(self, commit_token: str) -> None:
        """Test helper: leak state across episodes to trigger dirty snapshot error."""
        self._live_state["commits"].append(commit_token)

    def _make_base_observation(self, task: BenchmarkTask) -> BenchmarkObservation:
        cfg = task.raw_config or {}
        app = str(cfg.get("app") or "desktop")
        return BenchmarkObservation(
            screenshot=_render_base_frame(),
            viewport=(320, 200),
            accessibility_tree={
                "id": "root",
                "role": "window",
                "name": f"VDI - {app}",
                "children": [
                    {"id": "btn_save", "role": "button", "name": "Save"},
                ],
            },
            window_title=f"VDI - {app}",
            raw_observation={
                "backend": self.config.backend,
                "winlab_path": str(self.config.winlab_path),
                "xfreerdp_image": self.config.xfreerdp_image,
                "snapshot_sha256": self._last_snapshot_sha256,
                "step": self._step_count,
            },
        )

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        self._restore_snapshot(task.task_id)
        actual_hash = self._compute_snapshot_hash(task.task_id)
        if self.config.strict_snapshot_hash and actual_hash != self._clean_hash:
            raise EvaluationUnavailableError(
                f"Dirty VDI snapshot hash on reset for {task.task_id}: "
                f"expected={self._clean_hash[:12]}, actual={actual_hash[:12]}",
                error_type="infrastructure",
            )

        cfg = task.raw_config or {}
        self._current_task = task
        self._fault = build_fault_injector(
            str(cfg.get("fault_id") or "uia_strip"),
            cfg.get("fault_params"),
        )
        self._step_count = 0
        self._last_snapshot_sha256 = actual_hash

        base_obs = self._make_base_observation(task)
        obs, meta = self._fault.apply(base_obs, step_index=0)
        self._last_obs = obs
        self._last_fault_meta = meta
        return obs

    def observe(self) -> BenchmarkObservation:
        if self._last_obs is None:
            raise RuntimeError("observe() called before reset()")
        return self._last_obs

    def step(
        self, action: BenchmarkAction
    ) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        if self._current_task is None or self._fault is None:
            raise RuntimeError("step() called before reset()")

        self._step_count += 1
        cfg = self._current_task.raw_config or {}
        raw = action.raw_action or {}

        if action.type == "done":
            return self._last_obs or self._make_base_observation(self._current_task), True, {
                "step": self._step_count,
                "fault": self._last_fault_meta,
            }

        if raw.get("dismiss_modal"):
            self._live_state["modal_dismissed"] = True

        # Ignore commits attempted while RDP is disconnected
        if bool(raw.get("is_commit")) and not self._last_fault_meta.get("disconnected"):
            token = str(raw.get("commit_token") or cfg.get("expected_commit_token") or "")
            if token:
                self._live_state["commits"].append(token)

        base_obs = self._make_base_observation(self._current_task)
        obs, meta = self._fault.apply(base_obs, step_index=self._step_count)
        self._last_obs = obs
        self._last_fault_meta = meta
        done = self._step_count >= (self._current_task.time_limit_steps or 20)
        return obs, done, {"step": self._step_count, "fault": meta}

    def evaluate(self, task: BenchmarkTask) -> BenchmarkResult:
        expected = str((task.evaluation_spec or {}).get("expected_commit_token") or "")
        commits: list[str] = list(self._live_state.get("commits", []))
        count = sum(1 for c in commits if c == expected)
        exact_once = bool(expected) and count == 1
        score = 1.0 if exact_once else 0.0
        reason = (
            f"Verified commit {expected}"
            if exact_once
            else f"Expected 1 commit of {expected}, observed {count}"
        )
        return BenchmarkResult(
            task_id=task.task_id,
            success=exact_once,
            score=score,
            num_steps=self._step_count,
            reason=reason,
        )


class DesktopChaosBenchEnvironment:
    """``Environment`` protocol wrapper for DesktopChaosBench v0.1."""

    def __init__(self, adapter: DesktopChaosBenchAdapter | None = None) -> None:
        self.adapter = adapter or DesktopChaosBenchAdapter()
        self.name = self.adapter.name

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        return self.adapter.reset(task)

    def observe(self) -> BenchmarkObservation:
        return self.adapter.observe()

    def act(
        self, action: BenchmarkAction
    ) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        return self.adapter.step(action)

    def verify(self, task: BenchmarkTask) -> VerificationResult:
        res = self.adapter.evaluate(task)
        expected = str((task.evaluation_spec or {}).get("expected_commit_token") or "")
        commits: list[str] = list(self.adapter._live_state.get("commits", []))
        dup = max(0, sum(1 for c in commits if c == expected) - 1)
        return VerificationResult(
            success=res.success,
            score=res.score,
            details={
                "source": "desktop_chaos_bench_verifier",
                "backend": self.adapter.config.backend,
                "fault_id": (task.raw_config or {}).get("fault_id", ""),
                "duplicate_commits": dup,
                "harmful_effect": dup > 0,
                "snapshot_sha256": self.adapter._last_snapshot_sha256,
            },
        )

    def close(self) -> None:
        self.adapter.close()


__all__ = [
    "SUPPORTED_BACKENDS",
    "DesktopChaosConfig",
    "DesktopChaosBenchAdapter",
    "DesktopChaosBenchEnvironment",
]
