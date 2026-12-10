"""Blind-replay sanity audit (Section 2.1 & Remark 1 of arXiv:2605.08261).

Records a successful action sequence from a source agent on a static task
configuration and replays those exact actions blindly (ignoring all screen
observations) across both static and PRISM-varied configurations.

On static benchmarks, blind replay matches or beats the source agent
(E[SR(pi_R)] = pass@k). On a genuinely varied PRISM benchmark, blind replay
collapses near zero while an observation-driven agent retains accuracy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from openadapt_evals.prism.stats import WilsonInterval, wilson_interval


@dataclass(frozen=True)
class RecordedTrajectory:
    """A screen-blind sequence of actions captured from a successful rollout."""

    scenario_id: str
    actions: tuple[Any, ...]


class BlindReplayPolicy:
    """Executes a recorded action sequence without inspecting observations."""

    def __init__(self, trajectories: dict[str, RecordedTrajectory]) -> None:
        self._trajectories = dict(trajectories)

    def has_trajectory(self, scenario_id: str) -> bool:
        return scenario_id in self._trajectories

    def actions_for(self, scenario_id: str) -> tuple[Any, ...]:
        traj = self._trajectories.get(scenario_id)
        return traj.actions if traj is not None else ()

    def size_bytes(self) -> int:
        """Approximate serialized footprint of the blind replay script."""
        total = 0
        for scenario_id, traj in self._trajectories.items():
            total += len(scenario_id.encode("utf-8"))
            for act in traj.actions:
                total += len(repr(act).encode("utf-8"))
        return total


@dataclass(frozen=True)
class ReplayAuditReport:
    """Comparison of static vs. PRISM-varied blind-replay success rates."""

    static_ci: WilsonInterval
    varied_ci: WilsonInterval
    replay_size_bytes: int
    per_scenario_static: dict[str, float] = field(default_factory=dict)
    per_scenario_varied: dict[str, float] = field(default_factory=dict)

    @property
    def collapse_ratio(self) -> float:
        """Fraction of static blind-replay success eliminated by variation."""
        if self.static_ci.point <= 0.0:
            return 0.0
        return max(0.0, 1.0 - (self.varied_ci.point / self.static_ci.point))

    @property
    def resists_blind_replay(self) -> bool:
        """True when variation collapses blind replay below 15% absolute success."""
        return self.varied_ci.point < 0.15


def run_replay_audit(
    policy: BlindReplayPolicy,
    *,
    static_configs: Sequence[tuple[str, Any]],
    varied_configs: Sequence[tuple[str, Any]],
    execute_fn: Callable[[Any, tuple[Any, ...]], bool],
) -> ReplayAuditReport:
    """Run ``policy`` blindly on static and PRISM-varied configurations.

    Args:
        policy: BlindReplayPolicy holding one recorded successful trajectory per scenario.
        static_configs: Sequence of ``(scenario_id, config)`` pairs for the static baseline.
        varied_configs: Sequence of ``(scenario_id, config)`` pairs for PRISM-varied configs.
        execute_fn: Callable ``(config, actions) -> bool`` returning whether replaying
            ``actions`` verbatim succeeds on ``config``.
    """
    static_ok = 0
    varied_ok = 0
    scen_static_hits: dict[str, list[int]] = {}
    scen_varied_hits: dict[str, list[int]] = {}

    for scenario_id, cfg in static_configs:
        actions = policy.actions_for(scenario_id)
        ok = bool(actions) and bool(execute_fn(cfg, actions))
        static_ok += int(ok)
        scen_static_hits.setdefault(scenario_id, []).append(int(ok))

    for scenario_id, cfg in varied_configs:
        actions = policy.actions_for(scenario_id)
        ok = bool(actions) and bool(execute_fn(cfg, actions))
        varied_ok += int(ok)
        scen_varied_hits.setdefault(scenario_id, []).append(int(ok))

    return ReplayAuditReport(
        static_ci=wilson_interval(static_ok, len(static_configs)),
        varied_ci=wilson_interval(varied_ok, len(varied_configs)),
        replay_size_bytes=policy.size_bytes(),
        per_scenario_static={
            k: sum(v) / len(v) for k, v in sorted(scen_static_hits.items())
        },
        per_scenario_varied={
            k: sum(v) / len(v) for k, v in sorted(scen_varied_hits.items())
        },
    )
