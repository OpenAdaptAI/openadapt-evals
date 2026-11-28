"""Unit tests for $0.00 agents and append-only supervisor intervention hooks."""

from __future__ import annotations

import copy
import io
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkObservation,
    BenchmarkTask,
)
from openadapt_evals.agents.claude_computer_use_agent import ClaudeComputerUseAgent
from openadapt_evals.agents.local_mlx_agent import LocalMlxAgent
from openadapt_evals.agents.subscription_cli_agent import (
    STRIPPED_API_KEY_VARS,
    SubscriptionCliAgent,
    build_sanitized_env,
    parse_structured_action,
)


def _dummy_png_bytes(color: tuple[int, int, int] = (20, 40, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_task() -> BenchmarkTask:
    return BenchmarkTask(
        task_id="t-001",
        instruction="Submit the quarterly invoice after verifying total",
        domain="web",
    )


def _make_obs(url: str = "https://portal.example/invoice") -> BenchmarkObservation:
    return BenchmarkObservation(
        screenshot=_dummy_png_bytes(),
        viewport=(1000, 500),
        url=url,
        window_title="Invoice Portal",
    )


class TestSubscriptionCliAgent:
    def test_build_sanitized_env_strips_all_paid_keys(self) -> None:
        raw_env = {
            "PATH": "/usr/bin",
            "HOME": "/tmp/home",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
            "OPENAI_API_KEY": "sk-openai-secret",
            "GOOGLE_API_KEY": "AIza-secret",
            "GEMINI_API_KEY": "AIza-gemini-secret",
        }
        sanitized = build_sanitized_env(raw_env)
        for key in STRIPPED_API_KEY_VARS:
            assert key not in sanitized
        assert sanitized["PATH"] == "/usr/bin"
        assert sanitized["HOME"] == "/tmp/home"

    @pytest.mark.parametrize("provider", ["gemini", "claude", "codex"])
    def test_strips_paid_api_keys_in_subprocess_env(
        self, monkeypatch: pytest.MonkeyPatch, provider: str
    ) -> None:
        for var in STRIPPED_API_KEY_VARS:
            monkeypatch.setenv(var, f"fake-{var}")

        captured: dict[str, object] = {}

        def fake_runner(
            cmd: list[str], prompt: str, env: dict[str, str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            captured["cmd"] = cmd
            captured["prompt"] = prompt
            captured["env"] = env
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "click",
                        "x": 500,
                        "y": 250,
                        "is_commit": True,
                        "reasoning": "Click Submit",
                    }
                ),
                stderr="",
            )

        agent = SubscriptionCliAgent(provider=provider, runner=fake_runner)
        action = agent.act(_make_obs(), _make_task())

        env = captured["env"]
        assert isinstance(env, dict)
        for var in STRIPPED_API_KEY_VARS:
            assert var not in env

        assert action.type == "click"
        assert action.x == pytest.approx(0.5)
        assert action.y == pytest.approx(0.5)
        assert action.raw_action is not None
        assert action.raw_action["is_commit"] is True
        assert agent._last_step_logs["cost_usd"] == 0.0

    def test_supervisor_intervention_is_append_only(self) -> None:
        prompts: list[str] = []

        def fake_runner(
            cmd: list[str], prompt: str, env: dict[str, str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            prompts.append(prompt)
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout='{"type": "done", "is_commit": false}',
                stderr="",
            )

        agent = SubscriptionCliAgent(provider="claude", runner=fake_runner)
        agent.on_supervisor_intervention(
            hint="Use code 42",
            delta_note="Updated billing code",
            fast_forward_obs=_make_obs("https://portal.example/step2"),
        )
        first_snapshot = copy.deepcopy(agent.supervisor_interventions)

        agent.on_supervisor_intervention(
            hint="Verify receipt",
            delta_note="Receipt banner appeared",
        )
        assert agent.supervisor_interventions[0] == first_snapshot[0]
        assert len(agent.supervisor_interventions) == 2

        action = agent.act(_make_obs(), _make_task())
        assert action.type == "done"
        assert "Use code 42" in prompts[0]
        assert "Verify receipt" in prompts[0]
        assert "https://portal.example/step2" in prompts[0]

    def test_parse_structured_action_fenced_json_and_fallback(self) -> None:
        fenced = 'Sure!\n```json\n{"type": "type", "text": "REF-101", "is_commit": false}\n```'
        act = parse_structured_action(fenced)
        assert act.type == "type"
        assert act.text == "REF-101"
        assert act.raw_action is not None
        assert act.raw_action["is_commit"] is False

        fallback = parse_structured_action("ACTION: DONE()")
        assert fallback.type == "done"


class TestLocalMlxAgent:
    def test_mlx_action_and_veto_allow_and_block(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_post(url: str, payload: dict, timeout: float) -> dict:
            calls.append((url, payload))
            if payload["model"] == "Veto-4B-r6":
                return {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"allow": False, "reason": "Duplicate submission risk"}
                                )
                            }
                        }
                    ]
                }
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"type": "click", "x": 0.8, "y": 0.9, "is_commit": True}
                            )
                        }
                    }
                ]
            }

        agent = LocalMlxAgent(
            model="Qwen/Qwen2.5-VL-7B-Instruct",
            backend="mlx",
            veto_model="Veto-4B-r6",
            http_post=fake_post,
        )
        action = agent.act(_make_obs(), _make_task())
        assert len(calls) == 2
        assert calls[0][0].endswith("/chat/completions")
        assert calls[1][1]["model"] == "Veto-4B-r6"
        assert action.type == "wait"
        assert action.raw_action is not None
        assert action.raw_action["vetoed"] is True
        assert "Duplicate submission" in action.raw_action["veto_reason"]
        assert agent._last_step_logs["cost_usd"] == 0.0

    def test_ollama_non_commit_skips_veto_when_commit_only(self) -> None:
        calls: list[str] = []

        def fake_post(url: str, payload: dict, timeout: float) -> dict:
            calls.append(payload["model"])
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"type": "type", "text": "hello", "is_commit": False}
                            )
                        }
                    }
                ]
            }

        agent = LocalMlxAgent(
            model="qwen2.5vl:7b",
            backend="ollama",
            veto_model="Veto-4B-r6",
            veto_on_commit_only=True,
            http_post=fake_post,
        )
        action = agent.act(_make_obs(), _make_task())
        assert calls == ["qwen2.5vl:7b"]
        assert action.type == "type"
        assert action.text == "hello"


