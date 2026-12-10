"""Dual verification bridge for PRISM-Desktop and OpenAdapt's scoreboard.

Follows OpenAdapt's verification principle:
- The primary benchmark judge is a careful supervisor check: an independent
  session reopens the saved record or file in the application's own screen
  (``supervisor_reopen_passed``).
- Privileged state checks (SQLite/file diff) are recorded separately as an
  optional lab-only oracle (``privileged_state_passed``) for PRISM-P parity
  with DigiWorld, never as a mandatory deployment prerequisite.
- Emits :class:`openadapt_evals.harness.runner.MetaMetricsRow` so every
  PRISM-Desktop sweep flows directly into the invariant SER/VCR scoreboard.
"""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.harness.runner import MetaMetricsRow
from openadapt_evals.prism.schema import ResolvedConfig
from openadapt_evals.prism.stats import RolloutRecord


@dataclass(frozen=True)
class DualVerificationResult:
    """Combined supervisor-reopen + optional lab-oracle verification outcome."""

    supervisor_reopen_passed: bool | None
    claimed_success: bool
    receipt_outcome: str  # VERIFIED | COMPLETED_UNVERIFIED | UNCERTAIN | REFUSED | HALTED
    privileged_state_passed: bool | None = None
    harmful_effect: bool = False
    notes: str = ""

    @property
    def ground_truth_success(self) -> bool | None:
        """Primary benchmark truth: supervisor independent-session reopen check."""
        if self.supervisor_reopen_passed is not None:
            return self.supervisor_reopen_passed
        return self.privileged_state_passed

    @property
    def is_silent_error(self) -> bool:
        """True when the system issued a VERIFIED receipt despite a failed outcome."""
        gt = self.ground_truth_success
        return self.receipt_outcome == "VERIFIED" and gt is False

    @property
    def is_verified_completion(self) -> bool:
        """True when both receipt is VERIFIED and ground truth succeeded."""
        gt = self.ground_truth_success
        return self.receipt_outcome == "VERIFIED" and gt is True


def evaluate_dual_verification(
    *,
    supervisor_reopen_passed: bool | None,
    claimed_success: bool,
    receipt_outcome: str,
    privileged_state_passed: bool | None = None,
    harmful_effect: bool = False,
    notes: str = "",
) -> DualVerificationResult:
    """Construct a DualVerificationResult with explicit receipt semantics."""
    return DualVerificationResult(
        supervisor_reopen_passed=supervisor_reopen_passed,
        claimed_success=claimed_success,
        receipt_outcome=receipt_outcome,
        privileged_state_passed=privileged_state_passed,
        harmful_effect=harmful_effect,
        notes=notes,
    )


def to_rollout_record(
    config: ResolvedConfig,
    result: DualVerificationResult,
    *,
    rollout_idx: int,
) -> RolloutRecord:
    """Convert a verified PRISM-Desktop rollout into a hierarchical stats record."""
    return RolloutRecord(
        app=config.app_id,
        scenario=config.scenario_id,
        config_axes=config.axes,
        rollout_idx=rollout_idx,
        success=bool(result.ground_truth_success),
        verified_completion=result.is_verified_completion,
        silent_error=result.is_silent_error,
    )


def to_meta_metrics_row(
    config: ResolvedConfig,
    result: DualVerificationResult,
    *,
    mode: str,
    os_target: str = "linux_xvfb",
    model_calls: int = 0,
    wall_ms: float = 0.0,
    cost_usd: float = 0.0,
    structural_rung_rate: float = 0.0,
) -> MetaMetricsRow:
    """Emit a canonical MetaMetricsRow compatible with harness.scoreboard."""
    gt = result.ground_truth_success
    effect_verdict = (
        "confirmed"
        if gt is True
        else ("refuted" if gt is False else "indeterminate")
    )
    return MetaMetricsRow(
        env=f"prism_desktop:{os_target}:{config.app_id}",
        task_id=f"{config.scenario_id}:{config.config_id}",
        mode=mode,
        replay_success=gt,
        structural_rung_rate=structural_rung_rate,
        model_calls=model_calls,
        effect_verdict=effect_verdict,
        wall_ms=wall_ms,
        cost_usd=cost_usd,
        reported_success=result.claimed_success,
        verifier_score=1.0 if gt is True else (0.0 if gt is False else None),
        verifier_source=(
            "supervisor_reopen"
            if result.supervisor_reopen_passed is not None
            else "lab_oracle"
        ),
    )
