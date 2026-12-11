"""Micro-scale action-transition visual feedback (ActionDiffROI).

Eliminates "Silent Focus Loops" in stateless single-frame GUI agents by
capturing a compact 1:1 native-resolution ``[BEFORE | AFTER]`` ROI strip
centered on the last spatial action ``(x, y)`` plus a deterministic pixel-diff
summary (~10% of the vision tokens of a 1024x576 frame vs. ~300% for 1080p).

Zero per-app code, zero DOM/accessibility assumptions, zero test-oracle access.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ActionDiffResult:
    """Compact 1:1 local transition strip + deterministic pixel-change stats."""

    roi_strip_path: Path
    roi_changed_px: int
    roi_total_px: int
    roi_changed_pct: float
    screen_changed_pct: float
    action_x: int
    action_y: int

    def summary_line(self) -> str:
        return (
            f"last_action_diff at ({self.action_x},{self.action_y}): "
            f"roi_changed_px={self.roi_changed_px}/{self.roi_total_px} "
            f"({self.roi_changed_pct:.2f}%), screen_changed={self.screen_changed_pct:.2f}%"
        )


def compute_action_diff_roi(
    *,
    before_path: Path,
    after_path: Path,
    action_x: int,
    action_y: int,
    screen_width: int,
    screen_height: int,
    output_path: Path,
    roi_w: int = 256,
    roi_h: int = 128,
    pixel_threshold: int = 12,
) -> ActionDiffResult | None:
    """Build a 1:1 native-resolution ``[BEFORE | AFTER]`` ROI PNG and diff metrics.

    Handles HiDPI screenshots automatically by scaling logical ``(action_x, action_y)``
    from ``(screen_width, screen_height)`` into the native pixel dimensions of
    ``before_path`` / ``after_path``.
    """
    try:
        from PIL import Image, ImageChops, ImageDraw
    except ImportError:
        return None

    if not before_path.is_file() or not after_path.is_file():
        return None

    with Image.open(before_path) as raw_b, Image.open(after_path) as raw_a:
        img_b = raw_b.convert("RGB")
        img_a = raw_a.convert("RGB")
        if img_a.size != img_b.size:
            img_a = img_a.resize(img_b.size, Image.Resampling.LANCZOS)

        w, h = img_b.size
        # Map logical screen coords -> native screenshot pixels (handles 1.25x/1.5x DPI)
        nx = int(round((action_x / max(1.0, float(screen_width))) * w))
        ny = int(round((action_y / max(1.0, float(screen_height))) * h))
        nx = max(0, min(nx, w - 1))
        ny = max(0, min(ny, h - 1))

        half_w = roi_w // 2
        half_h = roi_h // 2
        x0 = max(0, min(nx - half_w, max(0, w - roi_w)))
        y0 = max(0, min(ny - half_h, max(0, h - roi_h)))
        x1 = min(w, x0 + roi_w)
        y1 = min(h, y0 + roi_h)

        crop_b = img_b.crop((x0, y0, x1, y1))
        crop_a = img_a.crop((x0, y0, x1, y1))

        # Pixel-level change counts inside ROI and across full screen
        diff_roi = ImageChops.difference(crop_b, crop_a)
        roi_data = diff_roi.getdata()
        roi_total = max(1, len(roi_data))
        roi_changed = sum(
            1 for r, g, b in roi_data if max(r, g, b) > pixel_threshold
        )

        # Fast downsampled full-screen change estimate
        small_b = img_b.resize((256, 144), Image.Resampling.BILINEAR)
        small_a = img_a.resize((256, 144), Image.Resampling.BILINEAR)
        diff_full = ImageChops.difference(small_b, small_a).getdata()
        screen_changed = sum(
            1 for r, g, b in diff_full if max(r, g, b) > pixel_threshold
        )
        screen_pct = 100.0 * screen_changed / max(1, len(diff_full))

        # Draw a subtle crosshair on BEFORE at the click point so the VLM sees exact target
        cw, ch = crop_b.size
        cx = max(0, min(nx - x0, cw - 1))
        cy = max(0, min(ny - y0, ch - 1))
        annotated_b = crop_b.copy()
        draw_b = ImageDraw.Draw(annotated_b)
        draw_b.line([(max(0, cx - 8), cy), (min(cw - 1, cx + 8), cy)], fill=(255, 80, 80), width=1)
        draw_b.line([(cx, max(0, cy - 8)), (cx, min(ch - 1, cy + 8))], fill=(255, 80, 80), width=1)

        # Side-by-side strip: [BEFORE | divider | AFTER]
        divider = 4
        strip = Image.new("RGB", (cw * 2 + divider, ch), (240, 200, 40))
        strip.paste(annotated_b, (0, 0))
        strip.paste(crop_a, (cw + divider, 0))

        output_path.parent.mkdir(parents=True, exist_ok=True)
        strip.save(output_path, format="PNG", optimize=True)

        return ActionDiffResult(
            roi_strip_path=output_path,
            roi_changed_px=roi_changed,
            roi_total_px=roi_total,
            roi_changed_pct=100.0 * roi_changed / roi_total,
            screen_changed_pct=screen_pct,
            action_x=action_x,
            action_y=action_y,
        )
