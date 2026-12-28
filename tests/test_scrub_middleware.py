"""Tests for ScrubMiddleware."""

from __future__ import annotations

import logging
import sys
import traceback
from io import BytesIO
from unittest.mock import MagicMock

import pytest
from PIL import Image

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
)
from openadapt_evals.adapters.scrub_middleware import ScrubMiddleware

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_PNG = b"\x89PNG\r\n\x1a\nFAKE"
SCRUBBED_PNG = b"\x89PNG\r\n\x1a\nSCRUBBED"
PRIVATE_TEXT = "user@example.org"


class DummyAdapter(BenchmarkAdapter):
    """Minimal adapter for testing the middleware wrapper."""

    @property
    def name(self) -> str:
        return "dummy"

    @property
    def benchmark_type(self) -> str:
        return "interactive"

    def list_tasks(self, domain=None):
        return []

    def load_task(self, task_id):
        raise KeyError(task_id)

    def reset(self, task):
        return BenchmarkObservation(screenshot=FAKE_PNG, viewport=(1920, 1080))

    def step(self, action):
        return BenchmarkObservation(screenshot=FAKE_PNG, viewport=(1920, 1080)), False, {}

    def evaluate(self, task):
        return BenchmarkResult(task_id=task.task_id, success=True, score=1.0)

    def observe(self):
        return BenchmarkObservation(screenshot=FAKE_PNG, viewport=(1920, 1080))


@pytest.fixture
def dummy_adapter():
    return DummyAdapter()


@pytest.fixture
def privacy(monkeypatch):
    module = MagicMock()
    provider = module.PresidioScrubbingProvider.return_value
    provider.capabilities = []
    provider.scrub_image.return_value = SCRUBBED_PNG
    provider.scrub_text.side_effect = lambda text: text.replace(PRIVATE_TEXT, "[EMAIL]")
    monkeypatch.setitem(sys.modules, "openadapt_privacy", module)
    return module


@pytest.fixture
def sample_task():
    return BenchmarkTask(
        task_id="scrub_test_1",
        instruction="Test PII scrubbing",
        domain="desktop",
    )


# ---------------------------------------------------------------------------
# Wrapping / delegation
# ---------------------------------------------------------------------------


class TestScrubMiddlewareWrapping:
    def test_wraps_adapter(self, dummy_adapter):
        mw = ScrubMiddleware(dummy_adapter)
        assert mw._adapter is dummy_adapter

    def test_name_includes_inner(self, dummy_adapter):
        mw = ScrubMiddleware(dummy_adapter)
        assert "dummy" in mw.name
        assert "scrub" in mw.name

    def test_benchmark_type_delegated(self, dummy_adapter):
        mw = ScrubMiddleware(dummy_adapter)
        assert mw.benchmark_type == "interactive"

    def test_list_tasks_delegated(self, dummy_adapter):
        mw = ScrubMiddleware(dummy_adapter)
        assert mw.list_tasks() == []

    def test_load_task_delegated(self, dummy_adapter):
        mw = ScrubMiddleware(dummy_adapter)
        with pytest.raises(KeyError):
            mw.load_task("nope")

    def test_evaluate_delegated(self, dummy_adapter, sample_task):
        mw = ScrubMiddleware(dummy_adapter)
        result = mw.evaluate(sample_task)
        assert result.success is True

    def test_close_delegated(self, dummy_adapter):
        dummy_adapter.close = MagicMock()
        mw = ScrubMiddleware(dummy_adapter)
        mw.close()
        dummy_adapter.close.assert_called_once()


# ---------------------------------------------------------------------------
# Scrubbing on observe / reset / step
# ---------------------------------------------------------------------------


