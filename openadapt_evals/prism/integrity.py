"""Offline PRISM integrity pipeline (Appendix K of arXiv:2605.08261).

Three automated checks run offline before any agent is evaluated:
1. Coherence checking: resolve ``{{placeholder}}`` tokens in instructions and
   expected effects against each DataProfile so every reference is grounded.
2. Constraint-based feasibility checking: evaluate explicit and auto-derived
   preconditions (EntityExists, DataVolume, Threshold, MaxCount).
3. Triviality filtering: exclude configurations where the expected effect is
   already satisfied in the initial profile state before the agent acts.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from openadapt_evals.prism.schema import (
    AppPack,
    Constraint,
    DataProfile,
    ResolvedConfig,
    ScenarioInstance,
    ScenarioTemplate,
)

_PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")


class PlaceholderResolutionError(ValueError):
    """Raised when a template placeholder cannot be grounded in the profile."""


def _matches_where(row: Mapping[str, Any], where: Mapping[str, Any]) -> bool:
    for key, expected in where.items():
        if row.get(key) != expected:
            return False
    return True


def _resolve_token(
    token: str,
    profile: DataProfile,
    params: Mapping[str, Any],
) -> Any:
    token = token.strip()
    if token.startswith("param:"):
        key = token.split(":", 1)[1]
        if key not in params:
            raise PlaceholderResolutionError(f"Missing instance param: {key}")
        return params[key]

    if token.startswith("user:"):
        key = token.split(":", 1)[1]
        if key not in profile.user:
            raise PlaceholderResolutionError(f"Missing user field: {key}")
        return profile.user[key]

    if token.startswith("scalar:"):
        key = token.split(":", 1)[1]
        if key not in profile.scalars:
            raise PlaceholderResolutionError(f"Missing scalar field: {key}")
        return profile.scalars[key]

    if token.startswith("first:"):
        parts = token.split(":")
        if len(parts) != 3:
            raise PlaceholderResolutionError(f"Malformed first token: {token}")
        _, collection, field_name = parts
        rows = profile.collections.get(collection, ())
        if not rows or field_name not in rows[0]:
            raise PlaceholderResolutionError(f"Cannot resolve {token} in {profile.profile_id}")
        return rows[0][field_name]

    if token.startswith("position:"):
        parts = token.split(":")
        if len(parts) != 4:
            raise PlaceholderResolutionError(f"Malformed position token: {token}")
        _, collection, pos, field_name = parts
        rows = list(profile.collections.get(collection, ()))
        if not rows:
            raise PlaceholderResolutionError(f"Empty collection {collection} for {token}")
        if pos == "beginning":
            idx = 0
        elif pos == "middle":
            idx = len(rows) // 2
        elif pos == "end":
            idx = len(rows) - 1
        else:
            raise PlaceholderResolutionError(f"Unknown position {pos}")
        if field_name not in rows[idx]:
            raise PlaceholderResolutionError(f"Missing field {field_name} in {collection}")
        return rows[idx][field_name]

    if token.startswith("filter:"):
        # filter:<collection>:<key>=<val>:<field>
        parts = token.split(":")
        if len(parts) != 4 or "=" not in parts[2]:
            raise PlaceholderResolutionError(f"Malformed filter token: {token}")
        _, collection, cond, field_name = parts
        cond_k, cond_v = cond.split("=", 1)
        for row in profile.collections.get(collection, ()):
            if str(row.get(cond_k)) == cond_v and field_name in row:
                return row[field_name]
        raise PlaceholderResolutionError(f"No matching row for {token}")

    if token.startswith("safe_amount:"):
        # safe_amount:<scalar_field>:<fraction>
        parts = token.split(":")
        if len(parts) != 3:
            raise PlaceholderResolutionError(f"Malformed safe_amount token: {token}")
        _, scalar_field, frac_str = parts
        if scalar_field not in profile.scalars:
            raise PlaceholderResolutionError(f"Missing scalar {scalar_field}")
        val = float(profile.scalars[scalar_field]) * float(frac_str)
        return round(val, 2)

    if token in params:
        return params[token]
    if token in profile.user:
        return profile.user[token]
    if token in profile.scalars:
        return profile.scalars[token]

    raise PlaceholderResolutionError(f"Unresolved placeholder: {{{{{token}}}}}")


def resolve_placeholders(
    obj: Any,
    profile: DataProfile,
    params: Mapping[str, Any],
) -> Any:
    """Recursively resolve ``{{...}}`` placeholders in strings, lists, and dicts."""
    if isinstance(obj, str):
        # Exact full-string token preserves non-string types when appropriate
        full_match = _PLACEHOLDER_RE.fullmatch(obj.strip())
        if full_match and obj == obj.strip():
            return _resolve_token(full_match.group(1), profile, params)

        def _repl(match: re.Match[str]) -> str:
            return str(_resolve_token(match.group(1), profile, params))

        return _PLACEHOLDER_RE.sub(_repl, obj)

    if isinstance(obj, Mapping):
        return {k: resolve_placeholders(v, profile, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_placeholders(v, profile, params) for v in obj]
    if isinstance(obj, tuple):
        return tuple(resolve_placeholders(v, profile, params) for v in obj)
    return obj


def derive_implicit_constraints(template_text: str) -> list[Constraint]:
    """Auto-derive EntityExists constraints from collection placeholders."""
    derived: list[Constraint] = []
    seen: set[str] = set()
    for match in _PLACEHOLDER_RE.finditer(template_text):
        token = match.group(1).strip()
        if token.startswith(("first:", "position:", "filter:")):
            parts = token.split(":")
            if len(parts) >= 2 and parts[1] not in seen:
                seen.add(parts[1])
                derived.append(
                    Constraint(kind="entity_exists", collection=parts[1], min_count=1)
                )
    return derived


def check_feasibility(
    constraints: Sequence[Constraint],
    profile: DataProfile,
    params: Mapping[str, Any],
) -> tuple[bool, str]:
    """Evaluate all preconditions for a (profile, instance) pair."""
    for c in constraints:
        if c.kind in ("entity_exists", "data_volume"):
            rows = profile.collections.get(c.collection, ())
            matched = [r for r in rows if _matches_where(r, c.where)]
            if len(matched) < c.min_count:
                return (
                    False,
                    f"{c.kind} failed on {c.collection}: {len(matched)} < {c.min_count}",
                )
        elif c.kind == "max_count":
            rows = profile.collections.get(c.collection, ())
            matched = [r for r in rows if _matches_where(r, c.where)]
            limit = c.max_count if c.max_count is not None else 0
            if len(matched) > limit:
                return (
                    False,
                    f"max_count failed on {c.collection}: {len(matched)} > {limit}",
                )
        elif c.kind == "threshold":
            if c.field not in profile.scalars:
                return False, f"threshold missing scalar field {c.field}"
            actual = float(profile.scalars[c.field])
            required = (
                float(params[c.param_ref])
                if c.param_ref is not None and c.param_ref in params
                else float(c.min_value or 0.0)
            )
            if actual < required:
                return False, f"threshold failed: {c.field}={actual} < {required}"
        else:
            return False, f"unknown constraint kind: {c.kind}"
    return True, "ok"


def check_non_trivial(
    resolved_effect: Mapping[str, Any],
    profile: DataProfile,
) -> tuple[bool, str]:
    """Return True if the task is NOT already completed in the initial profile state."""
    if not resolved_effect:
        return True, "ok"

    collection = resolved_effect.get("collection")
    match_fields = resolved_effect.get("row_match")
    if collection and isinstance(match_fields, Mapping):
        for row in profile.collections.get(str(collection), ()):
            if all(str(row.get(k)) == str(v) for k, v in match_fields.items()):
                return False, f"trivial: matching row already exists in {collection}"

    scalar_field = resolved_effect.get("scalar_field")
    if scalar_field is not None and "target_value" in resolved_effect:
        if str(profile.scalars.get(str(scalar_field))) == str(
            resolved_effect["target_value"]
        ):
            return False, f"trivial: scalar {scalar_field} already equals target"

    return True, "ok"


@dataclass(frozen=True)
class IntegrityReport:
    """Offline compilation summary for a PRISM-Desktop pack or suite."""

    total_candidates: int
    verified_configs: tuple[ResolvedConfig, ...]
    rejected_infeasible: int
    rejected_incoherent: int
    rejected_trivial: int
    rejection_samples: tuple[str, ...] = field(default_factory=tuple)

    @property
    def verified_count(self) -> int:
        return len(self.verified_configs)

    @property
    def acceptance_rate(self) -> float:
        return (
            self.verified_count / self.total_candidates
            if self.total_candidates > 0
            else 0.0
        )


def _config_hash(parts: Sequence[str]) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def compile_verified_space(
    packs: Sequence[AppPack],
    *,
    max_rejection_samples: int = 20,
) -> IntegrityReport:
    """Compile and integrity-check the full combinatorial configuration space."""
    total = 0
    infeasible = 0
    incoherent = 0
    trivial = 0
    samples: list[str] = []
    verified: list[ResolvedConfig] = []

    for pack in packs:
        displays = pack.display_themes or ()
        states = pack.desktop_states or ()
        if not displays or not states:
            continue

        for scen in pack.scenarios:
            implicit_constraints = derive_implicit_constraints(
                scen.instruction_template
            )
            all_constraints = tuple(scen.constraints) + tuple(implicit_constraints)

            for inst in scen.instances:
                for profile in pack.data_profiles:
                    # Evaluate profile-level feasibility, coherence, and triviality once
                    # before multiplying by (displays x states).
                    axis_mult = len(displays) * len(states)
                    total += axis_mult

                    ok_feas, reason_feas = check_feasibility(
                        all_constraints, profile, inst.params
                    )
                    if not ok_feas:
                        infeasible += axis_mult
                        if len(samples) < max_rejection_samples:
                            samples.append(
                                f"{pack.app_id}/{scen.scenario_id}/{inst.instance_id}/{profile.profile_id}: {reason_feas}"
                            )
                        continue

                    try:
                        instruction = str(
                            resolve_placeholders(
                                scen.instruction_template, profile, inst.params
                            )
                        )
                        resolved_effect = resolve_placeholders(
                            scen.expected_effect, profile, inst.params
                        )
                    except PlaceholderResolutionError as exc:
                        incoherent += axis_mult
                        if len(samples) < max_rejection_samples:
                            samples.append(
                                f"{pack.app_id}/{scen.scenario_id}/{inst.instance_id}/{profile.profile_id}: {exc}"
                            )
                        continue

                    ok_nt, reason_nt = check_non_trivial(resolved_effect, profile)
                    if not ok_nt:
                        trivial += axis_mult
                        if len(samples) < max_rejection_samples:
                            samples.append(
                                f"{pack.app_id}/{scen.scenario_id}/{inst.instance_id}/{profile.profile_id}: {reason_nt}"
                            )
                        continue

                    for disp in displays:
                        for st in states:
                            cid = _config_hash(
                                (
                                    pack.app_id,
                                    scen.scenario_id,
                                    inst.instance_id,
                                    profile.profile_id,
                                    disp.config_id,
                                    st.state_id,
                                )
                            )
                            verified.append(
                                ResolvedConfig(
                                    config_id=cid,
                                    app_id=pack.app_id,
                                    scenario_id=scen.scenario_id,
                                    instance_id=inst.instance_id,
                                    profile_id=profile.profile_id,
                                    display_theme_id=disp.config_id,
                                    desktop_state_id=st.state_id,
                                    instruction=instruction,
                                    resolved_effect=resolved_effect,
                                    axes={
                                        "instance": inst.instance_id,
                                        "data_profile": profile.profile_id,
                                        "display_theme": disp.config_id,
                                        "ui_state": st.state_id,
                                    },
                                )
                            )

    return IntegrityReport(
        total_candidates=total,
        verified_configs=tuple(verified),
        rejected_infeasible=infeasible,
        rejected_incoherent=incoherent,
        rejected_trivial=trivial,
        rejection_samples=tuple(samples),
    )


def sample_configurations(
    configs: Sequence[ResolvedConfig],
    *,
    per_scenario: int = 10,
    seed: int = 0,
) -> list[ResolvedConfig]:
    """Deterministically sample up to ``per_scenario`` verified configs per (app, scenario)."""
    rng = random.Random(seed)
    by_scen: dict[tuple[str, str], list[ResolvedConfig]] = {}
    for cfg in configs:
        by_scen.setdefault((cfg.app_id, cfg.scenario_id), []).append(cfg)

    sampled: list[ResolvedConfig] = []
    for key in sorted(by_scen.keys()):
        pool = list(by_scen[key])
        rng.shuffle(pool)
        sampled.extend(pool[:per_scenario])
    return sampled
