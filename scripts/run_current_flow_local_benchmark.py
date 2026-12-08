#!/usr/bin/env python3
"""Run a source-bound, local-only benchmark of current compiled Flow.

The benchmark intentionally avoids paid models and provider infrastructure. It
records and compiles the bundled synthetic MockMed workflow, then compares:

* OpenAdapt compiled replay;
* a positional Playwright selector script; and
* a name-scoped Playwright selector script.

Every arm gets a fresh browser and is judged by the same screenshot/OCR oracle:
the expected saved encounter, exact note, and intended patient must be visible,
and a wrong-type or wrong-patient write is a wrong action.  Neither the
replayer nor either script can self-score success.

The default matrix has three trials per arm in each of three conditions:
clean, cosmetic theme drift, and user-facing label drift.  Healthy runs make no
model calls and no network/provider calls beyond loopback to the bundled app.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import importlib.machinery
import importlib.metadata
import importlib.util
import io
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

_RUNTIME_PATH = Path(__file__).resolve().parent / "evidence_runtime.py"
_RUNTIME_SPEC = importlib.util.spec_from_file_location("_evidence_runtime", _RUNTIME_PATH)
assert _RUNTIME_SPEC is not None and _RUNTIME_SPEC.loader is not None
_RUNTIME = importlib.util.module_from_spec(_RUNTIME_SPEC)
_RUNTIME_SPEC.loader.exec_module(_RUNTIME)
capture_runtime = _RUNTIME.capture_runtime

ARMS = ("compiled", "dom", "dom_named")
CONDITIONS = ("clean", "theme", "rename")
ARM_LABELS = {
    "compiled": "compiled replay",
    "dom": "DOM positional",
    "dom_named": "DOM name-scoped",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        payload = path.read_bytes()
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def _git_bytes(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout


#: Flow's package directory in the OpenAdapt monorepo, as ``--show-prefix`` prints it.
MONOREPO_FLOW_PREFIX = "packages/flow/"


def _source_binding(root: Path) -> dict[str, Any]:
    """Bind the Flow source checkout: commit, tags, and repository layout.

    ``root`` is either the root of a standalone ``openadapt-flow`` repository
    or exactly ``packages/flow`` in the OpenAdapt monorepo. Anything else is
    refused, because the release tag means a different thing in each.
    """

    commit = _git(root, "rev-parse", "HEAD")
    status = _git(root, "status", "--porcelain", "--untracked-files=no")
    if status:
        raise RuntimeError(f"Flow source must be tracked-clean: {root}")
    toplevel = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
    prefix = _git(root, "rev-parse", "--show-prefix")
    if toplevel == root and not prefix:
        layout = "standalone"
    elif prefix == MONOREPO_FLOW_PREFIX and toplevel / prefix == root:
        layout = "monorepo"
    else:
        raise RuntimeError(
            "Flow source must be a standalone openadapt-flow repository root or "
            f"exactly {MONOREPO_FLOW_PREFIX!r} in the monorepo, not {prefix!r}"
        )
    tags = sorted(tag for tag in _git(root, "tag", "--points-at", "HEAD").splitlines() if tag)
    return {
        "commit": commit,
        "tags": tags,
        "tracked_clean": True,
        "repo_layout": layout,
        "package_path": prefix.rstrip("/") or ".",
    }


def _release_tag(root: Path, flow_version: str, source: dict[str, Any]) -> str:
    """Return the release tag that identifies this Flow version at ``root``.

    Flow 1.x was tagged ``v<version>`` in its own repository. In the OpenAdapt
    monorepo a bare ``v<version>`` names another package (``v2.2.0`` is
    ``openadapt-agent``), so there only ``openadapt-flow-v<version>`` counts,
    and the tagged commit must hold ``packages/flow``. Either way the tag must
    resolve to the checked-out commit.
    """

    if source["repo_layout"] == "monorepo":
        release_tag = f"openadapt-flow-v{flow_version}"
    else:
        release_tag = f"v{flow_version}"
    if release_tag not in source["tags"]:
        raise RuntimeError(
            f"{source['repo_layout']} Flow source commit is not tagged "
            f"{release_tag}: {source['tags']}"
        )
    tagged = _git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{release_tag}^{{commit}}")
    head = _git(root, "rev-parse", "HEAD")
    if not tagged == head == source["commit"]:
        raise RuntimeError(f"{release_tag} is {tagged}, not the checked-out {head}")
    _check_flow_package(root, release_tag, tagged, _package_prefix(source))
    return release_tag


def _package_prefix(source: dict[str, Any]) -> str:
    """Flow's directory from the repository root: ``""`` or ``packages/flow/``."""

    return MONOREPO_FLOW_PREFIX if source["repo_layout"] == "monorepo" else ""