class TestScrubMiddlewareScrubbing:
    @pytest.mark.parametrize("allow_unscrubbed", [False, True])
    def test_all_entry_points_scrub(
        self, dummy_adapter, sample_task, privacy, caplog, allow_unscrubbed
    ):
        mw = ScrubMiddleware(dummy_adapter, allow_unscrubbed=allow_unscrubbed)
        assert mw.observe().screenshot == SCRUBBED_PNG
        assert mw.reset(sample_task).screenshot == SCRUBBED_PNG
        obs, done, info = mw.step(BenchmarkAction(type="click", x=100, y=200))
        assert obs.screenshot == SCRUBBED_PNG
        assert (done, info) == (False, {})
        privacy.PresidioScrubbingProvider.assert_called_once_with()
        assert privacy.PresidioScrubbingProvider.return_value.scrub_image.call_count == 3
        assert mw.last_original_screenshot == FAKE_PNG
        assert not any(r.levelno >= logging.WARNING for r in caplog.records)

    def test_empty_observation_needs_no_provider(self, dummy_adapter, sample_task, privacy):
        dummy_adapter.reset = lambda t: BenchmarkObservation(screenshot=None)
        obs = ScrubMiddleware(dummy_adapter).reset(sample_task)
        assert obs.screenshot is None
        privacy.PresidioScrubbingProvider.assert_not_called()

    def test_presidio_image_round_trip(self, dummy_adapter, privacy):
        """Presidio consumes and returns Pillow images. The adapter uses PNG bytes."""
        png = BytesIO()
        Image.new("RGB", (2, 1), "white").save(png, format="PNG")
        dummy_adapter.observe = lambda: BenchmarkObservation(screenshot=png.getvalue())
        provider = privacy.PresidioScrubbingProvider.return_value
        provider.capabilities = ["PIL_IMAGE"]
        provider.scrub_image.side_effect = lambda image: Image.new("RGB", image.size, "black")
        obs = ScrubMiddleware(dummy_adapter).observe()
        with Image.open(BytesIO(obs.screenshot)) as image:
            assert image.format == "PNG"
            assert image.getpixel((0, 0)) == (0, 0, 0)

    def test_scrubs_text_and_nested_copies(self, dummy_adapter, privacy):
        original = BenchmarkObservation(
            screenshot=FAKE_PNG,
            screenshot_path="original.png",
            window_title=PRIVATE_TEXT,
            accessibility_tree={"children": [{"name": PRIVATE_TEXT}]},
            raw_observation={"screenshot": FAKE_PNG, "instruction": PRIVATE_TEXT},
        )
        dummy_adapter.observe = lambda: original
        obs = ScrubMiddleware(dummy_adapter).observe()
        assert obs.screenshot_path is None
        assert obs.window_title == "[EMAIL]"
        assert obs.accessibility_tree == {"children": [{"name": "[EMAIL]"}]}
        assert obs.raw_observation == {"screenshot": SCRUBBED_PNG, "instruction": "[EMAIL]"}
        assert original.screenshot == FAKE_PNG
        assert original.window_title == PRIVATE_TEXT

    def test_step_scrubs_metadata(self, dummy_adapter, privacy, sample_click_action):
        info = {"step": 1, "command": PRIVATE_TEXT}
        dummy_adapter.step = lambda action: (BenchmarkObservation(), True, info)
        _, done, result = ScrubMiddleware(dummy_adapter).step(sample_click_action)
        assert done
        assert result == {"step": 1, "command": "[EMAIL]"}


# ---------------------------------------------------------------------------
# Failure policy
# ---------------------------------------------------------------------------


