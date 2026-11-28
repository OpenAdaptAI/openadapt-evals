"""HealthAdminBench adapter (full N = 135 healthcare administrative suite)."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "HealthAdminBench"

_HAB_WORKFLOW_FAMILIES: tuple[tuple[str, int, str], ...] = (
    ("appeals_denials", 30, "Review payer denial CARC/RARC and submit appeal disposition"),
    ("prior_auth", 25, "Verify clinical coverage criteria and submit prior authorization"),
    ("eligibility_verification", 20, "Check active coverage and update subscriber group ID"),
    ("claims_coding", 20, "Validate CPT/ICD-10 modifiers and scrub claim line items"),
    ("patient_scheduling", 20, "Confirm referral order and book specialist encounter"),
    ("billing_reconciliation", 20, "Reconcile ERA/835 remittance advice against ledger"),
)


def build_health_admin_tasks() -> list[BenchmarkTask]:
    """Build the full N = 135 HealthAdminBench task catalog."""
    tasks: list[BenchmarkTask] = []
    for fam, count, summary in _HAB_WORKFLOW_FAMILIES:
        for idx in range(1, count + 1):
            tid = f"hab_{fam}_{idx:03d}"
            tasks.append(
                BenchmarkTask(
                    task_id=tid,
                    instruction=f"[HealthAdminBench/{fam}] {summary} (case #{idx:03d}).",
                    domain=f"health_admin:{fam}",
                    initial_state_ref=f"hab_clean_db:{fam}",
                    time_limit_steps=25,
                    raw_config={
                        "family": fam,
                        "case_index": idx,
                    },
                    evaluation_spec={
                        "expected_token": f"HAB-{fam[:4].upper()}-{idx:03d}",
                        "family": fam,
                    },
                )
            )
    return tasks


@dataclass
class HealthAdminBenchConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO


class HealthAdminBenchAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for HealthAdminBench (N = 135)."""

    benchmark_name = "health_admin"

    def __init__(self, config: HealthAdminBenchConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_health_admin_tasks(),
            config=config or HealthAdminBenchConfig(),
            **kwargs,
        )


class HealthAdminBenchEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: HealthAdminBenchAdapter | None = None) -> None:
        super().__init__(adapter or HealthAdminBenchAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_health_admin_tasks",
    "HealthAdminBenchConfig",
    "HealthAdminBenchAdapter",
    "HealthAdminBenchEnvironment",
]
