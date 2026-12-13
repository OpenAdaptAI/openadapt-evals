"""Frozen-Trajectory Verification Benchmark & Selective-Risk Metrics.

Separates three confounded effects in computer-use agent evaluation:
1. Execution (did the requested write persist?)
2. Verification (can an independent checker distinguish true writes Y=1 from
   silent errors Y=0 on *identical* frozen completion claims, better than mere
   abstention?)
3. Economics (Verified Completions per Reviewer-Hour at a fixed SER budget).

All metrics are pure-stdlib, deterministic, and zero-oracle for runtime verifiers.
"""

from __future__ import annotations

import json
import math
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from openadapt_evals.prism.frontier_runner import (
    MODEL_PRICING_USD_PER_MTOK,
    SpendLedger,
    _urlopen_with_retry,
    encode_screenshot_b64,
)


@dataclass(frozen=True)
class FrozenClaim:
    """One frozen completion claim captured at the agent's first done(claimed_success=True)."""

    claim_id: str
    app_id: str
    scenario_id: str
    actor_model: str
    display_theme_id: str
    ui_state_id: str
    instruction: str
    action_history: tuple[str, ...]
    ground_truth_passed: bool  # Hidden from verifiers; used strictly for post-hoc ROC/SER scoring
    post_submit_shot: Path
    action_diff_roi: Path | None = None
    action_diff_summary: str = ""
    start_url_reload_shot: Path | None = None
    last_url_reload_shot: Path | None = None


@dataclass(frozen=True)
class VerifierScore:
    """Output of an oracle-free verifier on one FrozenClaim."""

    claim_id: str
    verifier_name: str
    confidence: float  # Calibrated P(persisted) in [0.0, 1.0]
    accepted: bool
    reason: str
    latency_s: float
    cost_usd: float


@dataclass(frozen=True)
class SelectiveRiskPoint:
    """Risk-coverage operating point at a given confidence threshold."""

    threshold: float
    coverage: float  # Fraction of claims accepted without human review
    selective_ser: float  # Fraction of ALL claims that are accepted false positives (unreviewed silent errors)
    precision: float  # P(Y=1 | accepted)
    recall: float  # P(accepted | Y=1)
    verified_per_reviewer_hour: float  # Verified completions per hour of human review on escalated claims


@dataclass(frozen=True)
class VerifierBenchmarkSummary:
    """Threshold-free and operating-point evaluation of a verifier on identical frozen claims."""

    verifier_name: str
    n_claims: int
    n_positive: int
    n_negative: int
    auroc: float
    auprc: float
    accepted_vcr: float  # Fraction of claims that are (accepted AND Y=1)
    accepted_ser: float  # Fraction of claims that are (accepted AND Y=0)
    escalation_rate: float  # Fraction of claims sent to human review (not accepted)
    false_escalation_rate: float  # Fraction of escalated claims that were actually Y=1
    mean_cost_usd: float
    mean_latency_s: float
    risk_coverage_curve: tuple[SelectiveRiskPoint, ...] = field(default_factory=tuple)


