"""PRISM-Desktop: Multifactorial variation, integrity, and statistical evaluation for desktop CUAs.

Implements the five PRISM design principles from "Computer Use at the Edge of the
Statistical Precipice" (arXiv:2605.08261) for real desktop and enterprise applications:

- Privileged / dual verification (supervisor independent-session reopen + optional lab oracle)
- Realistic environments (real open-source desktop and self-hosted enterprise apps)
- Integrity-checked configurations (offline placeholder resolution, feasibility, triviality)
- Sandboxed execution (Colab zero-KVM parallel Xvfb desktops + cross-OS lab adapters)
- Multifactorial variability (instance params, data profiles, display/theme/DPI, initial UI state)
"""

from openadapt_evals.prism.action_diff import ActionDiffResult, compute_action_diff_roi
from openadapt_evals.prism.wrapper import (
    EvaluationUnavailableError,
    ObservationChannelConfig,
    PRISMPerturbationConfig,
    PRISMWrapper,
    SnapshotGuard,
)
from openadapt_evals.prism.integrity import (
    IntegrityReport,
    check_feasibility,
    check_non_trivial,
    compile_verified_space,
    resolve_placeholders,
    sample_configurations,
)
from openadapt_evals.prism.replay import (
    BlindReplayPolicy,
    ReplayAuditReport,
    run_replay_audit,
)
from openadapt_evals.prism.schema import (
    AppPack,
    Constraint,
    DataProfile,
    DesktopStateConfig,
    DisplayThemeConfig,
    ResolvedConfig,
    ScenarioInstance,
    ScenarioTemplate,
    load_all_packs,
)
from openadapt_evals.prism.stats import (
    AxisSensitivity,
    BootstrapSummary,
    RolloutRecord,
    WilsonInterval,
    hierarchical_bootstrap,
    variability_mad,
    wilson_interval,
)
from openadapt_evals.prism.live_executor import (
    GUIAction,
    X11ActionDriver,
    verify_independent_reopen,
)
from openadapt_evals.prism.local_webapp import LocalSQLiteWebApp
from openadapt_evals.prism.reference_solvers import execute_reference_solution
from openadapt_evals.prism.runner import (
    SweepSummary,
    reference_solver_executor,
    run_prism_sweep,
)
from openadapt_evals.prism.seeders import materialize_profile_artifacts
from openadapt_evals.prism.vlm_runner import (
    LocalVLMConfig,
    parse_vlm_action,
    run_live_vlm_episode,
    select_qwen_model_for_vram,
)
from openadapt_evals.prism.verifier import (
    DualVerificationResult,
    evaluate_dual_verification,
    to_meta_metrics_row,
)

__all__ = [
    "AppPack",
    "AxisSensitivity",
    "BlindReplayPolicy",
    "BootstrapSummary",
    "Constraint",
    "DataProfile",
    "DesktopStateConfig",
    "DisplayThemeConfig",
    "DualVerificationResult",
    "IntegrityReport",
    "ReplayAuditReport",
    "ResolvedConfig",
    "RolloutRecord",
    "ScenarioInstance",
    "ScenarioTemplate",
    "WilsonInterval",
    "check_feasibility",
    "check_non_trivial",
    "compile_verified_space",
    "evaluate_dual_verification",
    "hierarchical_bootstrap",
    "resolve_placeholders",
    "run_replay_audit",
    "to_meta_metrics_row",
    "variability_mad",
    "wilson_interval",
]
