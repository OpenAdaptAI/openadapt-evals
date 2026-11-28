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


def _agent() -> SubscriptionCliAgent:
    return SubscriptionCliAgent("gemini")


def _obs(**raw: str) -> BenchmarkObservation:
    return BenchmarkObservation(raw_observation=dict(raw))


class TestTerminalAndDocumentPrompt:
    def test_terminal_output_section_multiline_and_truncated(self) -> None:
        out = "line1\nline2\n" + "x" * 20000
        prompt = _agent()._build_prompt(_obs(terminal_output=out), _make_task(), None, None)
        assert "TERMINAL_OUTPUT:\nline1\nline2\n" in prompt
        assert "x" * (12000 - len("line1\nline2\n")) in prompt
        assert "x" * (12000 - len("line1\nline2\n") + 1) not in prompt

    def test_document_context_section(self) -> None:
        prompt = _agent()._build_prompt(
            _obs(document_text="Fax body\nPatient: X"), _make_task(), None, None
        )
        assert "DOCUMENT_CONTEXT:\nFax body\nPatient: X" in prompt

    def test_sections_absent_when_empty(self) -> None:
        prompt = _agent()._build_prompt(
            _obs(terminal_output="", document_text=""), _make_task(), None, None
        )
        assert "TERMINAL_OUTPUT" not in prompt
        assert "DOCUMENT_CONTEXT" not in prompt

    def test_recent_actions_retain_stdout_for_last_four_turns(self) -> None:
        history = []
        for i in range(6):
            act = parse_structured_action(json.dumps({"type": "bash", "command": f"cat f{i}"}))
            history.append((_obs(terminal_output=f"OUT{i}\nsecond{i}"), act))
        prompt = _agent()._build_prompt(_obs(), _make_task(), history, None)
        recent = prompt.split("RECENT_ACTIONS:")[1]
        assert "output: OUT5\n      second5" in recent
        assert "OUT2" in recent
        assert "OUT1" not in recent
        assert "OUT0" not in recent

    def test_history_output_capped(self) -> None:
        act = parse_structured_action('{"type":"bash","command":"cat a"}')
        prompt = _agent()._build_prompt(
            _obs(), _make_task(), [(_obs(terminal_output="y" * 5000), act)], None
        )
        assert "y" * 1200 in prompt
        assert "y" * 1201 not in prompt


class TestBashWriteFileParsing:
    def test_bash_command_populates_text(self) -> None:
        a = parse_structured_action('{"type":"bash","command":"ls -la"}')
        assert a.type == "bash"
        assert a.text == "ls -la"
        assert a.raw_action["command"] == "ls -la"

    def test_bash_text_wins_over_command(self) -> None:
        a = parse_structured_action('{"type":"bash","command":"ls","text":"pwd"}')
        assert a.text == "pwd"
        assert a.raw_action["command"] == "ls"

    def test_write_file_preserves_path_content(self) -> None:
        a = parse_structured_action('{"type":"write_file","path":"/tmp/a.py","content":"x=1\\n"}')
        assert a.type == "write_file"
        assert a.raw_action["path"] == "/tmp/a.py"
        assert a.raw_action["content"] == "x=1\n"
        assert a.text is None
