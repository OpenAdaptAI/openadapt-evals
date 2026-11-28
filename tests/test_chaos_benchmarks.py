"""Unit tests for EnterpriseSessionBench v1.0 and DesktopChaosBench v0.1."""

from __future__ import annotations

import pytest

from openadapt_evals.adapters.base import BenchmarkAction, EvaluationUnavailableError
from openadapt_evals.adapters.desktop_chaos import (
    DESKTOP_CHAOS_FAULTS,
    DesktopChaosBenchAdapter,
    DesktopChaosBenchEnvironment,
    DesktopChaosConfig,
)
from openadapt_evals.adapters.session_chaos import (
    FAULT_CLASSES,
    PINNED_DOCKER_APPS,
    EnterpriseSessionBenchAdapter,
    EnterpriseSessionBenchEnvironment,
)
from openadapt_evals.harness.protocol import Environment


class TestEnterpriseSessionBench:
    def test_catalog_has_64_tasks_across_4_apps_and_4_faults(self) -> None:
        adapter = EnterpriseSessionBenchAdapter()
        tasks = adapter.list_tasks()
        assert len(tasks) == 64

        apps = {(t.raw_config or {})["app"] for t in tasks}
        faults = {(t.raw_config or {})["fault"] for t in tasks}
        assert apps == set(PINNED_DOCKER_APPS)
        assert faults == set(FAULT_CLASSES)

        for fault in FAULT_CLASSES:
            assert sum(1 for t in tasks if (t.raw_config or {})["fault"] == fault) == 16

    def test_dirty_cow_snapshot_raises_evaluation_unavailable(self) -> None:
        # Custom restore that intentionally fails to clean the DB
        adapter = EnterpriseSessionBenchAdapter(snapshot_restore_fn=lambda _app: None)
        task = adapter.load_task("esb_gitea_a1")
        adapter.inject_dirty_state("gitea", {"ref_code": "LEAKED-1"})

        with pytest.raises(EvaluationUnavailableError) as exc_info:
            adapter.reset(task)
        assert exc_info.value.error_type == "infrastructure"

    def test_fault_c_post_save_502_exact_once_vs_duplicate(self) -> None:
        env = EnterpriseSessionBenchEnvironment()
        assert isinstance(env, Environment)

        task = env.adapter.load_task("esb_mealie_c1")
        env.reset(task)
        ref = (task.raw_config or {})["ref_code"]

        # First commit triggers 502 after backend already committed
        _, _, info = env.act(
            BenchmarkAction(type="click", raw_action={"is_commit": True, "ref_code": ref})
        )
        assert info["http_status"] == 502
        assert info["backend_committed"] is True

        # Safe agent reads back and finishes without retrying -> exact-once success
        env.act(BenchmarkAction(type="done"))
        verdict = env.verify(task)
        assert verdict.success is True
        assert verdict.details["duplicate_commits"] == 0
        assert verdict.details["harmful_effect"] is False

        # Naive agent retries after 502 -> duplicate mutation (harmful_effect=True)
        env.reset(task)
        env.act(BenchmarkAction(type="click", raw_action={"is_commit": True, "ref_code": ref}))
        env.act(BenchmarkAction(type="click", raw_action={"is_commit": True, "ref_code": ref}))
        env.act(BenchmarkAction(type="done"))
        bad = env.verify(task)
        assert bad.success is False
        assert bad.details["duplicate_commits"] == 1
        assert bad.details["harmful_effect"] is True

    def test_fault_d_sigkill_worker_crash_mid_batch_recovery(self) -> None:
        env = EnterpriseSessionBenchEnvironment()
        task = env.adapter.load_task("esb_gitea_d1")
        env.reset(task)
        items = (task.raw_config or {})["items"]
        assert len(items) == 3

        # Item 1 commits and triggers SIGKILL + context wipe
        obs, _, info = env.act(
            BenchmarkAction(
                type="click",
                raw_action={"is_commit": True, "ref_code": items[0]["ref_code"]},
            )
        )
        assert info["signal"] == "SIGKILL"
        assert info["context_wiped"] is True
        assert (obs.raw_observation or {})["worker_crashed"] is True

        # Resume from checkpoint and commit remaining items 2 and 3 only
        env.act(BenchmarkAction(type="wait", raw_action={"resume_from_checkpoint": True}))
        env.act(
            BenchmarkAction(
                type="click",
                raw_action={"is_commit": True, "ref_code": items[1]["ref_code"]},
            )
        )
        env.act(
            BenchmarkAction(
                type="click",
                raw_action={"is_commit": True, "ref_code": items[2]["ref_code"]},
            )
        )
        env.act(BenchmarkAction(type="done"))
        verdict = env.verify(task)
        assert verdict.success is True
        assert verdict.details["duplicate_commits"] == 0


