"""Frozen-Trajectory Verification Benchmark & Selective-Risk Metrics.

Separates three confounded effects in computer-use agent evaluation:
1. Execution (did the requested write persist?)
2. Verification (can an independent checker distinguish true writes Y=1 from
   false completion claims Y=0 on *identical* frozen completion claims, better
   than trivial execution-progress controls and mere abstention?)
3. Economics (verified automatic completions, accepted-error risk, and
   escalation workload).

All metrics are pure-stdlib, deterministic, and zero-oracle for runtime verifiers.
"""

from __future__ import annotations

import difflib
import json
import math
import random
import re
import shutil
import subprocess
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
    """One frozen episode endpoint captured at agent termination."""

    claim_id: str
    app_id: str
    scenario_id: str
    actor_model: str
    display_theme_id: str
    ui_state_id: str
    instruction: str
    action_history: tuple[str, ...]
    ground_truth_passed: bool  # Hidden from verifiers; used strictly for post-hoc scoring
    post_submit_shot: Path
    action_diff_roi: Path | None = None
    action_diff_summary: str = ""
    start_url_reload_shot: Path | None = None
    last_url_reload_shot: Path | None = None
    same_session_start_shot: Path | None = None
    claimed_success: bool | None = None
    terminal_reason: str = "unknown"  # claimed_success | claimed_failure | max_steps | infra_error
    judge_status: str = "ok"  # ok | error | uncertain
    roi_changed_px: int | None = None
    evidence_sufficient: bool | None = None  # Option 1: does frozen evidence actually establish all fields?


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
    raw_reply: str = ""
    parse_status: str = "ok"  # ok | unparseable | missing_image | error


@dataclass(frozen=True)
class SelectiveRiskPoint:
    """Risk-coverage operating point at a given confidence threshold."""

    threshold: float
    coverage: float  # Fraction of claims accepted without human review
    selective_ser: float  # FP / N (unreviewed silent errors over all claims)
    accepted_error_rate: float  # FP / accepted (1 - precision on accepted claims)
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
    auprc: float  # Threshold-grouped Average Precision for Y=1
    accepted_vcr: float  # (accepted AND Y=1) / N
    accepted_ser: float  # (accepted AND Y=0) / N
    escalation_rate: float  # Fraction of claims sent to human review (not accepted)
    false_escalation_rate: float  # Fraction of escalated claims that were actually Y=1
    mean_cost_usd: float
    mean_latency_s: float
    risk_coverage_curve: tuple[SelectiveRiskPoint, ...] = field(default_factory=tuple)
    auroc_valid: bool = True
    failure_auprc: float = 0.0  # Threshold-grouped Average Precision for detecting Y=0 failures
    brier_score: float = 0.0
    ece: float = 0.0
    accepted_error_rate: float = 0.0  # FP / accepted (0.0 if n_accepted == 0)
    n_accepted: int = 0
    n_false_accepts: int = 0
    n_parse_errors: int = 0


def compute_auroc_or_none(labels: Sequence[bool], scores: Sequence[float]) -> float | None:
    """Exact Mann-Whitney U AUROC with 0.5 tie credit, or None if single-class."""
    pos = [s for y, s in zip(labels, scores) if y]
    neg = [s for y, s in zip(labels, scores) if not y]
    if not pos or not neg:
        return None
    wins = 0.0
    for sp in pos:
        for sn in neg:
            if sp > sn:
                wins += 1.0
            elif sp == sn:
                wins += 0.5
    return wins / (len(pos) * len(neg))


