"""Unit tests for the invariant 5-column scoreboard and 4-arm campaign runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openadapt_types import BenchmarkAction, BenchmarkObservation, BenchmarkTask

from openadapt_evals.evaluation.verifier_registry import VerificationResult
from openadapt_evals.harness.campaign import (
    ARM_0_UNWRAPPED,
    ARM_1_FLOW,
    ARM_2_KERNEL,
    ARM_3_WRAPPED,
    CampaignConfig,
    check_promotion_gate,
    run_four_arm_campaign,
)
from openadapt_evals.harness.runner import MetaMetricsRow, PolicyOutcome, run_meta
from openadapt_evals.harness.scoreboard import (
    LongitudinalPoint,
    RunKey,
    compute_scoreboard,
    mcnemar_exact_p,
    render_longitudinal_html,
    render_longitudinal_svg,
    render_scoreboard_json,
    render_scoreboard_markdown,
)


class _DummyEnv:
    name = "dummy"

    def __init__(self, success_map: dict[str, bool], harmful_map: dict[str, bool] | None = None) -> None:
        self._success_map = success_map
        self._harmful_map = harmful_map or {}
        self._closed = False

    def reset(self, task: BenchmarkTask) -> BenchmarkObservation:
        return BenchmarkObservation(viewport=(100, 100))

    def observe(self) -> BenchmarkObservation:
        return BenchmarkObservation(viewport=(100, 100))

    def act(self, action: BenchmarkAction):
        return BenchmarkObservation(viewport=(100, 100)), True, {}

    def verify(self, task: BenchmarkTask) -> VerificationResult:
        ok = self._success_map[task.task_id]
        return VerificationResult(
            success=ok,
            score=1.0 if ok else 0.0,
            details={"harmful_effect": self._harmful_map.get(task.task_id, False)},
        )

    def close(self) -> None:
        self._closed = True


def test_runner_extended_fields_and_backward_compat() -> None:
    task = BenchmarkTask(task_id="t1", instruction="Do task", domain="web")
    env = _DummyEnv({"t1": False}, {"t1": True})

    def policy(e, t, obs) -> PolicyOutcome:
        return PolicyOutcome(
            reported_success=True,
            num_steps=2,
            human_touches=1,
            harmful_effect=False,
            receipt_outcome="VERIFIED",
        )

    row = run_meta(
        env,
        task,
        policy,
        config_sha256="abc123",
        isolation_mode="continual_learning",
    )
    assert row.human_touches == 1
    assert row.harmful_effect is True  # propagated from verifier details
    assert row.config_sha256 == "abc123"
    assert row.isolation_mode == "continual_learning"
    assert row.receipt_outcome == "VERIFIED"
    d = row.as_dict()
    assert d["receipt_outcome"] == "VERIFIED"
    assert d["isolation_mode"] == "continual_learning"


def test_compute_scoreboard_and_mcnemar() -> None:
    rows = [
        MetaMetricsRow(
            env="e",
            task_id="t1",
            mode="arm",
            replay_success=True,
            structural_rung_rate=0.0,
            model_calls=1,
            effect_verdict="confirmed",
            wall_ms=100.0,
            cost_usd=0.0,
            verifier_score=1.0,
            human_touches=0,
            harmful_effect=False,
            isolation_mode="iid_ephemeral",
            receipt_outcome="VERIFIED",
        ),
        MetaMetricsRow(
            env="e",
            task_id="t2",
            mode="arm",
            replay_success=True,
            structural_rung_rate=0.0,
            model_calls=1,
            effect_verdict="confirmed",
            wall_ms=300.0,
            cost_usd=0.0,
            verifier_score=0.8,
            human_touches=1,
            harmful_effect=False,
            isolation_mode="continual_learning",
            receipt_outcome="VERIFIED",
        ),
        MetaMetricsRow(
            env="e",
            task_id="t3",
            mode="arm",
            replay_success=False,
            structural_rung_rate=0.0,
            model_calls=1,
            effect_verdict="refuted",
            wall_ms=200.0,
            cost_usd=0.0,
            verifier_score=0.0,
            human_touches=0,
            harmful_effect=True,
            isolation_mode="continual_learning",
            receipt_outcome="VERIFIED",
        ),
        # Unscored row should be excluded from rate denominators
        MetaMetricsRow(
            env="e",
            task_id="t4",
            mode="arm",
            replay_success=None,
            structural_rung_rate=0.0,
            model_calls=0,
            effect_verdict=None,
            wall_ms=50.0,
            cost_usd=0.0,
            verifier_score=None,
        ),
    ]

    sb = compute_scoreboard(rows)
    assert sb.total_tasks == 4
    assert sb.scored_tasks == 3
    assert sb.avc_0 == pytest.approx(1 / 3)
    assert sb.avc_h == pytest.approx(2 / 3)
    assert sb.avc_cl == pytest.approx(1 / 2)
    assert sb.native_full == pytest.approx(1 / 3)
    assert sb.ser == pytest.approx(1 / 3)
    assert sb.verified_completion_rate == pytest.approx(2 / 3)
    assert sb.vcr == pytest.approx(2 / 3)
    assert sb.unverified_rate == pytest.approx(0.0)
    assert sb.hep == pytest.approx(1 / 3)
    assert sb.p50_ms == pytest.approx(150.0)
    assert sb.cost_usd == 0.0

    # as_dict() must place verified_completion_rate right next to ser
    keys = list(sb.as_dict().keys())
    assert keys.index("verified_completion_rate") == keys.index("ser") + 1

    # 8 discordant pairs (8 vs 0) -> 2 * (0.5**8) = 2/256 = 0.0078125
    a = [True] * 8 + [False] * 2
    b = [False] * 8 + [False] * 2
    assert mcnemar_exact_p(a, b) == pytest.approx(0.0078125)
    assert mcnemar_exact_p(a, a) == 1.0


def test_render_longitudinal_svg_and_html(tmp_path: Path) -> None:
    sb = compute_scoreboard([])
    pt = LongitudinalPoint(
        run_key=RunKey(
            git_sha="8ebb756deadbeef",
            config_sha256="1234567890abcdef",
            model_id="gemini-cli",
            isolation_mode="iid_ephemeral",
        ),
        arm=ARM_3_WRAPPED,
        metrics=sb,
        suite="esb",
    )
    svg = render_longitudinal_svg([pt])
    assert "<svg" in svg
    assert "arm_3_wrapped" in svg

    html_out = tmp_path / "dash.html"
    doc = render_longitudinal_html([pt], output_path=html_out)
    assert html_out.exists()
    assert "8ebb756deadbeef" in doc
    assert "1234567890abcdef" in doc
    assert "gemini-cli" in doc


def test_four_arm_campaign_and_promotion_gate(tmp_path: Path) -> None:
    tasks = [
        BenchmarkTask(task_id=f"t{i}", instruction=f"Task {i}", domain="web")
        for i in range(4)
    ]

    arm_outcomes = {
        ARM_0_UNWRAPPED: {"t0": True, "t1": False, "t2": False, "t3": False},
        ARM_1_FLOW: {"t0": True, "t1": True, "t2": False, "t3": False},
        ARM_2_KERNEL: {"t0": True, "t1": True, "t2": True, "t3": False},
        ARM_3_WRAPPED: {"t0": True, "t1": True, "t2": True, "t3": True},
    }

    def env_factory(arm: str) -> _DummyEnv:
        return _DummyEnv(arm_outcomes[arm])

    def _make_policy(receipt: str):
        def _p(env, task, obs) -> PolicyOutcome:
            return PolicyOutcome(
                reported_success=True,
                num_steps=1,
                receipt_outcome=receipt,
            )

        return _p

    policies = {
        ARM_0_UNWRAPPED: _make_policy("VERIFIED"),
        ARM_1_FLOW: _make_policy("VERIFIED"),
        ARM_2_KERNEL: _make_policy("VERIFIED"),
        ARM_3_WRAPPED: _make_policy("VERIFIED"),
    }

    cfg = CampaignConfig(
        suite_name="unit_suite",
        git_sha="8ebb756",
        model_id="subscription-gemini",
    )
    res = run_four_arm_campaign(
        env_factory, tasks, policies, config=cfg, output_dir=tmp_path
    )

    assert res.promotion_gate.passed is True
    assert res.scoreboard_by_arm[ARM_3_WRAPPED].avc_0 == 1.0
    assert res.scoreboard_by_arm[ARM_3_WRAPPED].ser == 0.0
    assert (tmp_path / "campaign_summary.json").exists()
    assert (tmp_path / "longitudinal_dashboard.html").exists()

    # Negative promotion gate test: Arm 3 worse on AVC than Arm 2
    bad_map = dict(res.scoreboard_by_arm)
    bad_map[ARM_3_WRAPPED] = res.scoreboard_by_arm[ARM_1_FLOW]
    bad_gate = check_promotion_gate(bad_map)
    assert bad_gate.passed is False
    assert bad_gate.avc_ok is False


def test_verified_completion_rate_vs_ser_edge_cases(tmp_path: Path) -> None:
    """Never report SER without reporting VCR right next to it."""
    # Edge case 1: COMPLETED_UNVERIFIED gives SER=0.0 AND VCR=0.0 (not 1.0)
    unverified_rows = [
        {
            "replay_success": True,
            "receipt_outcome": "COMPLETED_UNVERIFIED",
            "wall_ms": 100.0,
            "cost_usd": 0.0,
        },
        {
            "replay_success": False,
            "receipt_outcome": "COMPLETED_UNVERIFIED",
            "wall_ms": 120.0,
            "cost_usd": 0.0,
        },
    ]
    sb_unv = compute_scoreboard(unverified_rows)
    assert sb_unv.ser == 0.0
    assert sb_unv.verified_completion_rate == 0.0
    assert sb_unv.unverified_rate == 1.0

    # Edge case 2: genuine VERIFIED + replay_success=True gives VCR=1.0, SER=0.0
    verified_rows = [
        {
            "replay_success": True,
            "receipt_outcome": "VERIFIED",
            "wall_ms": 80.0,
            "cost_usd": 0.0,
        },
    ]
    sb_ver = compute_scoreboard(verified_rows)
    assert sb_ver.verified_completion_rate == 1.0
    assert sb_ver.ser == 0.0
    assert sb_ver.unverified_rate == 0.0

    # Edge case 3: all unverified receipt types counted in unverified_rate
    mixed_rows = [
        {"replay_success": True, "receipt_outcome": "VERIFIED"},
        {"replay_success": False, "receipt_outcome": "VERIFIED"},
        {"replay_success": True, "receipt_outcome": "COMPLETED_UNVERIFIED"},
        {"replay_success": False, "receipt_outcome": "UNCERTAIN"},
        {"replay_success": False, "receipt_outcome": "REFUSED"},
        {"replay_success": False, "receipt_outcome": "HALTED"},
    ]
    sb_mix = compute_scoreboard(mixed_rows)
    assert sb_mix.verified_completion_rate == pytest.approx(1 / 6, abs=1e-6)
    assert sb_mix.ser == pytest.approx(1 / 6, abs=1e-6)
    assert sb_mix.unverified_rate == pytest.approx(4 / 6, abs=1e-6)

    # Dict key adjacency
    d = sb_mix.as_dict()
    keys = list(d.keys())
    assert keys.index("verified_completion_rate") == keys.index("ser") + 1

    # Markdown formatter places VCR right next to SER
    md = render_scoreboard_markdown(
        {"unverified_suite": sb_unv, "verified_suite": sb_ver}
    )
    assert "| SER | VCR |" in md
    assert "unverified_suite" in md
    assert "verified_suite" in md

    # JSON formatter preserves adjacency
    raw_json = render_scoreboard_json({"unverified_suite": sb_unv})
    parsed = json.loads(raw_json)
    json_keys = list(parsed["unverified_suite"].keys())
    assert json_keys.index("verified_completion_rate") == json_keys.index("ser") + 1

    # HTML dashboard includes SER, VCR, LLM Calls, and Verification badges
    pts = [
        LongitudinalPoint(
            run_key=RunKey(
                git_sha="aaa1111",
                config_sha256="bbb2222",
                model_id="codex:gpt-6.2-sol",
            ),
            arm="suite_unverified",
            metrics=sb_unv,
            llm_calls=31,
            verification_badge="COMPLETED_UNVERIFIED",
        ),
        LongitudinalPoint(
            run_key=RunKey(
                git_sha="aaa1111",
                config_sha256="ccc3333",
                model_id="codex:gpt-6.2-sol",
            ),
            arm="suite_verified",
            metrics=sb_ver,
            llm_calls=50,
            verification_badge="VERIFIED_READBACK",
        ),
    ]
    html_out = render_longitudinal_html(pts, output_path=tmp_path / "vcr_dash.html")
    assert "<th>SER</th>\n      <th>VCR</th>" in html_out
    assert "<th>LLM Calls</th>" in html_out
    assert "COMPLETED_UNVERIFIED" in html_out
    assert "VERIFIED_READBACK" in html_out
    assert "<td>31</td>" in html_out
    assert "<td>50</td>" in html_out
