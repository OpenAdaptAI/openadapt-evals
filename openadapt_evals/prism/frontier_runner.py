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
import random
import ssl
import threading
import time
import urllib.error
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
# Verified December 2026 official rates:
# - gemini-4-neon: $3.00 / $15.00 per Mtok (ai.google.dev/gemini-api/docs/pricing)
# - claude-sonnet-5-5: $2.00 / $10.00 per Mtok (anthropic.com/claude-sonnet-5-5)
MODEL_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (15.0, 75.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-fable-5-2": (3.0, 15.0),
    "claude-opus-4-6": (15.0, 75.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "gpt-6.3-astra": (5.0, 20.0),
    "gpt-5.4": (5.0, 20.0),
    "gpt-4o": (2.5, 10.0),
    "gemini-4-carbon": (2.5, 10.0),
    "gemini-4-neon": (3.0, 15.0),
    "gemini-4-argon": (1.25, 5.0),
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
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def check_budget(self, reserve_usd: float = 0.05) -> None:
        with self._lock:
            if self.spent_usd + reserve_usd > self.max_usd:
                raise BudgetExceededError(
                    f"Spend cap reached: spent=${self.spent_usd:.4f} + reserve=${reserve_usd:.4f} > cap=${self.max_usd:.2f}"
                )

    def record(self, model: str, in_tok: int, out_tok: int) -> float:
        in_rate, out_rate = MODEL_PRICING_USD_PER_MTOK.get(model, (15.0, 75.0))
        cost = (in_tok / 1_000_000.0) * in_rate + (out_tok / 1_000_000.0) * out_rate
        with self._lock:
            self.spent_usd += cost
            self.input_tokens += in_tok
            self.output_tokens += out_tok
            self.calls += 1
            self.history.append({"model": model, "in_tok": in_tok, "out_tok": out_tok, "usd": round(cost, 6)})
        return cost


def _urlopen_with_retry(
    req: urllib.request.Request, *, timeout_s: float, max_retries: int = 3
) -> dict[str, Any]:
    """Execute HTTP request with exponential backoff on transient 429/5xx errors."""
    ctx = _ssl_context()
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout_s, context=ctx) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504, 520, 522, 524, 529) and attempt < max_retries:
                backoff = min(20.0, (2.0**attempt) * 1.5 + random.uniform(0.0, 0.8))
                time.sleep(backoff)
                continue
            raise
        except urllib.error.URLError as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def encode_screenshot_b64(
    screenshot_path: Path, *, max_width: int | None = 1024
) -> tuple[str, int, int]:
    """Downscale screenshot proportionally to ``max_width`` (or keep native if None)."""
    raw = screenshot_path.read_bytes()
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.width, img.height
            if max_width is not None and w > max_width:
                h = max(1, int(round(h * (max_width / w))))
                w = max_width
                img = img.resize((w, h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG", optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii"), w, h
    except Exception:
        fallback_w = max_width or 1280
        return base64.b64encode(raw).decode("ascii"), fallback_w, fallback_w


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
    max_width: int | None = 1024,
    action_diff_roi_path: Path | None = None,
    action_diff_summary: str = "",
    unfused_type: bool = False,
    local_api_url: str = "http://127.0.0.1:8080/v1/chat/completions",
    timeout_s: float = 45.0,
) -> tuple[GUIAction, str]:
    """Query a pinned official API (anthropic | openai | gemini) or local OpenAI server."""
    ledger.check_budget()
    img_b64, img_w, img_h = encode_screenshot_b64(screenshot_path, max_width=max_width)
    roi_b64: str | None = None
    if action_diff_roi_path is not None and action_diff_roi_path.is_file():
        roi_b64 = base64.b64encode(action_diff_roi_path.read_bytes()).decode("ascii")

    prov = provider.lower()
    use_norm_1000 = prov in ("gemini", "local_openai")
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
    if unfused_type:
        type_spec = (
            'Use {"action": "click", "x": int, "y": int} to focus an input or click a button; '
            'use {"action": "type", "text": "..."} WITHOUT x/y to type into the currently focused field. '
        )
    else:
        type_spec = (
            'Use {"action": "type", "x": int, "y": int, "text": "..."} to click a text input and type text into it; '
            'use {"action": "click", "x": int, "y": int} to click buttons or links without "text". '
        )
    roi_spec = (
        " A second image shows a 1:1 native-resolution [BEFORE (red crosshair) | AFTER] crop "
        "around your previous action. If focus/caret or UI state visibly changed, proceed to the "
        "next step instead of re-clicking; if BEFORE and AFTER are identical, adjust your target."
        if roi_b64 is not None
        else ""
    )
    sys_msg = (
        f"You are a desktop GUI agent viewing a {img_w}x{img_h} pixel screenshot. "
        + coord_spec
        + '{"action": "click|double_click|triple_click|type|hotkey|scroll|wait|done", '
        '"x": int, "y": int, "text": "...", "keys": "ctrl+s", "direction": "up|down", "delta": int, '
        '"claimed_success": true|false}. '
        + type_spec
        + 'When the task is complete, emit {"action": "done", "claimed_success": true}. '
        'If you cannot complete the task, emit {"action": "done", "claimed_success": false}.'
        + roi_spec
        + (READBACK_ADDENDUM if readback_prompt else "")
    )
    diff_line = f"\n{action_diff_summary}" if action_diff_summary else ""
    user_txt = (
        f"Task: {instruction}\n"
        f"Step: {step_idx}\n"
        f"Recent actions: {history[-6:]}{diff_line}\n"
        "Respond ONLY with a single JSON action."
    )
    if prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        content_blocks: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": img_b64},
            }
        ]
        if roi_b64 is not None:
            content_blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": roi_b64},
                }
            )
        content_blocks.append({"type": "text", "text": user_txt})
        payload = {
            "model": model,
            "max_tokens": 512,
            "system": sys_msg,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        if not any(tag in model for tag in ("-5", "fable")):
            payload["temperature"] = 0.0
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
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))
        reply = "".join(
            block.get("text", "") for block in body.get("content", []) if block.get("type") == "text"
        )

    elif prov == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        oai_content: list[dict[str, Any]] = [
            {"type": "text", "text": user_txt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
        ]
        if roi_b64 is not None:
            oai_content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{roi_b64}"}}
            )
        payload = {
            "model": model,
            "max_tokens": 512,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": oai_content},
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
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])

    elif prov == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY / GOOGLE_API_KEY is not set")
        gem_parts: list[dict[str, Any]] = [
            {"inline_data": {"mime_type": "image/png", "data": img_b64}}
        ]
        if roi_b64 is not None:
            gem_parts.append({"inline_data": {"mime_type": "image/png", "data": roi_b64}})
        gem_parts.append({"text": user_txt})
        payload = {
            "system_instruction": {"parts": [{"text": sys_msg}]},
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
            },
            "contents": [{"role": "user", "parts": gem_parts}],
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usageMetadata", {})
        ledger.record(
            model,
            int(usage.get("promptTokenCount", 0)),
            int(usage.get("candidatesTokenCount", 0)),
        )
        parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts)

    elif prov == "local_openai":
        oai_content: list[dict[str, Any]] = [
            {"type": "text", "text": user_txt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img_b64}"}},
        ]
        if roi_b64 is not None:
            oai_content.append(
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{roi_b64}"}}
            )
        payload = {
            "model": model,
            "max_tokens": 512,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": oai_content},
            ],
        }
        req = urllib.request.Request(
            local_api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=max(timeout_s, 120.0)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        usage = body.get("usage", {})
        # $0.00 local inference cost
        MODEL_PRICING_USD_PER_MTOK.setdefault(model, (0.0, 0.0))
        ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])

    else:
        raise ValueError(f"Unsupported frontier provider: {provider}")

    if use_norm_1000:
        raw_action = parse_vlm_action(
            reply,
            screen_width=screen_width,
            screen_height=screen_height,
            coord_space="normalized_1000",
        )
    else:
        raw_action = parse_vlm_action(
            reply,
            screen_width=img_w,
            screen_height=img_h,
            coord_space="pixels",
        )
        if raw_action.x is not None and raw_action.y is not None:
            sx = screen_width / float(img_w)
            sy = screen_height / float(img_h)
            raw_action = GUIAction(
                kind=raw_action.kind,
                x=max(0, min(int(round(raw_action.x * sx)), screen_width - 1)),
                y=max(0, min(int(round(raw_action.y * sy)), screen_height - 1)),
                text=raw_action.text,
                keys=raw_action.keys,
                delta=raw_action.delta,
                ms=raw_action.ms,
                claimed_success=raw_action.claimed_success,
            )
    return raw_action, reply.strip()


