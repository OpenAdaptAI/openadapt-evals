"""SalesforceAIResearch/SCUBA enterprise CRM benchmark adapter."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "SalesforceAIResearch/SCUBA"

_SCUBA_WORKFLOWS: tuple[tuple[str, str], ...] = (
    ("lead_conversion", "Qualify inbound enterprise lead and convert to opportunity"),
    ("case_escalation", "Escalate Sev-1 customer support case and attach SLA note"),
    ("quote_approval", "Configure multi-year seat quote and submit for deal desk approval"),
    ("account_merge", "Merge duplicate customer account records without losing contacts"),
    ("renewal_forecast", "Update Q4 renewal stage and forecast category on opportunity"),
    ("campaign_sync", "Assign webinar attendees to Q3 pipeline attribution campaign"),
)


def build_scuba_crm_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (workflow, desc) in enumerate(_SCUBA_WORKFLOWS, start=1):
        tid = f"scuba_{workflow}_{idx:02d}"
        tasks.append(
            BenchmarkTask(
                task_id=tid,
                instruction=f"[SCUBA/{workflow}] {desc}.",
                domain=f"scuba_crm:{workflow}",
                initial_state_ref="scuba_crm_clean_org",
                time_limit_steps=25,
                raw_config={"workflow": workflow},
                evaluation_spec={"expected_token": f"SCUBA-{idx:02d}", "workflow": workflow},
            )
        )
    return tasks


@dataclass
class ScubaCRMConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO


class ScubaCRMAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for SalesforceAIResearch/SCUBA."""

    benchmark_name = "scuba_crm"

    def __init__(self, config: ScubaCRMConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_scuba_crm_tasks(),
            config=config or ScubaCRMConfig(),
            **kwargs,
        )


class ScubaCRMEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: ScubaCRMAdapter | None = None) -> None:
        super().__init__(adapter or ScubaCRMAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_scuba_crm_tasks",
    "ScubaCRMConfig",
    "ScubaCRMAdapter",
    "ScubaCRMEnvironment",
]
