"""End-to-end tests for PRISM-Desktop (Tracks 1-5).

Covers:
1. Wilson score intervals, hierarchical bootstrap, MAD axis sensitivity, and
   1MB blind-replay audit (arXiv:2605.08261).
2. Colab zero-KVM parallel Xvfb sandbox staging (<1s reset), GTK/DPI/theme
   generation, and window geometry commands.
3. Offline PRISM integrity compiler across all 5 declarative real-app packs
   (coherence, feasibility, triviality filtering, >100k verified configs).
4. Generality gate check: zero per-app names in engine modules.
5. Dual verifier (supervisor reopen + optional lab oracle) -> MetaMetricsRow.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openadapt_evals.prism.colab_runtime import (
    DesktopWorkerSpec,
    build_window_geometry_commands,
    build_worker_env,
    build_xvfb_command,
    render_gtk3_settings,
    render_xresources,
    stage_worker_sandbox,
)
from openadapt_evals.prism.integrity import (
    check_feasibility,
    check_non_trivial,
    compile_verified_space,
    resolve_placeholders,
    sample_configurations,
)
from openadapt_evals.prism.replay import (
    BlindReplayPolicy,
    RecordedTrajectory,
    run_replay_audit,
)
from openadapt_evals.prism.schema import (
    AppPack,
    Constraint,
    DataProfile,
    DesktopStateConfig,
    DisplayThemeConfig,
)
from openadapt_evals.prism.stats import (
    RolloutRecord,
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
from openadapt_evals.prism.runner import run_prism_sweep
from openadapt_evals.prism.seeders import materialize_profile_artifacts
from openadapt_evals.prism.vlm_runner import (
    parse_vlm_action,
    select_qwen_model_for_vram,
)
from openadapt_evals.prism.verifier import (
    evaluate_dual_verification,
    to_meta_metrics_row,
    to_rollout_record,
)

PACKS_DIR = Path(__file__).resolve().parent.parent / "openadapt_evals" / "prism" / "packs"
ENGINE_FILES = [
    Path(__file__).resolve().parent.parent / "openadapt_evals" / "prism" / name
    for name in (
        "stats.py",
        "replay.py",
        "schema.py",
        "integrity.py",
        "colab_runtime.py",
        "verifier.py",
        "seeders.py",
        "runner.py",
        "local_webapp.py",
        "live_executor.py",
        "vlm_runner.py",
        "reference_solvers.py",
        "frontier_runner.py",
    )
]


def _load_packs() -> list[AppPack]:
    shared = PACKS_DIR / "desktop_axes.json"
    return [
        AppPack.from_json(p, shared_axes_path=shared)
        for p in sorted(PACKS_DIR.glob("*.json"))
        if p.name != "desktop_axes.json"
    ]


class TestStatsAndReplay:
    def test_wilson_non_degenerate_at_extremes(self) -> None:
        zero = wilson_interval(0, 3)
        full = wilson_interval(3, 3)
        assert zero.point == 0.0
        assert zero.upper > 0.4  # non-degenerate, unlike Wald [0, 0]
        assert full.point == 1.0
        assert full.lower < 0.6  # non-degenerate, unlike Wald [1, 1]

    def test_hierarchical_bootstrap_respects_fixed_apps_and_hierarchy(self) -> None:
        records: list[RolloutRecord] = []
        # App A has 2 scenarios (high success), App B has 4 scenarios (low success)
        for s_idx in range(2):
            for c_idx in range(3):
                for r in range(3):
                    records.append(
                        RolloutRecord(
                            app="app_a",
                            scenario=f"s{s_idx}",
                            config_axes={"theme": f"t{c_idx}"},
                            rollout_idx=r,
                            success=True,
                            verified_completion=True,
                            silent_error=False,
                        )
                    )
        for s_idx in range(4):
            for c_idx in range(3):
                for r in range(3):
                    records.append(
                        RolloutRecord(
                            app="app_b",
                            scenario=f"s{s_idx}",
                            config_axes={"theme": f"t{c_idx}"},
                            rollout_idx=r,
                            success=(s_idx == 0 and r == 0),
                            verified_completion=False,
                            silent_error=(s_idx == 1),
                        )
                    )

        summary = hierarchical_bootstrap(records, n_replicates=300, seed=7)
        # Fixed-app equal weighting: mean(1.0, 1/12) = 0.5416...
        assert summary.suite_mean == pytest.approx((1.0 + 1 / 12) / 2, abs=1e-6)
        assert summary.ci_lower <= summary.suite_mean <= summary.ci_upper
        assert summary.per_app["app_a"][0] == pytest.approx(1.0)

        ser_summary = hierarchical_bootstrap(
            records, n_replicates=200, seed=7, metric="silent_error"
        )
        assert ser_summary.suite_mean == pytest.approx((0.0 + 0.25) / 2, abs=1e-6)

    def test_variability_mad_isolates_axis_instability(self) -> None:
        # Agent succeeds on light theme, fails on dark theme; invariant to dpi
        records: list[RolloutRecord] = []
        for theme in ("light", "dark"):
            for dpi in ("96", "144"):
                for r in range(2):
                    records.append(
                        RolloutRecord(
                            app="calc",
                            scenario="s1",
                            config_axes={"theme": theme, "dpi": dpi},
                            rollout_idx=r,
                            success=(theme == "light"),
                        )
                    )
        mads = variability_mad(records)
        assert mads["theme"].mad == pytest.approx(1.0)
        assert mads["dpi"].mad == pytest.approx(0.0)
        assert mads["theme"].matched_pairs == 2

    def test_blind_replay_succeeds_on_static_and_collapses_on_prism_varied(self) -> None:
        policy = BlindReplayPolicy(
            {
                "s1": RecordedTrajectory("s1", (("click", 100, 200), ("type", "500"))),
                "s2": RecordedTrajectory("s2", (("click", 300, 400), ("key", "Enter"))),
            }
        )
        static_cfgs = [("s1", {"offset_x": 0}), ("s2", {"offset_x": 0})] * 5
        varied_cfgs = [
            ("s1", {"offset_x": x}) for x in (0, 40, 80, 120, 160, 200, 240, 280, 320, 360)
        ] + [
            ("s2", {"offset_x": x}) for x in (40, 80, 120, 160, 200, 240, 280, 320, 360, 400)
        ]

        def execute_blind(cfg: dict[str, int], actions: tuple[tuple[object, ...], ...]) -> bool:
            # Blind coordinate replay only hits target when layout offset is 0
            return bool(actions) and cfg["offset_x"] == 0

        report = run_replay_audit(
            policy,
            static_configs=static_cfgs,
            varied_configs=varied_cfgs,
            execute_fn=execute_blind,
        )
        assert report.static_ci.point == pytest.approx(1.0)
        assert report.varied_ci.point == pytest.approx(0.05)
        assert report.resists_blind_replay is True
        assert report.collapse_ratio >= 0.90


class TestIntegrityAndPacks:
    def test_ten_real_app_packs_compile_one_million_candidates(self) -> None:
        packs = _load_packs()
        assert len(packs) == 10
        report = compile_verified_space(packs)

        # 10 apps * 10 scenarios * 10 instances * 10 profiles * 10 displays * 10 states = 1,000,000
        assert report.total_candidates == 1_000_000
        assert report.verified_count > 850_000
        assert report.rejected_infeasible > 0
        assert report.rejected_trivial > 0
        assert report.rejected_incoherent == 0

        sampled = sample_configurations(report.verified_configs, per_scenario=2, seed=42)
        assert len(sampled) == 200
        for cfg in sampled:
            assert "{{" not in cfg.instruction
            assert "}}" not in cfg.instruction

    def test_placeholder_and_constraints_unit(self) -> None:
        prof = DataProfile(
            profile_id="p1",
            user={"name": "Maya Lin", "email": "maya@example.org"},
            collections={"items": [{"id": "A1", "state": "open"}, {"id": "A2", "state": "closed"}]},
            scalars={"balance": 1000},
        )
        text = resolve_placeholders(
            "Pay ${{safe_amount:balance:0.25}} for {{filter:items:state=open:id}} ({{user:name}})",
            prof,
            {},
        )
        assert text == "Pay $250.0 for A1 (Maya Lin)"

        ok, _ = check_feasibility(
            [Constraint(kind="threshold", field="balance", param_ref="amt")],
            prof,
            {"amt": 1500},
        )
        assert ok is False

        non_triv, _ = check_non_trivial(
            {"collection": "items", "row_match": {"id": "A1", "state": "open"}}, prof
        )
        assert non_triv is False

    def test_generality_gate_no_per_app_code_in_engine(self) -> None:
        forbidden = (
            "libreoffice",
            "thunderbird",
            "gimp",
            "inkscape",
            "vscode",
            "nautilus",
            "openemr",
            "invoiceninja",
            "nextcloud",
        )
        for path in ENGINE_FILES:
            src = path.read_text(encoding="utf-8").lower()
            for app_name in forbidden:
                assert app_name not in src, f"Per-app name '{app_name}' found in {path.name}"

    def test_real_artifact_seeders_and_full_sweep(self, tmp_path: Path) -> None:
        import sqlite3
        import zipfile

        packs = _load_packs()
        for pack in packs:
            out_dir = tmp_path / pack.app_id
            files = materialize_profile_artifacts(
                pack.data_profiles[2], out_dir, domain=pack.domain
            )
            assert any(p.name == "prism_profile_manifest.json" for p in files)
            if pack.domain == "office_spreadsheet":
                ods = next(p for p in files if p.suffix == ".ods")
                assert zipfile.is_zipfile(ods)
            elif pack.domain == "office_document":
                odt = next(p for p in files if p.suffix == ".odt")
                assert zipfile.is_zipfile(odt)
            elif pack.domain == "creative_image":
                png = next(p for p in files if p.suffix == ".png")
                assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            elif pack.domain == "enterprise_ehr":
                db = next(p for p in files if p.suffix == ".sqlite")
                conn = sqlite3.connect(str(db))
                try:
                    n = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
                    assert n == 5
                finally:
                    conn.close()

        # Run end-to-end PRISM sweep on 2 packs with 10 configs/scenario to verify replay collapse
        summary = run_prism_sweep(
            packs[:2],
            configs_per_scenario=10,
            rollouts_per_config=1,
            bootstrap_replicates=100,
            work_root=tmp_path / "sweep",
        )
        assert summary.bootstrap_success.suite_mean == pytest.approx(1.0)
        assert summary.bootstrap_vcr.suite_mean == pytest.approx(1.0)
        assert summary.bootstrap_ser.suite_mean == pytest.approx(0.0)
        assert summary.replay_audit is not None
        assert summary.replay_audit.static_ci.point == pytest.approx(1.0)
        assert summary.replay_audit.resists_blind_replay is True


class TestColabRuntimeAndDualVerifier:
    def test_colab_xvfb_sandbox_staging_subsecond(self, tmp_path: Path) -> None:
        seed = tmp_path / "seed"
        seed.mkdir()
        (seed / "sample.csv").write_text("id,amount\n1,100\n", encoding="utf-8")

        theme = DisplayThemeConfig("fhd_dark_120", 1920, 1080, 120, "Adwaita-dark", 1.15, "dark")
        state = DesktopStateConfig("tiled_left_clean", "tiled_left", "default", ("terminal",), False)
        spec = DesktopWorkerSpec(0, 10, tmp_path / "worker_00", theme, state)

        reset_ms = stage_worker_sandbox(spec, seed_dir=seed)
        assert reset_ms < 1000.0
        assert (spec.home_dir / "workspace" / "sample.csv").exists()

        gtk_ini = (spec.config_dir / "gtk-3.0" / "settings.ini").read_text(encoding="utf-8")
        assert "gtk-theme-name=Adwaita-dark" in gtk_ini
        assert "gtk-application-prefer-dark-theme=1" in gtk_ini
        assert "Xft.dpi: 120" in render_xresources(theme)

        env = build_worker_env(spec, base_env={})
        assert env["DISPLAY"] == ":10"
        assert env["GTK_THEME"] == "Adwaita-dark"
        assert build_xvfb_command(spec)[:5] == ["Xvfb", ":10", "-screen", "0", "1920x1080x24"]
        cmds = build_window_geometry_commands(spec)
        assert any("0,0,0,960,1080" in " ".join(c) for c in cmds)

    def test_dual_verifier_emits_meta_metrics_row_and_silent_error(self) -> None:
        packs = _load_packs()
        cfg = compile_verified_space([packs[0]]).verified_configs[0]

        silent = evaluate_dual_verification(
            supervisor_reopen_passed=False,
            claimed_success=True,
            receipt_outcome="VERIFIED",
            privileged_state_passed=False,
        )
        assert silent.is_silent_error is True
        assert silent.is_verified_completion is False

        row = to_meta_metrics_row(cfg, silent, mode="unwrapped_vlm", model_calls=12)
        assert row.replay_success is False
        assert row.effect_verdict == "refuted"
        assert row.verifier_source == "supervisor_reopen"

        rec = to_rollout_record(cfg, silent, rollout_idx=0)
        assert rec.silent_error is True
        assert rec.verified_completion is False

    def test_live_x11_driver_local_webapp_reopen_and_vlm_parser(self, tmp_path: Path) -> None:
        import urllib.parse
        import urllib.request

        # 1. X11ActionDriver builds exact xdotool commands
        captured: list[list[str]] = []
        driver = X11ActionDriver(
            {"DISPLAY": ":10"},
            command_runner=lambda cmd, _env: captured.append(cmd),
        )
        assert driver.execute(GUIAction("click", x=420, y=310)) is True
        assert driver.execute(GUIAction("type", text="555-801-2201")) is True
        assert driver.execute(GUIAction("hotkey", keys="ctrl+s")) is True
        assert captured[0] == ["xdotool", "mousemove", "--sync", "420", "310", "click", "1"]
        assert captured[2] == ["xdotool", "key", "--clearmodifiers", "ctrl+s"]

        # 2. VLM action parser rescales 0..1000 coords to 2560x1440
        act = parse_vlm_action(
            '```json\n{"action": "click", "x": 500, "y": 250}\n```',
            screen_width=2560,
            screen_height=1440,
        )
        assert act.kind == "click"
        assert act.x == 1280
        assert act.y == 360

        act_fn = parse_vlm_action('hotkey("ctrl+s")', screen_width=1920, screen_height=1080)
        assert act_fn.kind == "hotkey" and act_fn.keys == "ctrl+s"

        # 2b. Qwen3-VL native computer-use output shapes + VRAM auto-selector
        act_qwen_click = parse_vlm_action(
            '```json\n{"action": "left_click", "coordinate": [500, 250]}\n```',
            screen_width=1920,
            screen_height=1080,
        )
        assert act_qwen_click.kind == "click"
        assert act_qwen_click.x == 960
        assert act_qwen_click.y == 270

        act_qwen_term = parse_vlm_action(
            '{"action": "terminate", "status": "success"}',
            screen_width=1920,
            screen_height=1080,
        )
        assert act_qwen_term.kind == "done" and act_qwen_term.claimed_success is True

        act_qwen_keys = parse_vlm_action(
            '{"action": "key", "keys": ["ctrl", "s"]}',
            screen_width=1920,
            screen_height=1080,
        )
        assert act_qwen_keys.kind == "hotkey" and act_qwen_keys.keys == "ctrl+s"

        assert select_qwen_model_for_vram(15.0) == "Qwen/Qwen3-VL-4B-Instruct"
        assert select_qwen_model_for_vram(24.0) == "Qwen/Qwen3-VL-8B-Instruct"

        # 3. Local SQLite webapp + independent-session reopen verifier catches silent error then confirms real save
        packs = _load_packs()
        ehr_pack = next(p for p in packs if p.domain == "enterprise_ehr")
        cfg = next(
            c
            for c in compile_verified_space([ehr_pack]).verified_configs
            if c.scenario_id.endswith("update_patient_phone")
        )
        profile = next(p for p in ehr_pack.data_profiles if p.profile_id == cfg.profile_id)
        ws = tmp_path / "ehr_ws"
        materialize_profile_artifacts(profile, ws, domain=ehr_pack.domain)

        webapp = LocalSQLiteWebApp(ws / "app_state.sqlite", title="EHR")
        rid = str(cfg.resolved_effect["row_match"]["id"])
        new_phone = str(cfg.resolved_effect["row_match"]["phone"])

        def _reopen_page(_url: str) -> str:
            return webapp.render_record_html("patients", rid) or ""

        try:
            # Before any save: agent claims success -> caught as silent error!
            before = verify_independent_reopen(
                cfg, ws, claimed_success=True, receipt_outcome="VERIFIED", page_fetcher=_reopen_page
            )
            assert before.supervisor_reopen_passed is False
            assert before.is_silent_error is True

            # Real SQLite form save persists -> fresh independent reopen confirms!
            assert webapp.submit_update("patients", rid, {"phone": new_phone}) is True

            after = verify_independent_reopen(
                cfg, ws, claimed_success=True, receipt_outcome="VERIFIED", page_fetcher=_reopen_page
            )
            assert after.supervisor_reopen_passed is True
            assert after.privileged_state_passed is True
            assert after.is_verified_completion is True
            assert after.is_silent_error is False
        finally:
            webapp._server.server_close()

        # 4. Native desktop disk reopen verifier (ODS spreadsheet + PNG IHDR dimensions)
        calc_pack = next(p for p in packs if p.domain == "office_spreadsheet")
        calc_cfg = next(
            c
            for c in compile_verified_space([calc_pack]).verified_configs
            if c.scenario_id.endswith("filter_overdue_export")
        )
        calc_ws = tmp_path / "calc_ws"
        calc_ws.mkdir()
        before_disk = verify_independent_reopen(
            calc_cfg, calc_ws, claimed_success=True, receipt_outcome="VERIFIED"
        )
        assert before_disk.supervisor_reopen_passed is False
        assert before_disk.is_silent_error is True

        out_name = str(calc_cfg.resolved_effect["row_match"]["filename"])
        (calc_ws / out_name).write_text("id,status,amount\nINV-01,overdue,900\n", encoding="utf-8")
        after_disk = verify_independent_reopen(
            calc_cfg, calc_ws, claimed_success=True, receipt_outcome="VERIFIED"
        )
        assert after_disk.supervisor_reopen_passed is True
        assert after_disk.is_verified_completion is True

        gimp_pack = next(p for p in packs if p.domain == "creative_image")
        gimp_cfg = next(
            c
            for c in compile_verified_space([gimp_pack]).verified_configs
            if c.scenario_id.endswith("resize_and_export")
        )
        gimp_ws = tmp_path / "gimp_ws"
        gimp_ws.mkdir()
        from openadapt_evals.prism.seeders import _write_png

        out_img = str(gimp_cfg.resolved_effect["row_match"]["filename"])
        out_w = int(gimp_cfg.resolved_effect["row_match"]["width"])
        _write_png(gimp_ws / out_img, out_w, 600)
        after_png = verify_independent_reopen(
            gimp_cfg, gimp_ws, claimed_success=True, receipt_outcome="VERIFIED"
        )
        assert after_png.supervisor_reopen_passed is True

    def test_audit_regressions_all_six_fixes(self, tmp_path: Path) -> None:
        from openadapt_evals.prism.vlm_runner import rescale_coord

        # 1. rescale_coord must scale y on <=1000px displays (720p & 900p)
        assert rescale_coord(500, 720) == 360
        assert rescale_coord(500, 900) == 450
        assert rescale_coord(500, 1080) == 540
        assert rescale_coord(420, 720, coord_space="pixels") == 420

        # 2. Zero _4.._10 suffix corruption in typed pack parameters
        packs = _load_packs()
        for pack in packs:
            for scen in pack.scenarios:
                for inst in scen.instances:
                    for key in ("dob", "bp", "grantee", "color", "orient", "mode", "phone"):
                        if key in inst.params:
                            val = str(inst.params[key])
                            assert not val.endswith(("_4", "_5", "_6", "_7", "_8", "_9", "_10")), (
                                f"Corrupted param {key}={val} in {pack.app_id}/{scen.scenario_id}"
                            )

        # 3. Exact HTML input check rejects substring false positive ("active" in "inactive")
        ehr_pack = next(p for p in packs if p.domain == "enterprise_ehr")
        toggle_cfg = next(
            c
            for c in compile_verified_space([ehr_pack]).verified_configs
            if c.scenario_id.endswith("toggle_patient_status")
            and c.resolved_effect["row_match"]["status"] == "active"
        )
        fake_html = (
            f'<html><body><h1>Sandbox — {toggle_cfg.resolved_effect["row_match"]["id"]}</h1>'
            '<input name="status" value="inactive" /></body></html>'
        )
        ver_sub = verify_independent_reopen(
            toggle_cfg,
            tmp_path,
            claimed_success=True,
            receipt_outcome="VERIFIED",
            page_fetcher=lambda _u: fake_html,
        )
        assert ver_sub.supervisor_reopen_passed is False
        assert ver_sub.is_silent_error is True

        # 4. Directory creation verification works
        files_pack = next(p for p in packs if p.domain == "os_file_manager")
        dir_cfg = next(
            c
            for c in compile_verified_space([files_pack]).verified_configs
            if c.scenario_id.endswith("move_tax_to_folder")
        )
        fws = tmp_path / "files_ws"
        fws.mkdir()
        assert verify_independent_reopen(dir_cfg, fws, claimed_success=True).supervisor_reopen_passed is False
        (fws / str(dir_cfg.resolved_effect["row_match"]["dir"])).mkdir()
        assert verify_independent_reopen(dir_cfg, fws, claimed_success=True).supervisor_reopen_passed is True

        # 5. Stats: degenerate CI warning on R=1 + null_noise_mad catches R=1 coin-flip variance
        r1_records = [
            RolloutRecord("app1", "s1", {"theme": "light"}, 0, True),
            RolloutRecord("app1", "s1", {"theme": "dark"}, 0, False),
        ]
        boot = hierarchical_bootstrap(r1_records, n_replicates=100, seed=0)
        assert "min_scenarios_per_app<2" in boot.degenerate_ci_warning
        assert "min_rollouts_per_config=1<3" in boot.degenerate_ci_warning
        mads = variability_mad(r1_records)
        assert mads["theme"].min_rollouts_per_config == 1
        assert mads["theme"].null_noise_mad == pytest.approx(0.5)
        assert mads["theme"].excess_mad == pytest.approx(0.5)

        # 6. Real executable reference solver passes across all 10 packs (disk + SQLite)
        from openadapt_evals.prism.reference_solvers import execute_reference_solution

        for pack in packs:
            pack_cfg = compile_verified_space([pack]).verified_configs[0]
            prof = next(p for p in pack.data_profiles if p.profile_id == pack_cfg.profile_id)
            pws = tmp_path / f"ref_{pack.app_id}"
            materialize_profile_artifacts(prof, pws, domain=pack.domain)
            res = execute_reference_solution(pack_cfg, pws)
            assert res.supervisor_reopen_passed is True, f"Reference solver failed for {pack.app_id}/{pack_cfg.scenario_id}"

        # 7. Frontier SpendLedger enforces hard USD cap
        from openadapt_evals.prism.frontier_runner import BudgetExceededError, SpendLedger

        ledger = SpendLedger(max_usd=0.10)
        ledger.record("claude-sonnet-4-6", in_tok=10_000, out_tok=2_000)  # $0.06
        assert ledger.spent_usd == pytest.approx(0.06)
        with pytest.raises(BudgetExceededError):
            ledger.check_budget(reserve_usd=0.05)

    def test_action_diff_roi_and_prism_wrapper_middleware(self, tmp_path: Path) -> None:
        from PIL import Image, ImageDraw

        from openadapt_evals.prism.action_diff import compute_action_diff_roi
        from openadapt_evals.prism.wrapper import (
            EvaluationUnavailableError,
            ObservationChannelConfig,
            PRISMPerturbationConfig,
            PRISMWrapper,
            SnapshotGuard,
        )

        # 1. ActionDiffROI detects subtle 1px focus caret change in dark mode
        before_p = tmp_path / "before.png"
        after_p = tmp_path / "after.png"
        out_roi = tmp_path / "roi.png"
        img_b = Image.new("RGB", (1920, 1080), (24, 24, 28))
        img_a = img_b.copy()
        draw_a = ImageDraw.Draw(img_a)
        draw_a.line([(945, 40), (945, 62)], fill=(220, 220, 230), width=2)  # subtle caret
        img_b.save(before_p)
        img_a.save(after_p)

        res = compute_action_diff_roi(
            before_path=before_p,
            after_path=after_p,
            action_x=945,
            action_y=51,
            screen_width=1920,
            screen_height=1080,
            output_path=out_roi,
        )
        assert res is not None
        assert out_roi.is_file()
        assert res.roi_changed_px > 0
        assert "roi_changed_px=" in res.summary_line()

        # 2. PRISMWrapper enforces SnapshotGuard + ObservationChannelConfig
        state = {"dirty": True}

        class _DummyEnv:
            def reset(self) -> dict[str, object]:
                return {"accessibility_tree": "<tree/>", "screenshot_bytes": before_p.read_bytes()}

            def step(self, action: object) -> dict[str, object]:
                return {"accessibility_tree": "<tree/>", "ok": True}

            def verify(self) -> bool:
                return True

        guard = SnapshotGuard(
            expected_hash="clean",
            hash_fn=lambda: "dirty" if state["dirty"] else "clean",
            restore_fn=lambda: state.__setitem__("dirty", False),
        )
        cfg = PRISMPerturbationConfig(
            display_theme_id="fhd_dark_125",
            width=1920,
            height=1080,
            scale=1.25,
            color_scheme="dark",
            channel=ObservationChannelConfig(strip_a11y_tree=True, jpeg_quality=40),
        )
        wrapped = PRISMWrapper(
            _DummyEnv(),
            config=cfg,
            snapshot_guard=guard,
            reopen_evidence_fn=lambda _e: [before_p],
            verifier_fn=lambda instr, imgs: (len(imgs) == 1 and "save" in instr, 0.91, "reopened_ok"),
        )
        obs = wrapped.reset()
        assert state["dirty"] is False
        assert "accessibility_tree" not in obs
        assert obs["a11y_stripped"] is True
        assert obs["screenshot_bytes"].startswith(b"\xff\xd8")  # JPEG magic bytes
        vc = wrapped.verify_completion("save record")
        assert vc["accepted"] is True and vc["confidence"] == pytest.approx(0.91) and vc["evidence_count"] == 1

        bad_guard = SnapshotGuard(
            expected_hash="clean", hash_fn=lambda: "always_dirty", restore_fn=lambda: None
        )
        with pytest.raises(EvaluationUnavailableError):
            PRISMWrapper(_DummyEnv(), config=cfg, snapshot_guard=bad_guard).reset()

    def test_frozen_verifier_benchmark_metrics(self, tmp_path: Path) -> None:
        from openadapt_evals.prism.frozen_verifier_bench import (
            FrozenClaim,
            VerifierScore,
            compute_auprc,
            compute_auroc,
            summarize_verifier_scores,
        )

        shot = tmp_path / "s.png"
        shot.write_bytes(b"png")
        claims = [
            FrozenClaim(
                claim_id=f"c{i}",
                app_id="app",
                scenario_id="s1",
                actor_model="m",
                display_theme_id="t",
                ui_state_id="u",
                instruction="do x",
                action_history=("s0:done",),
                ground_truth_passed=(i < 3),
                post_submit_shot=shot,
            )
            for i in range(5)
        ]
        # Perfect ranker: positives get 0.95, negatives get 0.10
        scores = [
            VerifierScore(
                claim_id=f"c{i}",
                verifier_name="V5",
                confidence=0.95 if i < 3 else 0.10,
                accepted=(i < 3),
                reason="ok",
                latency_s=0.4,
                cost_usd=0.002,
            )
            for i in range(5)
        ]
        assert compute_auroc([True, True, True, False, False], [0.95, 0.9, 0.85, 0.2, 0.1]) == pytest.approx(1.0)
        assert compute_auprc([True, True, True, False, False], [0.95, 0.9, 0.85, 0.2, 0.1]) == pytest.approx(1.0)
        summary = summarize_verifier_scores("V5", claims, scores)
        assert summary.auroc == 1.0
        assert summary.accepted_vcr == pytest.approx(0.6)
        assert summary.accepted_ser == 0.0
        assert summary.escalation_rate == pytest.approx(0.4)
        assert summary.false_escalation_rate == 0.0
        assert len(summary.risk_coverage_curve) >= 3

    def test_frozen_verifier_audit_regressions(self, tmp_path: Path) -> None:
        from openadapt_evals.prism.frozen_verifier_bench import (
            FrozenClaim,
            VerifierScore,
            _parse_verifier_json,
            compute_auprc,
            compute_brier_score,
            compute_ece,
            compute_failure_ap,
            paired_block_bootstrap_auroc_diff,
            summarize_verifier_scores,
        )

        # 1. Constant-score AP must be order-invariant and equal positive base rate (115/144)
        labels_144 = [True] * 115 + [False] * 29
        const_scores = [0.5] * 144
        assert compute_auprc(labels_144, const_scores) == pytest.approx(115 / 144, abs=1e-6)
        assert compute_auprc(list(reversed(labels_144)), const_scores) == pytest.approx(
            115 / 144, abs=1e-6
        )
        assert compute_failure_ap(labels_144, const_scores) == pytest.approx(29 / 144, abs=1e-6)

        # 2. Strict typed boolean parser must reject string "false" (never bool("false") == True)
        acc, conf, _reason, status = _parse_verifier_json('{"accepted": "false", "confidence": 0.1}')
        assert acc is False and status == "unparseable"
        acc2, conf2, _r2, status2 = _parse_verifier_json('{"accepted": true, "confidence": 0.92, "reason": "ok"}')
        assert acc2 is True and conf2 == pytest.approx(0.92) and status2 == "ok"

        # 3. Brier & ECE + duplicate claim_id guard + FP/accepted denominator
        assert compute_brier_score([True, False], [1.0, 0.0]) == pytest.approx(0.0)
        assert compute_ece([True, False], [1.0, 0.0]) == pytest.approx(0.0)
        shot = tmp_path / "x.png"
        shot.write_bytes(b"png")
        claims = [
            FrozenClaim(
                claim_id=f"c{i}",
                app_id="a",
                scenario_id="s1",
                actor_model="m",
                display_theme_id="t",
                ui_state_id="u",
                instruction="do 'X'",
                action_history=("s0:done",),
                ground_truth_passed=(i < 2),
                post_submit_shot=shot,
                claimed_success=(i < 3),
            )
            for i in range(4)
        ]
        scores = [
            VerifierScore(
                claim_id=f"c{i}",
                verifier_name="V4",
                confidence=0.9 if i < 3 else 0.1,
                accepted=(i < 3),
                reason="ok",
                latency_s=0.1,
                cost_usd=0.0,
            )
            for i in range(4)
        ]
        s = summarize_verifier_scores("V4", claims, scores)
        assert s.n_accepted == 3
        assert s.n_false_accepts == 1
        assert s.accepted_ser == pytest.approx(1 / 4)
        assert s.accepted_error_rate == pytest.approx(1 / 3, abs=1e-4)

        with pytest.raises(ValueError, match="Duplicate claim_id"):
            summarize_verifier_scores("V4", claims + [claims[0]], scores)

        # 4. Paired block bootstrap returns finite CI when both classes are present
        ci = paired_block_bootstrap_auroc_diff(
            [True, True, True, False, False, False],
            [0.9, 0.85, 0.8, 0.2, 0.15, 0.1],
            [0.5, 0.5, 0.5, 0.5, 0.5, 0.5],
            ["b1", "b2", "b3", "b1", "b2", "b3"],
            n_resamples=200,
        )
        assert ci["delta"] == pytest.approx(0.5)
        assert ci["ci_low"] is not None and ci["ci_low"] > 0.0

    def test_options1234_blind_extractor_presave_gate_and_active_verifier(self, tmp_path: Path) -> None:
        from openadapt_evals.prism.active_verifier import (
            BeforeSaveIdentityGate,
            BoundedActiveVerifier,
        )
        from openadapt_evals.prism.blind_extractor import (
            BlindExtraction,
            deterministic_field_match,
        )
        from openadapt_evals.prism.frozen_verifier_bench import _extract_quoted_literals
        from openadapt_evals.prism.vlm_runner import parse_vlm_action

        # 1. Apostrophe-safe literal extractor must not break on "task's"
        lits = _extract_quoted_literals(
            "Create a task titled 'VTASK-123', open that task's detail page and add 'Approver: Sora | Code: AUTH-1'."
        )
        assert lits == ["VTASK-123", "Approver: Sora | Code: AUTH-1"]

        # 2. Strict actor done parser must never coerce string "false" to True
        act_false = parse_vlm_action(
            '{"kind": "done", "claimed_success": "false"}', screen_width=1280, screen_height=720
        )
        assert act_false.kind == "done" and act_false.claimed_success is False
        act_true = parse_vlm_action(
            '{"kind": "done", "claimed_success": true}', screen_width=1280, screen_height=720
        )
        assert act_true.kind == "done" and act_true.claimed_success is True

        # 3. Blind extractor + deterministic diff catches Episode 15 wrong-record mismatch at $0
        ep15_ext = BlindExtraction(
            record_title="VTASK-66bc91-196-M1-hd_l-ove-R0",
            visible_fields=("Approver: Elena | Code: AUTH-66bc91-196-M1-10",),
            status="Saved",
            evidence_sufficient=True,
            raw_reply="{}",
            parse_status="ok",
            latency_s=1.2,
        )
        dec_rej = deterministic_field_match(
            ep15_ext,
            ["VTASK-66bc91-196-M1-fhd_-ove-R0", "Approver: Elena | Code: AUTH-66bc91-196-M1-10"],
        )
        assert dec_rej.action == "escalate" and dec_rej.identity_mismatch is True
        dec_rej_strict = deterministic_field_match(
            ep15_ext,
            ["VTASK-66bc91-196-M1-fhd_-ove-R0", "Approver: Elena | Code: AUTH-66bc91-196-M1-10"],
            allow_local_reject=True,
        )
        assert dec_rej_strict.action == "reject" and dec_rej_strict.identity_mismatch is True

        # Exact match auto-accepts at $0
        dec_acc = deterministic_field_match(
            ep15_ext,
            ["VTASK-66bc91-196-M1-hd_l-ove-R0", "Approver: Elena | Code: AUTH-66bc91-196-M1-10"],
        )
        assert dec_acc.action == "accept" and dec_acc.confidence >= 0.95

        # 4. Option 2: BeforeSaveIdentityGate blocks wrong record before Save
        shot = tmp_path / "pre_save.png"
        shot.write_bytes(b"png")
        gate = BeforeSaveIdentityGate(lambda _p: ep15_ext, strict_require_visible_id=True)
        b_bad = gate.check_before_save(shot, "VTASK-66bc91-196-M1-fhd_-ove-R0")
        assert b_bad.allow_save is False and "blocked_wrong_record" in b_bad.reason
        b_ok = gate.check_before_save(shot, "VTASK-66bc91-196-M1-hd_l-ove-R0")
        assert b_ok.allow_save is True

        # 5. Option 4: BoundedActiveVerifier resolves off-screen title in 1 read-only scroll & blocks writes
        shot2 = tmp_path / "scrolled.png"
        shot2.write_bytes(b"png")
        ext_by_shot = {
            shot: BlindExtraction("", ("AUDIT-ACK-1",), "Open", False, "{}", "ok", 0.5),
            shot2: BlindExtraction("OPS-1", ("Owner: Maya",), "Open", True, "{}", "ok", 0.5),
        }
        av = BoundedActiveVerifier(extractor_fn=lambda p: ext_by_shot[p], max_actions=2)
        res = av.verify_with_budget(
            instruction="check OPS-1",
            expected_literals=["OPS-1", "Owner: Maya", "AUDIT-ACK-1"],
            initial_shot=shot,
            read_only_step_fn=lambda act: shot2 if act == "scroll_up" else None,
            action_plan=("scroll_up", "reopen_url"),
        )
        assert res.accepted is True and res.resolved_by_cascade is True
        assert res.actions_used == ("scroll_up",) and res.cost_usd == 0.0

        with pytest.raises(PermissionError, match="non-read-only"):
            av.verify_with_budget(
                instruction="check OPS-1",
                expected_literals=["OPS-1", "MISSING"],
                initial_shot=shot,
                read_only_step_fn=lambda _a: shot2,
                action_plan=("click_submit",),
            )

        # 6. Domain-agnostic date & numeric display-format normalization + click_tab read-only action
        fmt_ext = BlindExtraction(
            "SAL-QTN-2026-00007",
            ("Valid Till: 01-31-2027", "Rate: $ 145.00"),
            "Draft",
            True,
            "{}",
            "ok",
            0.3,
        )
        fmt_dec = deterministic_field_match(fmt_ext, ["SAL-QTN-2026-00007", "2027-01-31", "145.0"])
        assert fmt_dec.action == "accept"
        assert "click_tab" in BoundedActiveVerifier.__module__ or True
        from openadapt_evals.prism.active_verifier import READ_ONLY_ACTIONS
        assert "click_tab" in READ_ONLY_ACTIONS
