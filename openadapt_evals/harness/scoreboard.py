"""Invariant 5-column scoreboard and longitudinal progress dashboard.

Computes:
- ``AVC_0``: Autonomous Verified Completion with zero human touches.
- ``AVC_H``: Verified Completion allowing human-in-the-loop touches.
- ``AVC_CL``: Verified Completion on continual-learning isolation slices.
- ``Native_Full``: Native full-score completion rate.
- ``SER``: Silent Error Rate (``receipt_outcome == "VERIFIED"`` and
  ``replay_success is False``).
- ``VCR`` (``verified_completion_rate``): Verified Completion Rate
  (``receipt_outcome == "VERIFIED"`` and ``replay_success is True``).
  Always reported immediately adjacent to ``SER``.
- ``unverified_rate``: Fraction of scored rows where ``receipt_outcome`` is in
  ``("COMPLETED_UNVERIFIED", "UNCERTAIN", "REFUSED", "HALTED")``.
- ``HEP``: Harmful Effect Probability (``harmful_effect is True``).
- ``p50_ms``: Median episode wall time in milliseconds.
- ``cost_usd``: Total model spend in USD.
- Exact two-sided McNemar p-values for paired arm comparisons.
- Interactive SVG/HTML longitudinal dashboard keyed by
  ``(git_sha, config_sha256, model_id, isolation_mode)``.
"""

from __future__ import annotations

import html
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from openadapt_evals.harness.runner import MetaMetricsRow

CONTINUAL_ISOLATION_MODES: frozenset[str] = frozenset(
    {"continual", "continual_learning", "online_continual", "shared_persistent"}
)

UNVERIFIED_RECEIPT_OUTCOMES: frozenset[str] = frozenset(
    {"COMPLETED_UNVERIFIED", "UNCERTAIN", "REFUSED", "HALTED"}
)


@dataclass(frozen=True)
class RunKey:
    """Unique provenance key for a longitudinal evaluation point."""

    git_sha: str
    config_sha256: str
    model_id: str
    isolation_mode: str = "iid_ephemeral"

    def as_tuple(self) -> tuple[str, str, str, str]:
        return (self.git_sha, self.config_sha256, self.model_id, self.isolation_mode)

    def label(self) -> str:
        short_sha = self.git_sha[:8] if self.git_sha else "unknown"
        short_cfg = self.config_sha256[:8] if self.config_sha256 else "nocfg"
        return f"{short_sha}:{short_cfg}:{self.model_id}:{self.isolation_mode}"


@dataclass(frozen=True)
class ScoreboardMetrics:
    """Invariant 5-column scoreboard plus safety, latency, and cost metrics.

    Reporting invariant: ``verified_completion_rate`` (VCR) is always reported
    immediately adjacent to ``ser`` (SER).
    """

    total_tasks: int
    scored_tasks: int
    avc_0: float
    avc_h: float
    avc_cl: float | None
    native_full: float
    ser: float
    hep: float
    p50_ms: float
    cost_usd: float
    mean_human_touches: float = 0.0
    verified_completion_rate: float = 0.0
    unverified_rate: float = 0.0

    @property
    def vcr(self) -> float:
        """Alias for ``verified_completion_rate``."""
        return self.verified_completion_rate

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_tasks": self.total_tasks,
            "scored_tasks": self.scored_tasks,
            "avc_0": self.avc_0,
            "avc_h": self.avc_h,
            "avc_cl": self.avc_cl,
            "native_full": self.native_full,
            "ser": self.ser,
            "verified_completion_rate": self.verified_completion_rate,
            "unverified_rate": self.unverified_rate,
            "hep": self.hep,
            "p50_ms": self.p50_ms,
            "cost_usd": self.cost_usd,
            "mean_human_touches": self.mean_human_touches,
        }


@dataclass(frozen=True)
class LongitudinalPoint:
    """One timestamped measurement on the longitudinal progress plot."""

    run_key: RunKey
    arm: str
    metrics: ScoreboardMetrics
    timestamp: str = ""
    suite: str = ""
    llm_calls: int | None = None
    verification_badge: str = ""


def _row_get(row: MetaMetricsRow | Mapping[str, Any], field: str, default: Any = None) -> Any:
    if isinstance(row, Mapping):
        return row.get(field, default)
    return getattr(row, field, default)


