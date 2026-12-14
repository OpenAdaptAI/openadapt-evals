"""Co-located Colab GPU local VLM runner for PRISM-Desktop ($0 API spend).

Connects any OpenAI-compatible local VLM server (e.g. vLLM serving
``Qwen/Qwen2.5-VL-7B-Instruct`` or ``ByteDance-Seed/UI-TARS-1.5-7B`` on the
same Colab L4/A100 GPU) or custom vision callable to isolated ``Xvfb`` desktop
workers, rescales normalized coordinates to each worker's varied resolution,
and runs independent-session reopen verification.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    XvfbDesktopSession,
)
from openadapt_evals.prism.live_executor import (
    GUIAction,
    X11ActionDriver,
    verify_independent_reopen,
)
from openadapt_evals.prism.schema import (
    DesktopStateConfig,
    DisplayThemeConfig,
    ResolvedConfig,
)
from openadapt_evals.prism.verifier import DualVerificationResult

_CLICK_RE = re.compile(r"(click|double_click)\s*\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\)", re.I)
_TYPE_RE = re.compile(r'type\s*\(\s*["\'](.+?)["\']\s*\)', re.I)
_HOTKEY_RE = re.compile(r'hotkey\s*\(\s*["\'](.+?)["\']\s*\)', re.I)
_DONE_RE = re.compile(r"done\s*\(", re.I)


def rescale_coord(
    val: float,
    max_dim: int,
    *,
    normalized_scale: float = 1000.0,
    coord_space: str = "normalized_1000",
) -> int:
    """Convert VLM coordinates to screen pixels safely across ALL resolutions.

    Fixes asymmetric scaling on screens with height <= 1000 (e.g. 1280x720,
    1440x900) by unconditionally rescaling [0..1000] coordinates when
    ``coord_space == "normalized_1000"``.
    """
    if coord_space == "pixels":
        return max(0, min(int(round(val)), max_dim - 1))
    if 0.0 <= val <= 1.0:
        return max(0, min(int(round(val * max_dim)), max_dim - 1))
    if 0.0 <= val <= normalized_scale:
        return max(0, min(int(round((val / normalized_scale) * max_dim)), max_dim - 1))
    return max(0, min(int(round(val)), max_dim - 1))


def select_qwen_model_for_vram(vram_gb: float) -> str:
    """Choose the latest Qwen3-VL Instruct checkpoint that fits available GPU VRAM."""
    if vram_gb >= 22.0:
        return "Qwen/Qwen3-VL-8B-Instruct"
    return "Qwen/Qwen3-VL-4B-Instruct"


def parse_vlm_action(
    raw_text: str,
    *,
    screen_width: int,
    screen_height: int,
    coord_space: str = "normalized_1000",
) -> GUIAction:
    """Parse JSON or function-call VLM output into a pixel-scaled GUIAction.

    Handles both OpenAdapt JSON and native Qwen3-VL / Qwen2.5-VL computer-use
    schemas (e.g. ``left_click`` + ``coordinate: [x, y]``, ``terminate`` +
    ``status: "success"``, ``keys: ["ctrl", "s"]``).
    """
    stripped = raw_text.strip()
    # Try JSON first (extract first {...} block if wrapped in markdown fences)
    brace_start = stripped.find("{")
    brace_end = stripped.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        try:
            obj = json.loads(stripped[brace_start : brace_end + 1])
            # Support nested Qwen3-VL / OpenAI tool_call {"name": ..., "arguments": {...}}
            if isinstance(obj.get("arguments"), dict):
                merged = dict(obj["arguments"])
                if "action" not in merged and "kind" not in merged:
                    merged["action"] = obj.get("name", "wait")
                obj = merged
            raw_kind = str(obj.get("action", obj.get("kind", "wait"))).lower()
            kind_map = {
                "left_click": "click",
                "single_click": "click",
                "mouse_click": "click",
                "triple_click": "triple_click",
                "write": "type",
                "key": "hotkey",
                "press": "hotkey",
                "terminate": "done",
                "finish": "done",
                "answer": "done",
            }
            kind = kind_map.get(raw_kind, raw_kind)

            x_raw = obj.get("x")
            y_raw = obj.get("y")
            coord = obj.get("coordinate") or obj.get("point")
            if (x_raw is None or y_raw is None) and isinstance(coord, list) and len(coord) >= 2:
                x_raw, y_raw = coord[0], coord[1]

            raw_keys = obj.get("keys", "")
            if isinstance(raw_keys, list):
                keys_str = "+".join(str(k) for k in raw_keys)
            else:
                keys_str = str(raw_keys)

            raw_delta = obj.get("delta")
            if raw_delta is None:
                direction = str(obj.get("direction", obj.get("text", ""))).lower()
                if direction == "down":
                    delta_val = -3
                elif direction == "up":
                    delta_val = 3
                else:
                    delta_val = -3 if kind == "scroll" else 0
            else:
                delta_val = int(raw_delta)

            if "claimed_success" in obj:
                raw_claimed = obj.get("claimed_success")
                claimed = raw_claimed if isinstance(raw_claimed, bool) else False
            else:
                # Strict native terminate schema: only explicit status=="success" counts
                claimed = str(obj.get("status", "")).strip().lower() == "success"

            return GUIAction(
                kind=kind,
                x=rescale_coord(float(x_raw), screen_width, coord_space=coord_space)
                if x_raw is not None
                else None,
                y=rescale_coord(float(y_raw), screen_height, coord_space=coord_space)
                if y_raw is not None
                else None,
                text=str(obj.get("text", "")),
                keys=keys_str,
                delta=delta_val,
                claimed_success=claimed,
            )
        except (ValueError, TypeError):
            pass

    m_click = _CLICK_RE.search(stripped)
    if m_click:
        return GUIAction(
            kind=m_click.group(1).lower(),
            x=rescale_coord(float(m_click.group(2)), screen_width),
            y=rescale_coord(float(m_click.group(3)), screen_height),
        )
    m_type = _TYPE_RE.search(stripped)
    if m_type:
        return GUIAction(kind="type", text=m_type.group(1))
    m_hk = _HOTKEY_RE.search(stripped)
    if m_hk:
        return GUIAction(kind="hotkey", keys=m_hk.group(1))
    if _DONE_RE.search(stripped):
        # Strict claim parsing: regex fallback only marks claimed_success=True on explicit done(true)
        explicit_true = bool(re.search(r"done\s*\(\s*(?:claimed_success\s*=\s*)?true\s*\)", stripped, flags=re.IGNORECASE))
        return GUIAction(kind="done", claimed_success=explicit_true)

    return GUIAction(kind="wait", ms=250)


@dataclass(frozen=True)
class LocalVLMConfig:
    """Connection config for a co-located local vLLM / OpenAI-compatible VLM."""

    endpoint_url: str = "http://127.0.0.1:8000/v1/chat/completions"
    model: str = "Qwen/Qwen3-VL-4B-Instruct"
    max_steps: int = 12
    temperature: float = 0.0
    timeout_s: float = 30.0
    readback_prompt: bool = False


SYSTEM_PROMPT = (
    "You are a desktop GUI agent. Given the task instruction and current screenshot, "
    "respond with a single JSON object: "
    '{"action": "click|double_click|type|hotkey|scroll|done", "x": 0..1000, "y": 0..1000, '
    '"text": "...", "keys": "ctrl+s", "claimed_success": true|false}. '
    "When you believe the task is finished, emit "
    '{"action": "done", "claimed_success": true}. '
    "If you cannot complete the task, emit "
    '{"action": "done", "claimed_success": false}.'
)

READBACK_ADDENDUM = (
    " Before emitting done, reopen or reload the saved record/file in a fresh view "
    "and verify the updated value is visibly persisted on screen. Only set "
    "claimed_success=true if you positively confirm the saved value after reload; "
    "otherwise set claimed_success=false."
)


def query_local_vlm(
    cfg: LocalVLMConfig,
    *,
    instruction: str,
    screenshot_path: Path,
    step_idx: int,
    history: list[str],
) -> str:
    """Send a single screenshot + instruction to the co-located local VLM server."""
    img_b64 = base64.b64encode(screenshot_path.read_bytes()).decode("ascii")
    sys_msg = SYSTEM_PROMPT + (READBACK_ADDENDUM if cfg.readback_prompt else "")
    payload: dict[str, Any] = {
        "model": cfg.model,
        "temperature": cfg.temperature,
        "max_tokens": 128,
        "messages": [
            {"role": "system", "content": sys_msg},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": f"Task: {instruction}\nStep: {step_idx}\nHistory: {history[-4:]}",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    },
                ],
            },
        ],
    }
    req = urllib.request.Request(
        cfg.endpoint_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=cfg.timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return str(body["choices"][0]["message"]["content"])


def run_live_vlm_episode(
    config: ResolvedConfig,
    *,
    worker_spec: DesktopWorkerSpec,
    launch_cmd: tuple[str, ...],
    vlm_cfg: LocalVLMConfig,
    query_fn: Callable[..., str] = query_local_vlm,
    webapp_url: str | None = None,
) -> tuple[DualVerificationResult, list[GUIAction]]:
    """Run one live Xvfb episode with a local VLM, close session, and verify reopen."""
    session = XvfbDesktopSession(worker_spec)
    actions_taken: list[GUIAction] = []
    claimed_success = False
    try:
        session.start(launch_cmd=launch_cmd)
        driver = X11ActionDriver(session.env)
        history: list[str] = []
        for step in range(vlm_cfg.max_steps):
            shot = worker_spec.sandbox_root / f"step_{step:02d}.png"
            session.capture_screenshot(shot)
            reply = query_fn(
                vlm_cfg,
                instruction=config.instruction,
                screenshot_path=shot,
                step_idx=step,
                history=history,
            )
            action = parse_vlm_action(
                reply,
                screen_width=worker_spec.display_theme.width,
                screen_height=worker_spec.display_theme.height,
            )
            actions_taken.append(action)
            history.append(f"{action.kind}({action.x},{action.y},{action.text or action.keys})")
            driver.execute(action)
            if action.kind == "done":
                claimed_success = action.claimed_success
                break
    finally:
        # Close agent session completely before independent-session reopen check
        session.stop()

    receipt_outcome = "VERIFIED" if claimed_success else "COMPLETED_UNVERIFIED"
    ver = verify_independent_reopen(
        config,
        worker_spec.home_dir / "workspace",
        claimed_success=claimed_success,
        receipt_outcome=receipt_outcome,
        webapp_url=webapp_url,
    )
    return ver, actions_taken
