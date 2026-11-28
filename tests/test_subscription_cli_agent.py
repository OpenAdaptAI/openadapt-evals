"""Unit tests for SubscriptionCliAgent visual-mode grounding and structured parsing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from openadapt_evals.adapters.base import BenchmarkObservation, BenchmarkTask
from openadapt_evals.adapters.desktop_chaos import (
    BASE_SAVE_BOX,
    DesktopChaosBenchAdapter,
)
from openadapt_evals.agents.subscription_cli_agent import (
    SubscriptionCliAgent,
    parse_structured_action,
)


def _make_task() -> BenchmarkTask:
    return BenchmarkTask(
        task_id="dcb_uia_strip_01",
        instruction="Click Save to commit the form.",
        domain="desktop_chaos:uia_strip",
    )


class TestVisualModePrompt:
    def test_appends_visual_grounding_instruction_when_uia_missing_and_screenshot_present(
        self,
    ) -> None:
        captured_prompts: list[str] = []

        def fake_runner(
            cmd: list[str], prompt: str, env: dict[str, str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            captured_prompts.append(prompt)
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout='{"type":"click","x":525,"y":335,"is_commit":true}',
                stderr="",
            )

        adapter = DesktopChaosBenchAdapter()
        task = adapter.load_task("dcb_uia_strip_01")
        obs = adapter.reset(task)
        assert obs.accessibility_tree is None
        assert obs.screenshot is not None

        agent = SubscriptionCliAgent(provider="codex", runner=fake_runner)
        action = agent.act(obs, task)

        assert len(captured_prompts) == 1
        prompt = captured_prompts[0]
        assert "VISUAL_GROUNDING_REQUIRED" in prompt
        assert "accessibility tree is unavailable" in prompt.lower()
        assert '{"type":"click","x":...,"y":...,"is_commit":true}' in prompt
        assert "ACCESSIBILITY_TREE:" not in prompt

        # End-to-end: parsed normalized action hits the DesktopChaosBench Save box
        assert action.x == pytest.approx(525 / 640.0)
        assert action.y == pytest.approx(335 / 400.0)
        _, _, info = adapter.step(action)
        assert info.get("committed") is True
        assert adapter.evaluate(task).success is True

    def test_no_visual_grounding_prompt_when_accessibility_tree_present(self) -> None:
        agent = SubscriptionCliAgent(provider="gemini")
        obs = BenchmarkObservation(
            viewport=(640, 400),
            accessibility_tree={"id": "root", "role": "window", "name": "VDI"},
        )
        prompt = agent._build_prompt(obs, _make_task(), history=None, screenshot_path=Path("/tmp/s.png"))
        assert "ACCESSIBILITY_TREE:" in prompt
        assert "VISUAL_GROUNDING_REQUIRED" not in prompt

    def test_no_visual_grounding_prompt_when_screenshot_missing(self) -> None:
        agent = SubscriptionCliAgent(provider="gemini")
        obs = BenchmarkObservation(viewport=(640, 400), accessibility_tree=None)
        prompt = agent._build_prompt(obs, _make_task(), history=None, screenshot_path=None)
        assert "VISUAL_GROUNDING_REQUIRED" not in prompt


class TestParseStructuredActionFields:
    def test_preserves_is_commit_dismiss_modal_shared_content_and_xy(self) -> None:
        obs = BenchmarkObservation(viewport=(640, 400))
        payload = {
            "type": "click",
            "x": 320,
            "y": 250,
            "is_commit": False,
            "dismiss_modal": True,
            "shared_content": "policy-ack-42",
        }
        action = parse_structured_action(json.dumps(payload), observation=obs)
        assert action.type == "click"
        assert action.x == pytest.approx(320 / 640.0)
        assert action.y == pytest.approx(250 / 400.0)
        assert action.raw_action is not None
        assert action.raw_action["is_commit"] is False
        assert action.raw_action["dismiss_modal"] is True
        assert action.raw_action["shared_content"] == "policy-ack-42"

    def test_preserves_normalized_xy_and_outer_wrapper_fields(self) -> None:
        obs = BenchmarkObservation(viewport=(640, 400))
        cx = (BASE_SAVE_BOX[0] + BASE_SAVE_BOX[2]) / 2.0 / 640.0
        cy = (BASE_SAVE_BOX[1] + BASE_SAVE_BOX[3]) / 2.0 / 400.0
        wrapped = {
            "action": {"type": "click", "x": cx, "y": cy},
            "is_commit": True,
            "dismiss_modal": False,
            "shared_content": {"token": "DCB-01"},
        }
        action = parse_structured_action(json.dumps(wrapped), observation=obs)
        assert action.x == pytest.approx(cx)
        assert action.y == pytest.approx(cy)
        assert action.raw_action is not None
        assert action.raw_action["is_commit"] is True
        assert action.raw_action["dismiss_modal"] is False
        assert action.raw_action["shared_content"] == {"token": "DCB-01"}
