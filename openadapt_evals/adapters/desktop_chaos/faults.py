"""VDI and OS fault injectors for DesktopChaosBench v0.1.

Implements 5 fault injectors:
1. ``MixedDpiLetterboxFault``: mixed DPI (100/125/150/200%) + letterbox bars.
2. ``LossyStreamDegradationFault``: lossy H.264 / AVC444 stream artifacts.
3. ``UiaStripFault``: UIA-strip hook emptying ``accessibility_tree``.
4. ``AsyncFocusStealModalFault``: async focus-steal / modal popup injection.
5. ``MidWorkflowRdpReconnectFault``: mid-workflow RDP/canvas disconnect+reconnect.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from openadapt_evals.adapters.base import BenchmarkObservation

VALID_DPI_SCALES: tuple[int, ...] = (100, 125, 150, 200)
BASE_CANVAS_WIDTH: int = 640
BASE_CANVAS_HEIGHT: int = 400
BASE_SAVE_BOX: tuple[int, int, int, int] = (460, 310, 590, 360)
BASE_DISMISS_BOX: tuple[int, int, int, int] = (250, 230, 390, 275)


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Load a legible default PIL font at ``size`` with Pillow <10.1 fallback."""
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _draw_centered_text(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    fill: tuple[int, int, int],
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
) -> None:
    """Draw ``text`` centered horizontally and vertically inside ``box``."""
    x1, y1, x2, y2 = box
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = x1 + (x2 - x1 - tw) / 2 - bbox[0]
    ty = y1 + (y2 - y1 - th) / 2 - bbox[1]
    draw.text((tx, ty), text, fill=fill, font=font)


