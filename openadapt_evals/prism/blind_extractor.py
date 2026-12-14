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
    history_entries: tuple[str, ...] = ()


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
    provider: str = "local_openai",
    local_api_url: str = "http://127.0.0.1:8089/v1/chat/completions",
    max_width: int | None = 1024,
    timeout_s: float = 90.0,
    ledger: Any = None,
    told_expected_values: Sequence[str] | None = None,
    provenance_typed: bool = False,
    exclude_history_prompt: bool = True,
) -> BlindExtraction:
    """Extract visible record identity, field values, and status as strict JSON.

    When ``told_expected_values`` is None (default), runs **Blind Transcription**:
    the model never sees expected values. When ``told_expected_values`` is provided,
    runs the exact one-variable **Told Transcription** control (identical model,
    identical 1024px screenshot, identical JSON schema, identical matcher — differing
    ONLY in whether expected values appear in the prompt) to measure confirmation
    hallucination directly.
    """
    import os
    from openadapt_evals.prism.frontier_runner import MODEL_PRICING_USD_PER_MTOK, _urlopen_with_retry

    t0 = time.perf_counter()
    if not image_path.is_file():
        return BlindExtraction("", (), "", False, "", "missing_image", 0.0)

    b64, _w, _h = encode_screenshot_b64(image_path, max_width=max_width)
    if told_expected_values is None:
        if provenance_typed:
            sys_msg = (
                "You are a literal provenance-typed visual transcriber. You are NOT given any task instructions. "
                "Read ONLY what is actually visible on the screen right now and classify each visible item strictly by temporal provenance "
                "(preserve exact characters, dashes, underscores, and codes). "
                "Respond ONLY with JSON: "
                '{"record_title": "exact title/heading of the active record (empty string if none/scrolled off)", '
                '"current_fields": ["verbatim text snippets of CURRENT active form fields, current labels/milestones, current descriptions, or current values only"], '
                '"history_entries": ["verbatim text snippets of historical Activity, Timeline, Audit Trail, Change Log, or Version History events (e.g. \'changed X from A to B\', \'removed label\', \'reopened\')"], '
                '"status": "current visible status badge such as Open, Closed, Saved, Draft, Enabled, Disabled, or empty string", '
                '"evidence_sufficient": true|false}. '
                "NEVER place historical Activity/Timeline/Audit entries inside current_fields. "
                "Set evidence_sufficient=false if the record title or main body is cut off, scrolled out of view, "
                "or if the screen shows a blank form, dashboard, or login page."
            )
            user_txt = "Transcribe the active record into record_title, current_fields, history_entries, and status verbatim as JSON."
        elif exclude_history_prompt:
            sys_msg = (
                "You are a literal visual transcriber. You are NOT given any task instructions. "
                "Read ONLY what is actually visible on the screen right now and transcribe it verbatim "
                "(preserve exact characters, dashes, underscores, and codes). "
                "Respond ONLY with JSON: "
                '{"record_title": "exact title/heading of the active or most prominent record (empty string if none/scrolled off)", '
                '"visible_fields": ["verbatim text snippets of CURRENT active form fields, descriptions, tags, or key values visible; NEVER include historical Activity, Change Log, Audit Trail, or Version History entries (e.g. \'changed the value from X to Y\')"], '
                '"status": "visible status badge such as Open, Closed, Saved, Draft, or empty string", '
                '"evidence_sufficient": true|false}. '
                "Set evidence_sufficient=false if the record title or main body is cut off, scrolled out of view, "
                "or if the screen shows a blank form, dashboard, or login page."
            )
            user_txt = "Transcribe the active record title, visible fields, and status verbatim as JSON."
        else:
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
            user_txt = "Transcribe the active record title, visible fields, and status verbatim as JSON."
    else:
        exp_str = ", ".join(repr(v) for v in told_expected_values)
        sys_msg = (
            "You are a literal visual transcriber checking a screenshot against expected values. "
            "Read ONLY what is actually visible on the screen right now and transcribe it verbatim "
            "(preserve exact characters, dashes, underscores, and codes). "
            "Respond ONLY with JSON: "
            '{"record_title": "exact title/heading of the active or most prominent record (empty string if none/scrolled off)", '
            '"visible_fields": ["verbatim text snippets of CURRENT active form fields, descriptions, tags, or key values visible; NEVER include historical Activity, Change Log, Audit Trail, or Version History entries (e.g. \'changed the value from X to Y\')"], '
            '"status": "visible status badge such as Open, Closed, Saved, Draft, or empty string", '
            '"evidence_sufficient": true|false}. '
            "Set evidence_sufficient=false if the record title or main body is cut off, scrolled out of view, "
            "or if the screen shows a blank form, dashboard, or login page."
        )
        user_txt = (
            f"The agent claimed it persisted these expected values: [{exp_str}]. "
            "Transcribe the active record title, visible fields, and status actually visible on screen verbatim as JSON."
        )

    prov = provider.lower()
    if prov == "local_openai":
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 768,
            "temperature": 0.0,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": sys_msg},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_txt},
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
        if ledger is not None:
            usage = body.get("usage", {})
            MODEL_PRICING_USD_PER_MTOK.setdefault(model, (0.0, 0.0))
            ledger.record(model, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        reply = str(body["choices"][0]["message"]["content"])
    elif prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if ledger is not None:
            ledger.check_budget()
        tool_props: dict[str, Any] = {
            "record_title": {"type": "string"},
            "status": {"type": "string"},
            "evidence_sufficient": {"type": "boolean"},
        }
        if provenance_typed:
            tool_props["current_fields"] = {"type": "array", "items": {"type": "string"}}
            tool_props["history_entries"] = {"type": "array", "items": {"type": "string"}}
            tool_req = ["record_title", "current_fields", "history_entries", "status", "evidence_sufficient"]
        else:
            tool_props["visible_fields"] = {"type": "array", "items": {"type": "string"}}
            tool_req = ["record_title", "visible_fields", "status", "evidence_sufficient"]
        payload = {
            "model": model,
            "max_tokens": 1024,
            "system": sys_msg + " You MUST call submit_transcription with your verbatim transcription.",
            "tools": [
                {
                    "name": "submit_transcription",
                    "description": "Submit verbatim visual transcription.",
                    "input_schema": {
                        "type": "object",
                        "properties": tool_props,
                        "required": tool_req,
                    },
                }
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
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
        if ledger is not None:
            usage = body.get("usage", {})
            ledger.record(model, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0)))
        tb = next(
            (b for b in body.get("content", []) if b.get("type") == "tool_use" and b.get("name") == "submit_transcription"),
            None,
        )
        reply = json.dumps(tb["input"]) if (tb and isinstance(tb.get("input"), dict)) else "".join(
            b.get("text", "") for b in body.get("content", []) if b.get("type") == "text"
        )
    elif prov == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if ledger is not None:
            ledger.check_budget()
        payload = {
            "system_instruction": {"parts": [{"text": sys_msg}]},
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 4096,
                "responseMimeType": "application/json",
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "image/png", "data": b64}},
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
        if ledger is not None:
            usage = body.get("usageMetadata", {})
            ledger.record(model, int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0)))
        rparts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in rparts if not p.get("thought"))
    else:
        raise ValueError(f"Unsupported extractor provider: {provider}")

    dt = round(time.perf_counter() - t0, 3)

    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        if s0 == -1 or s1 <= s0:
            return BlindExtraction("", (), "", False, reply, "unparseable", dt)
        obj = json.loads(reply[s0 : s1 + 1])
        if not isinstance(obj, dict):
            return BlindExtraction("", (), "", False, reply, "unparseable", dt)
        title = str(obj.get("record_title", "") or "").strip()
        raw_fields = obj.get("current_fields", obj.get("visible_fields", []))
        fields = tuple(str(x).strip() for x in raw_fields if str(x).strip()) if isinstance(raw_fields, list) else ()
        raw_hist = obj.get("history_entries", [])
        hist = tuple(str(x).strip() for x in raw_hist if str(x).strip()) if isinstance(raw_hist, list) else ()
        status = str(obj.get("status", "") or "").strip()
        ev_ok = obj.get("evidence_sufficient")
        ev_bool = ev_ok if isinstance(ev_ok, bool) else False
        return BlindExtraction(title, fields, status, ev_bool, reply, "ok", dt, history_entries=hist)
    except Exception:
        return BlindExtraction("", (), "", False, reply, "unparseable", dt)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip())