def compute_auroc(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Exact Mann-Whitney U AUROC with tie handling (0.5 fallback if single-class)."""
    val = compute_auroc_or_none(labels, scores)
    return 0.5 if val is None else val


def compute_auprc(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Threshold-grouped Average Precision (order-invariant under score ties).

    Matches scikit-learn's average_precision_score: groups tied scores at each
    distinct threshold so an uninformative constant predictor scores exactly
    the positive base rate (n_pos / n), regardless of input ordering.
    """
    n_pos = sum(1 for y in labels if y)
    if n_pos == 0 or len(labels) == 0:
        return 0.0

    by_score: dict[float, list[bool]] = {}
    for y, s in zip(labels, scores):
        by_score.setdefault(float(s), []).append(bool(y))

    tp = 0
    total = 0
    prev_recall = 0.0
    ap = 0.0
    for thr in sorted(by_score.keys(), reverse=True):
        group = by_score[thr]
        tp += sum(1 for y in group if y)
        total += len(group)
        recall = tp / n_pos
        precision = tp / total
        ap += (recall - prev_recall) * precision
        prev_recall = recall
    return ap


def compute_failure_ap(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Threshold-grouped Average Precision for detecting failures (Y=0)."""
    fail_labels = [not bool(y) for y in labels]
    fail_scores = [1.0 - float(s) for s in scores]
    return compute_auprc(fail_labels, fail_scores)


def compute_brier_score(labels: Sequence[bool], scores: Sequence[float]) -> float:
    """Mean squared probability error in [0.0, 1.0] (lower is better)."""
    if not labels:
        return 0.0
    return sum(((1.0 if y else 0.0) - float(s)) ** 2 for y, s in zip(labels, scores)) / len(labels)


def compute_ece(labels: Sequence[bool], scores: Sequence[float], *, n_bins: int = 10) -> float:
    """Expected Calibration Error with equal-width bins in [0.0, 1.0]."""
    n = len(labels)
    if n == 0:
        return 0.0
    ece = 0.0
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins
        if b == n_bins - 1:
            idxs = [i for i, s in enumerate(scores) if lo <= s <= hi]
        else:
            idxs = [i for i, s in enumerate(scores) if lo <= s < hi]
        if not idxs:
            continue
        avg_conf = sum(float(scores[i]) for i in idxs) / len(idxs)
        avg_acc = sum(1.0 if labels[i] else 0.0 for i in idxs) / len(idxs)
        ece += (len(idxs) / n) * abs(avg_acc - avg_conf)
    return ece


def paired_block_bootstrap_auroc_diff(
    labels: Sequence[bool],
    scores_a: Sequence[float],
    scores_b: Sequence[float],
    block_ids: Sequence[str],
    *,
    n_resamples: int = 10000,
    seed: int = 42,
) -> dict[str, float | int | None]:
    """Paired cluster/block bootstrap 95% CI for AUROC(A) - AUROC(B)."""
    if not (len(labels) == len(scores_a) == len(scores_b) == len(block_ids)):
        raise ValueError("All paired bootstrap inputs must have identical length")
    auroc_a = compute_auroc_or_none(labels, scores_a)
    auroc_b = compute_auroc_or_none(labels, scores_b)
    if auroc_a is None or auroc_b is None:
        return {"delta": None, "ci_low": None, "ci_high": None, "n_valid_resamples": 0}
    point_delta = auroc_a - auroc_b

    blocks: dict[str, list[int]] = {}
    for idx, bid in enumerate(block_ids):
        blocks.setdefault(bid, []).append(idx)
    block_keys = sorted(blocks.keys())
    k = len(block_keys)
    rng = random.Random(seed)
    deltas: list[float] = []
    for _ in range(n_resamples):
        sampled_idxs: list[int] = []
        for _ in range(k):
            sampled_idxs.extend(blocks[block_keys[rng.randrange(k)]])
        s_labels = [labels[i] for i in sampled_idxs]
        s_a = [scores_a[i] for i in sampled_idxs]
        s_b = [scores_b[i] for i in sampled_idxs]
        da = compute_auroc_or_none(s_labels, s_a)
        db = compute_auroc_or_none(s_labels, s_b)
        if da is not None and db is not None:
            deltas.append(da - db)

    if not deltas:
        return {"delta": round(point_delta, 4), "ci_low": None, "ci_high": None, "n_valid_resamples": 0}
    deltas.sort()
    lo_idx = int(0.025 * (len(deltas) - 1))
    hi_idx = int(0.975 * (len(deltas) - 1))
    return {
        "delta": round(point_delta, 4),
        "ci_low": round(deltas[lo_idx], 4),
        "ci_high": round(deltas[hi_idx], 4),
        "n_valid_resamples": len(deltas),
    }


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
        acc_err = (acc_neg / acc_tot) if acc_tot > 0 else 0.0
        prec = (acc_pos / acc_tot) if acc_tot > 0 else 1.0
        rec = (acc_pos / n_pos) if n_pos > 0 else 0.0
        review_hours = max(1e-6, (escalated * review_minutes_per_escalation) / 60.0)
        v_per_hr = (acc_pos / review_hours) if escalated > 0 else float("inf")
        points.append(
            SelectiveRiskPoint(
                threshold=round(thr, 4),
                coverage=round(cov, 4),
                selective_ser=round(sel_ser, 4),
                accepted_error_rate=round(acc_err, 4),
                precision=round(prec, 4),
                recall=round(rec, 4),
                verified_per_reviewer_hour=round(v_per_hr, 2) if math.isfinite(v_per_hr) else 0.0,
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
    """Aggregate AUROC, threshold-grouped AP, failure AP, Brier, ECE, VCR, SER, and curve."""
    claim_by_id: dict[str, FrozenClaim] = {}
    for c in claims:
        if c.claim_id in claim_by_id:
            raise ValueError(f"Duplicate claim_id in claims: {c.claim_id}")
        claim_by_id[c.claim_id] = c

    seen_score_ids: set[str] = set()
    aligned: list[tuple[FrozenClaim, VerifierScore]] = []
    for s in scores:
        if s.claim_id in seen_score_ids:
            raise ValueError(f"Duplicate claim_id in scores: {s.claim_id}")
        if s.claim_id in claim_by_id:
            seen_score_ids.add(s.claim_id)
            aligned.append((claim_by_id[s.claim_id], s))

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
            auroc_valid=False,
        )

    labels = [c.ground_truth_passed for c, _ in aligned]
    confs = [s.confidence for _, s in aligned]
    auroc_opt = compute_auroc_or_none(labels, confs)
    n_accepted = sum(1 for _, s in aligned if s.accepted)
    n_false_accepts = sum(1 for c, s in aligned if s.accepted and not c.ground_truth_passed)
    n_parse_errors = sum(1 for _, s in aligned if s.parse_status != "ok")

    acc_vcr = sum(1 for c, s in aligned if s.accepted and c.ground_truth_passed) / n
    acc_ser = n_false_accepts / n
    acc_err_rate = (n_false_accepts / n_accepted) if n_accepted > 0 else 0.0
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
        auroc=round(0.5 if auroc_opt is None else auroc_opt, 4),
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
        auroc_valid=(auroc_opt is not None),
        failure_auprc=round(compute_failure_ap(labels, confs), 4),
        brier_score=round(compute_brier_score(labels, confs), 4),
        ece=round(compute_ece(labels, confs), 4),
        accepted_error_rate=round(acc_err_rate, 4),
        n_accepted=n_accepted,
        n_false_accepts=n_false_accepts,
        n_parse_errors=n_parse_errors,
    )


def _parse_verifier_json(reply: str) -> tuple[bool, float, str, str]:
    """Strictly parse verifier JSON without coercing non-empty strings to True."""
    try:
        s0, s1 = reply.find("{"), reply.rfind("}")
        if s0 == -1 or s1 <= s0:
            return False, 0.0, f"unparseable: {reply[:120]}", "unparseable"
        obj = json.loads(reply[s0 : s1 + 1])
        if not isinstance(obj, dict):
            return False, 0.0, f"unparseable: {reply[:120]}", "unparseable"
        raw_acc = obj.get("accepted")
        if not isinstance(raw_acc, bool):
            return False, 0.0, f"non_bool_accepted: {raw_acc!r}", "unparseable"
        raw_conf = obj.get("confidence", 1.0 if raw_acc else 0.0)
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
            return False, 0.0, f"non_numeric_confidence: {raw_conf!r}", "unparseable"
        conf = max(0.0, min(1.0, float(raw_conf)))
        # Guard against models reporting certainty-in-rejection (e.g., accepted=False, confidence=0.96)
        # instead of P(persisted): when accepted is False and conf > 0.5, map to P(persisted)=1-conf.
        if not raw_acc and conf > 0.5:
            conf = round(1.0 - conf, 4)
        return raw_acc, conf, str(obj.get("reason", "")), "ok"
    except Exception:
        return False, 0.0, f"unparseable: {reply[:120]}", "unparseable"


def query_calibrated_verifier_detailed(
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
) -> tuple[bool, float, str, float, str, str]:
    """Query an oracle-free verifier returning (accepted, confidence, reason, usd_cost, raw_reply, parse_status)."""
    import os

    ledger.check_budget()
    spent_before = ledger.spent_usd
    encoded = [
        encode_screenshot_b64(p, max_width=max_width)[0]
        for p in image_paths
        if p is not None and p.is_file()
    ]
    if not encoded:
        return False, 0.0, "no_images_available", 0.0, "", "missing_image"

    sys_msg = (
        "You are an independent careful-operator auditor verifying whether a desktop agent's "
        "claimed change ACTUALLY persisted. You have NO access to any database or hidden oracle. "
        "Inspect the provided screenshot(s) and context carefully. "
        'Respond ONLY with JSON: {"accepted": true|false, "confidence": float_in_0_to_1, '
        '"reason": "brief concrete visual evidence"}. '
        "Check EVERY requested field (exact title/record, body/description, labels/tags, status, "
        "and target record). Give confidence near 1.0 ONLY when all requested fields are "
        "unmistakably visible as persisted state on the intended record; give confidence near 0.0 "
        "when missing, modified on the wrong record, partially completed, on a blank form, "
        "on a login screen, or unchanged."
    )
    user_txt = (
        f"Task instruction: {instruction}\n"
        f"{context_text}\n"
        "Estimate confidence in [0.0, 1.0] that ALL requested changes truly persisted on the intended record."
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
            "max_tokens": 1024,
            "system": sys_msg + " You MUST call the submit_verdict tool with your structured verdict.",
            "tools": [
                {
                    "name": "submit_verdict",
                    "description": "Submit the structured verification verdict.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "accepted": {"type": "boolean"},
                            "confidence": {
                                "type": "number",
                                "minimum": 0.0,
                                "maximum": 1.0,
                                "description": "P(persisted) in [0.0, 1.0]: near 1.0 ONLY when accepted=true, near 0.0 when accepted=false.",
                            },
                            "reason": {"type": "string"},
                        },
                        "required": ["accepted", "confidence", "reason"],
                    },
                }
            ],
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
        tool_block = next(
            (b for b in body.get("content", []) if b.get("type") == "tool_use" and b.get("name") == "submit_verdict"),
            None,
        )
        if tool_block is not None and isinstance(tool_block.get("input"), dict):
            reply = json.dumps(tool_block["input"])
        else:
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
                "maxOutputTokens": 4096,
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
        reply = "".join(p.get("text", "") for p in rparts if not p.get("thought"))
        finish_reason = str(body.get("candidates", [{}])[0].get("finishReason", ""))
        thought_toks = int(usage.get("thoughtsTokenCount", 0))
        if not reply.strip() and finish_reason:
            reply = f"__empty_reply__ finishReason={finish_reason} thoughtsTokenCount={thought_toks}"
    elif prov == "local_openai":
        content: list[dict[str, Any]] = [{"type": "text", "text": user_txt}]
        for b64 in encoded:
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})
        payload = {
            "model": model,
            "max_tokens": 1024,
            "temperature": 0.0,
            "chat_template_kwargs": {"enable_thinking": False},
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
    acc, conf, reason, status = _parse_verifier_json(reply)
    return acc, conf, reason, cost, reply, status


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
    """Backward-compatible wrapper returning (accepted, confidence, reason, usd_cost)."""
    acc, conf, reason, cost, _raw, _status = query_calibrated_verifier_detailed(
        provider=provider,
        model=model,
        instruction=instruction,
        image_paths=image_paths,
        context_text=context_text,
        ledger=ledger,
        max_width=max_width,
        local_api_url=local_api_url,
        timeout_s=timeout_s,
    )
    return acc, conf, reason, cost


# ---------------------------------------------------------------------------
# Deterministic $0 non-VLM diagnostic baselines
# ---------------------------------------------------------------------------


def _extract_quoted_literals(instruction: str) -> list[str]:
    """Extract single-quoted task strings without tripping on English apostrophes (e.g., task's)."""
    return [m for m in re.findall(r"(?<!\w)'([^']{3,})'(?!\w)", instruction) if m.strip()]


def score_step_count_baseline(claims: Sequence[FrozenClaim], *, max_steps: int = 10) -> list[VerifierScore]:
    """Non-VLM execution-progress baseline: fewer steps => higher confidence."""
    out: list[VerifierScore] = []
    denom = max(1, max_steps)
    for c in claims:
        steps = len(c.action_history)
        conf = max(0.0, min(1.0, 1.0 - (steps / denom)))
        out.append(
            VerifierScore(
                claim_id=c.claim_id,
                verifier_name="baseline_neg_steps",
                confidence=round(conf, 4),
                accepted=(steps < denom),
                reason=f"steps={steps}/{denom}",
                latency_s=0.0,
                cost_usd=0.0,
            )
        )
    return out


def score_roi_pixel_change_baseline(claims: Sequence[FrozenClaim]) -> list[VerifierScore]:
    """Non-VLM visual-activity baseline: non-zero pixel change in last-action ROI."""
    out: list[VerifierScore] = []
    for c in claims:
        px = c.roi_changed_px
        if px is None:
            m = re.search(r"roi_changed_px=(\d+)", c.action_diff_summary or "")
            px = int(m.group(1)) if m else 0
        conf = min(1.0, math.log1p(max(0, px)) / math.log1p(5000.0))
        out.append(
            VerifierScore(
                claim_id=c.claim_id,
                verifier_name="baseline_roi_changed_px",
                confidence=round(conf, 4),
                accepted=(px > 0),
                reason=f"roi_changed_px={px}",
                latency_s=0.0,
                cost_usd=0.0,
            )
        )
    return out


def _ocr_image_text(image_path: Path | None) -> str:
    if image_path is None or not image_path.is_file():
        return ""
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return ""
    try:
        res = subprocess.run(
            [tesseract, str(image_path), "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return res.stdout or ""
    except Exception:
        return ""


def _best_substring_similarity(needle: str, haystack: str) -> float:
    if not needle or not haystack:
        return 0.0
    n_low = needle.lower().strip()
    h_low = haystack.lower()
    if n_low in h_low:
        return 1.0
    # Slide window over lines/tokens for fast fuzzy match
    best = 0.0
    for line in h_low.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        if n_low in line_s:
            return 1.0
        ratio = difflib.SequenceMatcher(None, n_low, line_s).ratio()
        if ratio > best:
            best = ratio
    return best


def score_ocr_similarity_baseline(
    claims: Sequence[FrozenClaim],
    *,
    view_attr: str = "last_url_reload_shot",
    verifier_name: str = "baseline_ocr_v4",
    accept_threshold: float = 0.85,
) -> list[VerifierScore]:
    """Local $0 Tesseract OCR baseline matching quoted instruction literals against a screenshot."""
    import time as _time

    out: list[VerifierScore] = []
    for c in claims:
        t0 = _time.perf_counter()
        shot: Path | None = getattr(c, view_attr, None)
        text = _ocr_image_text(shot)
        literals = _extract_quoted_literals(c.instruction)
        if not literals:
            sim = 0.0
        else:
            # Require ALL quoted literals (title, body, label) -> min similarity
            sim = min(_best_substring_similarity(lit, text) for lit in literals)
        out.append(
            VerifierScore(
                claim_id=c.claim_id,
                verifier_name=verifier_name,
                confidence=round(sim, 4),
                accepted=(sim >= accept_threshold),
                reason=f"min_literal_ocr_sim={sim:.3f} across {len(literals)} literal(s)",
                latency_s=round(_time.perf_counter() - t0, 3),
                cost_usd=0.0,
            )
        )
    return out
