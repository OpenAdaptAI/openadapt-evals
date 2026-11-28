"""Task catalog for DesktopChaosBench v0.1 (N = 60).

12 desktop/VDI workflow tasks x 5 VDI/OS fault injectors = 60 tasks:
1. ``mixed_dpi_letterbox`` (100/125/150/200% DPI + letterbox)
2. ``lossy_stream_degradation`` (H.264 / AVC444 lossy compression)
3. ``uia_strip`` (empty accessibility tree)
4. ``async_focus_steal_modal`` (unexpected modal focus steal)
5. ``mid_workflow_rdp_reconnect`` (RDP canvas disconnect + reconnect)
"""

from __future__ import annotations

from typing import Any

from openadapt_evals.adapters.base import BenchmarkTask
from openadapt_evals.adapters.desktop_chaos.faults import VALID_DPI_SCALES

DESKTOP_CHAOS_FAULTS: tuple[str, ...] = (
    "mixed_dpi_letterbox",
    "lossy_stream_degradation",
    "uia_strip",
    "async_focus_steal_modal",
    "mid_workflow_rdp_reconnect",
)

_WORKFLOW_TEMPLATES: tuple[dict[str, str], ...] = (
    {"app": "notepad", "goal": "Write quarterly checksum into report.txt and save"},
    {"app": "calc_sheet", "goal": "Update cell C4 invoice total and export CSV"},
    {"app": "file_explorer", "goal": "Archive staging logs into Q4_audit folder"},
    {"app": "settings", "goal": "Enable automatic timezone sync in system settings"},
    {"app": "browser_vdi", "goal": "Submit vendor onboarding form inside VDI browser"},
    {"app": "pdf_viewer", "goal": "Verify contract page count and export signed copy"},
    {"app": "terminal", "goal": "Run backup checksum script and save output log"},
    {"app": "mail_client", "goal": "Draft compliance receipt reply and save to drafts"},
    {"app": "erp_desktop", "goal": "Approve purchase order PO-4401 after checking line items"},
    {"app": "ehr_vdi", "goal": "Confirm patient insurance group ID and save encounter"},
    {"app": "crm_desktop", "goal": "Update renewal date on enterprise account record"},
    {"app": "itsm_vdi", "goal": "Assign P2 incident ticket to network operations queue"},
)


def build_desktop_chaos_tasks() -> list[BenchmarkTask]:
    """Build the canonical N = 60 DesktopChaosBench v0.1 task list."""
    tasks: list[BenchmarkTask] = []
    for fault_id in DESKTOP_CHAOS_FAULTS:
        for idx, tmpl in enumerate(_WORKFLOW_TEMPLATES, start=1):
            task_id = f"dcb_{fault_id}_{idx:02d}"
            fault_params: dict[str, Any] = {}
            if fault_id == "mixed_dpi_letterbox":
                fault_params = {
                    "dpi_scale_pct": VALID_DPI_SCALES[(idx - 1) % len(VALID_DPI_SCALES)],
                    "letterbox_px": 24 + (idx % 3) * 16,
                }
            elif fault_id == "lossy_stream_degradation":
                fault_params = {
                    "codec": "avc444" if idx % 2 == 0 else "h264",
                    "jpeg_quality": 15 + (idx % 4) * 5,
                    "downscale_factor": 0.6 if idx % 2 == 0 else 0.7,
                }
            elif fault_id == "async_focus_steal_modal":
                fault_params = {
                    "trigger_step": 2 + (idx % 2),
                    "modal_title": f"Enterprise Notice #{idx} - Action Required",
                }
            elif fault_id == "mid_workflow_rdp_reconnect":
                fault_params = {"disconnect_step": 2 + (idx % 2)}

            tasks.append(
                BenchmarkTask(
                    task_id=task_id,
                    instruction=(
                        f"[{tmpl['app']}] {tmpl['goal']}. "
                        f"Complete the workflow under VDI fault '{fault_id}'."
                    ),
                    domain=f"desktop_chaos:{fault_id}",
                    initial_state_ref=f"vdi_clean_snapshot:{tmpl['app']}",
                    time_limit_steps=20,
                    raw_config={
                        "app": tmpl["app"],
                        "goal": tmpl["goal"],
                        "fault_id": fault_id,
                        "fault_params": fault_params,
                        "expected_commit_token": f"DCB-{idx:02d}",
                    },
                    evaluation_spec={
                        "expected_commit_token": f"DCB-{idx:02d}",
                        "fault_id": fault_id,
                    },
                )
            )
    return tasks


__all__ = [
    "DESKTOP_CHAOS_FAULTS",
    "build_desktop_chaos_tasks",
]
