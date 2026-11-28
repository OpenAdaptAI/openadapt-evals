"""DesktopChaosBench v0.1 (N = 60) adapter, fault injectors, and environment."""

from openadapt_evals.adapters.desktop_chaos.adapter import (
    SUPPORTED_BACKENDS,
    DesktopChaosBenchAdapter,
    DesktopChaosBenchEnvironment,
    DesktopChaosConfig,
)
from openadapt_evals.adapters.desktop_chaos.faults import (
    BASE_CANVAS_HEIGHT,
    BASE_CANVAS_WIDTH,
    BASE_DISMISS_BOX,
    BASE_SAVE_BOX,
    VALID_DPI_SCALES,
    AsyncFocusStealModalFault,
    DesktopChaosFault,
    LossyStreamDegradationFault,
    MidWorkflowRdpReconnectFault,
    MixedDpiLetterboxFault,
    UiaStripFault,
    build_fault_injector,
)
from openadapt_evals.adapters.desktop_chaos.tasks import (
    DESKTOP_CHAOS_FAULTS,
    build_desktop_chaos_tasks,
)

__all__ = [
    "SUPPORTED_BACKENDS",
    "VALID_DPI_SCALES",
    "BASE_CANVAS_WIDTH",
    "BASE_CANVAS_HEIGHT",
    "BASE_SAVE_BOX",
    "BASE_DISMISS_BOX",
    "DESKTOP_CHAOS_FAULTS",
    "DesktopChaosFault",
    "MixedDpiLetterboxFault",
    "LossyStreamDegradationFault",
    "UiaStripFault",
    "AsyncFocusStealModalFault",
    "MidWorkflowRdpReconnectFault",
    "build_fault_injector",
    "build_desktop_chaos_tasks",
    "DesktopChaosConfig",
    "DesktopChaosBenchAdapter",
    "DesktopChaosBenchEnvironment",
]