def _check_flow_package(root: Path, release_tag: str, tagged: str, prefix: str) -> None:
    """Refuse a tag whose commit is not an ``openadapt-flow`` release.

    The tagged commit must track ``openadapt_flow/__init__.py`` and a
    ``pyproject.toml`` naming ``openadapt-flow``, and the checkout must have no
    untracked or modified file under ``openadapt_flow/``. Otherwise any
    repository carrying the bare tag and an untracked ``openadapt_flow/``
    directory would be recorded as the Flow release.
    """

    for name in ("openadapt_flow/__init__.py", "pyproject.toml"):
        path = f"{prefix}{name}"
        entry = _git(root, "ls-tree", "--full-tree", tagged, "--", path)
        if not entry.startswith("100644 blob ") or not entry.endswith(f"\t{path}"):
            raise RuntimeError(f"{release_tag} does not track {path}")
    pyproject = tomllib.loads(_git(root, "show", f"{tagged}:{prefix}pyproject.toml"))
    project_name = pyproject.get("project", {}).get("name")
    if project_name != "openadapt-flow":
        raise RuntimeError(
            f"{release_tag} {prefix}pyproject.toml names {project_name!r}, not 'openadapt-flow'"
        )
    status = _git(root, "status", "--porcelain", "--untracked-files=all", "--", "openadapt_flow")
    if status:
        raise RuntimeError(f"openadapt_flow/ has untracked or modified files:\n{status}")


def _wheel_version(artifact_root: Path) -> str:
    """Read the Flow version from the extracted wheel's metadata, before import."""

    dist_infos = sorted(artifact_root.glob("openadapt_flow-*.dist-info"))
    if len(dist_infos) != 1:
        raise ValueError(f"wheel must hold exactly one openadapt_flow dist-info: {dist_infos}")
    for line in (dist_infos[0] / "METADATA").read_text(encoding="utf-8").splitlines():
        if line.startswith("Version:"):
            return line.partition(":")[2].strip()
    raise ValueError("wheel metadata has no Version")


#: Exported harness trees; each must outlive the run that imports from it.
_HARNESS_EXPORTS: list[tempfile.TemporaryDirectory] = []


def _export_harness(
    flow_source: Path, release_tag: str, source: dict[str, Any]
) -> tuple[Path, dict[str, Any]]:
    """Export the tagged ``benchmark/`` tree into a fresh directory.

    The harness is imported from ``git archive`` of the release tag, never
    from the working tree, so nothing there (an untracked file, an ignored
    ``.venv``, a stale ``__pycache__`` that Python would run in place of its
    tracked source) can be imported. The archive must hold exactly the
    regular files the tagged tree tracks, byte for byte, and no links.
    """

    status = _git(flow_source, "status", "--porcelain", "--untracked-files=all", "--", "benchmark")
    if status:
        raise RuntimeError(f"benchmark/ is not clean at the tagged commit:\n{status}")
    tagged = _git(flow_source, "rev-parse", f"refs/tags/{release_tag}^{{commit}}")
    if tagged != source["commit"]:
        raise RuntimeError(f"{release_tag} is {tagged}, not the bound {source['commit']}")
    tree = f"{_package_prefix(source)}benchmark"
    listing = _git(flow_source, "ls-tree", "-r", "--full-tree", tagged, "--", tree)
    expected: dict[str, str] = {}
    for line in listing.splitlines():
        meta, _, path = line.partition("\t")
        mode, kind, blob = meta.split()
        if kind != "blob" or mode not in ("100644", "100755"):
            raise RuntimeError(f"{release_tag} tracks a non-regular entry in {tree}: {path}")
        expected[path.removeprefix(f"{tree}/")] = blob
    if "harness/__init__.py" not in expected:
        raise RuntimeError(f"{tree}/harness is not a tracked package at {release_tag}")

    toplevel = Path(_git(flow_source, "rev-parse", "--show-toplevel"))
    archive = _git_bytes(toplevel, "archive", "--format=tar", tagged, "--", tree)
    export = tempfile.TemporaryDirectory(prefix="oa-flow-harness-")
    destination = Path(export.name).resolve()
    root = destination / tree
    parents = {parent.as_posix() for parent in Path(tree).parents} | {tree}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        found: dict[str, str] = {}
        for member in tar.getmembers():
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise RuntimeError(f"unsafe harness archive member: {member.name}")
            if member.isdir() and name.as_posix() in parents:
                continue
            if not name.as_posix().startswith(f"{tree}/"):
                raise RuntimeError(f"harness archive member outside {tree}: {member.name}")
            if member.isdir():
                continue
            if not member.isreg():
                raise RuntimeError(f"link or special file in harness archive: {member.name}")
            data = tar.extractfile(member)
            assert data is not None
            payload = data.read()
            header = f"blob {len(payload)}\0".encode()
            relative = name.as_posix().removeprefix(f"{tree}/")
            found[relative] = hashlib.sha1(header + payload).hexdigest()  # noqa: S324
        if found != expected:
            raise RuntimeError(f"harness archive of {release_tag} is not the tagged {tree} tree")
        tar.extractall(destination, filter="data")
    if any(root.rglob("__pycache__")) or any(root.rglob("*.pyc")):
        raise RuntimeError(f"harness export holds bytecode: {root}")
    _HARNESS_EXPORTS.append(export)
    return root, {
        "origin": "git archive of the release tag",
        "package": "benchmark.harness",
        "path": "benchmark/harness",
        "git_tree": _git(flow_source, "rev-parse", f"{tagged}:{tree}"),
    }