class TestScrubMiddlewareErrors:
    @pytest.mark.parametrize("text_only", [False, True])
    def test_missing_provider_never_returns_raw(self, dummy_adapter, monkeypatch, text_only):
        monkeypatch.setitem(sys.modules, "openadapt_privacy", None)
        if text_only:
            dummy_adapter.observe = lambda: BenchmarkObservation(window_title=PRIVATE_TEXT)
        mw = ScrubMiddleware(dummy_adapter)
        # The second call used to bypass scrubbing after a failed lazy load.
        for _ in range(2):
            with pytest.raises(ImportError, match="openadapt-privacy"):
                mw.observe()
            assert mw.last_original_screenshot is None

    @pytest.mark.parametrize("failure", ["init", "scrub_image", "scrub_text"])
    def test_provider_error_blocks_observation(self, dummy_adapter, sample_task, privacy, failure):
        factory = privacy.PresidioScrubbingProvider
        failing_call = factory if failure == "init" else getattr(factory.return_value, failure)
        failing_call.side_effect = ValueError(PRIVATE_TEXT)
        dummy_adapter.reset = lambda t: BenchmarkObservation(
            screenshot=FAKE_PNG, dom_html=PRIVATE_TEXT
        )
        mw = ScrubMiddleware(dummy_adapter)
        for _ in range(2):
            with pytest.raises(RuntimeError, match="scrub") as error:
                mw.reset(sample_task)
            assert PRIVATE_TEXT not in "".join(traceback.format_exception(error.value))
            assert mw.last_original_screenshot is None

    def test_failed_load_can_recover(self, dummy_adapter, privacy):
        factory = privacy.PresidioScrubbingProvider
        factory.side_effect = [RuntimeError("init failed"), factory.return_value]
        mw = ScrubMiddleware(dummy_adapter)
        with pytest.raises(RuntimeError, match="scrub"):
            mw.observe()
        assert mw.observe().screenshot == SCRUBBED_PNG

    def test_path_only_cannot_bypass_scrubbing(self, dummy_adapter):
        dummy_adapter.observe = lambda: BenchmarkObservation(screenshot_path="original.png")
        with pytest.raises(RuntimeError, match="scrub"):
            ScrubMiddleware(dummy_adapter).observe()

    def test_invalid_scrubber_result_raises(self, dummy_adapter, privacy):
        privacy.PresidioScrubbingProvider.return_value.scrub_image.return_value = None
        with pytest.raises(RuntimeError, match="scrub"):
            ScrubMiddleware(dummy_adapter).observe()

    @pytest.mark.parametrize("failure", ["missing", "init", "scrub_image", "scrub_text"])
    def test_opt_in_warns_before_fallback(
        self, dummy_adapter, privacy, monkeypatch, caplog, failure
    ):
        factory = privacy.PresidioScrubbingProvider
        if failure == "missing":
            monkeypatch.setitem(sys.modules, "openadapt_privacy", None)
        elif failure == "init":
            factory.side_effect = ValueError(PRIVATE_TEXT)
        else:
            getattr(factory.return_value, failure).side_effect = ValueError(PRIVATE_TEXT)
        mw = ScrubMiddleware(dummy_adapter, allow_unscrubbed=True)
        if failure == "scrub_text":
            dummy_adapter.observe = lambda: BenchmarkObservation(window_title=PRIVATE_TEXT)
            assert mw.observe().window_title == PRIVATE_TEXT
        else:
            assert mw.observe().screenshot == FAKE_PNG
        assert any(
            r.levelno == logging.WARNING and "allow_unscrubbed=True" in r.message
            for r in caplog.records
        )
        assert PRIVATE_TEXT not in caplog.text

    @pytest.mark.parametrize(
        "options",
        [
            {"strict": False},
            {"strict": True},
            {"strict": True, "allow_unscrubbed": True},
            {"allow_unscrubbed": "false"},
            {"scrub_text": False, "scrub_images": False},
        ],
    )
    def test_no_implicit_opt_in(self, dummy_adapter, monkeypatch, options):
        monkeypatch.setitem(sys.modules, "openadapt_privacy", None)
        mw = ScrubMiddleware(dummy_adapter, **options)
        with pytest.raises((ImportError, RuntimeError)):
            mw.step(BenchmarkAction(type="click", x=100, y=200))

    def test_observe_without_inner_observe_raises(self):
        """If inner adapter lacks observe(), ScrubMiddleware.observe() raises."""
        # Create a bare BenchmarkAdapter mock without observe attribute
        inner = MagicMock(spec=BenchmarkAdapter)
        del inner.observe  # Remove observe from spec
        mw = ScrubMiddleware(inner)

        with pytest.raises(AttributeError, match="does not expose observe"):
            mw.observe()