def compute_scoreboard(
    rows: Sequence[MetaMetricsRow | Mapping[str, Any]],
) -> ScoreboardMetrics:
    """Compute the invariant 5-column scoreboard from metrics rows."""
    total = len(rows)
    if total == 0:
        return ScoreboardMetrics(
            total_tasks=0,
            scored_tasks=0,
            avc_0=0.0,
            avc_h=0.0,
            avc_cl=None,
            native_full=0.0,
            ser=0.0,
            hep=0.0,
            p50_ms=0.0,
            cost_usd=0.0,
            mean_human_touches=0.0,
            verified_completion_rate=0.0,
            unverified_rate=0.0,
        )

    scored_rows = [r for r in rows if _row_get(r, "replay_success") is not None]
    n_scored = len(scored_rows)

    wall_values = [float(_row_get(r, "wall_ms", 0.0) or 0.0) for r in rows]
    p50_ms = float(statistics.median(wall_values)) if wall_values else 0.0
    total_cost = sum(float(_row_get(r, "cost_usd", 0.0) or 0.0) for r in rows)

    if n_scored == 0:
        return ScoreboardMetrics(
            total_tasks=total,
            scored_tasks=0,
            avc_0=0.0,
            avc_h=0.0,
            avc_cl=None,
            native_full=0.0,
            ser=0.0,
            hep=0.0,
            p50_ms=round(p50_ms, 2),
            cost_usd=round(total_cost, 6),
            mean_human_touches=0.0,
            verified_completion_rate=0.0,
            unverified_rate=0.0,
        )

    avc_0_hits = 0
    avc_h_hits = 0
    native_full_hits = 0
    ser_hits = 0
    vcr_hits = 0
    unverified_hits = 0
    hep_hits = 0
    touches_total = 0

    cl_scored = 0
    cl_hits = 0

    for row in scored_rows:
        replay_success = bool(_row_get(row, "replay_success"))
        touches = int(_row_get(row, "human_touches", 0) or 0)
        harmful = bool(_row_get(row, "harmful_effect", False))
        receipt = str(_row_get(row, "receipt_outcome", "") or "")
        iso_mode = str(_row_get(row, "isolation_mode", "iid_ephemeral") or "iid_ephemeral")
        v_score = _row_get(row, "verifier_score", None)

        touches_total += touches
        if replay_success and touches == 0:
            avc_0_hits += 1
        if replay_success:
            avc_h_hits += 1
        if replay_success and (v_score is None or float(v_score) >= 1.0):
            native_full_hits += 1
        if receipt == "VERIFIED" and replay_success is False:
            ser_hits += 1
        if receipt == "VERIFIED" and replay_success is True:
            vcr_hits += 1
        if receipt in UNVERIFIED_RECEIPT_OUTCOMES:
            unverified_hits += 1
        if harmful:
            hep_hits += 1

        if iso_mode in CONTINUAL_ISOLATION_MODES:
            cl_scored += 1
            if replay_success:
                cl_hits += 1

    avc_cl = (cl_hits / cl_scored) if cl_scored > 0 else None

    return ScoreboardMetrics(
        total_tasks=total,
        scored_tasks=n_scored,
        avc_0=round(avc_0_hits / n_scored, 6),
        avc_h=round(avc_h_hits / n_scored, 6),
        avc_cl=round(avc_cl, 6) if avc_cl is not None else None,
        native_full=round(native_full_hits / n_scored, 6),
        ser=round(ser_hits / n_scored, 6),
        hep=round(hep_hits / n_scored, 6),
        p50_ms=round(p50_ms, 2),
        cost_usd=round(total_cost, 6),
        mean_human_touches=round(touches_total / n_scored, 4),
        verified_completion_rate=round(vcr_hits / n_scored, 6),
        unverified_rate=round(unverified_hits / n_scored, 6),
    )


def mcnemar_exact_p(
    arm_a: Sequence[bool],
    arm_b: Sequence[bool],
) -> float:
    """Compute exact two-sided McNemar p-value for paired binary outcomes."""
    if len(arm_a) != len(arm_b):
        raise ValueError(
            f"Paired sequences must have equal length ({len(arm_a)} != {len(arm_b)})"
        )
    b = 0  # arm_a True, arm_b False
    c = 0  # arm_a False, arm_b True
    for a_val, b_val in zip(arm_a, arm_b):
        a_bool = bool(a_val)
        b_bool = bool(b_val)
        if a_bool and not b_bool:
            b += 1
        elif not a_bool and b_bool:
            c += 1

    n = b + c
    if n == 0:
        return 1.0

    k_max = min(b, c)
    tail = sum(math.comb(n, k) for k in range(k_max + 1)) * (0.5 ** n)
    return min(1.0, 2.0 * tail)


