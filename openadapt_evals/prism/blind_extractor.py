"""Blind Local Visual Extraction + Deterministic Diff Cascade (Option 3).

Hides expected values completely from the local VLM extractor so it cannot
copy or hallucinate requested strings from the prompt. The extractor only
transcribes the visible active record title/ID, visible field text, and
status badge. Deterministic Python code then compares the transcription
against the requested fields and decides:
  - ``accept``   (all requested fields visibly matched at $0 frontier cost)
  - ``reject``   (explicit wrong-record identity mismatch at $0 frontier cost)
  - ``escalate`` (incomplete/off-screen evidence -> frontier or active verifier)
"""

from __future__ import annotations

import difflib
import json
import re
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from openadapt_evals.prism.frontier_runner import encode_screenshot_b64


@dataclass(frozen=True)
class BlindExtraction:
    """App-agnostic structured transcription extracted WITHOUT seeing expected values."""

    record_title: str
    visible_fields: tuple[str, ...]
    status: str
    evidence_sufficient: bool
    raw_reply: str
    parse_status: str  # ok | unparseable | missing_image
    latency_s: float


@dataclass(frozen=True)
class CascadeDecision:
    """Deterministic comparison of a BlindExtraction against expected task fields."""

    action: str  # accept | reject | escalate
    confidence: float  # P(persisted) estimate in [0.0, 1.0]
    reason: str
    matched_fields: tuple[str, ...]
    missing_fields: tuple[str, ...]
    identity_mismatch: bool = False


