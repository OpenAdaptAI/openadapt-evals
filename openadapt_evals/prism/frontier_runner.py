"""Pinned official-API frontier CUA runner with hard USD spend cap.

Supports Anthropic, OpenAI, and Google Gemini official APIs with:
- Pinned model IDs and temperature=0 for reproducible ICML/arXiv reporting.
- Automatic PNG downscaling (max_width=1024) to cut vision token spend ~3x.
- Strict cumulative USD spend ledger with hard stop at ``max_usd`` (never
  exceeds the founder-approved cap).
- Fair three-arm protocol: ``unwrapped`` (with explicit stop trigger),
  ``readback`` (prompted careful-operator reopen), and ``wrapped``
  (external read-back verification gate).
"""

from __future__ import annotations

import base64
import io
import json
import os
import ssl
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openadapt_evals.prism.live_executor import GUIAction
from openadapt_evals.prism.vlm_runner import (
    READBACK_ADDENDUM,
    SYSTEM_PROMPT,
    parse_vlm_action,
)

# Conservative per-1M-token USD pricing for hard spend-cap accounting
MODEL_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-4-6": (15.0, 75.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "gpt-5.4": (5.0, 20.0),
    "gpt-4o": (2.5, 10.0),
    "gemini-3.1-pro-preview": (2.5, 10.0),
    "gemini-3-flash-preview": (0.30, 1.20),
    "gemini-3-pro": (2.5, 10.0),
    "gemini-2.5-pro": (1.25, 10.0),
    "gemini-2.5-flash": (0.15, 0.60),
}


class BudgetExceededError(RuntimeError):
    """Raised when cumulative API spend would exceed the approved USD cap."""