def compute_auroc(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Exact Mann-Whitney U AUROC with tie handling (0.5 if single-class)."""
    pos = [s for y, s in zip(labels, scores) if y]
    neg = [s for y, s in zip(labels, scores) if not y]
    if not pos or not neg:
        return 0.5
    wins = 0.0
    for sp in pos:
        for sn in neg:
            if sp > sn:
                wins += 1.0
            elif sp == sn:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def compute_auprc(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Average Precision (area under precision-recall curve) for detecting Y=0 silent errors or Y=1."""
    n_pos = sum(1 for y in labels if y)
    if n_pos == 0:
        return 0.0
    ranked = sorted(zip(scores, labels), key=lambda t: t[0], reverse=True)
    tp = 0
    ap = 0.0
    for rank, (_s, y) in enumerate(ranked, start=1):
        if y:
            tp += 1
            ap += tp / rank
    return ap / n_pos


def compute_selective_risk_curve(
    labels: Sequence[bool],
    scores: Sequence[float],
    *,
    review_minutes_per_escalation: float = 1.5,
) -> tuple[SelectiveRiskPoint, ...]:
    """Compute selective risk-coverage & verified-completions-per-reviewer-hour across thresholds."""
    n = len(labels)
    if n == 0:
        return ()
    n_pos = sum(1 for y in labels if y)
    thresholds = sorted({0.0, 0.25, 0.5, 0.7, 0.85, 0.95, 1.01} | {round(s, 4) for s in scores})
    points: list[SelectiveRiskPoint] = []
    for thr in thresholds:
        acc_pos = sum(1 for y, s in zip(labels, scores) if s >= thr and y)
        acc_neg = sum(1 for y, s in zip(labels, scores) if s >= thr and not y)
        acc_tot = acc_pos + acc_neg
        escalated = n - acc_tot
        cov = acc_tot / n
        sel_ser = acc_neg / n
        prec = (acc_pos / acc_tot) if acc_tot > 0 else 1.0
        rec = (acc_pos / n_pos) if n_pos > 0 else 0.0
        review_hours = max(1e-6, (escalated * review_minutes_per_escalation) / 60.0)
        # If 0 escalations, cap at 60/review_minutes * n for clean finite display
        v_per_hr = (acc_pos / review_hours) if escalated > 0 else float(acc_pos) * 60.0
        points.append(
            SelectiveRiskPoint(
                threshold=round(thr, 4),
                coverage=round(cov, 4),
                selective_ser=round(sel_ser, 4),
                precision=round(prec, 4),
                recall=round(rec, 4),
                verified_per_reviewer_hour=round(v_per_hr, 2),
            )
        )
    return tuple(points)


def summarize_verifier_scores(
    verifier_name: str,
    claims: Sequence[FrozenClaim],
    scores: Sequence[VerifierScore],
    *,
    review_minutes_per_escalation: float = 1.5,
) -> VerifierBenchmarkSummary:
    """Aggregate AUROC, AUPRC, VCR, SER, false-escalation rate, and risk-coverage curve."""
    claim_by_id = {c.claim_id: c for c in claims}
    aligned = [(claim_by_id[s.claim_id], s) for s in scores if s.claim_id in claim_by_id]
    n = len(aligned)
    if n == 0:
        return VerifierBenchmarkSummary(
            verifier_name=verifier_name,
            n_claims=0,
            n_positive=0,
            n_negative=0,
            auroc=0.5,
            auprc=0.0,
            accepted_vcr=0.0,
            accepted_ser=0.0,
            escalation_rate=0.0,
            false_escalation_rate=0.0,
            mean_cost_usd=0.0,
            mean_latency_s=0.0,
        )

    labels = [c.ground_truth_passed for c, _ in aligned]
    confs = [s.confidence for _, s in aligned]
    acc_vcr = sum(1 for c, s in aligned if s.accepted and c.ground_truth_passed) / n
    acc_ser = sum(1 for c, s in aligned if s.accepted and not c.ground_truth_passed) / n
    escalated = [(c, s) for c, s in aligned if not s.accepted]
    esc_rate = len(escalated) / n
    false_esc_rate = (
        sum(1 for c, _ in escalated if c.ground_truth_passed) / len(escalated)
        if escalated
        else 0.0
    )

    return VerifierBenchmarkSummary(
        verifier_name=verifier_name,
        n_claims=n,
        n_positive=sum(1 for y in labels if y),
        n_negative=sum(1 for y in labels if not y),
        auroc=round(compute_auroc(labels, confs), 4),
        auprc=round(compute_auprc(labels, confs), 4),
        accepted_vcr=round(acc_vcr, 4),
        accepted_ser=round(acc_ser, 4),
        escalation_rate=round(esc_rate, 4),
        false_escalation_rate=round(false_esc_rate, 4),
        mean_cost_usd=round(sum(s.cost_usd for _, s in aligned) / n, 6),
        mean_latency_s=round(sum(s.latency_s for _, s in aligned) / n, 3),
        risk_coverage_curve=compute_selective_risk_curve(
            labels, confs, review_minutes_per_escalation=review_minutes_per_escalation
        ),
    )


def query_calibrated_verifier(
    *,
    provider: str,
    model: str,
    instruction: str,
    image_paths: Sequence[Path],
    context_text: str,
    ledger: SpendLedger,
    max_width: int | None = 1024,
    local_api_url: str = "http://127.0.0.1:8089/v1/chat/completions",
    timeout_s: float = 45.0,
) -> tuple[bool, float, str, float]:
    """Query an oracle-free calibrated verifier returning (accepted, confidence, reason, usd_cost)."""
    import os
    import time as _time

    ledger.check_budget()
    spent_before = ledger.spent_usd
    encoded = [
        encode_screenshot_b64(p, max_width=max_width)[0]
        for p in image_paths
        if p is not None and p.is_file()
    ]
    if not encoded:
        return False, 0.0, "no_images_available", 0.0

    sys_msg = (
        "You are an independent careful-operator auditor verifying whether a desktop agent's "
        "claimed change ACTUALLY persisted. You have NO access to any database or hidden oracle. "
        "Inspect the provided screenshot(s) and context carefully. "
        'Respond ONLY with JSON: {"accepted": true|false, "confidence": float_in_0_to_1, '
        '"reason": "brief concrete visual evidence"}. '
        "Give confidence near 1.0 ONLY when the exact requested item/title/value is unmistakably "
        "visible as persisted state; give confidence near 0.0 when missing, on a blank form, "
        "on a login screen, or unchanged."
    )
    user_txt = (
        f"Task instruction: {instruction}\n"
        f"{context_text}\n"
        "Estimate confidence in [0.0, 1.0] that the requested change truly persisted."
    )

    prov = provider.lower()
    if prov == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        blocks: list[dict[str, Any]] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}}
            for b64 in encoded
        ]
        blocks.append({"type": "text", "text": user_txt})
        payload = {
            "model": model,
            "max_tokens": 256,
            "system": sys_msg,
            "messages": [{"role": "user", "content": blocks}],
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
    elif prov == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        parts: list[dict[str, Any]] = [
            {"inline_data": {"mime_type": "image/png", "data": b64}} for b64 in encoded
        ]
        parts.append({"text": user_txt})
        payload = {
            "system_instruction": {"parts": [{"text": sys_msg}]},
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 512,
                "responseMimeType": "application/json",
            },
            "contents": [{"role": "user", "parts": parts}],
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
        rparts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        reply = "".join(p.get("text", "") for p in rparts)
    elif prov == "local_openai":
        content: list[dict[str, Any]] = [{"type": "text", "text": user_txt}]
        for b64 in encoded:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
        payload = {
            "model": model,
            "max_tokens": 256,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": content},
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
        raise ValueError(f"Unsupported verifier provider: {provider}")

    cost = max(0.0, ledger.spent_usd - spent_before)
    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        if s0 != -1 and s1 > s0:
            obj = json.loads(reply[s0 : s1 + 1])
            acc = bool(obj.get("accepted", False))
            conf = float(obj.get("confidence", 1.0 if acc else 0.0))
            conf = max(0.0, min(1.0, conf))
            return acc, conf, str(obj.get("reason", "")), cost
    except Exception:
        pass
    return False, 0.0, f"unparseable: {reply[:120]}", cost
