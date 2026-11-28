"""Accenture/ERPBench adapter (Docker ERPNext + MariaDB delta+frame)."""

from __future__ import annotations

from dataclasses import dataclass

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.external_base import (
    ExternalBenchmarkConfig,
    ExternalBenchmarkEnvironment,
    SnapshotVerifiedExternalAdapter,
)

UPSTREAM_REPO = "Accenture/ERPBench"

_ERP_DOMAINS: tuple[tuple[str, str, str], ...] = (
    ("buying", "Create and submit purchase order for raw materials", "tabPurchase Order"),
    ("selling", "Generate sales invoice and verify tax breakdown", "tabSales Invoice"),
    ("stock", "Record material receipt and reconcile warehouse stock", "tabStock Entry"),
    ("accounting", "Post journal entry and verify ledger balance", "tabJournal Entry"),
    ("hr", "Approve employee leave application and update roster", "tabLeave Application"),
    ("manufacturing", "Release work order for scheduled production batch", "tabWork Order"),
)


def build_erp_bench_tasks() -> list[BenchmarkTask]:
    tasks: list[BenchmarkTask] = []
    for idx, (module, goal, table) in enumerate(_ERP_DOMAINS, start=1):
        for variant in (1, 2):
            tid = f"erpbench_{module}_{variant:02d}"
            tasks.append(
                BenchmarkTask(
                    task_id=tid,
                    instruction=f"[ERPNext/{module}] {goal} (case {variant}).",
                    domain=f"erp_bench:{module}",
                    initial_state_ref="erpnext_mariadb_clean",
                    time_limit_steps=25,
                    raw_config={
                        "module": module,
                        "mariadb_table": table,
                        "verification_mode": "delta+frame",
                        "variant": variant,
                    },
                    evaluation_spec={
                        "expected_token": f"ERP-{idx:02d}-{variant:02d}",
                        "mariadb_table": table,
                        "verification_mode": "delta+frame",
                    },
                )
            )
    return tasks


@dataclass
class ERPBenchConfig(ExternalBenchmarkConfig):
    upstream_repo: str = UPSTREAM_REPO
    mariadb_dsn: str = "mysql://root@127.0.0.1:3306/erpnext"
    verification_mode: str = "delta+frame"


class ERPBenchAdapter(SnapshotVerifiedExternalAdapter):
    """BenchmarkAdapter for Accenture/ERPBench (Docker ERPNext + MariaDB)."""

    benchmark_name = "erp_bench"

    def __init__(self, config: ERPBenchConfig | None = None, **kwargs) -> None:
        super().__init__(
            tasks=build_erp_bench_tasks(),
            config=config or ERPBenchConfig(),
            **kwargs,
        )


class ERPBenchEnvironment(ExternalBenchmarkEnvironment):
    def __init__(self, adapter: ERPBenchAdapter | None = None) -> None:
        super().__init__(adapter or ERPBenchAdapter())


__all__ = [
    "UPSTREAM_REPO",
    "build_erp_bench_tasks",
    "ERPBenchConfig",
    "ERPBenchAdapter",
    "ERPBenchEnvironment",
]