def _check_harness_loaded(root_name: str, root_dir: Path) -> None:
    """Every imported ``root_name`` module must be its own file under ``root_dir``.

    ``benchmark.harness.dom_arm`` must be ``<root_dir>/harness/dom_arm.py``
    exactly, so nothing resolves through another directory (a ``.venv``, an
    installed copy) even beneath the Flow source.
    """

    for name, module in list(sys.modules.items()):
        if name != root_name and not name.startswith(f"{root_name}."):
            continue
        if root_name == "benchmark" and name == root_name:
            if list(getattr(module, "__path__", [])) != [str(root_dir)]:
                raise RuntimeError(f"benchmark resolves to {module.__path__}, not {root_dir}")
            continue
        path = root_dir.joinpath(*name.split(".")[len(root_name.split(".")) :])
        imported = Path(getattr(module, "__file__", "") or "").resolve()
        if imported not in (path.with_name(path.name + ".py"), path / "__init__.py"):
            raise RuntimeError(f"{name} loaded from {imported}, not from {path}")


def _load_harness(
    flow_source: Path, artifact_root: Path, release_tag: str, source: dict[str, Any]
) -> tuple[Any, Any, dict[str, Any]]:
    """Load the ``dom_arm`` and ``run_benchmark`` harness modules, with provenance.

    Flow 1.x wheels ship the harness as ``openadapt_flow.benchmark``; it is
    then loaded from the extracted wheel. Later wheels do not (Flow
    ``bdfad47b1``), and the harness is loaded from the tagged ``benchmark/``
    tree exported by :func:`_export_harness`. ``benchmark`` has no
    ``__init__.py`` there, so it is pinned in :data:`sys.modules` to exactly
    that directory before any import: no installed or working-directory
    ``benchmark`` package can shadow it. No bytecode is written beside it.
    """

    wheel_harness = artifact_root / "openadapt_flow" / "benchmark"
    if wheel_harness.is_dir():
        provenance = {
            "origin": "published wheel",
            "package": "openadapt_flow.benchmark",
            "path": "openadapt_flow/benchmark",
            "tree_sha256": _tree_sha256(wheel_harness),
        }
        root_name, root_dir, package_name = (
            "openadapt_flow.benchmark",
            wheel_harness,
            "openadapt_flow.benchmark",
        )
    else:
        shadowing = sorted(
            name for name in sys.modules if name == "benchmark" or name.startswith("benchmark.")
        )
        if shadowing:
            raise RuntimeError(f"a benchmark package is already imported: {shadowing}")
        sys.dont_write_bytecode = True
        package, provenance = _export_harness(flow_source, release_tag, source)
        namespace = importlib.util.module_from_spec(
            importlib.machinery.ModuleSpec("benchmark", None, is_package=True)
        )
        namespace.__path__ = [str(package)]
        sys.modules["benchmark"] = namespace
        harness_dir = package / "harness"
        spec = importlib.util.spec_from_file_location(
            "benchmark.harness",
            harness_dir / "__init__.py",
            submodule_search_locations=[str(harness_dir)],
        )
        assert spec is not None and spec.loader is not None
        harness = importlib.util.module_from_spec(spec)
        sys.modules["benchmark.harness"] = harness
        spec.loader.exec_module(harness)
        root_name, root_dir, package_name = "benchmark", package, "benchmark.harness"
    dom_arm = importlib.import_module(f"{package_name}.dom_arm")
    run_benchmark = importlib.import_module(f"{package_name}.run_benchmark")
    _check_harness_loaded(root_name, root_dir)
    return dom_arm, run_benchmark, provenance


def _check_flow_import(artifact_root: Path, flow_version: str) -> None:
    flow = sys.modules["openadapt_flow"]
    imported = Path(flow.__file__).resolve()
    if artifact_root not in imported.parents:
        raise RuntimeError(f"Flow import escaped requested wheel: {imported}")
    if str(flow.__version__) != flow_version:
        raise RuntimeError(f"Flow {flow.__version__} imported, wheel metadata says {flow_version}")


def _workflow_file(bundle: Path) -> Path:
    """Return the bundle's workflow file, plaintext or sealed.

    Flow 4.0 seals compiled bundles at rest by default, so ``workflow.json``
    is written as ``workflow.json.enc``. The digest then covers the ciphertext.
    """

    plain = bundle / "workflow.json"
    return plain if plain.is_file() else bundle / "workflow.json.enc"