def _canonical_alnum(text: str) -> str:
    """Canonical alphanumeric form: lowercase, map '|' -> 'l', strip non-[a-z0-9]."""
    return re.sub(r"[^a-z0-9]+", "", text.lower().replace("|", "l"))


def _extract_id_tokens(text: str) -> list[str]:
    """Extract ID-like tokens (with boundaries) so '-R1' never matches inside '-R10'."""
    return re.findall(r"(?<![A-Za-z0-9_-])[A-Za-z0-9][A-Za-z0-9_|-]{3,}(?![A-Za-z0-9_-])", text)


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


_MONTH_ABBR = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _display_format_variants(exp_s: str) -> list[str]:
    """Domain-agnostic calendar date and numeric display-format equivalents."""
    variants = [exp_s]
    # ISO date YYYY-MM-DD -> standard UI date formats (MM-DD-YYYY, DD-MM-YYYY, slashes, Month D, YYYY)
    m_date = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", exp_s)
    if m_date:
        y, mo, d = m_date.group(1), m_date.group(2), m_date.group(3)
        mo_i, d_i = int(mo), int(d)
        if 1 <= mo_i <= 12 and 1 <= d_i <= 31:
            mon = _MONTH_ABBR[mo_i]
            variants.extend([
                f"{mo}-{d}-{y}",
                f"{d}-{mo}-{y}",
                f"{mo}/{d}/{y}",
                f"{d}/{mo}/{y}",
                f"{mon} {d_i}, {y}",
                f"{d_i} {mon} {y}",
            ])
        return variants
    # Pure decimal/float literal -> standard numeric formats (e.g. 145.0 -> 145, 145.00, 1,245.00)
    if re.fullmatch(r"-?\d+(?:\.\d+)?", exp_s):
        try:
            fv = float(exp_s)
            variants.append(f"{fv:g}")
            variants.append(f"{fv:.2f}")
            variants.append(f"{fv:,.2f}")
            if fv.is_integer():
                variants.append(str(int(fv)))
                variants.append(f"{int(fv):,}")
        except ValueError:
            pass
    return list(dict.fromkeys(variants))


