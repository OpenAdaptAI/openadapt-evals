"""Zero-dollar subscription CLI agent for benchmark evaluation.

Wraps the ``gemini``, ``claude``, and ``codex`` subscription CLIs while
stripping paid API key environment variables so evaluation runs stay at
$0.00 paid API spend.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkObservation,
    BenchmarkTask,
)
from openadapt_evals.agents.base import (
    BenchmarkAgent,
    action_to_string,
    format_accessibility_tree,
    parse_action_response,
)

logger = logging.getLogger(__name__)

#: Paid API key environment variables stripped before spawning any CLI process.
STRIPPED_API_KEY_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
)

SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"gemini", "claude", "codex"})

_DEFAULT_SYSTEM_PROMPT = (
    "You are a desktop and web GUI automation agent. "
    "Return a single JSON object describing the next action with keys: "
    '"type" ("click"|"type"|"key"|"scroll"|"drag"|"wait"|"done"|"answer"), '
    'optional coordinates ("x", "y", "end_x", "end_y" in [0, 1]), '
    'optional "text", "key", "modifiers", "scroll_direction", '
    '"target_node_id", "target_name", "answer", "reasoning", and '
    'optional boolean "is_commit" (true when the action submits, saves, deletes, '
    "transfers, or otherwise mutates external state)."
)

SubprocessRunner = Callable[
    [list[str], str, dict[str, str], float],
    subprocess.CompletedProcess[str],
]


@dataclass(frozen=True)
class SupervisorIntervention:
    """Immutable append-only record of a supervisor intervention."""

    step_index: int
    hint: str
    delta_note: str = ""
    obs_summary: dict[str, Any] = field(default_factory=dict)


def build_sanitized_env(
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a copy of ``base_env`` with all paid API key variables removed."""
    env = dict(os.environ if base_env is None else base_env)
    for var in STRIPPED_API_KEY_VARS:
        env.pop(var, None)
    return env