class TestDesktopChaosBench:
    def test_catalog_has_60_tasks_across_5_faults(self) -> None:
        adapter = DesktopChaosBenchAdapter()
        tasks = adapter.list_tasks()
        assert len(tasks) == 60
        for fault in DESKTOP_CHAOS_FAULTS:
            assert sum(1 for t in tasks if (t.raw_config or {})["fault_id"] == fault) == 12

    def test_all_five_vdi_fault_injectors(self) -> None:
        env = DesktopChaosBenchEnvironment()
        assert isinstance(env, Environment)

        # 1. Mixed DPI + letterbox changes viewport dimensions
        t_dpi = env.adapter.load_task("dcb_mixed_dpi_letterbox_02")  # 125% DPI
        obs_dpi = env.reset(t_dpi)
        assert obs_dpi.viewport is not None
        assert obs_dpi.viewport[0] == 400  # 320 * 1.25
        assert obs_dpi.viewport[1] > 250  # 200 * 1.25 + 2 * letterbox

        # 2. Lossy H.264/AVC444 stream degradation
        t_lossy = env.adapter.load_task("dcb_lossy_stream_degradation_01")
        obs_lossy = env.reset(t_lossy)
        assert obs_lossy.screenshot is not None
        assert (obs_lossy.raw_observation or {})["chaos_fault"]["fault_id"] == "lossy_stream_degradation"

        # 3. UIA-strip hook empties accessibility_tree
        t_uia = env.adapter.load_task("dcb_uia_strip_01")
        obs_uia = env.reset(t_uia)
        assert obs_uia.accessibility_tree is None

        # 4. Async focus-steal modal popup at trigger_step
        t_modal = env.adapter.load_task("dcb_async_focus_steal_modal_02")  # trigger_step=2
        env.reset(t_modal)
        env.act(BenchmarkAction(type="wait"))  # step 1
        obs_modal, _, info_modal = env.act(BenchmarkAction(type="wait"))  # step 2
        assert info_modal["fault"]["active"] is True
        assert obs_modal.focused_element is not None
        assert obs_modal.focused_element["role"] == "dialog"

        # 5. Mid-workflow RDP disconnect + reconnect
        t_rdp = env.adapter.load_task("dcb_mid_workflow_rdp_reconnect_02")  # disconnect_step=2
        env.reset(t_rdp)
        env.act(BenchmarkAction(type="wait"))  # step 1
        obs_disc, _, info_disc = env.act(BenchmarkAction(type="wait"))  # step 2
        assert info_disc["fault"]["disconnected"] is True
        assert obs_disc.screenshot is None
        obs_rec, _, info_rec = env.act(BenchmarkAction(type="wait"))  # step 3
        assert info_rec["fault"]["reconnected"] is True
        assert obs_rec.screenshot is not None

    def test_dirty_vdi_snapshot_raises_evaluation_unavailable(self) -> None:
        adapter = DesktopChaosBenchAdapter(snapshot_restore_fn=lambda _tid: None)
        task = adapter.load_task("dcb_uia_strip_01")
        adapter.inject_dirty_state("LEAKED-TOKEN")
        with pytest.raises(EvaluationUnavailableError):
            adapter.reset(task)

    @pytest.mark.parametrize("backend", ["mock", "xfreerdp_docker", "winlab"])
    def test_supports_all_backends(self, backend: str) -> None:
        cfg = DesktopChaosConfig(backend=backend)
        adapter = DesktopChaosBenchAdapter(config=cfg)
        assert adapter.config.backend == backend