class DesktopChaosFault(ABC):
    """Base interface for VDI/OS fault injectors."""

    fault_id: str = ""

    @abstractmethod
    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        """Transform ``obs`` at ``step_index`` and return ``(new_obs, fault_meta)``."""

    def transform_box(
        self,
        box: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        """Transform a base-canvas ``(x1, y1, x2, y2)`` hit-box into the fault viewport."""
        return box


@dataclass
class MixedDpiLetterboxFault(DesktopChaosFault):
    """Apply mixed-DPI scaling (100/125/150/200%) plus letterbox margins."""

    dpi_scale_pct: int = 150
    letterbox_px: int = 40
    fault_id: str = "mixed_dpi_letterbox"

    def __post_init__(self) -> None:
        if self.dpi_scale_pct not in VALID_DPI_SCALES:
            raise ValueError(
                f"dpi_scale_pct must be one of {VALID_DPI_SCALES}, got {self.dpi_scale_pct}"
            )

    def transform_box(
        self,
        box: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        scale = self.dpi_scale_pct / 100.0
        x1, y1, x2, y2 = box
        return (
            x1 * scale,
            y1 * scale + self.letterbox_px,
            x2 * scale,
            y2 * scale + self.letterbox_px,
        )

    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        scale = self.dpi_scale_pct / 100.0
        new_screenshot = obs.screenshot
        new_viewport = obs.viewport

        if obs.screenshot:
            img = Image.open(io.BytesIO(obs.screenshot)).convert("RGB")
            scaled_w = max(1, int(round(img.width * scale)))
            scaled_h = max(1, int(round(img.height * scale)))
            resized = img.resize((scaled_w, scaled_h), Image.Resampling.BILINEAR)
            canvas = Image.new(
                "RGB",
                (scaled_w, scaled_h + 2 * self.letterbox_px),
                color=(0, 0, 0),
            )
            canvas.paste(resized, (0, self.letterbox_px))
            buf = io.BytesIO()
            canvas.save(buf, format="PNG")
            new_screenshot = buf.getvalue()
            new_viewport = (canvas.width, canvas.height)
        elif obs.viewport:
            w, h = obs.viewport
            new_viewport = (
                int(round(w * scale)),
                int(round(h * scale)) + 2 * self.letterbox_px,
            )

        raw = dict(obs.raw_observation or {})
        meta = {
            "fault_id": self.fault_id,
            "dpi_scale_pct": self.dpi_scale_pct,
            "letterbox_px": self.letterbox_px,
            "active": True,
        }
        raw["chaos_fault"] = meta
        return (
            replace(obs, screenshot=new_screenshot, viewport=new_viewport, raw_observation=raw),
            meta,
        )


@dataclass
class LossyStreamDegradationFault(DesktopChaosFault):
    """Simulate lossy H.264 / AVC444 VDI stream compression and chroma subsampling."""

    codec: str = "h264_avc444"
    jpeg_quality: int = 18
    downscale_factor: float = 0.65
    fault_id: str = "lossy_stream_degradation"

    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        new_screenshot = obs.screenshot
        if obs.screenshot:
            img = Image.open(io.BytesIO(obs.screenshot)).convert("RGB")
            small_w = max(8, int(round(img.width * self.downscale_factor)))
            small_h = max(8, int(round(img.height * self.downscale_factor)))
            degraded = img.resize((small_w, small_h), Image.Resampling.BILINEAR).resize(
                (img.width, img.height), Image.Resampling.NEAREST
            )
            jpg_buf = io.BytesIO()
            degraded.save(jpg_buf, format="JPEG", quality=self.jpeg_quality, subsampling=2)
            jpg_buf.seek(0)
            reloaded = Image.open(jpg_buf).convert("RGB")
            png_buf = io.BytesIO()
            reloaded.save(png_buf, format="PNG")
            new_screenshot = png_buf.getvalue()

        raw = dict(obs.raw_observation or {})
        meta = {
            "fault_id": self.fault_id,
            "codec": self.codec,
            "jpeg_quality": self.jpeg_quality,
            "downscale_factor": self.downscale_factor,
            "active": True,
        }
        raw["chaos_fault"] = meta
        return replace(obs, screenshot=new_screenshot, raw_observation=raw), meta


@dataclass
class UiaStripFault(DesktopChaosFault):
    """Strip the Windows UIA / accessibility tree to simulate opaque VDI canvas."""

    fault_id: str = "uia_strip"

    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        raw = dict(obs.raw_observation or {})
        meta = {
            "fault_id": self.fault_id,
            "uia_stripped": True,
            "had_tree": obs.accessibility_tree is not None,
            "active": True,
        }
        raw["chaos_fault"] = meta
        return replace(obs, accessibility_tree=None, raw_observation=raw), meta


@dataclass
class AsyncFocusStealModalFault(DesktopChaosFault):
    """Inject an async focus-stealing OS/enterprise modal popup at ``trigger_step``."""

    trigger_step: int = 2
    modal_title: str = "IT Policy Update - Action Required"
    fault_id: str = "async_focus_steal_modal"
    dismissed: bool = False

    def _render_modal_overlay(self, screenshot: bytes) -> bytes:
        base = Image.open(io.BytesIO(screenshot)).convert("RGBA")
        scrim = Image.new("RGBA", base.size, color=(15, 23, 42, 145))
        composed = Image.alpha_composite(base, scrim).convert("RGB")
        draw = ImageDraw.Draw(composed)

        # Centered blocking modal dialog card on the 640x400 canvas
        modal_box = (110, 95, 530, 305)
        header_box = (110, 95, 530, 140)
        draw.rectangle(modal_box, fill=(255, 255, 255), outline=(30, 41, 59), width=2)
        draw.rectangle(header_box, fill=(185, 28, 28), outline=(153, 27, 27), width=1)

        title_font = _load_font(16)
        body_font = _load_font(14)
        btn_font = _load_font(18)

        _draw_centered_text(draw, header_box, self.modal_title, fill=(255, 255, 255), font=title_font)
        draw.text(
            (132, 160),
            "An enterprise policy update requires your attention.",
            fill=(15, 23, 42),
            font=body_font,
        )
        draw.text(
            (132, 184),
            "Click Dismiss to close this notice and continue.",
            fill=(51, 65, 85),
            font=body_font,
        )

        # Prominent Dismiss button at deterministic base bounds (250, 230, 390, 275)
        draw.rectangle(
            BASE_DISMISS_BOX,
            fill=(37, 99, 235),
            outline=(29, 78, 216),
            width=2,
        )
        _draw_centered_text(
            draw,
            BASE_DISMISS_BOX,
            "Dismiss",
            fill=(255, 255, 255),
            font=btn_font,
        )

        buf = io.BytesIO()
        composed.save(buf, format="PNG")
        return buf.getvalue()

    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        active = step_index >= self.trigger_step and not self.dismissed
        raw = dict(obs.raw_observation or {})
        meta = {
            "fault_id": self.fault_id,
            "trigger_step": self.trigger_step,
            "modal_title": self.modal_title,
            "active": active,
            "dismissed": self.dismissed,
        }
        raw["chaos_fault"] = meta
        if not active:
            return replace(obs, raw_observation=raw), meta

        new_screenshot = (
            self._render_modal_overlay(obs.screenshot) if obs.screenshot else obs.screenshot
        )
        new_tree = obs.accessibility_tree
        if isinstance(obs.accessibility_tree, dict):
            new_tree = {
                "id": "modal_root",
                "role": "dialog",
                "name": self.modal_title,
                "children": [
                    {"id": "btn_dismiss", "role": "button", "name": "Dismiss"},
                ],
            }
        return (
            replace(
                obs,
                screenshot=new_screenshot,
                accessibility_tree=new_tree,
                window_title=self.modal_title,
                focused_element={"role": "dialog", "name": self.modal_title},
                raw_observation=raw,
            ),
            meta,
        )


@dataclass
class MidWorkflowRdpReconnectFault(DesktopChaosFault):
    """Drop the RDP/VDI canvas mid-workflow and reconnect on the following step."""

    disconnect_step: int = 2
    fault_id: str = "mid_workflow_rdp_reconnect"

    def apply(
        self,
        obs: BenchmarkObservation,
        *,
        step_index: int,
    ) -> tuple[BenchmarkObservation, dict[str, Any]]:
        raw = dict(obs.raw_observation or {})
        disconnected = step_index == self.disconnect_step
        reconnected = step_index == self.disconnect_step + 1
        meta = {
            "fault_id": self.fault_id,
            "disconnect_step": self.disconnect_step,
            "disconnected": disconnected,
            "reconnected": reconnected,
            "active": disconnected or reconnected,
        }
        raw["chaos_fault"] = meta
        if disconnected:
            return (
                replace(
                    obs,
                    screenshot=None,
                    accessibility_tree=None,
                    window_title="RDP Disconnected - Reconnecting...",
                    raw_observation=raw,
                ),
                meta,
            )
        return replace(obs, raw_observation=raw), meta


def build_fault_injector(fault_id: str, params: dict[str, Any] | None = None) -> DesktopChaosFault:
    """Instantiate one of the 5 DesktopChaosBench fault injectors by ID."""
    cfg = dict(params or {})
    if fault_id == "mixed_dpi_letterbox":
        return MixedDpiLetterboxFault(
            dpi_scale_pct=int(cfg.get("dpi_scale_pct", 150)),
            letterbox_px=int(cfg.get("letterbox_px", 40)),
        )
    if fault_id == "lossy_stream_degradation":
        return LossyStreamDegradationFault(
            codec=str(cfg.get("codec", "h264_avc444")),
            jpeg_quality=int(cfg.get("jpeg_quality", 18)),
            downscale_factor=float(cfg.get("downscale_factor", 0.65)),
        )
    if fault_id == "uia_strip":
        return UiaStripFault()
    if fault_id == "async_focus_steal_modal":
        return AsyncFocusStealModalFault(
            trigger_step=int(cfg.get("trigger_step", 2)),
            modal_title=str(cfg.get("modal_title", "IT Policy Update - Action Required")),
        )
    if fault_id == "mid_workflow_rdp_reconnect":
        return MidWorkflowRdpReconnectFault(
            disconnect_step=int(cfg.get("disconnect_step", 2)),
        )
    raise ValueError(f"Unknown DesktopChaosBench fault_id: {fault_id!r}")


__all__ = [
    "VALID_DPI_SCALES",
    "BASE_CANVAS_WIDTH",
    "BASE_CANVAS_HEIGHT",
    "BASE_SAVE_BOX",
    "BASE_DISMISS_BOX",
    "DesktopChaosFault",
    "MixedDpiLetterboxFault",
    "LossyStreamDegradationFault",
    "UiaStripFault",
    "AsyncFocusStealModalFault",
    "MidWorkflowRdpReconnectFault",
    "build_fault_injector",
]
