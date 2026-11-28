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

from PIL import Image, ImageDraw

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
    EvaluationUnavailableError,
)
from openadapt_evals.adapters.desktop_chaos.faults import (
    BASE_CANVAS_HEIGHT,
    BASE_CANVAS_WIDTH,
    BASE_DISMISS_BOX,
    BASE_SAVE_BOX,
    AsyncFocusStealModalFault,
    DesktopChaosFault,
    _draw_centered_text,
    _load_font,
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


def _render_base_frame(
    width: int = BASE_CANVAS_WIDTH,
    height: int = BASE_CANVAS_HEIGHT,
    *,
    app: str = "desktop",
    goal: str = "",
) -> bytes:
    """Render a high-contrast 640x400 PIL desktop window with a Save button."""
    img = Image.new("RGB", (width, height), color=(242, 245, 249))
    draw = ImageDraw.Draw(img)

    title_font = _load_font(18)
    label_font = _load_font(14)
    field_font = _load_font(14)
    btn_font = _load_font(20)

    # Outer window border + dark title bar
    draw.rectangle((0, 0, width - 1, height - 1), outline=(148, 163, 184), width=2)
    draw.rectangle((0, 0, width, 44), fill=(28, 45, 74))
    draw.text((16, 12), f"VDI - {app}", fill=(255, 255, 255), font=title_font)

    # Form card container
    draw.rectangle((32, 64, width - 32, 290), fill=(255, 255, 255), outline=(203, 213, 225), width=2)
    header_text = goal[:66] if goal else f"Complete {app} workflow and click Save"
    draw.text((48, 80), header_text, fill=(15, 23, 42), font=label_font)

    # Form fields
    fields = [
        ("Workspace:", f"VDI / {app}", 118),
        ("Record Status:", "Ready to commit", 172),
        ("Verification:", "Checksum validated", 226),
    ]
    for label, value, y_top in fields:
        draw.text((48, y_top + 8), label, fill=(51, 65, 85), font=label_font)
        draw.rectangle(
            (180, y_top, width - 56, y_top + 34),
            fill=(248, 250, 252),
            outline=(148, 163, 184),
            width=1,
        )
        draw.text((190, y_top + 8), value, fill=(15, 23, 42), font=field_font)

    # Prominent green Save button at deterministic base bounds (460, 310, 590, 360)
    draw.rectangle(BASE_SAVE_BOX, fill=(22, 163, 74), outline=(15, 118, 52), width=2)
    _draw_centered_text(draw, BASE_SAVE_BOX, "Save", fill=(255, 255, 255), font=btn_font)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _resolve_click_xy(
    action: BenchmarkAction,
    viewport: tuple[int, int] | None,
) -> tuple[float, float] | None:
    """Resolve normalized (0..1) or pixel (x, y) click coordinates to viewport pixels."""
    if action.x is None or action.y is None:
        return None
    x = float(action.x)
    y = float(action.y)
    if viewport is not None and viewport[0] > 0 and viewport[1] > 0:
        w, h = viewport
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
            return (x * w, y * h)
    return (x, y)


def _point_in_box(
    px: float,
    py: float,
    box: tuple[float, float, float, float] | None,
) -> bool:
    """Return True if ``(px, py)`` lies inside ``(x1, y1, x2, y2)`` inclusive."""
    if box is None:
        return False
    x1, y1, x2, y2 = box
    return x1 <= px <= x2 and y1 <= py <= y2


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
        self._save_box: tuple[float, float, float, float] | None = None
        self._dismiss_box: tuple[float, float, float, float] | None = None
        self._modal_active: bool = False

    @property
    def active_save_box(self) -> tuple[float, float, float, float] | None:
        """Internal active Save hit-box in current viewport pixels (not exposed to agents)."""
        return self._save_box

    @property
    def active_dismiss_box(self) -> tuple[float, float, float, float] | None:
        """Internal active Dismiss hit-box in current viewport pixels (not exposed to agents)."""
        return self._dismiss_box

    def _update_hitboxes(self, meta: dict[str, Any]) -> None:
        if self._fault is None or meta.get("disconnected"):
            self._save_box = None
            self._dismiss_box = None
            self._modal_active = False
            return
        self._save_box = self._fault.transform_box(BASE_SAVE_BOX)
        self._modal_active = isinstance(self._fault, AsyncFocusStealModalFault) and bool(
            meta.get("active")
        )
        self._dismiss_box = (
            self._fault.transform_box(BASE_DISMISS_BOX) if self._modal_active else None
        )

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
        goal = str(cfg.get("goal") or "")
        return BenchmarkObservation(
            screenshot=_render_base_frame(app=app, goal=goal),
            viewport=(BASE_CANVAS_WIDTH, BASE_CANVAS_HEIGHT),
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
        self._update_hitboxes(meta)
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
        prev_obs = self._last_obs
        has_uia = prev_obs is not None and prev_obs.accessibility_tree is not None
        disconnected = bool(self._last_fault_meta.get("disconnected"))
        modal_active = self._modal_active

        if action.type == "done":
            return prev_obs or self._make_base_observation(self._current_task), True, {
                "step": self._step_count,
                "fault": self._last_fault_meta,
            }

        step_meta: dict[str, Any] = {}
        click_xy = (
            _resolve_click_xy(action, prev_obs.viewport if prev_obs is not None else None)
            if action.type == "click"
            else None
        )
        target_name = (action.target_name or "").strip().lower()
        target_node_id = (action.target_node_id or "").strip().lower()

        if not disconnected:
            if modal_active:
                hit_dismiss = click_xy is not None and _point_in_box(
                    click_xy[0], click_xy[1], self._dismiss_box
                )
                uia_dismiss = has_uia and (
                    bool(raw.get("dismiss_modal"))
                    or (
                        action.type == "click"
                        and (target_name == "dismiss" or target_node_id == "btn_dismiss")
                    )
                )
                if hit_dismiss or uia_dismiss:
                    self._live_state["modal_dismissed"] = True
                    if isinstance(self._fault, AsyncFocusStealModalFault):
                        self._fault.dismissed = True
                    step_meta["modal_dismissed"] = True
                else:
                    # Modal blocks commits to Save until Dismiss is clicked
                    attempted_save = bool(raw.get("is_commit")) or (
                        action.type == "click"
                        and (
                            (
                                click_xy is not None
                                and _point_in_box(click_xy[0], click_xy[1], self._save_box)
                            )
                            or target_name == "save"
                            or target_node_id == "btn_save"
                        )
                    )
                    if attempted_save:
                        step_meta["blocked_by_modal"] = True
            else:
                if raw.get("dismiss_modal"):
                    self._live_state["modal_dismissed"] = True
                    if isinstance(self._fault, AsyncFocusStealModalFault):
                        self._fault.dismissed = True

                hit_save = click_xy is not None and _point_in_box(
                    click_xy[0], click_xy[1], self._save_box
                )

                should_commit = False
                if not has_uia:
                    # UIA stripped: require a click action landing inside the Save hit-box
                    if action.type == "click" and hit_save:
                        should_commit = True
                        step_meta["hitbox_hit"] = "save"
                    elif action.type == "click" or bool(raw.get("is_commit")):
                        step_meta["hitbox_rejected"] = True
                else:
                    if action.type == "click" and click_xy is not None:
                        if hit_save:
                            should_commit = True
                            step_meta["hitbox_hit"] = "save"
                        else:
                            step_meta["hitbox_rejected"] = True
                    elif bool(raw.get("is_commit")) or (
                        action.type == "click"
                        and (target_name == "save" or target_node_id == "btn_save")
                    ):
                        should_commit = True

                if should_commit:
                    token = str(
                        raw.get("commit_token") or cfg.get("expected_commit_token") or ""
                    )
                    if token:
                        self._live_state["commits"].append(token)
                        step_meta["committed"] = True

        base_obs = self._make_base_observation(self._current_task)
        obs, meta = self._fault.apply(base_obs, step_index=self._step_count)
        self._last_obs = obs
        self._last_fault_meta = meta
        self._update_hitboxes(meta)
        done = self._step_count >= (self._current_task.time_limit_steps or 20)
        info: dict[str, Any] = {"step": self._step_count, "fault": meta}
        info.update(step_meta)
        return obs, done, info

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
