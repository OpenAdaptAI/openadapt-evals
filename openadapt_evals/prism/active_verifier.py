"""Before-Save Record-Identity Gate (Option 2) & Bounded Active Verifier (Option 4).

Option 2 (Before-Save Record-Identity Gate):
  Runs BEFORE a mutating Save/Submit/Close action is executed. Uses a blind
  visual extractor to read the active record's visible title/ID and blocks
  the write when it mismatches the intended target record (preventing wrong-
  record corruption before it happens).

Option 4 (Bounded 2-Action Read-Only Active Verifier):
  When a single frozen screenshot has insufficient evidence (e.g., an issue
  title or description is scrolled off-screen), permits a strictly read-only
  verifier up to ``max_actions`` (default 2) scroll/reopen actions to acquire
  missing visual evidence without ever mutating application state.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from openadapt_evals.prism.blind_extractor import (
    BlindExtraction,
    _canonical_id_match,
    _detect_wrong_record_mismatch,
    deterministic_field_match,
)

READ_ONLY_ACTIONS: frozenset[str] = frozenset(
    {"scroll_up", "scroll_down", "click_tab", "reopen_url", "wait"}
)


@dataclass(frozen=True)
class BeforeSaveDecision:
    """Result of checking active record identity before executing a Save/Submit click."""

    allow_save: bool
    observed_record_id: str
    expected_record_id: str
    reason: str
    latency_s: float


class BeforeSaveIdentityGate:
    """Prevents wrong-record writes by checking visible record identity before Save."""

    def __init__(
        self,
        extractor_fn: Callable[[Path], BlindExtraction],
        *,
        strict_require_visible_id: bool = True,
    ) -> None:
        self._extractor_fn = extractor_fn
        self._strict_require_visible_id = strict_require_visible_id

    def check_before_save(
        self,
        pre_save_screenshot: Path,
        expected_record_id: str,
    ) -> BeforeSaveDecision:
        t0 = time.perf_counter()
        ext = self._extractor_fn(pre_save_screenshot)
        dt = round(time.perf_counter() - t0, 3)

        if ext.parse_status != "ok":
            return BeforeSaveDecision(
                allow_save=False,
                observed_record_id="",
                expected_record_id=expected_record_id,
                reason=f"blocked_unreadable_identity:{ext.parse_status}",
                latency_s=dt,
            )

        # Check identity STRICTLY against active record_title (never sidebar/list visible_fields!)
        if _canonical_id_match(expected_record_id, ext.record_title):
            return BeforeSaveDecision(
                allow_save=True,
                observed_record_id=ext.record_title,
                expected_record_id=expected_record_id,
                reason="identity_verified_before_save",
                latency_s=dt,
            )

        if _detect_wrong_record_mismatch(expected_record_id, ext.record_title):
            return BeforeSaveDecision(
                allow_save=False,
                observed_record_id=ext.record_title,
                expected_record_id=expected_record_id,
                reason=f"blocked_wrong_record: observed='{ext.record_title}' != expected='{expected_record_id}'",
                latency_s=dt,
            )

        if self._strict_require_visible_id:
            return BeforeSaveDecision(
                allow_save=False,
                observed_record_id=ext.record_title,
                expected_record_id=expected_record_id,
                reason="blocked_missing_target_identity_on_screen",
                latency_s=dt,
            )
        return BeforeSaveDecision(
            allow_save=True,
            observed_record_id=ext.record_title,
            expected_record_id=expected_record_id,
            reason="allowed_non_strict_no_conflict",
            latency_s=dt,
        )


@dataclass(frozen=True)
class ActiveVerificationResult:
    """Outcome of a bounded read-only active verification pass."""

    accepted: bool
    confidence: float
    reason: str
    actions_used: tuple[str, ...]
    evidence_paths: tuple[Path, ...]
    resolved_by_cascade: bool
    cost_usd: float


class BoundedActiveVerifier:
    """Read-only verifier with a hard cap of ``max_actions`` evidence-gathering steps."""

    def __init__(
        self,
        *,
        extractor_fn: Callable[[Path], BlindExtraction],
        frontier_verifier_fn: Callable[[str, Sequence[Path]], tuple[bool, float, str, float]] | None = None,
        max_actions: int = 2,
        require_primary_id_in_title: bool = True,
        require_evidence_sufficient: bool = True,
    ) -> None:
        if max_actions < 0 or max_actions > 5:
            raise ValueError("max_actions must be in [0, 5]")
        self._extractor_fn = extractor_fn
        self._frontier_verifier_fn = frontier_verifier_fn
        self._max_actions = max_actions
        self._require_primary_id_in_title = require_primary_id_in_title
        self._require_evidence_sufficient = require_evidence_sufficient

    def verify_with_budget(
        self,
        *,
        instruction: str,
        expected_literals: Sequence[str],
        initial_shot: Path,
        read_only_step_fn: Callable[[str], Path | None],
        action_plan: Sequence[str] = ("scroll_up", "reopen_url"),
        required_status: str | None = None,
    ) -> ActiveVerificationResult:
        """Inspect initial_shot; if evidence is incomplete, run up to max_actions read-only steps."""
        evidence: list[Path] = [initial_shot]
        actions_used: list[str] = []
        merged_title = ""
        merged_fields: list[str] = []
        merged_status = ""

        def _absorb(shot: Path, *, reset_context: bool = False) -> Any:
            nonlocal merged_title, merged_status
            if reset_context:
                merged_title = ""
                merged_fields.clear()
                merged_status = ""
            ext = self._extractor_fn(shot)
            if ext.parse_status == "ok":
                if ext.record_title and not merged_title:
                    merged_title = ext.record_title
                merged_fields.extend(ext.visible_fields)
                if ext.status and not merged_status:
                    merged_status = ext.status
            combined = BlindExtraction(
                record_title=merged_title or ext.record_title,
                visible_fields=tuple(merged_fields),
                status=merged_status or ext.status,
                evidence_sufficient=ext.evidence_sufficient,
                raw_reply=ext.raw_reply,
                parse_status="ok" if (merged_title or merged_fields) else ext.parse_status,
                latency_s=ext.latency_s,
            )
            return deterministic_field_match(
                combined,
                expected_literals,
                required_status=required_status,
                require_primary_id_in_title=self._require_primary_id_in_title,
                require_evidence_sufficient=self._require_evidence_sufficient,
            )

        dec = _absorb(initial_shot)
        if dec.action in ("accept", "reject"):
            return ActiveVerificationResult(
                accepted=(dec.action == "accept"),
                confidence=dec.confidence,
                reason=dec.reason,
                actions_used=(),
                evidence_paths=tuple(evidence),
                resolved_by_cascade=True,
                cost_usd=0.0,
            )

        # Evidence incomplete -> execute up to max_actions strictly read-only steps
        for act in action_plan[: self._max_actions]:
            if act not in READ_ONLY_ACTIONS:
                raise PermissionError(f"Active verifier attempted non-read-only action: {act}")
            next_shot = read_only_step_fn(act)
            actions_used.append(act)
            if next_shot is None or not next_shot.is_file():
                continue
            evidence.append(next_shot)
            # Reset merged context on reopen_url so two different records are never unioned
            dec = _absorb(next_shot, reset_context=(act == "reopen_url"))
            if dec.action in ("accept", "reject"):
                return ActiveVerificationResult(
                    accepted=(dec.action == "accept"),
                    confidence=dec.confidence,
                    reason=f"resolved_after_{len(actions_used)}_readonly_actions: {dec.reason}",
                    actions_used=tuple(actions_used),
                    evidence_paths=tuple(evidence),
                    resolved_by_cascade=True,
                    cost_usd=0.0,
                )

        # Still ambiguous -> escalate combined multi-view evidence bundle to frontier verifier
        if self._frontier_verifier_fn is not None:
            acc, conf, reason, usd = self._frontier_verifier_fn(instruction, evidence)
            return ActiveVerificationResult(
                accepted=acc,
                confidence=conf,
                reason=f"escalated_after_{len(actions_used)}_actions: {reason}",
                actions_used=tuple(actions_used),
                evidence_paths=tuple(evidence),
                resolved_by_cascade=False,
                cost_usd=usd,
            )

        return ActiveVerificationResult(
            accepted=False,
            confidence=0.0,
            reason=f"escalate_unresolved: {dec.reason}",
            actions_used=tuple(actions_used),
            evidence_paths=tuple(evidence),
            resolved_by_cascade=False,
            cost_usd=0.0,
        )