def _summarize_observation(obs: BenchmarkObservation | None) -> dict[str, Any]:
    if obs is None:
        return {}
    summary: dict[str, Any] = {}
    if obs.url:
        summary["url"] = obs.url
    if obs.window_title:
        summary["window_title"] = obs.window_title
    if obs.viewport:
        summary["viewport"] = list(obs.viewport)
    if obs.screenshot:
        summary["screenshot_sha256"] = hashlib.sha256(obs.screenshot).hexdigest()[:16]
    return summary


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from raw or fenced CLI output."""
    stripped = text.strip()
    if not stripped:
        return None

    # 1. Direct JSON object
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # 2. Fenced ```json ... ``` block
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL)
    for block in fenced:
        try:
            obj = json.loads(block)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue

    # 3. Balanced brace scan for an embedded JSON object
    depth = 0
    start_idx: int | None = None
    for idx, ch in enumerate(stripped):
        if ch == "{":
            if depth == 0:
                start_idx = idx
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start_idx is not None:
                    candidate = stripped[start_idx : idx + 1]
                    try:
                        obj = json.loads(candidate)
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        start_idx = None
    return None


def parse_structured_action(
    response: str,
    observation: BenchmarkObservation | None = None,
) -> BenchmarkAction:
    """Parse structured JSON action output (with optional ``is_commit``).

    Falls back to :func:`parse_action_response` if no JSON object is found.
    """
    payload = _extract_json_object(response)
    if payload is None:
        return parse_action_response(response, observation=observation)

    # Some CLIs wrap output in {"result": "..."} or {"action": {...}}
    if "action" in payload and isinstance(payload["action"], dict):
        inner = dict(payload["action"])
        for outer_key in ("is_commit", "dismiss_modal", "shared_content"):
            if outer_key in payload and outer_key not in inner:
                inner[outer_key] = payload[outer_key]
        payload = inner
    elif "result" in payload and isinstance(payload["result"], str) and "type" not in payload:
        nested = _extract_json_object(payload["result"])
        if nested is not None:
            payload = nested

    action_type = str(payload.get("type", "")).strip().lower()
    if not action_type:
        return parse_action_response(response, observation=observation)

    raw_action: dict[str, Any] = {
        "response": response,
        "parsed_json": payload,
    }
    if "is_commit" in payload:
        raw_action["is_commit"] = bool(payload["is_commit"])
    if "dismiss_modal" in payload:
        raw_action["dismiss_modal"] = bool(payload["dismiss_modal"])
    if "shared_content" in payload:
        raw_action["shared_content"] = payload["shared_content"]
    if "reasoning" in payload:
        raw_action["reasoning"] = payload["reasoning"]
    for key in ("command", "path", "content"):
        if payload.get(key) is not None:
            raw_action[key] = payload[key]

    def _maybe_float(val: Any) -> float | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    x = _maybe_float(payload.get("x"))
    y = _maybe_float(payload.get("y"))
    end_x = _maybe_float(payload.get("end_x"))
    end_y = _maybe_float(payload.get("end_y"))

    if observation and observation.viewport:
        width, height = observation.viewport
        if width > 0 and height > 0:
            needs_norm = any(
                coord is not None and coord > 1.0
                for coord in (x, y, end_x, end_y)
            )
            if needs_norm:
                raw_action["normalized"] = True
                if x is not None:
                    x = x / width
                if y is not None:
                    y = y / height
                if end_x is not None:
                    end_x = end_x / width
                if end_y is not None:
                    end_y = end_y / height

    modifiers = payload.get("modifiers")
    if isinstance(modifiers, str):
        modifiers = [m.strip() for m in modifiers.split("+") if m.strip()]
    elif isinstance(modifiers, list):
        modifiers = [str(m) for m in modifiers]
    else:
        modifiers = None

    return BenchmarkAction(
        type=action_type,
        x=x,
        y=y,
        end_x=end_x,
        end_y=end_y,
        text=(
            str(payload["text"])
            if payload.get("text") is not None
            else (
                str(payload["command"])
                if action_type == "bash" and payload.get("command")
                else None
            )
        ),
        key=str(payload["key"]) if payload.get("key") is not None else None,
        modifiers=modifiers,
        scroll_direction=(
            str(payload["scroll_direction"]).lower()
            if payload.get("scroll_direction") is not None
            else None
        ),
        target_node_id=(
            str(payload["target_node_id"])
            if payload.get("target_node_id") is not None
            else None
        ),
        target_name=(
            str(payload["target_name"])
            if payload.get("target_name") is not None
            else None
        ),
        answer=str(payload["answer"]) if payload.get("answer") is not None else None,
        raw_action=raw_action,
    )


def _default_subprocess_runner(
    cmd: list[str],
    prompt: str,
    env: dict[str, str],
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=prompt,
        text=True,
        capture_output=True,
        env=env,
        timeout=timeout_seconds,
        check=False,
    )


class SubscriptionCliAgent(BenchmarkAgent):
    """BenchmarkAgent backed by ``gemini``, ``claude``, or ``codex`` CLIs.

    Strips paid API keys from the subprocess environment so calls run through
    the user's local subscription CLI at $0.00 API cost.
    """

    def __init__(
        self,
        provider: str = "gemini",
        *,
        model: str | None = None,
        cli_binary: str | None = None,
        timeout_seconds: float = 120.0,
        extra_args: list[str] | None = None,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
        max_history_turns: int = 8,
        runner: SubprocessRunner | None = None,
    ) -> None:
        normalized = provider.strip().lower()
        if normalized not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Unsupported provider {provider!r}; expected one of {sorted(SUPPORTED_PROVIDERS)}"
            )
        self.provider = normalized
        self.model = model
        self.cli_binary = cli_binary or normalized
        self.timeout_seconds = float(timeout_seconds)
        self.extra_args = list(extra_args or [])
        self.system_prompt = system_prompt
        self.max_history_turns = max_history_turns
        self._runner = runner or _default_subprocess_runner

        self._step_count: int = 0
        self._supervisor_interventions: list[SupervisorIntervention] = []
        self._transcript: list[dict[str, Any]] = []
        self._last_step_logs: dict[str, Any] = {}

    @property
    def supervisor_interventions(self) -> tuple[SupervisorIntervention, ...]:
        """Read-only view of all appended supervisor interventions."""
        return tuple(self._supervisor_interventions)

    @property
    def transcript(self) -> tuple[dict[str, Any], ...]:
        """Read-only view of the append-only episode transcript."""
        return tuple(self._transcript)

    def reset(self) -> None:
        """Reset per-episode state."""
        self._step_count = 0
        self._supervisor_interventions = []
        self._transcript = []
        self._last_step_logs = {}

    def on_supervisor_intervention(
        self,
        hint: str,
        delta_note: str = "",
        fast_forward_obs: BenchmarkObservation | None = None,
    ) -> None:
        """Append a supervisor intervention without mutating prior history."""
        obs_summary = _summarize_observation(fast_forward_obs)
        record = SupervisorIntervention(
            step_index=self._step_count,
            hint=hint,
            delta_note=delta_note,
            obs_summary=obs_summary,
        )
        self._supervisor_interventions.append(record)
        self._transcript.append(
            {
                "role": "supervisor",
                "step_index": self._step_count,
                "hint": hint,
                "delta_note": delta_note,
                "obs_summary": obs_summary,
            }
        )

    def _build_command(self, screenshot_path: Path | None) -> list[str]:
        cmd = [self.cli_binary]
        if self.provider == "claude":
            cmd.extend(["-p", "--output-format", "text"])
            if self.model:
                cmd.extend(["--model", self.model])
        elif self.provider == "gemini":
            cmd.extend(["-p", ""])
            if self.model:
                cmd.extend(["-m", self.model])
        elif self.provider == "codex":
            cmd.extend(["exec", "-"])
            if self.model:
                cmd.extend(["-m", self.model])
            if screenshot_path is not None:
                cmd.extend(["-i", str(screenshot_path)])
        cmd.extend(self.extra_args)
        return cmd

    def _build_prompt(
        self,
        observation: BenchmarkObservation,
        task: BenchmarkTask,
        history: list[tuple[BenchmarkObservation, BenchmarkAction]] | None,
        screenshot_path: Path | None,
    ) -> str:
        sections: list[str] = [
            self.system_prompt,
            f"TASK ID: {task.task_id}",
            f"INSTRUCTION: {task.instruction}",
        ]
        obs_lines = [f"STEP: {self._step_count}"]
        if observation.url:
            obs_lines.append(f"URL: {observation.url}")
        if observation.window_title:
            obs_lines.append(f"WINDOW: {observation.window_title}")
        if observation.viewport:
            obs_lines.append(f"VIEWPORT: {observation.viewport[0]}x{observation.viewport[1]}")
        if screenshot_path is not None:
            obs_lines.append(f"SCREENSHOT_PATH: {screenshot_path}")
        sections.append("\n".join(obs_lines))

        if observation.accessibility_tree:
            tree_text = format_accessibility_tree(observation.accessibility_tree)
            sections.append(f"ACCESSIBILITY_TREE:\n{tree_text[:4000]}")
        elif observation.accessibility_tree is None and screenshot_path is not None:
            viewport_note = (
                f" (viewport {observation.viewport[0]}x{observation.viewport[1]})"
                if observation.viewport
                else ""
            )
            sections.append(
                "VISUAL_GROUNDING_REQUIRED:\n"
                "The accessibility tree is unavailable for this screen. "
                "Locate buttons and controls visually in the attached screenshot"
                f"{viewport_note} and output pixel or normalized (0..1) (x, y) coordinates, "
                'for example: {"type":"click","x":...,"y":...,"is_commit":true}. '
                "Do not rely on text-only target_name clicks without (x, y) coordinates."
            )

        raw = observation.raw_observation or {}
        terminal_output = raw.get("terminal_output")
        if isinstance(terminal_output, str) and terminal_output.strip():
            sections.append(f"TERMINAL_OUTPUT:\n{terminal_output[:12000]}")
        document_text = raw.get("document_text")
        if isinstance(document_text, str) and document_text.strip():
            sections.append(f"DOCUMENT_CONTEXT:\n{document_text[:8000]}")

        if history:
            recent = history[-self.max_history_turns :]
            recent_start = max(0, len(recent) - 4)
            hist_lines = []
            for i, (past_obs, act) in enumerate(recent):
                hist_lines.append(f"  - step {i + 1}: {action_to_string(act)}")
                if i >= recent_start:
                    past_raw = getattr(past_obs, "raw_observation", None) or {}
                    out = past_raw.get("terminal_output")
                    if isinstance(out, str) and out.strip():
                        snippet = out.strip()[:1200].replace("\n", "\n      ")
                        hist_lines.append(f"      output: {snippet}")
            sections.append("RECENT_ACTIONS:\n" + "\n".join(hist_lines))

        if self._supervisor_interventions:
            sup_lines: list[str] = []
            for idx, item in enumerate(self._supervisor_interventions, start=1):
                line = f"  [{idx} @ step {item.step_index}] hint={item.hint}"
                if item.delta_note:
                    line += f" | delta={item.delta_note}"
                if item.obs_summary:
                    line += f" | obs={json.dumps(item.obs_summary, sort_keys=True)}"
                sup_lines.append(line)
            sections.append("SUPERVISOR_INTERVENTIONS:\n" + "\n".join(sup_lines))

        sections.append("Respond with ONLY a single JSON object for the next action.")
        return "\n\n".join(sections)

    def act(
        self,
        observation: BenchmarkObservation,
        task: BenchmarkTask,
        history: list[tuple[BenchmarkObservation, BenchmarkAction]] | None = None,
    ) -> BenchmarkAction:
        self._step_count += 1
        env = build_sanitized_env()
        temp_file: Path | None = None

        try:
            if observation.screenshot:
                with tempfile.NamedTemporaryFile(
                    suffix=".png", prefix="oa_cli_", delete=False
                ) as f:
                    f.write(observation.screenshot)
                    temp_file = Path(f.name)

            prompt = self._build_prompt(observation, task, history, temp_file)
            cmd = self._build_command(temp_file)

            proc = self._runner(cmd, prompt, env, self.timeout_seconds)
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "").strip() or (
                    f"{self.provider} CLI exited with code {proc.returncode}"
                )
                self._last_step_logs = {
                    "cost_usd": 0.0,
                    "provider": self.provider,
                    "model": self.model,
                    "returncode": proc.returncode,
                    "error": err_msg,
                }
                return BenchmarkAction(
                    type="error",
                    raw_action={
                        "reason": err_msg,
                        "error_type": "infrastructure",
                        "provider": self.provider,
                    },
                )

            action = parse_structured_action(proc.stdout, observation=observation)
            is_commit = bool((action.raw_action or {}).get("is_commit", False))
            self._transcript.append(
                {
                    "role": "assistant",
                    "step_index": self._step_count,
                    "action": action_to_string(action),
                    "is_commit": is_commit,
                }
            )
            self._last_step_logs = {
                "cost_usd": 0.0,
                "provider": self.provider,
                "model": self.model,
                "is_commit": is_commit,
                "returncode": 0,
            }
            return action
        except subprocess.TimeoutExpired:
            self._last_step_logs = {
                "cost_usd": 0.0,
                "provider": self.provider,
                "model": self.model,
                "error": "timeout",
            }
            return BenchmarkAction(
                type="error",
                raw_action={
                    "reason": f"{self.provider} CLI timed out after {self.timeout_seconds}s",
                    "error_type": "infrastructure",
                },
            )
        finally:
            if temp_file is not None:
                try:
                    temp_file.unlink(missing_ok=True)
                except OSError:
                    pass
