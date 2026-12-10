"""Declarative data schema for PRISM-Desktop.

Engine code never names or branches on a specific application. Every app,
scenario template, data profile, display/theme config, and initial desktop
state lives in declarative pack data loaded into these dataclasses.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class Constraint:
    """Precondition constraint evaluated against a DataProfile + instance params.

    Supported ``kind`` values (Appendix K.2 of arXiv:2605.08261):
    - ``entity_exists``: at least ``min_count`` records in ``collection`` matching ``where``.
    - ``data_volume``: at least ``min_count`` records in ``collection`` matching compound ``where``.
    - ``threshold``: numeric profile field ``field`` >= ``min_value`` (or ``param_ref``).
    - ``max_count``: at most ``max_count`` records in ``collection`` matching ``where``.
    """

    kind: str
    collection: str = ""
    field: str = ""
    where: Mapping[str, Any] = dc_field(default_factory=dict)
    min_count: int = 1
    max_count: int | None = None
    min_value: float | None = None
    param_ref: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Constraint":
        return cls(
            kind=str(data["kind"]),
            collection=str(data.get("collection", "")),
            field=str(data.get("field", "")),
            where=dict(data.get("where", {})),
            min_count=int(data.get("min_count", 1)),
            max_count=int(data["max_count"]) if data.get("max_count") is not None else None,
            min_value=float(data["min_value"]) if data.get("min_value") is not None else None,
            param_ref=str(data["param_ref"]) if data.get("param_ref") is not None else None,
        )


@dataclass(frozen=True)
class DataProfile:
    """Seeded local application data profile (DB / file tree / user identity)."""

    profile_id: str
    user: Mapping[str, Any]
    collections: Mapping[str, Sequence[Mapping[str, Any]]]
    scalars: Mapping[str, Any] = dc_field(default_factory=dict)
    seed_artifact: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DataProfile":
        return cls(
            profile_id=str(data["profile_id"]),
            user=dict(data.get("user", {})),
            collections={
                str(k): [dict(row) for row in v]
                for k, v in data.get("collections", {}).items()
            },
            scalars=dict(data.get("scalars", {})),
            seed_artifact=str(data.get("seed_artifact", "")),
        )


@dataclass(frozen=True)
class DisplayThemeConfig:
    """Desktop display and visual theme variation axis."""

    config_id: str
    width: int
    height: int
    dpi: int
    gtk_theme: str
    font_scale: float = 1.0
    color_scheme: str = "light"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DisplayThemeConfig":
        return cls(
            config_id=str(data["config_id"]),
            width=int(data["width"]),
            height=int(data["height"]),
            dpi=int(data["dpi"]),
            gtk_theme=str(data["gtk_theme"]),
            font_scale=float(data.get("font_scale", 1.0)),
            color_scheme=str(data.get("color_scheme", "light")),
        )


@dataclass(frozen=True)
class DesktopStateConfig:
    """Initial desktop windowing and focus state variation axis."""

    state_id: str
    window_mode: str  # maximized | tiled_left | tiled_right | floating_center | floating_offset
    initial_screen: str  # default | secondary_tab | settings | search | file_dialog
    background_windows: tuple[str, ...] = ()
    notification_banner: bool = False
    window_x: int = 0
    window_y: int = 0

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DesktopStateConfig":
        return cls(
            state_id=str(data["state_id"]),
            window_mode=str(data["window_mode"]),
            initial_screen=str(data.get("initial_screen", "default")),
            background_windows=tuple(str(w) for w in data.get("background_windows", ())),
            notification_banner=bool(data.get("notification_banner", False)),
            window_x=int(data.get("window_x", 0)),
            window_y=int(data.get("window_y", 0)),
        )


@dataclass(frozen=True)
class ScenarioInstance:
    """Concrete parameter binding for a ScenarioTemplate."""

    instance_id: str
    params: Mapping[str, Any]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ScenarioInstance":
        return cls(
            instance_id=str(data["instance_id"]),
            params=dict(data.get("params", {})),
        )


@dataclass(frozen=True)
class ScenarioTemplate:
    """Parameterized task template with constraints and verification spec."""

    scenario_id: str
    task_type: str  # "action" | "ir"
    instruction_template: str
    instances: tuple[ScenarioInstance, ...]
    constraints: tuple[Constraint, ...] = ()
    expected_effect: Mapping[str, Any] = dc_field(default_factory=dict)
    initial_trivial_check: Mapping[str, Any] = dc_field(default_factory=dict)
    tags: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ScenarioTemplate":
        return cls(
            scenario_id=str(data["scenario_id"]),
            task_type=str(data.get("task_type", "action")),
            instruction_template=str(data["instruction_template"]),
            instances=tuple(ScenarioInstance.from_dict(i) for i in data.get("instances", ())),
            constraints=tuple(Constraint.from_dict(c) for c in data.get("constraints", ())),
            expected_effect=dict(data.get("expected_effect", {})),
            initial_trivial_check=dict(data.get("initial_trivial_check", {})),
            tags=tuple(str(t) for t in data.get("tags", ())),
        )


@dataclass(frozen=True)
class AppPack:
    """Self-contained declarative pack for one real desktop or enterprise app."""

    app_id: str
    domain: str
    launch_cmd: tuple[str, ...]
    os_targets: tuple[str, ...]
    scenarios: tuple[ScenarioTemplate, ...]
    data_profiles: tuple[DataProfile, ...]
    display_themes: tuple[DisplayThemeConfig, ...] = ()
    desktop_states: tuple[DesktopStateConfig, ...] = ()

    @classmethod
    def from_json(
        cls,
        path: Path | str,
        *,
        shared_axes_path: Path | str | None = None,
    ) -> "AppPack":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        shared_display: tuple[DisplayThemeConfig, ...] = ()
        shared_states: tuple[DesktopStateConfig, ...] = ()
        if shared_axes_path is not None:
            shared = json.loads(Path(shared_axes_path).read_text(encoding="utf-8"))
            shared_display = tuple(
                DisplayThemeConfig.from_dict(d) for d in shared.get("display_themes", ())
            )
            shared_states = tuple(
                DesktopStateConfig.from_dict(s) for s in shared.get("desktop_states", ())
            )

        own_display = tuple(
            DisplayThemeConfig.from_dict(d) for d in raw.get("display_themes", ())
        )
        own_states = tuple(
            DesktopStateConfig.from_dict(s) for s in raw.get("desktop_states", ())
        )

        return cls(
            app_id=str(raw["app_id"]),
            domain=str(raw["domain"]),
            launch_cmd=tuple(str(arg) for arg in raw.get("launch_cmd", ())),
            os_targets=tuple(str(t) for t in raw.get("os_targets", ("linux_xvfb",))),
            scenarios=tuple(ScenarioTemplate.from_dict(s) for s in raw.get("scenarios", ())),
            data_profiles=tuple(DataProfile.from_dict(p) for p in raw.get("data_profiles", ())),
            display_themes=own_display or shared_display,
            desktop_states=own_states or shared_states,
        )


@dataclass(frozen=True)
class ResolvedConfig:
    """One verified, ready-to-run PRISM-Desktop configuration."""

    config_id: str
    app_id: str
    scenario_id: str
    instance_id: str
    profile_id: str
    display_theme_id: str
    desktop_state_id: str
    instruction: str
    resolved_effect: Mapping[str, Any]
    axes: Mapping[str, str]


def load_all_packs(packs_dir: Path | str) -> list[AppPack]:
    """Load every declarative AppPack JSON in ``packs_dir`` with shared desktop axes."""
    pdir = Path(packs_dir)
    shared_axes = pdir / "desktop_axes.json"
    shared_arg = shared_axes if shared_axes.exists() else None
    packs: list[AppPack] = []
    for path in sorted(pdir.glob("*.json")):
        if path.name == "desktop_axes.json":
            continue
        packs.append(AppPack.from_json(path, shared_axes_path=shared_arg))
    return packs
