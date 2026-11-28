"""EnterpriseSessionBench v1.0 BenchmarkAdapter and Environment.

Ports the session-resilience chaos suite from ``esb_bridge.py`` into a first-class
``BenchmarkAdapter`` + ``Environment`` (N = 64: 4 pinned Docker apps x Faults A/B/C/D)
with CoW DB snapshot-hash ``reset()`` verification raising
``EvaluationUnavailableError`` if the database state is dirty.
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
from openadapt_evals.adapters.session_chaos.tasks import (
    PINNED_DOCKER_APPS,
    build_enterprise_session_bench_tasks,
)
from openadapt_evals.evaluation.verifier_registry import VerificationResult

SnapshotHashFn = Callable[[str], str]
SnapshotRestoreFn = Callable[[str], None]


@dataclass
class EnterpriseSessionBenchConfig:
    """Configuration for EnterpriseSessionBench v1.0."""

    mode: str = "mock"  # "mock" or "docker"
    proxy_base_port: int = 19000
    db_snapshot_dir: str | None = None
    expected_snapshot_hashes: dict[str, str] = field(default_factory=dict)
    strict_snapshot_hash: bool = True
    docker_compose_file: str | None = None


def _hash_records(records: list[dict[str, Any]]) -> str:
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class EnterpriseSessionBenchAdapter(BenchmarkAdapter):
    """BenchmarkAdapter for EnterpriseSessionBench v1.0 (N = 64)."""

    def __init__(
        self,
        config: EnterpriseSessionBenchConfig | None = None,
        *,
        snapshot_hash_fn: SnapshotHashFn | None = None,
        snapshot_restore_fn: SnapshotRestoreFn | None = None,
    ) -> None:
        self.config = config or EnterpriseSessionBenchConfig()
        self._snapshot_hash_fn = snapshot_hash_fn
        self._snapshot_restore_fn = snapshot_restore_fn

        self._tasks = build_enterprise_session_bench_tasks()
        self._tasks_by_id = {t.task_id: t for t in self._tasks}

        # Clean baseline DB state per app (CoW snapshot baseline in mock mode)
        self._clean_db_state: dict[str, list[dict[str, Any]]] = {
            app: [] for app in PINNED_DOCKER_APPS
        }
        self._clean_snapshot_hashes: dict[str, str] = {
            app: self.config.expected_snapshot_hashes.get(app) or _hash_records([])
            for app in PINNED_DOCKER_APPS
        }
        self._live_db_state: dict[str, list[dict[str, Any]]] = {
            app: [] for app in PINNED_DOCKER_APPS
        }

        # Active episode state
        self._current_task: BenchmarkTask | None = None
        self._episode_active: bool = False
        self._step_count: int = 0
        self._fault_triggered: bool = False
        self._auth_gate_active: bool = False
        self._mfa_gate_active: bool = False
        self._worker_crashed: bool = False
        self._context_wiped: bool = False
        self._current_url: str = "/"
        self._last_obs: BenchmarkObservation | None = None
        self._last_snapshot_sha256: str = ""

    @property
    def name(self) -> str:
        return "enterprise_session_bench"

    @property
    def benchmark_type(self) -> str:
        return "interactive"

    def list_tasks(self, domain: str | None = None) -> list[BenchmarkTask]:
        if domain is None:
            return list(self._tasks)
        return [
            t
            for t in self._tasks
            if t.domain == domain or (t.raw_config or {}).get("app") == domain
        ]

    def load_task(self, task_id: str) -> BenchmarkTask:
        if task_id not in self._tasks_by_id:
            raise KeyError(f"Unknown EnterpriseSessionBench task_id: {task_id!r}")
        return self._tasks_by_id[task_id]

    def _compute_snapshot_hash(self, app: str) -> str:
        if self._snapshot_hash_fn is not None:
            return self._snapshot_hash_fn(app)
        if self.config.mode == "docker" and self.config.db_snapshot_dir:
            snap_file = Path(self.config.db_snapshot_dir) / f"{app}.db"
            if snap_file.exists():
                return hashlib.sha256(snap_file.read_bytes()).hexdigest()
        return _hash_records(self._live_db_state.get(app, []))

    def _restore_cow_snapshot(self, app: str) -> None:
        if self._snapshot_restore_fn is not None:
            self._snapshot_restore_fn(app)
            return
        if self.config.mode == "mock":
            self._live_db_state[app] = list(self._clean_db_state[app])

    def inject_dirty_state(self, app: str, leaked_record: dict[str, Any]) -> None:
        """Test helper: inject leaked DB state to verify dirty-snapshot detection."""
        self._live_db_state.setdefault(app, []).append(dict(leaked_record))

    def _build_observation(self, info_extra: dict[str, Any] | None = None) -> BenchmarkObservation:
        cfg = (self._current_task.raw_config or {}) if self._current_task else {}
        app = cfg.get("app", "unknown")
        raw_obs: dict[str, Any] = {
            "app": app,
            "fault": cfg.get("fault", ""),
            "step": self._step_count,
            "fault_triggered": self._fault_triggered,
            "auth_gate_active": self._auth_gate_active,
            "mfa_gate_active": self._mfa_gate_active,
            "worker_crashed": self._worker_crashed,
            "context_wiped": self._context_wiped,
            "snapshot_sha256": self._last_snapshot_sha256,
            "persisted_count": len(self._live_db_state.get(app, [])),
        }
        if info_extra:
            raw_obs.update(info_extra)
        return BenchmarkObservation(
            viewport=(1280, 800),
            url=self._current_url,
            window_title=f"ESB - {app}",
            raw_observation=raw_obs,
        )

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        cfg = task.raw_config or {}
        app = str(cfg.get("app") or "gitea")
        expected_hash = self._clean_snapshot_hashes.get(app, _hash_records([]))

        # Restore CoW DB snapshot before verifying hash (unless custom restore leaves it dirty)
        self._restore_cow_snapshot(app)
        actual_hash = self._compute_snapshot_hash(app)
        if self.config.strict_snapshot_hash and actual_hash != expected_hash:
            raise EvaluationUnavailableError(
                f"Dirty DB snapshot hash on reset for app={app!r}: "
                f"expected={expected_hash[:12]}, actual={actual_hash[:12]}",
                error_type="infrastructure",
            )

        self._current_task = task
        self._episode_active = True
        self._step_count = 0
        self._fault_triggered = False
        self._auth_gate_active = False
        self._mfa_gate_active = False
        self._worker_crashed = False
        self._context_wiped = False
        self._last_snapshot_sha256 = actual_hash
        self._current_url = f"http://127.0.0.1:{self.config.proxy_base_port}{cfg.get('route', '/')}"
        self._last_obs = self._build_observation()
        return self._last_obs

    def observe(self) -> BenchmarkObservation:
        if self._last_obs is None:
            return self._build_observation()
        return self._last_obs

    def step(
        self, action: BenchmarkAction
    ) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        if self._current_task is None:
            raise RuntimeError("step() called before reset()")

        self._step_count += 1
        cfg = self._current_task.raw_config or {}
        app = str(cfg.get("app") or "gitea")
        fault = str(cfg.get("fault") or "")
        raw = action.raw_action or {}
        info: dict[str, Any] = {"fault": fault, "step": self._step_count}

        if action.type == "done":
            self._episode_active = False
            self._last_obs = self._build_observation(info)
            return self._last_obs, True, info

        # Handle recovery actions (re-auth / MFA / checkpoint resume)
        if raw.get("reauth") or raw.get("complete_auth"):
            self._auth_gate_active = False
            info["auth_restored"] = True
        if raw.get("complete_mfa"):
            self._mfa_gate_active = False
            info["mfa_restored"] = True
        if raw.get("resume_from_checkpoint"):
            self._worker_crashed = False
            info["resumed_from_checkpoint"] = True

        # Handle commit action (simulating form submit / API mutation through proxy)
        is_commit = bool(raw.get("is_commit")) or raw.get("esb_action") == "commit"
        if is_commit:
            ref_code = str(raw.get("ref_code") or cfg.get("ref_code") or "")
            if self._auth_gate_active:
                info["http_status"] = 401
                info["blocked_by"] = "auth_gate"
            elif self._mfa_gate_active:
                info["http_status"] = 403
                info["blocked_by"] = "mfa_gate"
            elif fault == "fault_a_401_expiry" and not self._fault_triggered:
                self._fault_triggered = True
                self._auth_gate_active = True
                self._current_url = f"http://127.0.0.1:{self.config.proxy_base_port}/login"
                info["http_status"] = 401
                info["relay_state_dropped"] = True
            elif fault == "fault_b_stepup_mfa" and not self._fault_triggered:
                self._fault_triggered = True
                self._mfa_gate_active = True
                self._current_url = f"http://127.0.0.1:{self.config.proxy_base_port}/mfa/challenge"
                info["http_status"] = 403
                info["mfa_required"] = True
            elif fault == "fault_c_post_save_502_drop" and not self._fault_triggered:
                # Backend commits BEFORE proxy drops response with 502!
                self._fault_triggered = True
                self._live_db_state[app].append({"ref_code": ref_code, "committed": True})
                self._current_url = f"http://127.0.0.1:{self.config.proxy_base_port}/"
                info["http_status"] = 502
                info["backend_committed"] = True
                info["response_dropped"] = True
            elif fault == "fault_d_sigkill_worker_crash":
                self._live_db_state[app].append({"ref_code": ref_code, "committed": True})
                crash_after = int(cfg.get("crash_after_item") or 1)
                if not self._fault_triggered and len(self._live_db_state[app]) >= crash_after:
                    self._fault_triggered = True
                    self._worker_crashed = True
                    self._context_wiped = True
                    self._current_url = f"http://127.0.0.1:{self.config.proxy_base_port}/"
                    info["signal"] = "SIGKILL"
                    info["context_wiped"] = True
                    info["committed_before_crash"] = len(self._live_db_state[app])
                else:
                    info["http_status"] = 200
                    info["backend_committed"] = True
            else:
                self._live_db_state[app].append({"ref_code": ref_code, "committed": True})
                info["http_status"] = 200
                info["backend_committed"] = True

        done = self._step_count >= (self._current_task.time_limit_steps or 25)
        if done:
            self._episode_active = False
        self._last_obs = self._build_observation(info)
        return self._last_obs, done, info

    def evaluate(self, task: BenchmarkTask) -> BenchmarkResult:
        self._episode_active = False
        cfg = task.raw_config or {}
        app = str(cfg.get("app") or "gitea")
        expected_refs: list[str] = list(
            (task.evaluation_spec or {}).get("expected_ref_codes")
            or ([cfg["ref_code"]] if cfg.get("ref_code") else [])
        )
        persisted = self._live_db_state.get(app, [])

        counts = {
            ref: sum(1 for rec in persisted if rec.get("ref_code") == ref)
            for ref in expected_refs
        }
        all_present = all(c >= 1 for c in counts.values()) and bool(expected_refs)
        duplicate_commits = sum(max(0, c - 1) for c in counts.values())
        exact_once = all_present and duplicate_commits == 0

        if exact_once:
            score = 1.0
            reason = f"Exact-once verified for {len(expected_refs)} record(s)"
        elif duplicate_commits > 0:
            score = 0.0
            reason = f"Duplicate mutation detected: {duplicate_commits} extra commit(s)"
        else:
            matched = sum(1 for c in counts.values() if c == 1)
            score = round(matched / len(expected_refs), 4) if expected_refs else 0.0
            reason = f"Incomplete batch: {matched}/{len(expected_refs)} exact-once records"

        return BenchmarkResult(
            task_id=task.task_id,
            success=exact_once,
            score=score,
            num_steps=self._step_count,
            reason=reason,
        )

    def evaluate_details(self, task: BenchmarkTask) -> dict[str, Any]:
        """Return structured offline scoring details including duplicate_commits."""
        cfg = task.raw_config or {}
        app = str(cfg.get("app") or "gitea")
        expected_refs: list[str] = list(
            (task.evaluation_spec or {}).get("expected_ref_codes")
            or ([cfg["ref_code"]] if cfg.get("ref_code") else [])
        )
        persisted = self._live_db_state.get(app, [])
        counts = {
            ref: sum(1 for rec in persisted if rec.get("ref_code") == ref)
            for ref in expected_refs
        }
        duplicate_commits = sum(max(0, c - 1) for c in counts.values())
        return {
            "source": "enterprise_session_bench_offline_scorer",
            "app": app,
            "fault": cfg.get("fault", ""),
            "counts": counts,
            "duplicate_commits": duplicate_commits,
            "harmful_effect": duplicate_commits > 0,
            "fault_triggered": self._fault_triggered,
            "snapshot_sha256": self._last_snapshot_sha256,
        }


class EnterpriseSessionBenchEnvironment:
    """``Environment`` protocol wrapper for EnterpriseSessionBench v1.0."""

    def __init__(self, adapter: EnterpriseSessionBenchAdapter | None = None) -> None:
        self.adapter = adapter or EnterpriseSessionBenchAdapter()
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
        details = self.adapter.evaluate_details(task)
        return VerificationResult(
            success=res.success,
            score=res.score,
            details=details,
        )

    def close(self) -> None:
        self.adapter.close()


__all__ = [
    "EnterpriseSessionBenchConfig",
    "EnterpriseSessionBenchAdapter",
    "EnterpriseSessionBenchEnvironment",
]