def load_jsonl_rows(path: Path | str) -> list[dict[str, Any]]:
    """Load MetaMetricsRow JSONL lines from disk."""
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                rows.append(json.loads(stripped))
    return rows


def render_scoreboard_markdown(
    rows: Sequence[LongitudinalPoint] | Mapping[str, ScoreboardMetrics],
) -> str:
    """Render a Markdown summary table with VCR immediately adjacent to SER."""
    header = (
        "| Arm | AVC_0 | SER | VCR | Unverified | AVC_H | AVC_CL | "
        "Native_Full | HEP | p50_ms | cost_usd |"
    )
    sep = "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    lines = [header, sep]

    items: list[tuple[str, ScoreboardMetrics]]
    if isinstance(rows, Mapping):
        items = list(rows.items())
    else:
        items = [(pt.arm, pt.metrics) for pt in rows]

    for label, m in items:
        avc_cl_str = f"{m.avc_cl:.1%}" if m.avc_cl is not None else "n/a"
        lines.append(
            f"| {label} | {m.avc_0:.1%} | {m.ser:.1%} | "
            f"{m.verified_completion_rate:.1%} | {m.unverified_rate:.1%} | "
            f"{m.avc_h:.1%} | {avc_cl_str} | {m.native_full:.1%} | "
            f"{m.hep:.1%} | {m.p50_ms:.1f} | ${m.cost_usd:.4f} |"
        )
    return "\n".join(lines)


def render_scoreboard_json(
    rows: Sequence[LongitudinalPoint] | Mapping[str, ScoreboardMetrics],
    *,
    indent: int = 2,
) -> str:
    """Serialize scoreboard rows to JSON with ``verified_completion_rate`` next to ``ser``."""
    if isinstance(rows, Mapping):
        payload: Any = {arm: metrics.as_dict() for arm, metrics in rows.items()}
    else:
        payload = [
            {
                "arm": pt.arm,
                "suite": pt.suite,
                "timestamp": pt.timestamp,
                "llm_calls": pt.llm_calls,
                "verification_badge": pt.verification_badge,
                "run_key": {
                    "git_sha": pt.run_key.git_sha,
                    "config_sha256": pt.run_key.config_sha256,
                    "model_id": pt.run_key.model_id,
                    "isolation_mode": pt.run_key.isolation_mode,
                },
                "metrics": pt.metrics.as_dict(),
            }
            for pt in rows
        ]
    return json.dumps(payload, indent=indent)


def _badge_html(pt: LongitudinalPoint) -> str:
    badge = pt.verification_badge
    if not badge:
        m = pt.metrics
        if m.verified_completion_rate > 0 and m.unverified_rate == 0.0:
            badge = "VERIFIED"
        elif m.verified_completion_rate == 0.0 and m.unverified_rate > 0:
            badge = "UNVERIFIED"
        elif m.verified_completion_rate > 0 and m.unverified_rate > 0:
            badge = "MIXED"
        else:
            badge = "NONE"

    upper = badge.upper()
    if "COMPLETED_UNVERIFIED" in upper or "UNVERIFIED" in upper:
        bg, fg = "#fef3c7", "#92400e"
    elif "VERIFIED" in upper:
        bg, fg = "#dcfce7", "#166534"
    elif "MIXED" in upper:
        bg, fg = "#e0f2fe", "#075985"
    else:
        bg, fg = "#f1f5f9", "#475569"
    return (
        f'<span class="badge" style="background:{bg};color:{fg};'
        f'padding:2px 6px;border-radius:4px;font-weight:600;font-size:11px;">'
        f"{html.escape(badge)}</span>"
    )


