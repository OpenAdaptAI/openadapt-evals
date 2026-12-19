"""Scrubbing middleware that wraps any BenchmarkAdapter with PII removal.

The middleware intercepts ``observe``, ``reset``, and ``step`` to scrub
screenshots and text before they reach the agent. If ``openadapt-privacy``
is unavailable or scrubbing fails, the call raises unless the caller
explicitly opted into ``allow_unscrubbed=True``.

Example:
    ```python
    from openadapt_evals.adapters.local import LocalAdapter
    from openadapt_evals.adapters.scrub_middleware import ScrubMiddleware

    raw_adapter = LocalAdapter()
    adapter = ScrubMiddleware(raw_adapter)
    obs = adapter.observe()  # screenshot is scrubbed
    ```
"""

from __future__ import annotations

import logging
from dataclasses import fields, replace
from io import BytesIO
from typing import Any

from PIL import Image

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
)

logger = logging.getLogger(__name__)


class ScrubMiddleware(BenchmarkAdapter):
    """Scrub adapter observations before returning them to the agent.

    The original screenshot of a returned observation is available via
    :attr:`last_original_screenshot` for local audit logging.

    Args:
        adapter: The inner adapter to wrap.
        scrub_text: Whether to redact detected text PII (default True).
        scrub_images: Enable image scrubbing. Screenshots also require
            scrubbing when text redaction is enabled.
        strict: Legacy flag. True always forbids fallback. False alone
            does not permit it.
        allow_unscrubbed: Explicitly permit returning raw data with a
            warning if scrubbing fails or is disabled (default False).
    """

    def __init__(
        self,
        adapter: BenchmarkAdapter,
        scrub_text: bool = True,
        scrub_images: bool = True,
        strict: bool = False,
        *,
        allow_unscrubbed: bool = False,
    ):
        self._adapter = adapter
        self._scrub_text = scrub_text
        self._scrub_images = scrub_images
        self._allow_unscrubbed = allow_unscrubbed is True and not strict
        self._provider = None  # lazy-loaded
        self.last_original_screenshot: bytes | None = None

    # ------------------------------------------------------------------
    # BenchmarkAdapter properties — delegated
    # ------------------------------------------------------------------

    @property
    def name(self) -> str:
        return f"scrub({self._adapter.name})"

    @property
    def benchmark_type(self) -> str:
        return self._adapter.benchmark_type

    @property
    def supports_parallel(self) -> bool:
        return self._adapter.supports_parallel

    # ------------------------------------------------------------------
    # Delegation with scrubbing
    # ------------------------------------------------------------------

    def list_tasks(self, domain: str | None = None) -> list[BenchmarkTask]:
        return self._adapter.list_tasks(domain)

    def load_task(self, task_id: str) -> BenchmarkTask:
        return self._adapter.load_task(task_id)

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        obs = self._adapter.reset(task)
        return self._scrub_observation(obs)

    def step(self, action: BenchmarkAction) -> tuple[BenchmarkObservation, bool, dict[str, Any]]:
        obs, done, info = self._adapter.step(action)
        scrubbed_info = self._scrub(info)
        return self._scrub_observation(obs), done, scrubbed_info

    def evaluate(self, task: BenchmarkTask) -> BenchmarkResult:
        return self._adapter.evaluate(task)

    def close(self) -> None:
        self._adapter.close()

    # ------------------------------------------------------------------
    # Public observe (if called directly)
    # ------------------------------------------------------------------

    def observe(self) -> BenchmarkObservation:
        """Capture and scrub an observation.

        If the inner adapter exposes an ``observe`` method, it is called
        directly. Otherwise we fall back to the interface contract (which
        does not define ``observe`` — callers should use ``reset``/``step``).
        """
        if hasattr(self._adapter, "observe"):
            obs = self._adapter.observe()  # type: ignore[attr-defined]
        else:
            raise AttributeError(f"Inner adapter {self._adapter.name!r} does not expose observe()")
        return self._scrub_observation(obs)

    # ------------------------------------------------------------------
    # Scrubbing internals
    # ------------------------------------------------------------------

    def _scrub_observation(self, obs: BenchmarkObservation) -> BenchmarkObservation:
        """Keep the adapter's original separate from the returned copy."""
        self.last_original_screenshot = None
        scrubbed = self._scrub(obs)
        self.last_original_screenshot = obs.screenshot
        return scrubbed

    def _scrub(self, value: Any) -> Any:
        """Apply the same failure policy to import, initialization and redaction."""
        try:
            return self._scrub_value(value)
        except Exception as exc:
            # Provider messages can contain PII. Keep them out of logs and tracebacks.
            if self._allow_unscrubbed:
                logger.warning(
                    "openadapt-privacy scrubbing failed (%s). Returning raw data "
                    "because allow_unscrubbed=True.",
                    type(exc).__name__,
                )
                return value
            if isinstance(exc, ImportError):
                raise ImportError(
                    "Could not load openadapt-privacy. Refusing to return unscrubbed data. "
                    "Install 'openadapt-privacy[presidio]'."
                ) from None
            raise RuntimeError(
                f"PII scrubbing failed ({type(exc).__name__}). Refusing to return unscrubbed data."
            ) from None

    def _scrub_value(self, value: Any) -> Any:
        """Scrub nested observation data, including copies in raw_observation."""
        if isinstance(value, BenchmarkObservation):
            # Agents can load the original file in preference to the scrubbed bytes.
            if value.screenshot_path and value.screenshot is None:
                raise RuntimeError("Cannot scrub a screenshot path without image bytes")
            return replace(
                value,
                screenshot_path=None,
                **{
                    field.name: self._scrub_value(getattr(value, field.name))
                    for field in fields(value)
                    if field.name != "screenshot_path"
                },
            )
        if isinstance(value, dict):
            return {
                self._scrub_value(key): self._scrub_value(item)
                for key, item in value.items()
                if key != "screenshot_path"
            }
        if isinstance(value, list):
            return [self._scrub_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self._scrub_value(item) for item in value)
        if isinstance(value, str):
            if not value:
                return value
            if not self._scrub_text:
                raise RuntimeError("Text scrubbing is disabled")
            text = self._get_provider().scrub_text(value)
            if not isinstance(text, str):
                raise RuntimeError("Invalid scrubbed text")
            return text
        if isinstance(value, (bytes, Image.Image)):
            if not (self._scrub_images or self._scrub_text):
                raise RuntimeError("Screenshot scrubbing is disabled")
            return self._scrub_image(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        raise RuntimeError("Unsupported observation data cannot be scrubbed")

    def _scrub_image(self, image: bytes | Image.Image) -> bytes | Image.Image:
        provider = self._get_provider()
        if isinstance(image, bytes) and "PIL_IMAGE" not in getattr(provider, "capabilities", ()):
            result = provider.scrub_image(image)
            if not isinstance(result, bytes) or not result:
                raise RuntimeError("Invalid scrubbed screenshot")
            return result

        # Presidio operates on Pillow images. Adapters exchange PNG bytes.
        if isinstance(image, bytes):
            with Image.open(BytesIO(image)) as source:
                pixels = source.convert("RGB")
        else:
            pixels = image.copy()
        redacted = provider.scrub_image(pixels)
        if not isinstance(redacted, Image.Image):
            raise RuntimeError("Invalid scrubbed image")
        if isinstance(image, Image.Image):
            return redacted
        output = BytesIO()
        redacted.save(output, format="PNG")
        return output.getvalue()

    def _get_provider(self):
        """Cache only successful loads so a failed attempt cannot bypass scrubbing."""
        if self._provider is None:
            from openadapt_privacy import PresidioScrubbingProvider  # type: ignore[import-untyped]

            self._provider = PresidioScrubbingProvider()
            logger.info("PII scrubbing enabled via openadapt-privacy (Presidio)")
        return self._provider