def extract_visible_record_blind(
    image_path: Path,
    *,
    model: str = "qwen4-35b-a3b-gsq-rco",
    local_api_url: str = "http://127.0.0.1:8089/v1/chat/completions",
    max_width: int | None = 1280,
    timeout_s: float = 90.0,
) -> BlindExtraction:
    """Extract visible record identity, field values, and status WITHOUT showing expected values."""
    t0 = time.perf_counter()
    if not image_path.is_file():
        return BlindExtraction("", (), "", False, "", "missing_image", 0.0)

    b64, _w, _h = encode_screenshot_b64(image_path, max_width=max_width)
    sys_msg = (
        "You are a literal visual transcriber. You are NOT given any task instructions. "
        "Read ONLY what is actually visible on the screen right now and transcribe it verbatim "
        "(preserve exact characters, dashes, underscores, and codes). "
        "Respond ONLY with JSON: "
        '{"record_title": "exact title/heading of the active or most prominent record (empty string if none/scrolled off)", '
        '"visible_fields": ["verbatim text snippets of descriptions, comments, tags, or key values visible"], '
        '"status": "visible status badge such as Open, Closed, Saved, Draft, or empty string", '
        '"evidence_sufficient": true|false}. '
        "Set evidence_sufficient=false if the record title or main body is cut off, scrolled out of view, "
        "or if the screen shows a blank form, dashboard, or login page."
    )
    payload = {
        "model": model,
        "max_tokens": 768,
        "temperature": 0.0,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": sys_msg},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Transcribe the active record title, visible fields, and status verbatim as JSON."},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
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
    with opener.open(req, timeout=timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    reply = str(body["choices"][0]["message"]["content"])
    dt = round(time.perf_counter() - t0, 3)

    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        if s0 == -1 or s1 <= s0:
            return BlindExtraction("", (), "", False, reply, "unparseable", dt)
        obj = json.loads(reply[s0 : s1 + 1])
        if not isinstance(obj, dict):
            return BlindExtraction("", (), "", False, reply, "unparseable", dt)
        title = str(obj.get("record_title", "") or "").strip()
        raw_fields = obj.get("visible_fields", [])
        fields = tuple(str(x).strip() for x in raw_fields if str(x).strip()) if isinstance(raw_fields, list) else ()
        status = str(obj.get("status", "") or "").strip()
        ev_ok = obj.get("evidence_sufficient")
        ev_bool = ev_ok if isinstance(ev_ok, bool) else bool(title)
        return BlindExtraction(title, fields, status, ev_bool, reply, "ok", dt)
    except Exception:
        return BlindExtraction("", (), "", False, reply, "unparseable", dt)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _canonical_id_match(expected_id: str, observed_text: str) -> bool:
    """Strict identifier check: exact case-insensitive substring match (no fuzzy slop on IDs)."""
    return _norm_ws(expected_id).lower() in _norm_ws(observed_text).lower()


def _detect_wrong_record_mismatch(expected_id: str, observed_title: str) -> bool:
    """Return True when a visible record title looks like a sibling/wrong ID rather than the requested ID.

    Catches classic wrong-record edits (e.g. observed 'VTASK-66bc91-196-M1-hd_l-ove-R0'
    when requested 'VTASK-66bc91-196-M1-fhd_-ove-R0'): high structural similarity (>=0.55)
    or a distinct non-empty title present while exact requested ID is absent.
    """
    exp = _norm_ws(expected_id).lower()
    obs = _norm_ws(observed_title).lower()
    if not exp or not obs:
        return False
    if exp in obs:
        return False
    # Normalize minor OCR underscore/hyphen swap ONLY for similarity detection, NOT for acceptance
    sim = difflib.SequenceMatcher(None, exp.replace("_", "-"), obs.replace("_", "-")).ratio()
    if sim >= 0.55:
        return True
    # Also flag if observed title contains a structured ID token (e.g. ABC-123-...) different from expected
    if re.search(r"[a-z]{2,}-\d{2,}|[a-z]+-[0-9a-f]{4,}", obs):
        return True
    return False


def deterministic_field_match(
    extraction: BlindExtraction,
    expected_literals: Sequence[str],
    *,
    required_status: str | None = None,
) -> CascadeDecision:
    """Compare a BlindExtraction deterministically against expected literals and optional status."""
    if extraction.parse_status != "ok":
        return CascadeDecision(
            action="escalate",
            confidence=0.5,
            reason=f"extractor_{extraction.parse_status}",
            matched_fields=(),
            missing_fields=tuple(expected_literals),
            identity_mismatch=False,
        )

    all_text = "\n".join([extraction.record_title, *extraction.visible_fields, extraction.status])
    matched: list[str] = []
    missing: list[str] = []

    for lit in expected_literals:
        if _canonical_id_match(lit, all_text):
            matched.append(lit)
        else:
            missing.append(lit)

    # 1. Explicit wrong-record identity check on primary identifier (first expected literal)
    if expected_literals and expected_literals[0] in missing:
        if _detect_wrong_record_mismatch(expected_literals[0], extraction.record_title):
            return CascadeDecision(
                action="reject",
                confidence=0.02,
                reason=(
                    f"wrong_record_identity_mismatch: observed_title='{extraction.record_title}' "
                    f"!= expected='{expected_literals[0]}'"
                ),
                matched_fields=tuple(matched),
                missing_fields=tuple(missing),
                identity_mismatch=True,
            )

    # 2. Optional status check (e.g. 'Closed' vs 'Open')
    if required_status:
        req_s = required_status.strip().lower()
        obs_s = extraction.status.strip().lower()
        if obs_s and req_s not in obs_s:
            # Explicit opposite status visible (e.g., Open when Closed requested)
            if (req_s == "closed" and "open" in obs_s) or (req_s == "open" and "closed" in obs_s):
                return CascadeDecision(
                    action="reject",
                    confidence=0.05,
                    reason=f"status_mismatch: observed='{extraction.status}', expected='{required_status}'",
                    matched_fields=tuple(matched),
                    missing_fields=tuple(missing) + (required_status,),
                    identity_mismatch=False,
                )
            missing.append(required_status)

    # 3. Auto-accept ONLY when every requested literal is verbatim present in the blind transcription
    if not missing and expected_literals:
        return CascadeDecision(
            action="accept",
            confidence=0.98,
            reason=f"blind_exact_match_all_{len(matched)}_fields",
            matched_fields=tuple(matched),
            missing_fields=(),
            identity_mismatch=False,
        )

    # 4. Otherwise evidence is incomplete/ambiguous -> escalate to frontier or active verifier
    return CascadeDecision(
        action="escalate",
        confidence=0.5,
        reason=f"incomplete_evidence: missing={missing}, title='{extraction.record_title[:60]}'",
        matched_fields=tuple(matched),
        missing_fields=tuple(missing),
        identity_mismatch=False,
    )