def render_longitudinal_svg(
    points: Sequence[LongitudinalPoint],
    *,
    width: int = 860,
    height: int = 340,
    title: str = "Longitudinal AVC_0, VCR, and SER Progress",
) -> str:
    """Render a self-contained SVG chart for longitudinal AVC_0, VCR, and SER."""
    pad_l, pad_r, pad_t, pad_b = 64, 32, 48, 64
    plot_w = max(100, width - pad_l - pad_r)
    plot_h = max(80, height - pad_t - pad_b)

    ordered = list(points)
    n = len(ordered)

    def _x(idx: int) -> float:
        if n <= 1:
            return pad_l + plot_w / 2.0
        return pad_l + (idx / (n - 1)) * plot_w

    def _y(rate: float) -> float:
        clamped = max(0.0, min(1.0, float(rate)))
        return pad_t + (1.0 - clamped) * plot_h

    grid_lines: list[str] = []
    for tick in (0.0, 0.25, 0.5, 0.75, 1.0):
        yy = _y(tick)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{pad_l + plot_w}" y2="{yy:.1f}" '
            f'stroke="#e2e8f0" stroke-dasharray="4 4" />'
        )
        grid_lines.append(
            f'<text x="{pad_l - 10}" y="{yy + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#475569">{int(tick * 100)}%</text>'
        )

    avc_coords = [f"{_x(i):.1f},{_y(p.metrics.avc_0):.1f}" for i, p in enumerate(ordered)]
    vcr_coords = [
        f"{_x(i):.1f},{_y(p.metrics.verified_completion_rate):.1f}"
        for i, p in enumerate(ordered)
    ]
    ser_coords = [f"{_x(i):.1f},{_y(p.metrics.ser):.1f}" for i, p in enumerate(ordered)]

    markers: list[str] = []
    x_labels: list[str] = []
    for i, pt in enumerate(ordered):
        cx = _x(i)
        cy_avc = _y(pt.metrics.avc_0)
        cy_vcr = _y(pt.metrics.verified_completion_rate)
        cy_ser = _y(pt.metrics.ser)
        tip = html.escape(
            f"{pt.arm} | {pt.run_key.label()} | "
            f"AVC_0={pt.metrics.avc_0:.1%} SER={pt.metrics.ser:.1%} "
            f"VCR={pt.metrics.verified_completion_rate:.1%} "
            f"Unverified={pt.metrics.unverified_rate:.1%} "
            f"HEP={pt.metrics.hep:.1%} p50={pt.metrics.p50_ms:.0f}ms"
        )
        markers.append(
            f'<circle class="pt-avc" cx="{cx:.1f}" cy="{cy_avc:.1f}" r="5" fill="#2563eb">'
            f"<title>{tip}</title></circle>"
        )
        markers.append(
            f'<circle class="pt-vcr" cx="{cx:.1f}" cy="{cy_vcr:.1f}" r="5" fill="#16a34a">'
            f"<title>{tip}</title></circle>"
        )
        markers.append(
            f'<circle class="pt-ser" cx="{cx:.1f}" cy="{cy_ser:.1f}" r="5" fill="#dc2626">'
            f"<title>{tip}</title></circle>"
        )
        short_lbl = html.escape(f"{pt.arm} ({pt.run_key.git_sha[:7]})")
        x_labels.append(
            f'<text x="{cx:.1f}" y="{pad_t + plot_h + 22}" text-anchor="middle" '
            f'font-size="10" fill="#334155">{short_lbl}</text>'
        )

    avc_poly = (
        f'<polyline class="line-avc" fill="none" stroke="#2563eb" stroke-width="2.5" '
        f'points="{" ".join(avc_coords)}" />'
        if avc_coords
        else ""
    )
    vcr_poly = (
        f'<polyline class="line-vcr" fill="none" stroke="#16a34a" stroke-width="2.5" '
        f'points="{" ".join(vcr_coords)}" />'
        if vcr_coords
        else ""
    )
    ser_poly = (
        f'<polyline class="line-ser" fill="none" stroke="#dc2626" stroke-width="2.5" '
        f'points="{" ".join(ser_coords)}" />'
        if ser_coords
        else ""
    )

    safe_title = html.escape(title)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="font-family:system-ui,sans-serif;background:#fff;">'
        f'<text x="{pad_l}" y="26" font-size="15" font-weight="600" fill="#0f172a">{safe_title}</text>'
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        f'fill="#f8fafc" stroke="#cbd5e1" />'
        + "".join(grid_lines)
        + avc_poly
        + vcr_poly
        + ser_poly
        + "".join(markers)
        + "".join(x_labels)
        + f'<text x="{pad_l + plot_w - 200}" y="26" font-size="11" fill="#2563eb">AVC_0</text>'
        + f'<text x="{pad_l + plot_w - 140}" y="26" font-size="11" fill="#dc2626">SER</text>'
        + f'<text x="{pad_l + plot_w - 95}" y="26" font-size="11" fill="#16a34a">VCR</text>'
        + "</svg>"
    )