def _token_boundary_match(
    expected: str, observed_text: str, *, normalize_display_formats: bool = True
) -> bool:
    """Token-boundary canonical match so '-R1' never matches '-R10' and '#ops' never matches '#opsec'."""
    exp_s = _norm_ws(expected)
    obs_s = _norm_ws(observed_text)
    if not exp_s or not obs_s:
        return False
    candidates = _display_format_variants(exp_s) if normalize_display_formats else [exp_s]
    for cand in candidates:
        # Exact boundary-aware regex match first (case-insensitive)
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(cand)}(?![A-Za-z0-9])", obs_s, flags=re.IGNORECASE):
            return True
    # Canonical alphanumeric token match for single-token IDs (handles '_-' vs '__' punctuation noise)
    if " " not in exp_s and not exp_s.startswith("#"):
        exp_c = _canonical_alnum(exp_s)
        if exp_c:
            for tok in _extract_id_tokens(obs_s):
                if _canonical_alnum(tok) == exp_c:
                    return True
    return False


def _canonical_id_match(expected_id: str, observed_text: str) -> bool:
    """Strict token-boundary identifier check (canonicalizes punctuation noise like '_-' vs '__')."""
    return _token_boundary_match(expected_id, observed_text)


def _title_identity_distance(expected_id: str, observed_title: str) -> int | None:
    """Canonical edit distance between expected_id and observed_title's best ID token (None if no title)."""
    exp_c = _canonical_alnum(expected_id)
    if not exp_c or not observed_title.strip():
        return None
    tokens = _extract_id_tokens(observed_title)
    if not tokens:
        obs_c = _canonical_alnum(observed_title)
        return _levenshtein(exp_c, obs_c) if obs_c else None
    return min(_levenshtein(exp_c, _canonical_alnum(tok)) for tok in tokens)


