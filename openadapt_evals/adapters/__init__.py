"""Benchmark adapters for evaluation infrastructure.

This module provides adapters for integrating various GUI benchmarks
with the evaluation framework:
- WAAAdapter: Windows Agent Arena (requires WAA repo)
- WAAMockAdapter: Mock adapter for testing (no Windows required)
- WAALiveAdapter: HTTP adapter for remote WAA server
- LocalAdapter: Local desktop automation (no VM required)
- ScrubMiddleware: PII scrubbing wrapper for any adapter

Available adapters:
    - BenchmarkAdapter: Abstract base class
    - StaticDatasetAdapter: For static trajectory datasets
    - WAAAdapter: Full WAA integration
    - WAAMockAdapter: Testing adapter
    - WAALiveAdapter: Remote HTTP adapter
    - LocalAdapter: Local desktop adapter
    - ScrubMiddleware: PII scrubbing middleware

Example:
    ```python
    from openadapt_evals.adapters import WAAMockAdapter, WAALiveAdapter
    from openadapt_evals.adapters import LocalAdapter, ScrubMiddleware

    # For local testing (no Windows VM)
    adapter = WAAMockAdapter(num_tasks=10)

    # For remote evaluation
    adapter = WAALiveAdapter(server_url="http://vm-ip:5000")

    # For local desktop with PII scrubbing
    adapter = ScrubMiddleware(LocalAdapter())
    ```
"""

from openadapt_evals.adapters.agent_ci import (
    AgentCIBenchAdapter,
    AgentCIBenchConfig,
    AgentCIBenchEnvironment,
)
from openadapt_evals.adapters.base import (
    BENCHMARK_ERROR_TYPES,
    BenchmarkAction,
    BenchmarkAdapter,
    BenchmarkObservation,
    BenchmarkResult,
    BenchmarkTask,
    EvaluationUnavailableError,
    StaticDatasetAdapter,
    UIElement,
    normalize_benchmark_result,
)
from openadapt_evals.adapters.continual_gui import (
    ContinualGUIAdapter,
    ContinualGUIConfig,
    ContinualGUIEnvironment,
)
from openadapt_evals.adapters.desktop_chaos import (
    DesktopChaosBenchAdapter,
    DesktopChaosBenchEnvironment,
    DesktopChaosConfig,
)
from openadapt_evals.adapters.erp_bench import (
    ERPBenchAdapter,
    ERPBenchConfig,
    ERPBenchEnvironment,
)
from openadapt_evals.adapters.health_admin import (
    HealthAdminBenchAdapter,
    HealthAdminBenchConfig,
    HealthAdminBenchEnvironment,
)
from openadapt_evals.adapters.local import LocalAdapter
from openadapt_evals.adapters.med_harness import (
    MedHarnessBenchAdapter,
    MedHarnessBenchConfig,
    MedHarnessBenchEnvironment,
)
from openadapt_evals.adapters.rl_env import (
    HealthStatus,
    ResetConfig,
    RLEnvironment,
    RolloutCollectionError,
    RolloutStep,
)
from openadapt_evals.adapters.scrub_middleware import ScrubMiddleware
from openadapt_evals.adapters.scuba_crm import (
    ScubaCRMAdapter,
    ScubaCRMConfig,
    ScubaCRMEnvironment,
)
from openadapt_evals.adapters.session_chaos import (
    EnterpriseSessionBenchAdapter,
    EnterpriseSessionBenchConfig,
    EnterpriseSessionBenchEnvironment,
)
from openadapt_evals.adapters.st_web import (
    STWebAgentBenchAdapter,
    STWebAgentBenchConfig,
    STWebAgentBenchEnvironment,
)
from openadapt_evals.adapters.verl_env import (
    WAADesktopEnv,
    generate_env_spec,
    register_in_vagen,
)
from openadapt_evals.adapters.waa import (
    SyntheticTaskError,
    WAAAdapter,
    WAAConfig,
    WAALiveAdapter,
    WAALiveConfig,
    WAAMockAdapter,
    is_real_waa_task_id,
    is_synthetic_task_id,
)
from openadapt_evals.adapters.windows_world import (
    WindowsWorldAdapter,
    WindowsWorldConfig,
    WindowsWorldEnvironment,
)
from openadapt_evals.adapters.wow_servicenow import (
    WoWServiceNowAdapter,
    WoWServiceNowConfig,
    WoWServiceNowEnvironment,
)

__all__ = [
    # Base classes
    "BenchmarkAdapter",
    "BenchmarkTask",
    "BenchmarkObservation",
    "BenchmarkAction",
    "BenchmarkResult",
    "BENCHMARK_ERROR_TYPES",
    "normalize_benchmark_result",
    "EvaluationUnavailableError",
    "StaticDatasetAdapter",
    "UIElement",
    # Local adapter
    "LocalAdapter",
    # Scrubbing middleware
    "ScrubMiddleware",
    # RL environment
    "RLEnvironment",
    "ResetConfig",
    "RolloutStep",
    "RolloutCollectionError",
    "HealthStatus",
    # WAA adapters
    "WAAAdapter",
    "WAAConfig",
    "WAAMockAdapter",
    "WAALiveAdapter",
    "WAALiveConfig",
    # verl-agent / VAGEN integration
    "WAADesktopEnv",
    "register_in_vagen",
    "generate_env_spec",
    # Task ID validation
    "SyntheticTaskError",
    "is_real_waa_task_id",
    "is_synthetic_task_id",
    # Custom chaos benchmarks
    "EnterpriseSessionBenchAdapter",
    "EnterpriseSessionBenchConfig",
    "EnterpriseSessionBenchEnvironment",
    "DesktopChaosBenchAdapter",
    "DesktopChaosConfig",
    "DesktopChaosBenchEnvironment",
    # Tier 1 & Tier 2 external adapters
    "ERPBenchAdapter",
    "ERPBenchConfig",
    "ERPBenchEnvironment",
    "HealthAdminBenchAdapter",
    "HealthAdminBenchConfig",
    "HealthAdminBenchEnvironment",
    "MedHarnessBenchAdapter",
    "MedHarnessBenchConfig",
    "MedHarnessBenchEnvironment",
    "AgentCIBenchAdapter",
    "AgentCIBenchConfig",
    "AgentCIBenchEnvironment",
    "STWebAgentBenchAdapter",
    "STWebAgentBenchConfig",
    "STWebAgentBenchEnvironment",
    "ContinualGUIAdapter",
    "ContinualGUIConfig",
    "ContinualGUIEnvironment",
    "WindowsWorldAdapter",
    "WindowsWorldConfig",
    "WindowsWorldEnvironment",
    "ScubaCRMAdapter",
    "ScubaCRMConfig",
    "ScubaCRMEnvironment",
    "WoWServiceNowAdapter",
    "WoWServiceNowConfig",
    "WoWServiceNowEnvironment",
]
