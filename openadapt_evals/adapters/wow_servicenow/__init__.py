"""WoW-bench ServiceNow ITSM benchmark adapter."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "WoW-bench"

_WOW_WORKFLOWS: tuple[tuple[str, str], ...] = (
    ("incident_triage", "Categorize P2 network outage incident and assign on-call group"),
    ("change_request", "Submit standard firewall change request with rollback plan"),
    ("catalog_fulfillment", "Approve laptop hardware catalog request and link asset tag"),
    ("knowledge_article", "Publish verified VPN troubleshooting KB article"),
    ("problem_rca", "Link recurring incidents to root-cause problem record"),
    ("sla_breach_review", "Audit breached SLA tickets and record remediation owner"),
)


def build_wow_servicenow_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (workflow, desc) in enumerate(_WOW_WORKFLOWS, start=1):
        tid = f"wow_sn_{workflow}_{idx:02d}"
        tasks.append(
            BenchmarkTask(
                task_id=tid,
                instruction=f"[WoW-bench/{workflow}] {desc}.",
                domain=f"wow_servicenow:{workflow}",
                initial_state_ref="servicenow_clean_instance",
                time_limit_steps=25,
                raw_config={"workflow": workflow},
                evaluation_spec={"expected_token": f"WOW-{idx:02d}", "workflow": workflow},
            )
        )
    return tasks


@dataclass
class WoWServiceNowConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO


class WoWServiceNowAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for WoW-bench (ServiceNow ITSM)."""

    benchmark_name = "wow_servicenow"

    def __init__(self, config: WoWServiceNowConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_wow_servicenow_tasks(),
            config=config or WoWServiceNowConfig(),
            **kwargs,
        )


class WoWServiceNowEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: WoWServiceNowAdapter | None = None) -> None:
        super().__init__(adapter or WoWServiceNowAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_wow_servicenow_tasks",
    "WoWServiceNowConfig",
    "WoWServiceNowAdapter",
    "WoWServiceNowEnvironment",
]
