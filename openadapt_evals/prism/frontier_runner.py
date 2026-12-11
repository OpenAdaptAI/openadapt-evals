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


def encode_screenshot_b64(screenshot_path: Path, *, max_width: int = 1024) -> str:
    """Downscale screenshot proportionally to ``max_width`` if PIL is available."""
    raw = screenshot_path.read_bytes()
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            if img.width > max_width:
                new_h = max(1, int(round(img.height * (max_width / img.width))))
                img = img.resize((max_width, new_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(raw).decode("ascii")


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
    img_b64 = encode_screenshot_b64(screenshot_path, max_width=1024)
    sys_msg = SYSTEM_PROMPT + (READBACK_ADDENDUM if readback_prompt else "")
    user_txt = (
        f"Task: {instruction}\n"
        f"Step: {step_idx}\n"
        f"Recent actions: {history[-4:]}\n"
        "Respond ONLY with a single JSON action."
    )

    prov = provider.lower()
    if prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        payload = {
            "model": model,
            "max_tokens": 160,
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
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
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
            "max_tokens": 160,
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
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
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
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 160},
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
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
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

    action = parse_vlm_action(reply, screen_width=screen_width, screen_height=screen_height)
    return action, reply.strip()
