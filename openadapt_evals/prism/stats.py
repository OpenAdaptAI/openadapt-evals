"""Principled statistical aggregation for nested CUA benchmarks.

Implements Section 4 and Appendix H of "Computer Use at the Edge of the
Statistical Precipice" (arXiv:2605.08261):

1. Wilson score intervals for binary rollout outcomes (non-degenerate at p=0/1).
2. Hierarchical bootstrap across apps (fixed) -> scenarios -> config axes -> rollouts.
3. Matched-pair Mean Absolute Deviation (MAD) and 90th-percentile sensitivity
   along each independent environmental variability axis.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Mapping, Sequence


@dataclass(frozen=True)
class WilsonInterval:
    """Wilson score interval for a binomial proportion."""

    point: float
    center: float
    lower: float
    upper: float
    successes: int
    trials: int


def wilson_interval(
    successes: int,
    trials: int,
    *,
    z: float = 1.959963984540054,
) -> WilsonInterval:
    """Compute the Wilson score interval (Eq. 1 of arXiv:2605.08261).

    Provides near-nominal coverage even for small rollout budgets (e.g. R=3)
    and extreme success rates (p_hat = 0 or p_hat = 1), where Wald intervals
    collapse to zero width.
    """
    if trials < 0 or successes < 0 or successes > trials:
        raise ValueError(f"Invalid counts: successes={successes}, trials={trials}")
    if trials == 0:
        return WilsonInterval(
            point=0.0, center=0.5, lower=0.0, upper=1.0, successes=0, trials=0
        )

    p_hat = successes / trials
    z2 = z * z
    denom = 1.0 + z2 / trials
    center = (p_hat + z2 / (2.0 * trials)) / denom
    half_width = (
        z
        * math.sqrt((p_hat * (1.0 - p_hat)) / trials + z2 / (4.0 * trials * trials))
        / denom
    )
    return WilsonInterval(
        point=p_hat,
        center=center,
        lower=max(0.0, center - half_width),
        upper=min(1.0, center + half_width),
        successes=successes,
        trials=trials,
    )


@dataclass(frozen=True)
class RolloutRecord:
    """One binary evaluation rollout inside a nested PRISM benchmark hierarchy."""

    app: str
    scenario: str
    config_axes: Mapping[str, str]
    rollout_idx: int
    success: bool
    verified_completion: bool | None = None
    silent_error: bool | None = None

    def config_key(self, axes: Sequence[str] | None = None) -> tuple[tuple[str, str], ...]:
        keys = sorted(self.config_axes.keys()) if axes is None else list(axes)
        return tuple((k, str(self.config_axes.get(k, ""))) for k in keys)


@dataclass(frozen=True)
class BootstrapSummary:
    """Suite-level and per-app point estimates with hierarchical bootstrap CIs."""

    suite_mean: float
    ci_lower: float
    ci_upper: float
    per_app: dict[str, tuple[float, float, float]]
    n_replicates: int
    alpha: float
    trim: float = 0.0
    metric: str = "success"


def _trimmed_mean(values: Sequence[float], trim: float) -> float:
    if not values:
        return 0.0
    if trim <= 0.0:
        return sum(values) / len(values)
    ordered = sorted(values)
    k = int(math.floor(len(ordered) * trim))
    if 2 * k >= len(ordered):
        return ordered[len(ordered) // 2]
    sliced = ordered[k : len(ordered) - k]
    return sum(sliced) / len(sliced)


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _extract_outcome(record: RolloutRecord, metric: str) -> float | None:
    if metric == "success":
        return 1.0 if record.success else 0.0
    if metric == "verified_completion":
        if record.verified_completion is None:
            return None
        return 1.0 if record.verified_completion else 0.0
    if metric == "silent_error":
        if record.silent_error is None:
            return None
        return 1.0 if record.silent_error else 0.0
    raise ValueError(f"Unknown metric: {metric}")


def hierarchical_bootstrap(
    records: Sequence[RolloutRecord],
    *,
    n_replicates: int = 1000,
    alpha: float = 0.05,
    seed: int = 0,
    trim: float = 0.0,
    metric: str = "success",
) -> BootstrapSummary:
    """Compute suite-level and per-app CIs via hierarchical bootstrap.

    Follows Section 4.3 of arXiv:2605.08261:
    - Apps are treated as a fixed curated population (never resampled), so each
      app contributes equally regardless of scenario count.
    - Within each app:
      (1) resample scenarios with replacement,
      (2) within each sampled scenario, resample along active configuration
          buckets with replacement,
      (3) within each sampled configuration, resample rollouts with replacement.
    """
    if n_replicates < 1:
        raise ValueError("n_replicates must be >= 1")
    if not (0.0 < alpha < 1.0):
        raise ValueError("alpha must be in (0, 1)")

    # Build hierarchy: app -> scenario -> config_key -> list[float]
    tree: dict[str, dict[str, dict[tuple[tuple[str, str], ...], list[float]]]] = (
        defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    )
    for rec in records:
        val = _extract_outcome(rec, metric)
        if val is None:
            continue
        tree[rec.app][rec.scenario][rec.config_key()].append(val)

    if not tree:
        return BootstrapSummary(
            suite_mean=0.0,
            ci_lower=0.0,
            ci_upper=0.0,
            per_app={},
            n_replicates=n_replicates,
            alpha=alpha,
            trim=trim,
            metric=metric,
        )

    apps = sorted(tree.keys())

    # Point estimates: per-app mean over all rollouts in app, then suite mean across apps.
    app_point: dict[str, float] = {}
    app_scenarios: dict[str, list[list[list[float]]]] = {}
    for app in apps:
        all_vals: list[float] = []
        scen_list: list[list[list[float]]] = []
        for scen in sorted(tree[app].keys()):
            cfg_list: list[list[float]] = []
            for cfg_key in sorted(tree[app][scen].keys()):
                vals = tree[app][scen][cfg_key]
                cfg_list.append(vals)
                all_vals.extend(vals)
            scen_list.append(cfg_list)
        app_point[app] = sum(all_vals) / len(all_vals)
        app_scenarios[app] = scen_list

    suite_point = _trimmed_mean([app_point[a] for a in apps], trim)

    rng = random.Random(seed)
    suite_reps: list[float] = []
    app_reps: dict[str, list[float]] = {a: [] for a in apps}

    for _ in range(n_replicates):
        rep_app_means: list[float] = []
        for app in apps:
            scens = app_scenarios[app]
            n_scens = len(scens)
            app_total = 0.0
            app_count = 0
            # (1) Resample scenarios
            for _ in range(n_scens):
                cfgs = scens[rng.randrange(n_scens)]
                n_cfgs = len(cfgs)
                # (2) Resample configurations within scenario
                for _ in range(n_cfgs):
                    rolls = cfgs[rng.randrange(n_cfgs)]
                    n_rolls = len(rolls)
                    # (3) Resample rollouts within configuration
                    for _ in range(n_rolls):
                        app_total += rolls[rng.randrange(n_rolls)]
                        app_count += 1
            mean_a = app_total / app_count if app_count else 0.0
            app_reps[app].append(mean_a)
            rep_app_means.append(mean_a)
        suite_reps.append(_trimmed_mean(rep_app_means, trim))

    suite_reps.sort()
    lo_q = alpha / 2.0
    hi_q = 1.0 - alpha / 2.0

    per_app_summary: dict[str, tuple[float, float, float]] = {}
    for app in apps:
        reps = sorted(app_reps[app])
        per_app_summary[app] = (
            app_point[app],
            _quantile(reps, lo_q),
            _quantile(reps, hi_q),
        )

    return BootstrapSummary(
        suite_mean=suite_point,
        ci_lower=_quantile(suite_reps, lo_q),
        ci_upper=_quantile(suite_reps, hi_q),
        per_app=per_app_summary,
        n_replicates=n_replicates,
        alpha=alpha,
        trim=trim,
        metric=metric,
    )


@dataclass(frozen=True)
class AxisSensitivity:
    """Matched-pair sensitivity summary for one environmental variability axis."""

    axis: str
    mad: float
    p90_abs_delta: float
    matched_pairs: int
    per_app_mad: dict[str, float] = field(default_factory=dict)


def variability_mad(
    records: Sequence[RolloutRecord],
    *,
    axes: Sequence[str] | None = None,
    metric: str = "success",
) -> dict[str, AxisSensitivity]:
    """Compute matched-pair Mean Absolute Deviation (Appendix H, Eq. 2).

    For each axis, pairs configurations that share (app, scenario) and all OTHER
    axis values, differing only on the target axis, and computes the average
    and 90th-percentile magnitude |p_hat(c1) - p_hat(c2)|.
    """
    if not records:
        return {}

    discovered_axes: set[str] = set()
    for rec in records:
        discovered_axes.update(rec.config_axes.keys())
    target_axes = list(axes) if axes is not None else sorted(discovered_axes)

    # Aggregate mean outcome per (app, scenario, full_config_key)
    cfg_buckets: dict[tuple[str, str, tuple[tuple[str, str], ...]], list[float]] = (
        defaultdict(list)
    )
    all_axis_names = sorted(discovered_axes)
    for rec in records:
        val = _extract_outcome(rec, metric)
        if val is None:
            continue
        key = (rec.app, rec.scenario, rec.config_key(all_axis_names))
        cfg_buckets[key].append(val)

    cfg_means = {k: sum(v) / len(v) for k, v in cfg_buckets.items()}

    results: dict[str, AxisSensitivity] = {}
    for axis in target_axes:
        # Group by (app, scenario, other_axes) -> list[(axis_val, mean)]
        groups: dict[tuple[str, str, tuple[tuple[str, str], ...]], list[tuple[str, float]]] = (
            defaultdict(list)
        )
        for (app, scenario, full_cfg), mean_val in cfg_means.items():
            cfg_dict = dict(full_cfg)
            axis_val = cfg_dict.get(axis, "")
            other = tuple((k, v) for k, v in full_cfg if k != axis)
            groups[(app, scenario, other)].append((axis_val, mean_val))

        all_deltas: list[float] = []
        app_deltas: dict[str, list[float]] = defaultdict(list)
        for (app, _scenario, _other), entries in groups.items():
            if len(entries) < 2:
                continue
            entries.sort(key=lambda item: item[0])
            for i in range(len(entries)):
                for j in range(i + 1, len(entries)):
                    if entries[i][0] == entries[j][0]:
                        continue
                    delta = abs(entries[i][1] - entries[j][1])
                    all_deltas.append(delta)
                    app_deltas[app].append(delta)

        if not all_deltas:
            results[axis] = AxisSensitivity(
                axis=axis, mad=0.0, p90_abs_delta=0.0, matched_pairs=0, per_app_mad={}
            )
            continue

        all_deltas.sort()
        per_app_mad = {
            app: sum(ds) / len(ds) for app, ds in sorted(app_deltas.items()) if ds
        }
        results[axis] = AxisSensitivity(
            axis=axis,
            mad=sum(all_deltas) / len(all_deltas),
            p90_abs_delta=_quantile(all_deltas, 0.90),
            matched_pairs=len(all_deltas),
            per_app_mad=per_app_mad,
        )

    return results
