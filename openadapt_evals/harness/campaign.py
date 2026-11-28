"""4-arm campaign runner and promotion gate verification.

Compares four arms on the exact same task list:
- ``arm_0_unwrapped``: Arm 0 (Unwrapped base agent)
- ``arm_1_flow``: Arm 1 (Flow / HybridFlowAgent)
- ``arm_2_kernel``: Arm 2 (Kernel)
- ``arm_3_wrapped``: Arm 3 (``openadapt.wrap(agent)``)

Promotion gate rule:
``Arm 3 >= max(Arm 1, Arm 2)`` on AVC AND ``Arm 3 <= min(Arm 1, Arm 2)`` on SER.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from openadapt_types import BenchmarkTask

from openadapt_evals.harness.protocol import Environment
from openadapt_evals.harness.runner import MetaMetricsRow, Policy, run_meta
from openadapt_evals.harness.scoreboard import (
    LongitudinalPoint,
    RunKey,
    ScoreboardMetrics,
    compute_scoreboard,
    mcnemar_exact_p,
    render_longitudinal_html,
)

ARM_0_UNWRAPPED = "arm_0_unwrapped"
ARM_1_FLOW = "arm_1_flow"
ARM_2_KERNEL = "arm_2_kernel"
ARM_3_WRAPPED = "arm_3_wrapped"

CANONICAL_ARMS: tuple[str, ...] = (
    ARM_0_UNWRAPPED,
    ARM_1_FLOW,
    ARM_2_KERNEL,
    ARM_3_WRAPPED,
)


@dataclass(frozen=True)
class CampaignConfig:
    """Provenance and output settings for a 4-arm campaign."""

    suite_name: str
    git_sha: str = "HEAD"
    model_id: str = "unknown"
    isolation_mode: str = "iid_ephemeral"
    primary_avc_metric: str = "avc_0"  # "avc_0" or "avc_h"
    extra_config: dict[str, Any] = field(default_factory=dict)

    @property
    def config_sha256(self) -> str:
        canonical = json.dumps(
            {
                "suite_name": self.suite_name,
                "model_id": self.model_id,
                "isolation_mode": self.isolation_mode,
                "primary_avc_metric": self.primary_avc_metric,
                "extra_config": self.extra_config,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class PromotionGateResult:
    """Result of the Arm 3 promotion gate against Arm 1 and Arm 2."""

    passed: bool
    avc_metric: str
    arm3_avc: float
    best_baseline_avc: float
    arm3_ser: float
    best_baseline_ser: float
    avc_ok: bool
    ser_ok: bool
    reasons: tuple[str, ...] = ()


@dataclass
class CampaignResult:
    """Full output of a 4-arm campaign."""

    config: CampaignConfig
    config_sha256: str
    rows_by_arm: dict[str, list[MetaMetricsRow]]
    scoreboard_by_arm: dict[str, ScoreboardMetrics]
    mcnemar_p_values: dict[str, dict[str, float]]
    promotion_gate: PromotionGateResult
    dashboard_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite_name": self.config.suite_name,
            "git_sha": self.config.git_sha,
            "config_sha256": self.config_sha256,
            "model_id": self.config.model_id,
            "isolation_mode": self.config.isolation_mode,
            "scoreboard_by_arm": {
                arm: sb.as_dict() for arm, sb in self.scoreboard_by_arm.items()
            },
            "mcnemar_p_values": self.mcnemar_p_values,
            "promotion_gate": asdict(self.promotion_gate),
            "dashboard_path": self.dashboard_path,
        }


def check_promotion_gate(
    scoreboard_by_arm: Mapping[str, ScoreboardMetrics],
    *,
    avc_metric: str = "avc_0",
) -> PromotionGateResult:
    """Check whether Arm 3 beats or ties max(Arm 1, Arm 2) on AVC and min on SER."""
    for required in (ARM_1_FLOW, ARM_2_KERNEL, ARM_3_WRAPPED):
        if required not in scoreboard_by_arm:
            raise KeyError(f"Missing required arm {required!r} for promotion gate")

    arm1 = scoreboard_by_arm[ARM_1_FLOW]
    arm2 = scoreboard_by_arm[ARM_2_KERNEL]
    arm3 = scoreboard_by_arm[ARM_3_WRAPPED]

    arm1_avc = float(getattr(arm1, avc_metric))
    arm2_avc = float(getattr(arm2, avc_metric))
    arm3_avc = float(getattr(arm3, avc_metric))

    best_baseline_avc = max(arm1_avc, arm2_avc)
    best_baseline_ser = min(arm1.ser, arm2.ser)

    avc_ok = arm3_avc >= best_baseline_avc
    ser_ok = arm3.ser <= best_baseline_ser

    reasons: list[str] = []
    if not avc_ok:
        reasons.append(
            f"Arm 3 {avc_metric} ({arm3_avc:.4f}) < max(Arm 1, Arm 2) ({best_baseline_avc:.4f})"
        )
    if not ser_ok:
        reasons.append(
            f"Arm 3 SER ({arm3.ser:.4f}) > min(Arm 1, Arm 2) ({best_baseline_ser:.4f})"
        )

    return PromotionGateResult(
        passed=avc_ok and ser_ok,
        avc_metric=avc_metric,
        arm3_avc=arm3_avc,
        best_baseline_avc=best_baseline_avc,
        arm3_ser=arm3.ser,
        best_baseline_ser=best_baseline_ser,
        avc_ok=avc_ok,
        ser_ok=ser_ok,
        reasons=tuple(reasons),
    )


def _paired_bools(
    rows_a: Sequence[MetaMetricsRow],
    rows_b: Sequence[MetaMetricsRow],
    predicate: Callable[[MetaMetricsRow], bool],
) -> tuple[list[bool], list[bool]]:
    by_id_a = {r.task_id: r for r in rows_a if r.scored}
    by_id_b = {r.task_id: r for r in rows_b if r.scored}
    shared_ids = sorted(set(by_id_a).intersection(by_id_b))
    return (
        [predicate(by_id_a[tid]) for tid in shared_ids],
        [predicate(by_id_b[tid]) for tid in shared_ids],
    )


def run_four_arm_campaign(
    env_factory: Callable[[str], Environment],
    tasks: Sequence[BenchmarkTask],
    arm_policies: Mapping[str, Policy],
    *,
    config: CampaignConfig,
    output_dir: Path | str | None = None,
) -> CampaignResult:
    """Execute all 4 arms across ``tasks`` and evaluate the promotion gate.

    Args:
        env_factory: Callable taking the arm name and returning a fresh
            :class:`Environment` instance (closed after the arm finishes).
        tasks: Ordered tasks to run across every arm.
        arm_policies: Mapping of arm name -> :class:`Policy`. Must include
            ``arm_0_unwrapped``, ``arm_1_flow``, ``arm_2_kernel``, and
            ``arm_3_wrapped``.
        config: Campaign provenance configuration.
        output_dir: Optional directory to write JSONL rows, summary JSON, and
            interactive HTML longitudinal dashboard.
    """
    missing = [arm for arm in CANONICAL_ARMS if arm not in arm_policies]
    if missing:
        raise ValueError(f"arm_policies missing canonical arms: {missing}")

    cfg_sha = config.config_sha256
    out_path = Path(output_dir) if output_dir is not None else None
    if out_path is not None:
        out_path.mkdir(parents=True, exist_ok=True)

    rows_by_arm: dict[str, list[MetaMetricsRow]] = {}
    scoreboard_by_arm: dict[str, ScoreboardMetrics] = {}

    for arm in CANONICAL_ARMS:
        env = env_factory(arm)
        jsonl_path = (out_path / f"{arm}.jsonl") if out_path is not None else None
        arm_rows: list[MetaMetricsRow] = []
        try:
            for task in tasks:
                row = run_meta(
                    env,
                    task,
                    arm_policies[arm],
                    mode=arm,
                    jsonl_path=jsonl_path,
                    config_sha256=cfg_sha,
                    isolation_mode=config.isolation_mode,
                )
                arm_rows.append(row)
        finally:
            env.close()

        rows_by_arm[arm] = arm_rows
        scoreboard_by_arm[arm] = compute_scoreboard(arm_rows)

    # Paired McNemar exact p-values comparing Arm 3 against Arms 0, 1, 2
    def avc_pred(row: MetaMetricsRow) -> bool:
        if config.primary_avc_metric == "avc_h":
            return bool(row.replay_success)
        return bool(row.replay_success) and row.human_touches == 0

    def ser_pred(row: MetaMetricsRow) -> bool:
        return row.receipt_outcome == "VERIFIED" and row.replay_success is False

    mcnemar_p_values: dict[str, dict[str, float]] = {}
    for baseline_arm in (ARM_0_UNWRAPPED, ARM_1_FLOW, ARM_2_KERNEL):
        a_avc, b_avc = _paired_bools(
            rows_by_arm[ARM_3_WRAPPED], rows_by_arm[baseline_arm], avc_pred
        )
        a_ser, b_ser = _paired_bools(
            rows_by_arm[ARM_3_WRAPPED], rows_by_arm[baseline_arm], ser_pred
        )
        mcnemar_p_values[f"{ARM_3_WRAPPED}_vs_{baseline_arm}"] = {
            "avc_p": round(mcnemar_exact_p(a_avc, b_avc), 6),
            "ser_p": round(mcnemar_exact_p(a_ser, b_ser), 6),
        }

    gate = check_promotion_gate(
        scoreboard_by_arm, avc_metric=config.primary_avc_metric
    )

    dashboard_path: str | None = None
    if out_path is not None:
        run_key = RunKey(
            git_sha=config.git_sha,
            config_sha256=cfg_sha,
            model_id=config.model_id,
            isolation_mode=config.isolation_mode,
        )
        points = [
            LongitudinalPoint(
                run_key=run_key,
                arm=arm,
                metrics=scoreboard_by_arm[arm],
                suite=config.suite_name,
            )
            for arm in CANONICAL_ARMS
        ]
        html_file = out_path / "longitudinal_dashboard.html"
        render_longitudinal_html(
            points,
            title=f"4-Arm Campaign: {config.suite_name}",
            output_path=html_file,
        )
        dashboard_path = str(html_file)

    result = CampaignResult(
        config=config,
        config_sha256=cfg_sha,
        rows_by_arm=rows_by_arm,
        scoreboard_by_arm=scoreboard_by_arm,
        mcnemar_p_values=mcnemar_p_values,
        promotion_gate=gate,
        dashboard_path=dashboard_path,
    )

    if out_path is not None:
        (out_path / "campaign_summary.json").write_text(
            json.dumps(result.to_dict(), indent=2),
            encoding="utf-8",
        )

    return result


__all__ = [
    "ARM_0_UNWRAPPED",
    "ARM_1_FLOW",
    "ARM_2_KERNEL",
    "ARM_3_WRAPPED",
    "CANONICAL_ARMS",
    "CampaignConfig",
    "PromotionGateResult",
    "CampaignResult",
    "check_promotion_gate",
    "run_four_arm_campaign",
]