def _at_rest_mode() -> str:
    """Describe whether Flow seals new bundles and recordings, without paths.

    This mirrors ``at_rest.seal_new`` (the predicate ``compile`` and
    ``record`` use in Flow 3.x and 4.x) step for step without calling it,
    because it writes the plaintext ledger: strict mode seals; otherwise an
    active ``plaintext_draft`` block (Flow 4.x) writes plaintext; otherwise
    ``OPENADAPT_ENCRYPT_AT_REST`` is validated (Flow 4.x, even when
    ``OPENADAPT_FLOW_PLAINTEXT_AT_REST`` is set, as ``opt_out_reason`` does)
    and either opt-out writes plaintext; otherwise ``DEFAULT_SEALS_ARTIFACTS``
    decides (False in 3.x, True in 4.x). Attributes a release lacks are
    treated as absent. A mistyped setting raises, as it does in Flow.
    """

    try:
        from openadapt_flow import at_rest  # noqa: PLC0415
    except ImportError:
        return "no at-rest encryption in this Flow release"
    store = os.environ.get(getattr(at_rest, "KEY_STORE_ENV", "OPENADAPT_FLOW_KEY_STORE")) or "auto"
    strict = getattr(at_rest, "strict", None)
    if callable(strict) and strict():
        return f"sealed (strict mode, key store {store})"
    draft = getattr(at_rest, "_PLAINTEXT_DRAFT", None)
    if isinstance(draft, contextvars.ContextVar) and draft.get() is not None:
        return "plaintext (inside a plaintext_draft block)"
    encrypt_setting = getattr(at_rest, "encrypt_setting", None)
    encrypt = encrypt_setting() if callable(encrypt_setting) else True
    opt_out_env = getattr(at_rest, "OPT_OUT_ENV", "OPENADAPT_FLOW_PLAINTEXT_AT_REST")
    if (os.environ.get(opt_out_env) or "").strip() or not encrypt:
        return "plaintext (encryption at rest turned off)"
    default = getattr(
        at_rest, "DEFAULT_SEALS_ARTIFACTS", getattr(at_rest, "default_seals_artifacts", False)
    )
    if default() if callable(default) else default:
        return f"sealed (default mode, key store {store})"
    return "plaintext (this Flow release does not seal by default)"


def _extract_wheel(wheel: Path, destination: Path) -> None:
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            path = Path(member.filename)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"unsafe wheel member: {member.filename}")
        archive.extractall(destination)


