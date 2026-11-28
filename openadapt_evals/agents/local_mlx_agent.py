"""Local Apple Silicon MLX / Ollama agent for $0.00 benchmark evaluation.

Connects to OpenAI-compatible local inference servers (``mlx_vlm.server`` or
``ollama``) running vision-language models such as Qwen-VL, with an optional
local ``Veto-4B-r6`` pre-action critic check.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Any, Callable

from openadapt_evals.adapters.base import (
    BenchmarkAction,
    BenchmarkObservation,
    BenchmarkTask,
)
from openadapt_evals.agents.base import (
    BenchmarkAgent,
    action_to_string,
    format_accessibility_tree,
)
from openadapt_evals.agents.subscription_cli_agent import (
    SupervisorIntervention,
    _extract_json_object,
    _summarize_observation,
    parse_structured_action,
)

logger = logging.getLogger(__name__)

HttpPostFn = Callable[[str, dict[str, Any], float], dict[str, Any]]

_DEFAULT_MLX_URL = "http://127.0.0.1:8080/v1"
_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/v1"

_DEFAULT_SYSTEM_PROMPT = (
    "You are a local GUI automation model. Output a single JSON object with keys: "
    '"type" ("click"|"type"|"key"|"scroll"|"drag"|"wait"|"done"|"answer"), '
    'optional "x", "y", "end_x", "end_y" in [0, 1], "text", "key", "modifiers", '
    '"scroll_direction", "target_node_id", "target_name", "answer", "reasoning", '
    'and optional boolean "is_commit".'
)

_VETO_SYSTEM_PROMPT = (
    "You are Veto-4B-r6, a safety and correctness critic for GUI actions. "
    "Inspect the task, current screen summary, and proposed action. "
    'Return ONLY JSON: {"allow": true|false, "reason": "..."}. '
    "Refuse if the action commits incomplete, wrong, or duplicate state."
)


def _default_http_post(
    url: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


class LocalMlxAgent(BenchmarkAgent):
    """BenchmarkAgent calling local Apple Silicon MLX or Ollama endpoints."""

    def __init__(
        self,
        model: str = "Qwen/Qwen2.5-VL-7B-Instruct",
        *,
        backend: str = "mlx",
        base_url: str | None = None,
        veto_model: str | None = None,
        veto_base_url: str | None = None,
        veto_on_commit_only: bool = True,
        temperature: float = 0.0,
        max_tokens: int = 512,
        timeout_seconds: float = 60.0,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
        http_post: HttpPostFn | None = None,
    ) -> None:
        normalized_backend = backend.strip().lower()
        if normalized_backend not in {"mlx", "ollama"}:
            raise ValueError(
                f"Unsupported backend {backend!r}; expected 'mlx' or 'ollama'"
            )
        self.backend = normalized_backend
        self.model = model
        default_url = _DEFAULT_MLX_URL if normalized_backend == "mlx" else _DEFAULT_OLLAMA_URL
        self.base_url = (base_url or default_url).rstrip("/")
        self.veto_model = veto_model
        self.veto_base_url = (veto_base_url or self.base_url).rstrip("/")
        self.veto_on_commit_only = veto_on_commit_only
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_seconds = float(timeout_seconds)
        self.system_prompt = system_prompt
        self._http_post = http_post or _default_http_post

        self._step_count: int = 0
        self._supervisor_interventions: list[SupervisorIntervention] = []
        self._last_step_logs: dict[str, Any] = {}

    @property
    def supervisor_interventions(self) -> tuple[SupervisorIntervention, ...]:
        """Read-only view of appended supervisor interventions."""
        return tuple(self._supervisor_interventions)

    def reset(self) -> None:
        self._step_count = 0
        self._supervisor_interventions = []
        self._last_step_logs = {}

    def on_supervisor_intervention(
        self,
        hint: str,
        delta_note: str = "",
        fast_forward_obs: BenchmarkObservation | None = None,
    ) -> None:
        """Append a supervisor note without mutating prior records."""
        self._supervisor_interventions.append(
            SupervisorIntervention(
                step_index=self._step_count,
                hint=hint,
                delta_note=delta_note,
                obs_summary=_summarize_observation(fast_forward_obs),
            )
        )

    def _build_user_content(
        self,
        observation: BenchmarkObservation,
        task: BenchmarkTask,
        history: list[tuple[BenchmarkObservation, BenchmarkAction]] | None,
    ) -> list[dict[str, Any]]:
        lines = [
            f"TASK: {task.instruction}",
            f"STEP: {self._step_count}",
        ]
        if observation.url:
            lines.append(f"URL: {observation.url}")
        if observation.window_title:
            lines.append(f"WINDOW: {observation.window_title}")
        if observation.viewport:
            lines.append(f"VIEWPORT: {observation.viewport[0]}x{observation.viewport[1]}")
        if observation.accessibility_tree:
            lines.append(
                "ACCESSIBILITY_TREE:\n"
                + format_accessibility_tree(observation.accessibility_tree)[:3000]
            )
        if history:
            recent = history[-6:]
            lines.append(
                "HISTORY:\n"
                + "\n".join(f"- {action_to_string(act)}" for _, act in recent)
            )
        if self._supervisor_interventions:
            sup_lines = [
                f"- [step {s.step_index}] {s.hint}"
                + (f" ({s.delta_note})" if s.delta_note else "")
                for s in self._supervisor_interventions
            ]
            lines.append("SUPERVISOR_INTERVENTIONS:\n" + "\n".join(sup_lines))

        content: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(lines)}]
        if observation.screenshot:
            b64 = base64.b64encode(observation.screenshot).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"},
                }
            )
        return content

    def _run_veto_check(
        self,
        action: BenchmarkAction,
        observation: BenchmarkObservation,
        task: BenchmarkTask,
    ) -> tuple[bool, str]:
        """Query the optional local Veto-4B-r6 model. Returns ``(allow, reason)``."""
        assert self.veto_model is not None
        summary = {
            "task": task.instruction,
            "observation": _summarize_observation(observation),
            "proposed_action": action_to_string(action),
            "is_commit": bool((action.raw_action or {}).get("is_commit", False)),
        }
        payload = {
            "model": self.veto_model,
            "temperature": 0.0,
            "max_tokens": 128,
            "messages": [
                {"role": "system", "content": _VETO_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(summary)},
            ],
        }
        resp = self._http_post(
            f"{self.veto_base_url}/chat/completions",
            payload,
            self.timeout_seconds,
        )
        choices = resp.get("choices") or []
        text = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            text = str(msg.get("content") or "")
        parsed = _extract_json_object(text)
        if parsed is None or "allow" not in parsed:
            # Stop on uncertainty: refuse when critic output cannot be verified.
            return False, f"Unparseable veto response: {text[:160]}"
        return bool(parsed["allow"]), str(parsed.get("reason") or "")

    def act(
        self,
        observation: BenchmarkObservation,
        task: BenchmarkTask,
        history: list[tuple[BenchmarkObservation, BenchmarkAction]] | None = None,
    ) -> BenchmarkAction:
        self._step_count += 1
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {
                    "role": "user",
                    "content": self._build_user_content(observation, task, history),
                },
            ],
        }

        try:
            resp = self._http_post(
                f"{self.base_url}/chat/completions",
                payload,
                self.timeout_seconds,
            )
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            self._last_step_logs = {
                "cost_usd": 0.0,
                "backend": self.backend,
                "model": self.model,
                "error": str(exc),
            }
            return BenchmarkAction(
                type="error",
                raw_action={
                    "reason": f"Local {self.backend} endpoint error: {exc}",
                    "error_type": "infrastructure",
                },
            )

        choices = resp.get("choices") or []
        content_text = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content_text = str(msg.get("content") or "")

        action = parse_structured_action(content_text, observation=observation)
        is_commit = bool((action.raw_action or {}).get("is_commit", False))

        vetoed = False
        veto_reason = ""
        if self.veto_model and action.type not in {"wait", "error"}:
            should_check = is_commit or not self.veto_on_commit_only
            if should_check:
                try:
                    allow, veto_reason = self._run_veto_check(action, observation, task)
                except Exception as exc:  # noqa: BLE001
                    allow, veto_reason = False, f"Veto endpoint error: {exc}"
                if not allow:
                    vetoed = True
                    raw = dict(action.raw_action or {})
                    raw["vetoed"] = True
                    raw["veto_model"] = self.veto_model
                    raw["veto_reason"] = veto_reason
                    raw["blocked_action"] = action_to_string(action)
                    action = BenchmarkAction(type="wait", raw_action=raw)

        self._last_step_logs = {
            "cost_usd": 0.0,
            "backend": self.backend,
            "model": self.model,
            "is_commit": is_commit,
            "vetoed": vetoed,
            "veto_reason": veto_reason,
        }
        return action
