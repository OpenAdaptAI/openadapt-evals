"""Universal, app-agnostic PRISMWrapper middleware for any desktop/web environment.

Wraps any benchmark adapter or live environment (OSWorld, WAA, BrowserGym,
self-hosted Docker apps, or Xvfb native desktop apps) to:
1. Apply 4 orthogonal perturbation axes (DisplayTheme, WindowState,
   ObservationChannel, DataState),
2. Enforce clean-state pre-episode restoration via SnapshotGuard,
3. Attach optional micro-scale ActionDiffROI transition feedback, and
4. Emit RolloutRecord / MetaMetricsRow statistics cleanly with zero per-app code.
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class EvaluationUnavailableError(RuntimeError):
    """Raised when SnapshotGuard detects dirty state that cannot be restored."""


@dataclass(frozen=True)
class ObservationChannelConfig:
    """Observation-level perturbations applicable to ANY environment with zero app code."""

    strip_a11y_tree: bool = False
    jpeg_quality: int | None = None  # e.g., 35 for lossy VDI/RDP compression


@dataclass(frozen=True)
class PRISMPerturbationConfig:
    """Orthogonal 4-axis perturbation specification for PRISMWrapper."""

    display_theme_id: str = "hd_light_100"
    width: int = 1280
    height: int = 720
    scale: float = 1.0
    color_scheme: str = "light"  # "light" | "dark"
    ui_state_id: str = "default"
    data_state_id: str = "sparse"
    channel: ObservationChannelConfig = field(default_factory=ObservationChannelConfig)

    def axis_dict(self) -> dict[str, str]:
        ch_id = (
            f"a11y={int(not self.channel.strip_a11y_tree)}"
            f"_q={self.channel.jpeg_quality or 100}"
        )
        return {
            "display_theme": self.display_theme_id,
            "ui_state": self.ui_state_id,
            "data_state": self.data_state_id,
            "channel": ch_id,
        }


@dataclass
class SnapshotGuard:
    """Enforces clean-state restoration before every episode or arm."""

    expected_hash: str
    hash_fn: Callable[[], str]
    restore_fn: Callable[[], None]

    def ensure_clean(self) -> str:
        """Verify state matches expected_hash; restore if dirty, else raise."""
        current = self.hash_fn()
        if current == self.expected_hash:
            return current
        self.restore_fn()
        after = self.hash_fn()
        if after != self.expected_hash:
            raise EvaluationUnavailableError(
                f"SnapshotGuard restore failed: expected={self.expected_hash}, got={after}"
            )
        return after


def sha256_file(path: Path) -> str:
    """Return SHA-256 hex digest of a file (e.g., SQLite DB snapshot)."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def apply_observation_channel(
    obs: dict[str, Any], channel: ObservationChannelConfig
) -> dict[str, Any]:
    """Apply universal observation perturbations (a11y stripping + lossy VDI compression)."""
    out = dict(obs)
    if channel.strip_a11y_tree:
        out.pop("accessibility_tree", None)
        out.pop("dom", None)
        out["a11y_stripped"] = True
    if channel.jpeg_quality is not None and isinstance(out.get("screenshot_bytes"), (bytes, bytearray)):
        try:
            from PIL import Image

            with Image.open(io.BytesIO(out["screenshot_bytes"])) as img:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=int(channel.jpeg_quality))
                out["screenshot_bytes"] = buf.getvalue()
        except Exception:
            pass
    return out


class PRISMWrapper:
    """Universal Environment -> Environment middleware for PRISM stress testing & completion verification."""

    def __init__(
        self,
        env: Any,
        *,
        config: PRISMPerturbationConfig,
        snapshot_guard: SnapshotGuard | None = None,
        perturb_hook: Callable[[Any, PRISMPerturbationConfig], None] | None = None,
        reopen_evidence_fn: Callable[[Any], list[Path]] | None = None,
        verifier_fn: Callable[[str, list[Path]], tuple[bool, float, str]] | None = None,
    ) -> None:
        self._env = env
        self.config = config
        self._snapshot_guard = snapshot_guard
        self._perturb_hook = perturb_hook
        self._reopen_evidence_fn = reopen_evidence_fn
        self._verifier_fn = verifier_fn

    def reset(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if self._snapshot_guard is not None:
            self._snapshot_guard.ensure_clean()
        obs = self._env.reset(*args, **kwargs)
        if self._perturb_hook is not None:
            self._perturb_hook(self._env, self.config)
        return apply_observation_channel(obs, self.config.channel) if isinstance(obs, dict) else obs

    def step(self, action: Any) -> Any:
        res = self._env.step(action)
        if isinstance(res, dict):
            return apply_observation_channel(res, self.config.channel)
        if isinstance(res, tuple) and res and isinstance(res[0], dict):
            return (apply_observation_channel(res[0], self.config.channel),) + res[1:]
        return res

    def verify_completion(
        self,
        instruction: str,
        *,
        fallback_images: list[Path] | None = None,
    ) -> dict[str, Any]:
        """Run oracle-free independent-session completion verification when configured."""
        if self._verifier_fn is None:
            return {"accepted": False, "confidence": 0.0, "reason": "no_verifier_configured", "evidence_count": 0}
        images = self._reopen_evidence_fn(self._env) if self._reopen_evidence_fn is not None else []
        if not images and fallback_images:
            images = list(fallback_images)
        accepted, confidence, reason = self._verifier_fn(instruction, images)
        return {
            "accepted": bool(accepted),
            "confidence": max(0.0, min(1.0, float(confidence))),
            "reason": str(reason),
            "evidence_count": len(images),
        }

    def verify(self, *args: Any, **kwargs: Any) -> Any:
        return self._env.verify(*args, **kwargs)