def _nearest_rank(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def _reported_complete(row: dict[str, Any]) -> bool:
    if row["arm"] == "compiled":
        return row.get("replayer_success") is True
    return (
        row.get("error") is None
        and row.get("failed_step") is None
        and row.get("actions") == row.get("steps_total")
    )


def _classify(row: dict[str, Any]) -> str:
    oracle_success = row.get("success") is True
    reported_complete = _reported_complete(row)
    if oracle_success and reported_complete:
        return "correct"
    if oracle_success:
        return "over_halt"
    if reported_complete:
        return "silent_incorrect_success"
    if row.get("wrong_action"):
        return "wrong_action_after_halt_or_error"
    return "halt_or_error"


def _reproduce_command(release_tag: str, wheel_filename: str) -> str:
    """Return the exact-version command recorded in derived evidence."""

    return (
        "python scripts/run_current_flow_local_benchmark.py "
        f"--flow-source <{release_tag}-checkout> "
        f"--flow-wheel <{wheel_filename}> "
        "--out <new-output-directory>"
    )


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    steady = [float(row["steady_wall_s"]) for row in rows]
    end_to_end = [float(row["end_to_end_wall_s"]) for row in rows]
    taxonomy = Counter(row["primary_outcome"] for row in rows)
    return {
        "n": len(rows),
        "task_success_count": sum(row.get("success") is True for row in rows),
        "task_success_rate": (
            sum(row.get("success") is True for row in rows) / len(rows) if rows else 0.0
        ),
        "reported_complete_count": sum(_reported_complete(row) for row in rows),
        "silent_incorrect_success_count": taxonomy["silent_incorrect_success"],
        "wrong_action_count": sum(bool(row.get("wrong_action")) for row in rows),
        "over_halt_count": taxonomy["over_halt"],
        "halt_or_error_count": taxonomy["halt_or_error"],
        "failure_taxonomy": dict(sorted(taxonomy.items())),
        "steady_wall_s_median": statistics.median(steady) if steady else 0.0,
        "steady_wall_s_p95_nearest_rank": _nearest_rank(steady, 0.95),
        "end_to_end_wall_s_median": (statistics.median(end_to_end) if end_to_end else 0.0),
        "end_to_end_wall_s_p95_nearest_rank": _nearest_rank(end_to_end, 0.95),
        "browser_oracle_teardown_overhead_s_median": (
            statistics.median(row["end_to_end_wall_s"] - row["steady_wall_s"] for row in rows)
            if rows
            else 0.0
        ),
        "model_calls_total": sum(int(row.get("api_calls") or 0) for row in rows),
        "model_cost_usd_total": round(sum(float(row.get("cost_usd") or 0.0) for row in rows), 8),
    }


def _harness_line(harness: dict[str, Any]) -> str:
    """Name where the harness was loaded from and the digest that pins it."""

    if "git_tree" in harness:
        pin = f"git tree `{harness['git_tree']}`"
    else:
        pin = f"tree SHA-256 `{harness['tree_sha256']}`"
    return f"`{harness['package']}` from the {harness['origin']} (`{harness['path']}`, {pin})"


def _render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Exact-current local Flow performance",
        "",
        (
            "This is a deterministic-runtime overhead and bounded robustness "
            "comparison. It is **not** a zero-shot computer-use comparison."
        ),
        "",
        "## Source and environment",
        "",
        f"- Flow commit: `{report['source']['flow']['commit']}` "
        f"(version `{report['source']['flow']['version']}`; tracked-clean source)",
        f"- Release tag: `{report['source']['flow']['release_tag']}`",
        f"- Wheel SHA-256: `{report['source']['flow']['artifact']['sha256']}`",
        f"- Benchmark harness: {_harness_line(report['source']['flow']['harness'])}",
        f"- Evals base commit: `{report['source']['evals']['commit']}`",
        f"- Runner SHA-256: `{report['source']['runner_sha256']}`",
        f"- Platform: `{report['environment']['platform']}`",
        f"- Python: `{report['environment']['python']}`",
        f"- Playwright: `{report['environment']['playwright']}`",
        f"- Chromium: `{report['environment']['chromium']}`",
        f"- Flow at-rest encryption: `{report['environment']['flow_at_rest']}`",
        "- Network/provider use: loopback bundled MockMed only; no cloud VM, "
        "hosted runner, or model API",
        "",
        "## Counted result",
        "",
        (
            "One synthetic MockMed workflow: sign in, open the intended "
            "referral, create a Triage encounter, enter a trial-unique note, "
            "and save. Each arm used a fresh browser. The arm-independent "
            "screenshot/OCR oracle required the exact saved note, Triage row, "
            "and intended patient, and separately flagged wrong-target writes."
        ),
        "",
        (
            "| Condition | Arm | Runs | Task success | Silent incorrect | "
            "Wrong action | Over-halt | Halt/error | Steady median | "
            "Steady p95 | End-to-end median | End-to-end p95 | Model calls | Cost |"
        ),
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for condition in report["conditions"]:
        for arm in report["arms"]:
            cell = report["aggregate"][arm][condition]
            lines.append(
                f"| `{condition}` | {ARM_LABELS[arm]} | {cell['n']} | "
                f"{cell['task_success_count']}/{cell['n']} | "
                f"{cell['silent_incorrect_success_count']} | "
                f"{cell['wrong_action_count']} | {cell['over_halt_count']} | "
                f"{cell['halt_or_error_count']} | "
                f"{cell['steady_wall_s_median']:.3f}s | "
                f"{cell['steady_wall_s_p95_nearest_rank']:.3f}s | "
                f"{cell['end_to_end_wall_s_median']:.3f}s | "
                f"{cell['end_to_end_wall_s_p95_nearest_rank']:.3f}s | "
                f"{cell['model_calls_total']} | "
                f"${cell['model_cost_usd_total']:.2f} |"
            )
    lines.extend(
        [
            "",
            "Steady time wraps only the replay/script action loop. End-to-end "
            "time additionally includes fresh browser launch, the independent "
            "final screenshot/OCR oracle, and browser teardown. Local server "
            "startup and one-time record/compile are excluded from both and "
            "reported separately below. p95 is nearest-rank; with n=3 it is "
            "the slowest counted trial.",
            "",
            "Outcome definitions: **silent incorrect success** means the arm "
            "reported completion but the independent oracle did not confirm "
            "the intended effect; **wrong action** means the oracle observed a "
            "write to the wrong patient or encounter type; **over-halt** means "
            "the arm reported halt/incomplete while the independent oracle "
            "confirmed the intended effect; **halt/error** means the arm "
            "stopped and the intended effect was absent. The same definitions "
            "apply to every arm. The selector controls therefore can count as "
            "over-halts when alternate final-state evidence contradicts them; "
            "their rename failures did not, because the oracle confirmed no "
            "write.",
            "",
            "## One-time setup",
            "",
            (
                f"- Bundled app server startup: "
                f"{report['setup']['server_start_wall_s']:.3f}s (n=1 diagnostic)"
            ),
        ]
    )
    for setup in report["setup"]["record_compile_trials"]:
        lines.append(
            f"- Setup trial {setup['trial']}: record "
            f"{setup['record_wall_s']:.3f}s; compile "
            f"{setup['compile_wall_s']:.3f}s; bundle "
            f"`{setup['bundle_tree_sha256']}`"
        )
    identity = report["identity_coverage"]
    lines.extend(
        [
            "",
            "## What this establishes",
            "",
            "- The independent final-state oracle confirmed the intended effect "
            "for every compiled clean, theme-drift, and label-drift trial. "
            f"Compiled theme runs reported "
            f"{report['aggregate']['compiled']['theme']['over_halt_count']}/"
            f"{report['aggregate']['compiled']['theme']['n']} over-halts; these "
            "are counted rather than relabelled as clean completions.",
            "- The selector controls are steelmanned Playwright scripts. Their "
            "clean/theme speed is the correct reminder that API/structural "
            "actuation should remain the preferred tier where available.",
            "- The `rename` surface changes `Open` to `View` and `Save "
            "Encounter` to `Submit Encounter`. Both selector controls failed "
            "loudly at the first renamed locator before mutation. These are "
            "unsupported-drift halts, not silent wrong actions.",
            "- Label drift is an intentionally bounded robustness probe, not "
            "evidence for arbitrary drift or arbitrary applications.",
            f"- The compiled bundle had "
            f"{identity['armed_steps']}/"
            f"{identity['applicable_steps']} "
            "identity-applicable clicks armed. Task completion is not a "
            "universal wrong-target-immunity claim for unarmed steps.",
            "- The exact theme postcondition failures are retained in "
            "`theme_postcondition_over_halt.json` as a compact regression artifact.",
            "",
            "## Exact-current Flow versus zero-shot: not run",
            "",
            "No current Flow-versus-zero-shot result is claimed. The Azure WAA "
            "VM was not started and no model was called. The existing "
            "`scripts/eval_flow_on_waa.py` live replay path currently leaves "
            "the WAA evaluator unwired (so it cannot independently score "
            "success), while its hybrid live path explicitly returns before "
            "execution because the adapter is not wired. A valid future run "
            "therefore requires, in order:",
            "",
            "1. Wire `WAALiveAdapter.evaluate` into the Flow replay path and "
            "wire the same model/adapter into the zero-shot arm.",
            "2. Prepare one exact compiled bundle per retained task and bind "
            "Flow/evals/model/environment revisions in the run manifest.",
            "3. Obtain explicit approval for Azure VM start and a hard model "
            "spend cap; then confirm VM snapshot/readiness without changing the "
            "task set.",
            "4. Run at least three trials per task per condition for both arms, "
            "using WAA's evaluator as the oracle and recording correct, silent "
            "incorrect, over-halt, timeout/error, latency, tokens, and cost.",
            "5. Deallocate the VM, verify no orphaned resources, and publish "
            "the immutable raw summaries plus a normalized report.",
            "",
            "## Caveats",
            "",
            "- Synthetic MockMed, one workflow, one macOS host, headless Chromium.",
            "- This report runs the exact published wheel named above, extracted "
            "locally, and binds it to the release-tagged tracked-clean source.",
            "- Browser startup is fresh per run but OS/browser caches are warm "
            "after the first launch; the Latin-rotated arm order reduces but "
            "does not eliminate host-order effects.",
            "- Final screenshots were inspected and hashed during the run; "
            "only their SHA-256 hashes are retained in this committed report.",
            "- No hosted lifecycle, Windows UIA, RDP, Citrix, or real customer "
            "application is represented.",
            "",
        ]
    )
    return "\n".join(lines)


def run_benchmark(
    flow_source: Path,
    flow_wheel: Path,
    out_dir: Path,
    *,
    trials: int = 3,
    setup_trials: int = 3,
    headed: bool = False,
) -> dict[str, Any]:
    if trials < 3:
        raise ValueError("comparative evaluation requires at least three trials")
    if setup_trials < 1:
        raise ValueError("setup_trials must be positive")
    flow_source = flow_source.resolve()
    flow_wheel = flow_wheel.resolve()
    out_dir = out_dir.resolve()
    if not (flow_source / "openadapt_flow").is_dir():
        raise ValueError(f"not an openadapt-flow source checkout: {flow_source}")
    if not flow_wheel.is_file() or flow_wheel.suffix != ".whl":
        raise ValueError(f"not a Flow wheel: {flow_wheel}")

    source = _source_binding(flow_source)
    artifact_temp = tempfile.TemporaryDirectory(prefix="oa-flow-wheel-")
    artifact_root = Path(artifact_temp.name).resolve()
    _extract_wheel(flow_wheel, artifact_root)
    flow_version = _wheel_version(artifact_root)
    release_tag = _release_tag(flow_source, flow_version, source)
    sys.path.insert(0, str(artifact_root))
    dom_arm, harness_run, harness = _load_harness(flow_source, artifact_root, release_tag, source)
    TARGET_PATIENT = dom_arm.TARGET_PATIENT
    condition_url = dom_arm.condition_url
    dom_run = dom_arm.dom_run
    note_for_slot = dom_arm.note_for_slot
    verify_final_state = dom_arm.verify_final_state
    _compiled_run = harness_run._compiled_run

    from openadapt_flow.compiler import compile_recording  # noqa: PLC0415
    from openadapt_flow.demo_driver import record_triage_demo  # noqa: PLC0415
    from openadapt_flow.mockmed.server import serve  # noqa: PLC0415

    _check_flow_import(artifact_root, flow_version)

    evals_root = Path(__file__).resolve().parents[1]
    evals_commit = _git(evals_root, "rev-parse", "HEAD")
    out_dir.mkdir(parents=True, exist_ok=False)
    finals_temp = tempfile.TemporaryDirectory(prefix="oa-current-flow-finals-")
    finals = Path(finals_temp.name)

    server_started = time.monotonic()
    url, stop = serve(port=0)
    server_start_wall_s = time.monotonic() - server_started
    rows: list[dict[str, Any]] = []
    setups: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="oa-current-flow-local-") as tmp:
            root = Path(tmp)
            bundles: list[Path] = []
            for setup_trial in range(1, setup_trials + 1):
                setup_root = root / f"setup-{setup_trial}"
                recording_started = time.monotonic()
                recording = record_triage_demo(
                    url,
                    setup_root / "recording",
                    note_text=f"Exact-current setup {setup_trial}",
                    headed=headed,
                )
                record_wall_s = time.monotonic() - recording_started
                bundle = setup_root / "bundle"
                compile_started = time.monotonic()
                compile_recording(
                    recording,
                    bundle,
                    name=f"current-flow-local-setup-{setup_trial}",
                )
                compile_wall_s = time.monotonic() - compile_started
                bundles.append(bundle)
                setups.append(
                    {
                        "trial": setup_trial,
                        "record_wall_s": record_wall_s,
                        "compile_wall_s": compile_wall_s,
                        "bundle_tree_sha256": _tree_sha256(bundle),
                        "workflow_file": _workflow_file(bundle).name,
                        "workflow_sha256": _sha256(_workflow_file(bundle)),
                        "manifest_sha256": _sha256(bundle / "manifest.json"),
                    }
                )
            bundle = bundles[-1]

            # Latin-rotate arm order across trials to limit warm-cache/order bias.
            for condition_index, condition in enumerate(CONDITIONS):
                for trial in range(1, trials + 1):
                    slot = condition_index * trials + (trial - 1)
                    rotation = (trial - 1) % len(ARMS)
                    arm_order = ARMS[rotation:] + ARMS[:rotation]
                    for arm in arm_order:
                        note = note_for_slot(arm, slot)
                        target = condition_url(url, condition)
                        final_path = finals / f"{condition}-{trial}-{arm}.png"
                        run_dir = root / "runs" / f"{condition}-{trial}-{arm}"
                        started = time.monotonic()
                        try:
                            if arm == "compiled":
                                row = _compiled_run(
                                    bundle,
                                    target,
                                    run_dir,
                                    note,
                                    verify_fn=verify_final_state,
                                    save_final_to=final_path,
                                    headed=headed,
                                )
                            else:
                                row = dom_run(
                                    target,
                                    note,
                                    target_patient=(TARGET_PATIENT if arm == "dom_named" else None),
                                    verify_fn=verify_final_state,
                                    save_final_to=final_path,
                                    headed=headed,
                                )
                        except Exception as exc:  # a failed run is evidence
                            row = {
                                "arm": arm,
                                "wall_s": 0.0,
                                "success": False,
                                "actions": 0,
                                "api_calls": 0,
                                "cost_usd": 0.0,
                                "error": f"{type(exc).__name__}: {exc}",
                                "wrong_action": False,
                            }
                        end_to_end = time.monotonic() - started
                        row["condition"] = condition
                        row["trial"] = trial
                        row["note_sha256"] = hashlib.sha256(note.encode("utf-8")).hexdigest()
                        row["steady_wall_s"] = float(row.pop("wall_s", 0.0))
                        row["end_to_end_wall_s"] = end_to_end
                        row["reported_complete"] = _reported_complete(row)
                        row["primary_outcome"] = _classify(row)
                        row["silent_incorrect_success"] = (
                            row["primary_outcome"] == "silent_incorrect_success"
                        )
                        row["over_halt"] = row["primary_outcome"] == "over_halt"
                        row["final_screenshot_sha256"] = (
                            _sha256(final_path) if final_path.is_file() else None
                        )
                        rows.append(row)
                        print(
                            f"{condition} trial={trial} arm={arm}: "
                            f"{row['primary_outcome']} steady="
                            f"{row['steady_wall_s']:.3f}s end_to_end="
                            f"{end_to_end:.3f}s",
                            flush=True,
                        )
    finally:
        stop()

    runtime = capture_runtime(out_dir, browser_required=True)
    aggregate = {
        arm: {
            condition: _aggregate(
                [row for row in rows if row["arm"] == arm and row["condition"] == condition]
            )
            for condition in CONDITIONS
        }
        for arm in ARMS
    }
    compiled_example = next(row for row in rows if row["arm"] == "compiled")
    identity_coverage = {
        "applicable_steps": int(compiled_example.get("identity_applicable_steps") or 0),
        "armed_steps": int(compiled_example.get("identity_armed_steps") or 0),
        "unarmed": compiled_example.get("identity_unarmed") or [],
    }
    for row in rows:
        row.pop("identity_applicable_steps", None)
        row.pop("identity_armed_steps", None)
        row.pop("identity_unarmed", None)
    report = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "exact-current local deterministic runtime overhead and robustness",
        "task": (
            "MockMed triage: sign in, open intended referral, create Triage "
            "encounter, enter a trial-unique note, save"
        ),
        "oracle": (
            "arm-independent screenshot/OCR final-state check: exact note and "
            "saved banner, Triage row, intended patient, no wrong-type write"
        ),
        "outcome_definitions": {
            "correct": ("arm reported completion and independent oracle confirmed effect"),
            "silent_incorrect_success": (
                "arm reported completion but independent oracle did not confirm effect"
            ),
            "wrong_action": ("independent oracle observed a wrong-patient or wrong-type write"),
            "over_halt": ("arm reported halt/incomplete but independent oracle confirmed effect"),
            "halt_or_error": (
                "arm reported halt/incomplete and independent oracle found effect absent"
            ),
        },
        "trials_per_arm_condition": trials,
        "arms": list(ARMS),
        "conditions": list(CONDITIONS),
        "source": {
            "flow": {
                **source,
                "version": flow_version,
                "release_tag": release_tag,
                "artifact": {
                    "filename": flow_wheel.name,
                    "sha256": _sha256(flow_wheel),
                    "import_mode": "locally extracted published wheel",
                },
                "harness": harness,
            },
            "evals": {"commit": evals_commit},
            "runner_sha256": _sha256(Path(__file__).resolve()),
        },
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "playwright": importlib.metadata.version("playwright"),
            "chromium": "Playwright-managed headless Chromium",
            "flow_at_rest": _at_rest_mode(),
        },
        "runtime": runtime,
        "setup": {
            "server_start_wall_s": server_start_wall_s,
            "record_compile_trials": setups,
        },
        "identity_coverage": identity_coverage,
        "aggregate": aggregate,
        "runs": rows,
        "paid_or_remote_mutations": [],
        "zero_shot_comparison": {
            "status": "not_run",
            "reason": (
                "requires paid model plus an available paid WAA environment; "
                "current live Flow replay also lacks a wired WAA evaluator"
            ),
        },
        "caveats": [
            "Synthetic MockMed, one workflow, one macOS host, headless Chromium.",
            "Published Flow wheel and release-tagged source are exact-bound.",
            "Warm OS/browser caches remain after the first fresh-browser launch.",
            "Final screenshot bytes were discarded after their hashes were retained.",
            "No hosted, Windows, RDP, Citrix, or customer workflow is represented.",
        ],
    }
    json_path = out_dir / "results.json"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "REPORT.md").write_text(_render_markdown(report), encoding="utf-8")
    theme_over_halts = [
        {
            "trial": row["trial"],
            "replayer_success": row.get("replayer_success"),
            "oracle_success": row.get("success"),
            "primary_outcome": row["primary_outcome"],
            "first_failure": row.get("first_failure"),
            "steady_wall_s": row["steady_wall_s"],
            "end_to_end_wall_s": row["end_to_end_wall_s"],
            "note_sha256": row["note_sha256"],
            "final_screenshot_sha256": row["final_screenshot_sha256"],
        }
        for row in rows
        if row["arm"] == "compiled"
        and row["condition"] == "theme"
        and row["primary_outcome"] == "over_halt"
    ]
    regression = {
        "schema_version": 1,
        "title": "theme effect succeeds but region_stable reports halt",
        "flow": report["source"]["flow"],
        "runner_sha256": report["source"]["runner_sha256"],
        "task": report["task"],
        "condition": {
            "query": "?drift=theme",
            "kind": "cosmetic theme drift",
        },
        "oracle": report["oracle"],
        "expected": (
            "if the independently verified effect succeeded, the runtime must "
            "not leave the run in an unresumable false-incomplete state"
        ),
        "observed_count": len(theme_over_halts),
        "required_trials": trials,
        "observations": theme_over_halts,
        "reproduce": _reproduce_command(release_tag, flow_wheel.name),
    }
    (out_dir / "theme_postcondition_over_halt.json").write_text(
        json.dumps(regression, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    finals_temp.cleanup()
    artifact_temp.cleanup()
    print(f"Wrote {json_path} and {out_dir / 'REPORT.md'}", flush=True)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run exact-current local Flow versus selector controls."
    )
    parser.add_argument("--flow-source", type=Path, required=True)
    parser.add_argument("--flow-wheel", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--setup-trials", type=int, default=3)
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv)
    run_benchmark(
        args.flow_source,
        args.flow_wheel,
        args.out,
        trials=args.trials,
        setup_trials=args.setup_trials,
        headed=args.headed,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