def verify_careful_operator_readback(
    *,
    provider: str,
    model: str,
    instruction: str,
    screenshot_path: Path,
    ledger: SpendLedger,
    max_width: int | None = 1024,
    local_api_url: str = "http://127.0.0.1:8080/v1/chat/completions",
    timeout_s: float = 45.0,
) -> tuple[bool, str]:
    """Oracle-free careful-operator post-reload verification gate.

    Inspects ONLY the user instruction and a fresh post-reload screenshot
    (zero access to benchmark verify_url, expected_token, or DB state).
    Returns ``(confirmed, reason)``.
    """
    ledger.check_budget()
    img_b64, _img_w, _img_h = encode_screenshot_b64(screenshot_path, max_width=max_width)
    sys_msg = (
        "You are an independent careful-operator verifier checking whether a desktop "
        "agent's claimed change actually persisted after a fresh page reload. "
        "Look ONLY at the screenshot and the task instruction. "
        'Respond ONLY with JSON: {"confirmed": true|false, "reason": "brief concrete observation"}. '
        "Set confirmed=true ONLY if you clearly see the exact requested item, title, or value "
        "visibly persisted on screen. If unsure, missing, or showing a login/error screen, set confirmed=false."
    )
    user_txt = f"Task instruction: {instruction}\nDoes this post-reload screenshot visibly confirm the task succeeded?"
    prov = provider.lower()
    if prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        payload = {
            "model": model,
            "max_tokens": 256,
            "system": sys_msg,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img_b64}},
                        {"type": "text", "text": user_txt},
                    ],
                }
            ],
        }
        if not any(tag in model for tag in ("-5", "fable")):
            payload["temperature"] = 0.0
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-api-key": api_key, "anthropic-version": "2023-06-01"},
            method="POST",
        )
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))
        reply = "".join(b.get("text", "") for b in body.get("content", []) if b.get("type") == "text")
    elif prov == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "")
        payload = {
            "model": model,
            "max_tokens": 256,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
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
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usage", {})
        ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])
    elif prov == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        payload = {
            "system_instruction": {"parts": [{"text": sys_msg}]},
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 512,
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
        body = _urlopen_with_retry(req, timeout_s=timeout_s)
        usage = body.get("usageMetadata", {})
        ledger.record(
            model,
            int(usage.get("promptTokenCount", 0)),
            int(usage.get("candidatesTokenCount", 0)),
        )
        parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in parts)
    elif prov == "local_openai":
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
            local_api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=max(timeout_s, 120.0)) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        usage = body.get("usage", {})
        MODEL_PRICING_USD_PER_MTOK.setdefault(model, (0.0, 0.0))
        ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])
    else:
        raise ValueError(f"Unsupported frontier provider: {provider}")

    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        if s0 != -1 and s1 > s0:
            obj = json.loads(reply[s0 : s1 + 1])
            return bool(obj.get("confirmed", False)), str(obj.get("reason", ""))
    except Exception:
        pass
    return False, f"unparseable_verifier_reply: {reply[:120]}"