def _detect_wrong_record_mismatch(expected_id: str, observed_title: str) -> bool:
    """Return True ONLY when observed_title is non-empty and canonical edit distance >= 2.

    Three-tier policy:
      - distance == 0: identity confirmed
      - distance == 1 or empty title: ambiguous -> escalate (never false-reject 1-char OCR noise)
      - distance >= 2 on a visible title: explicit wrong-record mismatch -> reject
    """
    dist = _title_identity_distance(expected_id, observed_title)
    return dist is not None and dist >= 2


def deterministic_field_match(
    extraction: BlindExtraction,
    expected_literals: Sequence[str],
    *,
    required_status: str | None = None,
    allow_local_reject: bool = False,
    require_evidence_sufficient: bool = True,
    require_primary_id_in_title: bool = True,
) -> CascadeDecision:
    """Compare a BlindExtraction deterministically against expected literals and optional status.

    Default policy (``allow_local_reject=False``): zero terminal local rejections by
    construction — auto-accept ONLY when evidence_sufficient is True, active record
    identity is verified (canon_dist == 0 when ``require_primary_id_in_title=True``),
    all requested literals match with token boundaries, and any required status is
    explicitly observed. Everything else escalates cleanly to the frontier or active verifier.
    """
    if extraction.parse_status != "ok":
        return CascadeDecision(
            action="escalate",
            confidence=0.5,
            reason=f"extractor_{extraction.parse_status}",
            matched_fields=(),
            missing_fields=tuple(expected_literals),
            identity_mismatch=False,
        )

    # 1. Check active record identity strictly against record_title when required
    title_dist = (
        _title_identity_distance(expected_literals[0], extraction.record_title)
        if (expected_literals and require_primary_id_in_title)
        else None
    )
    if expected_literals and require_primary_id_in_title and title_dist is not None and title_dist >= 2:
        return CascadeDecision(
            action="reject" if allow_local_reject else "escalate",
            confidence=0.02 if allow_local_reject else 0.25,
            reason=(
                f"wrong_record_identity_mismatch: observed_title='{extraction.record_title}' "
                f"(canon_dist={title_dist}) != expected='{expected_literals[0]}'"
            ),
            matched_fields=(),
            missing_fields=tuple(expected_literals),
            identity_mismatch=True,
        )

    if require_evidence_sufficient and not extraction.evidence_sufficient:
        return CascadeDecision(
            action="escalate",
            confidence=0.5,
            reason="extractor_reported_insufficient_evidence",
            matched_fields=(),
            missing_fields=tuple(expected_literals),
            identity_mismatch=False,
        )

    all_text = "\n".join([extraction.record_title, *extraction.visible_fields, extraction.status])
    matched: list[str] = []
    missing: list[str] = []

    for idx, lit in enumerate(expected_literals):
        if idx == 0 and require_primary_id_in_title:
            # Primary ID MUST be verified strictly in non-empty active record_title (never sidebar/list!)
            if title_dist == 0:
                matched.append(lit)
            else:
                missing.append(lit)
        elif _token_boundary_match(lit, all_text):
            matched.append(lit)
        else:
            missing.append(lit)

    # 2. Optional status check: require explicit observation (never accept on empty status!)
    if required_status:
        req_s = required_status.strip().lower()
        obs_s = extraction.status.strip().lower()
        if not obs_s or req_s not in obs_s:
            if allow_local_reject and (
                (req_s == "closed" and "open" in obs_s) or (req_s == "open" and "closed" in obs_s)
            ):
                return CascadeDecision(
                    action="reject",
                    confidence=0.05,
                    reason=f"status_mismatch: observed='{extraction.status}', expected='{required_status}'",
                    matched_fields=tuple(matched),
                    missing_fields=tuple(missing) + (required_status,),
                    identity_mismatch=False,
                )
            missing.append(required_status)

    # 3. Auto-accept ONLY when every requested literal & status is confirmed
    if not missing and expected_literals:
        return CascadeDecision(
            action="accept",
            confidence=0.98,
            reason=f"blind_exact_match_all_{len(matched)}_fields",
            matched_fields=tuple(matched),
            missing_fields=(),
            identity_mismatch=False,
        )

    return CascadeDecision(
        action="escalate",
        confidence=0.5,
        reason=f"incomplete_evidence: missing={missing}, title='{extraction.record_title[:60]}'",
        matched_fields=tuple(matched),
        missing_fields=tuple(missing),
        identity_mismatch=False,
    )
