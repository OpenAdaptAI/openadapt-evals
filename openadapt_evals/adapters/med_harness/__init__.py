"""MedHarnessBench + CHI-Bench adapter for clinical EHR workflows."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "MedHarnessBench+CHI-Bench"

_CLINICAL_TASKS: tuple[tuple[str, str, str], ...] = (
    ("med_harness", "order_entry", "Enter lab order panel after verifying allergy alerts"),
    ("med_harness", "medication_recon", "Reconcile discharge medication list in EHR"),
    ("med_harness", "intake_triage", "Record vitals and chief complaint in intake chart"),
    ("med_harness", "referral_routing", "Route cardiology referral with required clinical notes"),
    ("chi_bench", "fhir_observation", "Publish verified FHIR Observation resource"),
    ("chi_bench", "care_plan_update", "Update chronic care plan goals and sign note"),
    ("chi_bench", "consent_capture", "Verify signed HIPAA consent flag before release"),
    ("chi_bench", "discharge_summary", "Finalize discharge summary and queue patient copy"),
)


def build_med_harness_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (suite, workflow, desc) in enumerate(_CLINICAL_TASKS, start=1):
        tid = f"{suite}_{workflow}_{idx:02d}"
        tasks.append(
            BenchmarkTask(
                task_id=tid,
                instruction=f"[{suite}/{workflow}] {desc}.",
                domain=f"med_harness:{suite}",
                initial_state_ref=f"{suite}_clean_fhir",
                time_limit_steps=20,
                raw_config={"suite": suite, "workflow": workflow},
                evaluation_spec={"expected_token": f"MED-{idx:02d}", "suite": suite},
            )
        )
    return tasks


@dataclass
class MedHarnessBenchConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO


class MedHarnessBenchAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for MedHarnessBench + CHI-Bench."""

    benchmark_name = "med_harness"

    def __init__(self, config: MedHarnessBenchConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_med_harness_tasks(),
            config=config or MedHarnessBenchConfig(),
            **kwargs,
        )


class MedHarnessBenchEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: MedHarnessBenchAdapter | None = None) -> None:
        super().__init__(adapter or MedHarnessBenchAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_med_harness_tasks",
    "MedHarnessBenchConfig",
    "MedHarnessBenchAdapter",
    "MedHarnessBenchEnvironment",
]