class TestClaudeSupervisorIntervention:
    def test_closes_open_tool_use_without_mutating_earlier_blocks(self) -> None:
        agent = ClaudeComputerUseAgent(api_key="test-key")
        mock_client = MagicMock()

        tool_block = SimpleNamespace(
            type="tool_use",
            id="toolu_open_123",
            name="computer",
            input={"action": "left_click", "coordinate": [200, 100]},
        )
        done_block = SimpleNamespace(type="text", text="All done.")

        mock_client.beta.messages.create.side_effect = [
            SimpleNamespace(content=[tool_block]),
            SimpleNamespace(content=[done_block]),
        ]
        agent._client = mock_client

        obs1 = _make_obs()
        task = _make_task()
        act1 = agent.act(obs1, task)
        assert isinstance(act1, BenchmarkAction)
        assert act1.type == "click"
        assert agent._last_tool_use_id == "toolu_open_123"

        # Snapshot existing messages to verify zero mutation of earlier image blocks
        prefix_before = copy.deepcopy(agent._messages)
        assert len(prefix_before) == 2

        ff_obs = BenchmarkObservation(
            screenshot=_dummy_png_bytes(color=(100, 150, 200)),
            viewport=(1000, 500),
            url="https://portal.example/after-mfa",
        )
        agent.on_supervisor_intervention(
            hint="MFA completed, continue with submit",
            delta_note="Session restored",
            fast_forward_obs=ff_obs,
        )

        # Open tool_use_id is cleanly closed, and earlier messages are byte-for-byte intact
        assert agent._last_tool_use_id is None
        assert agent._messages[:2] == prefix_before
        assert len(agent._messages) == 3
        appended = agent._messages[2]
        assert appended["role"] == "user"
        assert appended["content"][0]["type"] == "tool_result"
        assert appended["content"][0]["tool_use_id"] == "toolu_open_123"
        assert appended["content"][0]["content"][0]["type"] == "image"
        assert "MFA completed" in appended["content"][1]["text"]

        # Next act() proceeds cleanly without mutating the prefix or duplicating user turns
        act2 = agent.act(ff_obs, task)
        assert act2.type == "done"
        assert agent._messages[:2] == prefix_before