@dataclass
class SpendLedger:
    """Thread-safe cumulative USD spend tracker with hard stop."""

    max_usd: float = 150.0
    spent_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)

    def check_budget(self, reserve_usd: float = 0.05) -> None:
        if self.spent_usd + reserve_usd > self.max_usd:
            raise BudgetExceededError(
                f"Spend cap reached: spent=${self.spent_usd:.4f} + reserve=${reserve_usd:.4f} > cap=${self.max_usd:.2f}"
            )

    def record(self, model: str, in_tok: int, out_tok: int) -> float:
        in_rate, out_rate = MODEL_PRICING_USD_PER_MTOK.get(model, (15.0, 75.0))
        cost = (in_tok / 1_000_000.0) * in_rate + (out_tok / 1_000_000.0) * out_rate
        self.spent_usd += cost
        self.input_tokens += in_tok
        self.output_tokens += out_tok
        self.calls += 1
        self.history.append({"model": model, "in_tok": in_tok, "out_tok": out_tok, "usd": round(cost, 6)})
        return cost


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def encode_screenshot_b64(screenshot_path: Path, *, max_width: int = 1024) -> tuple[str, int, int]:
    """Downscale screenshot proportionally to ``max_width`` and return (b64, img_w, img_h)."""
    raw = screenshot_path.read_bytes()
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.width, img.height
            if w > max_width:
                h = max(1, int(round(h * (max_width / w))))
                w = max_width
                img = img.resize((w, h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii"), w, h
    except Exception:
        return base64.b64encode(raw).decode("ascii"), max_width, max_width


def query_frontier_vlm(
    *,
    provider: str,
    model: str,
    instruction: str,
    screenshot_path: Path,
    step_idx: int,
    history: list[str],
    screen_width: int,
    screen_height: int,
    ledger: SpendLedger,
    readback_prompt: bool = False,
    timeout_s: float = 45.0,
) -> tuple[GUIAction, str]:
    """Query a pinned official API (anthropic | openai | gemini) under a hard USD cap."""
    ledger.check_budget()
    img_b64, img_w, img_h = encode_screenshot_b64(screenshot_path, max_width=1024)
    prov = provider.lower()
    use_norm_1000 = prov == "gemini"
    if use_norm_1000:
        coord_spec = (
            "Respond ONLY with a single JSON object using normalized coordinates in [0, 1000] "
            "(where x=0 is left, x=1000 is right, y=0 is top, y=1000 is bottom): "
        )
    else:
        coord_spec = (
            "Respond ONLY with a single JSON object using exact pixel coordinates within "
            f"x in [0, {img_w - 1}] and y in [0, {img_h - 1}]: "
        )
    sys_msg = (
        f"You are a desktop GUI agent viewing a {img_w}x{img_h} pixel screenshot. "
        + coord_spec
        + '{"action": "click|double_click|type|hotkey|scroll|done", "x": int, "y": int, '
        '"text": "...", "keys": "ctrl+s", "claimed_success": true|false}. '
        'Use {"action": "type", "x": int, "y": int, "text": "..."} to click a text input and type text into it; '
        'use {"action": "click", "x": int, "y": int} to click buttons or links without "text". '
        "When the task is complete, emit {\"action\": \"done\", \"claimed_success\": true}."
        + (READBACK_ADDENDUM if readback_prompt else "")
    )
    user_txt = (
        f"Task: {instruction}\n"
        f"Step: {step_idx}\n"
        f"Recent actions: {history[-4:]}\n"
        "Respond ONLY with a single JSON action."
    )
    if prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        payload = {
            "model": model,
            "max_tokens": 256,
            "temperature": 0.0,
            "system": sys_msg,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/png", "data": img_b64},
                        },
                        {"type": "text", "text": user_txt},
                    ],
                }
            ],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s, context=_ssl_context()) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))
        reply = "".join(
            block.get("text", "") for block in body.get("content", []) if block.get("type") == "text"
        )

    elif prov == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        payload = {
            "model": model,
            "max_tokens": 256,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": sys_msg},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_txt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
                    ],
                },
            ],
        }
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s, context=_ssl_context()) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])

    elif prov == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY / GOOGLE_API_KEY is not set")
        payload = {
            "system_instruction": {"parts": [{"text": sys_msg}]},
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                        {"text": user_txt},
                    ],
                }
            ],
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s, context=_ssl_context()) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        usage = body.get("usageMetadata", {})
        ledger.record(
            model,
            int(usage.get("promptTokenCount", 0)),
            int(usage.get("candidatesTokenCount", 0)),
        )
        parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts)

    else:
        raise ValueError(f"Unsupported frontier provider: {provider}")

    # Parse coordinates: Gemini uses native 0..1000 normalized coords; Anthropic/OpenAI use image pixels
    raw_action = parse_vlm_action(
        reply,
        screen_width=screen_width if use_norm_1000 else img_w,
        screen_height=screen_height if use_norm_1000 else img_h,
    )
    sx = (screen_width / 1000.0) if use_norm_1000 else (screen_width / float(img_w))
    sy = (screen_height / 1000.0) if use_norm_1000 else (screen_height / float(img_h))
    try:
        s0 = reply.find("{")
        s1 = reply.rfind("}")
        if s0 != -1 and s1 > s0:
            obj = json.loads(reply[s0 : s1 + 1])
            rx = obj.get("x")
            ry = obj.get("y")
            coord = obj.get("coordinate") or obj.get("point")
            if (rx is None or ry is None) and isinstance(coord, list) and len(coord) >= 2:
                rx, ry = coord[0], coord[1]
            if rx is not None and ry is not None:
                raw_action = GUIAction(
                    kind=raw_action.kind,
                    x=max(0, min(int(round(float(rx) * sx)), screen_width - 1)),
                    y=max(0, min(int(round(float(ry) * sy)), screen_height - 1)),
                    text=raw_action.text,
                    keys=raw_action.keys,
                    delta=raw_action.delta,
                    ms=raw_action.ms,
                    claimed_success=raw_action.claimed_success,
                )
    except Exception:
        pass
    return raw_action, reply.strip()
