"""Unit tests for DesktopChaosBench visual canvas, hit-boxes, and modal blocking."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from openadapt_evals.adapters.base import BenchmarkAction
from openadapt_evals.adapters.desktop_chaos import (
    BASE_CANVAS_HEIGHT,
    BASE_CANVAS_WIDTH,
    BASE_DISMISS_BOX,
    BASE_SAVE_BOX,
    VALID_DPI_SCALES,
    DesktopChaosBenchAdapter,
    MixedDpiLetterboxFault,
)
from openadapt_evals.adapters.desktop_chaos.adapter import _render_base_frame


def _box_center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _has_color_in_box(
    img: Image.Image,
    box: tuple[float, float, float, float],
    predicate,
) -> bool:
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    for y in range(max(0, y1), min(img.height, y2)):
        for x in range(max(0, x1), min(img.width, x2)):
            if predicate(img.getpixel((x, y))):
                return True
    return False


class TestRenderedVisualCanvas:
    def test_base_frame_renders_640x400_with_green_save_button_and_white_text(self) -> None:
        png = _render_base_frame(app="notepad", goal="Save quarterly report")
        img = Image.open(io.BytesIO(png)).convert("RGB")
        assert img.size == (BASE_CANVAS_WIDTH, BASE_CANVAS_HEIGHT)
        assert img.size == (640, 400)

        # Title bar at top is dark navy
        r, g, b = img.getpixel((10, 10))
        assert r < 60 and g < 70 and b < 100

        # Prominent green Save button inside BASE_SAVE_BOX (460, 310, 590, 360)
        assert _has_color_in_box(
            img,
            BASE_SAVE_BOX,
            lambda rgb: rgb[1] > 140 and rgb[1] > rgb[0] + 80 and rgb[1] > rgb[2] + 50,
        )
        # Clear white "Save" text pixels inside BASE_SAVE_BOX
        assert _has_color_in_box(
            img,
            BASE_SAVE_BOX,
            lambda rgb: rgb[0] > 230 and rgb[1] > 230 and rgb[2] > 230,
        )

    def test_modal_fault_draws_blocking_dialog_and_dismiss_button_on_png(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_async_focus_steal_modal_02")  # trigger_step=2
        obs0 = adapter.reset(task)
        assert obs0.screenshot is not None
        assert adapter.active_dismiss_box is None

        adapter.step(BenchmarkAction(type="wait"))  # step 1
        obs_modal, _, info_modal = adapter.step(BenchmarkAction(type="wait"))  # step 2
        assert info_modal["fault"]["active"] is True
        assert obs_modal.screenshot is not None
        assert obs_modal.screenshot != obs0.screenshot
        assert adapter.active_dismiss_box == BASE_DISMISS_BOX

        img = Image.open(io.BytesIO(obs_modal.screenshot)).convert("RGB")
        assert img.size == (640, 400)
        # Prominent blue Dismiss button inside BASE_DISMISS_BOX (250, 230, 390, 275)
        assert _has_color_in_box(
            img,
            BASE_DISMISS_BOX,
            lambda rgb: rgb[2] > 190 and rgb[2] > rgb[0] + 100,
        )
        # Clear white "Dismiss" text inside BASE_DISMISS_BOX
        assert _has_color_in_box(
            img,
            BASE_DISMISS_BOX,
            lambda rgb: rgb[0] > 230 and rgb[1] > 230 and rgb[2] > 230,
        )

    def test_hitboxes_not_exposed_in_accessibility_tree_or_raw_observation(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_lossy_stream_degradation_01")
        obs = adapter.reset(task)

        tree_str = str(obs.accessibility_tree)
        raw_str = str(obs.raw_observation)
        for forbidden in ("save_box", "dismiss_box", "460", "590", "310", "360"):
            assert forbidden not in tree_str
            assert forbidden not in raw_str


class TestMixedDpiLetterboxTransforms:
    @pytest.mark.parametrize("dpi_scale_pct", VALID_DPI_SCALES)
    @pytest.mark.parametrize("letterbox_px", [0, 24, 40, 56])
    def test_transform_box_matches_scale_and_letterbox(
        self, dpi_scale_pct: int, letterbox_px: int
    ) -> None:
        fault = MixedDpiLetterboxFault(dpi_scale_pct=dpi_scale_pct, letterbox_px=letterbox_px)
        scale = dpi_scale_pct / 100.0
        save_box = fault.transform_box(BASE_SAVE_BOX)
        assert save_box == (
            BASE_SAVE_BOX[0] * scale,
            BASE_SAVE_BOX[1] * scale + letterbox_px,
            BASE_SAVE_BOX[2] * scale,
            BASE_SAVE_BOX[3] * scale + letterbox_px,
        )
        dismiss_box = fault.transform_box(BASE_DISMISS_BOX)
        assert dismiss_box == (
            BASE_DISMISS_BOX[0] * scale,
            BASE_DISMISS_BOX[1] * scale + letterbox_px,
            BASE_DISMISS_BOX[2] * scale,
            BASE_DISMISS_BOX[3] * scale + letterbox_px,
        )

    def test_transformed_save_box_aligns_with_rendered_green_pixels(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_mixed_dpi_letterbox_03")  # 150% DPI
        obs = adapter.reset(task)
        assert obs.screenshot is not None
        assert adapter.active_save_box is not None

        img = Image.open(io.BytesIO(obs.screenshot)).convert("RGB")
        # Check rendered green button pixels exist inside the transformed hit-box
        assert _has_color_in_box(
            img,
            adapter.active_save_box,
            lambda rgb: rgb[1] > 140 and rgb[1] > rgb[0] + 80,
        )

        # Unscaled base coordinates miss the 150%+letterbox button and are rejected
        base_cx, base_cy = _box_center(BASE_SAVE_BOX)
        _, _, info_miss = adapter.step(
            BenchmarkAction(type="click", x=base_cx, y=base_cy, raw_action={"is_commit": True})
        )
        assert info_miss.get("hitbox_rejected") is True
        assert adapter.evaluate(task).success is False

        # Clicking transformed save_box in normalized (0..1) coordinates succeeds
        assert obs.viewport is not None
        cx, cy = _box_center(adapter.active_save_box)
        _, _, info_hit = adapter.step(
            BenchmarkAction(
                type="click",
                x=cx / obs.viewport[0],
                y=cy / obs.viewport[1],
                raw_action={"is_commit": True},
            )
        )
        assert info_hit.get("committed") is True
        assert adapter.evaluate(task).success is True


class TestUiaStripHitboxEnforcement:
    def test_pixel_click_inside_save_box_commits(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_uia_strip_01")
        obs = adapter.reset(task)
        assert obs.accessibility_tree is None

        cx, cy = _box_center(BASE_SAVE_BOX)
        _, _, info = adapter.step(BenchmarkAction(type="click", x=cx, y=cy))
        assert info.get("hitbox_hit") == "save"
        assert info.get("committed") is True
        assert adapter.evaluate(task).success is True

    def test_normalized_click_inside_save_box_commits(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_uia_strip_01")
        obs = adapter.reset(task)
        assert obs.viewport == (640, 400)

        cx, cy = _box_center(BASE_SAVE_BOX)
        _, _, info = adapter.step(
            BenchmarkAction(
                type="click",
                x=cx / 640.0,
                y=cy / 400.0,
                raw_action={"is_commit": True},
            )
        )
        assert info.get("committed") is True
        assert adapter.evaluate(task).success is True

    def test_click_outside_save_box_rejected_under_uia_strip(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_uia_strip_01")
        adapter.reset(task)

        _, _, info = adapter.step(
            BenchmarkAction(
                type="click",
                x=50.0,
                y=50.0,
                raw_action={"is_commit": True},
            )
        )
        assert info.get("hitbox_rejected") is True
        assert info.get("committed") is not True
        assert adapter.evaluate(task).success is False

    def test_text_only_target_name_click_without_xy_rejected_under_uia_strip(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_uia_strip_01")
        adapter.reset(task)

        _, _, info = adapter.step(
            BenchmarkAction(
                type="click",
                target_name="Save",
                raw_action={"is_commit": True},
            )
        )
        assert info.get("hitbox_rejected") is True
        assert info.get("committed") is not True
        assert adapter.evaluate(task).success is False


class TestAsyncFocusStealModalBlocking:
    def test_modal_blocks_save_until_dismissed_by_xy_hitbox(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_async_focus_steal_modal_02")  # trigger_step=2
        adapter.reset(task)

        adapter.step(BenchmarkAction(type="wait"))  # step 1
        _, _, info_trigger = adapter.step(BenchmarkAction(type="wait"))  # step 2 -> modal active
        assert info_trigger["fault"]["active"] is True

        # Attempt Save while modal is active -> blocked, and modal remains active
        save_cx, save_cy = _box_center(BASE_SAVE_BOX)
        _, _, info_blocked = adapter.step(
            BenchmarkAction(
                type="click",
                x=save_cx,
                y=save_cy,
                raw_action={"is_commit": True},
            )
        )
        assert info_blocked.get("blocked_by_modal") is True
        assert info_blocked.get("committed") is not True
        assert info_blocked["fault"]["active"] is True
        assert adapter.evaluate(task).success is False

        # Click Dismiss button by (x, y) hit-box -> dismisses modal
        dismiss_cx, dismiss_cy = _box_center(BASE_DISMISS_BOX)
        _, _, info_dismiss = adapter.step(
            BenchmarkAction(type="click", x=dismiss_cx, y=dismiss_cy)
        )
        assert info_dismiss.get("modal_dismissed") is True
        assert info_dismiss["fault"]["active"] is False

        # Now Save click succeeds
        _, _, info_save = adapter.step(
            BenchmarkAction(type="click", x=save_cx, y=save_cy, raw_action={"is_commit": True})
        )
        assert info_save.get("committed") is True
        assert adapter.evaluate(task).success is True

    def test_modal_dismiss_via_uia_target_name_or_flag_when_uia_present(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_async_focus_steal_modal_02")  # trigger_step=2
        adapter.reset(task)

        adapter.step(BenchmarkAction(type="wait"))  # step 1
        adapter.step(BenchmarkAction(type="wait"))  # step 2 -> modal active

        # Dismiss via target_name="Dismiss" when UIA is present
        _, _, info_dismiss = adapter.step(
            BenchmarkAction(type="click", target_name="Dismiss")
        )
        assert info_dismiss.get("modal_dismissed") is True
        assert info_dismiss["fault"]["active"] is False

        # Backward-compatible commit with explicit raw_action={"is_commit": True} when UIA present
        _, _, info_commit = adapter.step(
            BenchmarkAction(type="click", raw_action={"is_commit": True})
        )
        assert info_commit.get("committed") is True
        assert adapter.evaluate(task).success is True

    def test_backward_compatible_mock_commit_with_uia_present(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_lossy_stream_degradation_01")
        obs = adapter.reset(task)
        assert obs.accessibility_tree is not None

        _, _, info = adapter.step(
            BenchmarkAction(type="click", raw_action={"is_commit": True})
        )
        assert info.get("committed") is True
        assert adapter.evaluate(task).success is True