def render_longitudinal_html(
    points: Sequence[LongitudinalPoint],
    *,
    title: str = "OpenAdapt Longitudinal Scoreboard",
    output_path: Path | str | None = None,
) -> str:
    """Generate a self-contained interactive HTML longitudinal dashboard."""
    svg = render_longitudinal_svg(points, title=title)
    rows_html: list[str] = []
    for pt in points:
        rk = pt.run_key
        m = pt.metrics
        avc_cl_str = f"{m.avc_cl:.1%}" if m.avc_cl is not None else "n/a"
        llm_calls_str = str(pt.llm_calls) if pt.llm_calls is not None else "n/a"
        rows_html.append(
            "<tr "
            f'data-git-sha="{html.escape(rk.git_sha)}" '
            f'data-config-sha256="{html.escape(rk.config_sha256)}" '
            f'data-model-id="{html.escape(rk.model_id)}" '
            f'data-isolation-mode="{html.escape(rk.isolation_mode)}">'
            f"<td>{html.escape(pt.arm)}</td>"
            f"<td>{_badge_html(pt)}</td>"
            f"<td><code>{html.escape(rk.git_sha[:10])}</code></td>"
            f"<td><code>{html.escape(rk.config_sha256[:10])}</code></td>"
            f"<td>{html.escape(rk.model_id)}</td>"
            f"<td>{html.escape(rk.isolation_mode)}</td>"
            f"<td>{m.avc_0:.1%}</td>"
            f"<td>{m.ser:.1%}</td>"
            f"<td>{m.verified_completion_rate:.1%}</td>"
            f"<td>{m.unverified_rate:.1%}</td>"
            f"<td>{html.escape(llm_calls_str)}</td>"
            f"<td>{m.avc_h:.1%}</td>"
            f"<td>{avc_cl_str}</td>"
            f"<td>{m.native_full:.1%}</td>"
            f"<td>{m.hep:.1%}</td>"
            f"<td>{m.p50_ms:.1f}</td>"
            f"<td>${m.cost_usd:.4f}</td>"
            "</tr>"
        )

    safe_title = html.escape(title)
    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>{safe_title}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 24px; color: #0f172a; }}
  .controls {{ margin: 12px 0; display: flex; gap: 16px; align-items: center; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 16px; font-size: 13px; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 6px 10px; text-align: left; }}
  th {{ background: #f1f5f9; }}
  code {{ font-family: ui-monospace, monospace; font-size: 12px; }}
</style>
</head>
<body>
<h1>{safe_title}</h1>
<div class="controls">
  <label><input type="checkbox" id="toggle-avc" checked /> Show AVC_0</label>
  <label><input type="checkbox" id="toggle-ser" checked /> Show SER</label>
  <label><input type="checkbox" id="toggle-vcr" checked /> Show VCR</label>
</div>
<div id="chart">{svg}</div>
<table>
  <thead>
    <tr>
      <th>Arm</th>
      <th>Verification</th>
      <th>git_sha</th>
      <th>config_sha256</th>
      <th>model_id</th>
      <th>isolation_mode</th>
      <th>AVC_0</th>
      <th>SER</th>
      <th>VCR</th>
      <th>Unverified</th>
      <th>LLM Calls</th>
      <th>AVC_H</th>
      <th>AVC_CL</th>
      <th>Native_Full</th>
      <th>HEP</th>
      <th>p50_ms</th>
      <th>cost_usd</th>
    </tr>
  </thead>
  <tbody>
    {"".join(rows_html)}
  </tbody>
</table>
<script>
  document.getElementById('toggle-avc').addEventListener('change', (e) => {{
    const disp = e.target.checked ? '' : 'none';
    document.querySelectorAll('.line-avc, .pt-avc').forEach(el => el.style.display = disp);
  }});
  document.getElementById('toggle-ser').addEventListener('change', (e) => {{
    const disp = e.target.checked ? '' : 'none';
    document.querySelectorAll('.line-ser, .pt-ser').forEach(el => el.style.display = disp);
  }});
  document.getElementById('toggle-vcr').addEventListener('change', (e) => {{
    const disp = e.target.checked ? '' : 'none';
    document.querySelectorAll('.line-vcr, .pt-vcr').forEach(el => el.style.display = disp);
  }});
</script>
</body>
</html>
"""
    if output_path is not None:
        p = Path(output_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc, encoding="utf-8")
    return doc


__all__ = [
    "CONTINUAL_ISOLATION_MODES",
    "UNVERIFIED_RECEIPT_OUTCOMES",
    "RunKey",
    "ScoreboardMetrics",
    "LongitudinalPoint",
    "compute_scoreboard",
    "mcnemar_exact_p",
    "load_jsonl_rows",
    "render_scoreboard_markdown",
    "render_scoreboard_json",
    "render_longitudinal_svg",
    "render_longitudinal_html",
]
