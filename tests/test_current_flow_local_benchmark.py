from __future__ import annotations

import contextvars
import importlib.util
import os
import py_compile
import subprocess
import sys
import types
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_current_flow_local_benchmark.py"
SPEC = importlib.util.spec_from_file_location("current_flow_local_benchmark", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _row(
    *,
    outcome: str,
    steady: float,
    end_to_end: float,
    success: bool,
    reported: bool,
) -> dict:
    return {
        "arm": "compiled",
        "primary_outcome": outcome,
        "steady_wall_s": steady,
        "end_to_end_wall_s": end_to_end,
        "success": success,
        "replayer_success": reported,
        "wrong_action": False,
        "api_calls": 0,
        "cost_usd": 0.0,
    }


def test_aggregate_reports_nearest_rank_and_failure_taxonomy() -> None:
    rows = [
        _row(
            outcome="correct",
            steady=1.0,
            end_to_end=2.0,
            success=True,
            reported=True,
        ),
        _row(
            outcome="silent_incorrect_success",
            steady=2.0,
            end_to_end=3.5,
            success=False,
            reported=True,
        ),
        _row(
            outcome="halt_or_error",
            steady=3.0,
            end_to_end=5.0,
            success=False,
            reported=False,
        ),
    ]

    result = MODULE._aggregate(rows)

    assert result["n"] == 3
    assert result["task_success_count"] == 1
    assert result["silent_incorrect_success_count"] == 1
    assert result["halt_or_error_count"] == 1
    assert result["steady_wall_s_median"] == 2.0
    assert result["steady_wall_s_p95_nearest_rank"] == 3.0
    assert result["end_to_end_wall_s_p95_nearest_rank"] == 5.0
    assert result["model_calls_total"] == 0
    assert result["model_cost_usd_total"] == 0.0


def test_classification_never_trusts_actor_completion_as_oracle() -> None:
    assert (
        MODULE._classify({"arm": "compiled", "success": False, "replayer_success": True})
        == "silent_incorrect_success"
    )
    assert (
        MODULE._classify({"arm": "compiled", "success": True, "replayer_success": False})
        == "over_halt"
    )


def test_rejects_less_than_three_counted_trials(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least three"):
        MODULE.run_benchmark(
            tmp_path,
            tmp_path / "flow.whl",
            tmp_path / "out",
            trials=2,
        )


def test_wheel_extraction_rejects_path_traversal(tmp_path: Path) -> None:
    wheel = tmp_path / "unsafe.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("../escaped.py", "bad")

    with pytest.raises(ValueError, match="unsafe wheel member"):
        MODULE._extract_wheel(wheel, tmp_path / "extract")


def test_reproduce_command_binds_the_measured_release() -> None:
    assert MODULE._reproduce_command("v1.24.0", "openadapt_flow-1.24.0-py3-none-any.whl") == (
        "python scripts/run_current_flow_local_benchmark.py "
        "--flow-source <v1.24.0-checkout> "
        "--flow-wheel <openadapt_flow-1.24.0-py3-none-any.whl> "
        "--out <new-output-directory>"
    )


SIBLINGS = {
    name: ROOT / "scripts" / f"{name}.py"
    for name in ("run_flow_transaction_probe", "probe_remote_lease_safety")
}


def _load(name: str, path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(f"_test_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUNNERS = [MODULE] + [_load(name, path) for name, path in SIBLINGS.items()]

HARNESS = {
    "harness/__init__.py": "",
    "harness/hybrid_benchmark.py": "MARKER = 'tagged'\n",
    "harness/dom_arm.py": (
        "from benchmark.harness.hybrid_benchmark import MARKER\n"
        "def note_for_slot(arm, slot):\n"
        "    return f'{arm}-{slot}'\n"
    ),
    "harness/run_benchmark.py": "def _compiled_run(*args, **kwargs):\n    return {}\n",
}


@pytest.fixture(autouse=True)
def _isolated_imports(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Hermetic git, and no harness or Flow module leaks between tests."""

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "Evidence Test")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "evidence@example.invalid")
    for name in list(sys.modules):
        if name.split(".")[0] in {"benchmark", "openadapt_flow"}:
            monkeypatch.delitem(sys.modules, name)
    yield
    # monkeypatch restores what it removed; drop what the test imported.
    for name in list(sys.modules):
        if name.split(".")[0] in {"benchmark", "openadapt_flow"}:
            del sys.modules[name]


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _flow_repo(repo: Path, package: str, tags: tuple[str, ...]) -> Path:
    """A committed, tagged repository holding Flow at ``package``; returns Flow's path."""

    flow = repo / package if package else repo
    _write(
        flow,
        {
            "openadapt_flow/__init__.py": "__version__ = '4.2.0'\n",
            "pyproject.toml": '[project]\nname = "openadapt-flow"\nversion = "4.2.0"\n',
        },
    )
    _write(flow / "benchmark", HARNESS)
    _write(repo, {".gitignore": ".venv/\n__pycache__/\n"})
    _git(repo.parent, "init", "-q", repo.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "release")
    for tag in tags:
        _git(repo, "tag", tag)
    return flow.resolve()


# Finding 2: release identity.


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda module: module.__name__)
def test_monorepo_rejects_a_bare_version_tag(tmp_path: Path, runner: types.ModuleType) -> None:
    # In the monorepo ``v2.2.0`` names openadapt-agent, not Flow 2.2.0.
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("v4.2.0",))
    source = runner._source_binding(flow)
    assert source["repo_layout"] == "monorepo"
    assert source["package_path"] == "packages/flow"
    with pytest.raises(RuntimeError, match="not tagged openadapt-flow-v4.2.0"):
        runner._release_tag(flow, "4.2.0", source)


def test_monorepo_accepts_only_the_package_qualified_tag(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("v4.2.0", "openadapt-flow-v4.2.0"))
    source = MODULE._source_binding(flow)
    assert MODULE._release_tag(flow, "4.2.0", source) == "openadapt-flow-v4.2.0"


def test_standalone_repo_accepts_its_bare_version_tag(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "openadapt-flow", "", ("v1.35.1",))
    source = MODULE._source_binding(flow)
    assert source["repo_layout"] == "standalone"
    assert MODULE._release_tag(flow, "1.35.1", source) == "v1.35.1"
    with pytest.raises(RuntimeError, match="not tagged v1.35.0"):
        MODULE._release_tag(flow, "1.35.0", source)


def test_flow_source_must_be_exactly_the_monorepo_flow_package(tmp_path: Path) -> None:
    _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    with pytest.raises(RuntimeError, match="exactly 'packages/flow/'"):
        MODULE._source_binding((tmp_path / "OpenAdapt" / "packages").resolve())
    with pytest.raises(RuntimeError, match="exactly 'packages/flow/'"):
        MODULE._source_binding((tmp_path / "OpenAdapt" / "packages/flow/benchmark").resolve())


def test_release_tag_must_resolve_to_the_checked_out_commit(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    source = MODULE._source_binding(flow)
    _git(flow, "commit", "-q", "--allow-empty", "-m", "after the release")
    with pytest.raises(RuntimeError, match="not the checked-out"):
        MODULE._release_tag(flow, "4.2.0", source)


def _impostor_repo(repo: Path, tag: str) -> Path:
    """An unrelated, bare-tagged repository with an untracked ``openadapt_flow/``."""

    _write(repo, {"README.md": "not Flow\n"})
    _git(repo.parent, "init", "-q", repo.name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "unrelated")
    _git(repo, "tag", tag)
    _write(repo, {"openadapt_flow/__init__.py": "__version__ = '4.2.0'\n"})
    return repo.resolve()


def _wheel(path: Path, version: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"openadapt_flow-{version}.dist-info/METADATA",
            f"Name: openadapt-flow\nVersion: {version}\n",
        )
    return path


ENTRY_POINTS = {
    "current_flow_local_benchmark": "run_benchmark",
    "_test_run_flow_transaction_probe": "run_probe",
    "_test_probe_remote_lease_safety": "probe",
}


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda module: module.__name__)
def test_unrelated_bare_tagged_repo_with_untracked_flow_dir_is_refused(
    tmp_path: Path, runner: types.ModuleType
) -> None:
    repo = _impostor_repo(tmp_path / "impostor", "v4.2.0")
    source = runner._source_binding(repo)
    assert source["repo_layout"] == "standalone"
    with pytest.raises(RuntimeError, match="does not track openadapt_flow/__init__.py"):
        runner._release_tag(repo, "4.2.0", source)
    # And through the runner's own entry point, before Flow or a harness loads.
    entry = getattr(runner, ENTRY_POINTS[runner.__name__])
    wheel = _wheel(tmp_path / "openadapt_flow-4.2.0-py3-none-any.whl", "4.2.0")
    with pytest.raises(RuntimeError, match="does not track openadapt_flow/__init__.py"):
        entry(repo, wheel, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert "openadapt_flow" not in sys.modules
    assert "benchmark" not in sys.modules


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda module: module.__name__)
@pytest.mark.parametrize(
    ("package", "tag"), [("", "v4.2.0"), ("packages/flow", "openadapt-flow-v4.2.0")]
)
def test_tagged_pyproject_must_name_openadapt_flow(
    tmp_path: Path, runner: types.ModuleType, package: str, tag: str
) -> None:
    flow = _flow_repo(tmp_path / "repo", package, ())
    _write(flow, {"pyproject.toml": '[project]\nname = "openadapt-agent"\n'})
    _git(flow, "commit", "-q", "-am", "another package")
    _git(flow, "tag", tag)
    source = runner._source_binding(flow)
    with pytest.raises(RuntimeError, match="names 'openadapt-agent', not 'openadapt-flow'"):
        runner._release_tag(flow, "4.2.0", source)


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda module: module.__name__)
@pytest.mark.parametrize(
    ("package", "tag"), [("", "v4.2.0"), ("packages/flow", "openadapt-flow-v4.2.0")]
)
def test_untracked_or_modified_flow_package_files_are_refused(
    tmp_path: Path, runner: types.ModuleType, package: str, tag: str
) -> None:
    flow = _flow_repo(tmp_path / "repo", package, (tag,))
    source = runner._source_binding(flow)
    assert runner._release_tag(flow, "4.2.0", source) == tag
    (flow / "openadapt_flow" / "extra.py").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="untracked or modified"):
        runner._release_tag(flow, "4.2.0", source)
    (flow / "openadapt_flow" / "extra.py").unlink()
    # Ignored bytecode is not Flow source and is never imported from here.
    (flow / "openadapt_flow" / "__pycache__").mkdir()
    (flow / "openadapt_flow" / "__pycache__" / "__init__.cpython-312.pyc").write_bytes(b"")
    assert runner._release_tag(flow, "4.2.0", source) == tag


def test_wheel_version_is_read_from_metadata_before_import(tmp_path: Path) -> None:
    _write(tmp_path, {"openadapt_flow-4.2.0.dist-info/METADATA": "Name: x\nVersion: 4.2.0\n"})
    assert MODULE._wheel_version(tmp_path) == "4.2.0"


# Finding 1: source-harness provenance.


TAG = "openadapt-flow-v4.2.0"


def _monorepo_flow(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", (TAG,))
    return flow, MODULE._source_binding(flow)


@pytest.mark.parametrize("runner", RUNNERS[:2], ids=lambda module: module.__name__)
def test_source_harness_loads_only_from_an_export_of_the_tagged_tree(
    tmp_path: Path, runner: types.ModuleType
) -> None:
    flow, source = _monorepo_flow(tmp_path)

    dom_arm, run_benchmark, provenance = runner._load_harness(
        flow, tmp_path / "no-wheel", TAG, source
    )

    package = Path(sys.modules["benchmark"].__path__[0])
    assert flow not in package.parents and package.name == "benchmark"
    assert Path(dom_arm.__file__).resolve() == package / "harness" / "dom_arm.py"
    assert Path(run_benchmark.__file__).resolve() == package / "harness" / "run_benchmark.py"
    assert sys.modules["benchmark.harness.hybrid_benchmark"].MARKER == "tagged"
    assert provenance["origin"] == "git archive of the release tag"
    assert provenance["git_tree"] == _git(flow, "rev-parse", f"{TAG}:packages/flow/benchmark")
    assert not list(package.rglob("*.pyc"))


def test_stale_pycache_in_the_checkout_is_never_executed(tmp_path: Path) -> None:
    flow, source = _monorepo_flow(tmp_path)
    tracked = flow / "benchmark" / "harness" / "hybrid_benchmark.py"
    stale = tmp_path / "stale.py"
    stale.write_text("MARKER = 'stale!'\n", encoding="utf-8")
    # An unchecked-hash .pyc is run without ever consulting its source.
    py_compile.compile(
        str(stale),
        cfile=importlib.util.cache_from_source(str(tracked)),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        doraise=True,
    )
    assert _git(flow, "status", "--porcelain", "--untracked-files=all") == ""
    # Control: importing the tracked file in place runs the poisoned bytecode.
    spec = importlib.util.spec_from_file_location("_poison_control", tracked)
    assert spec is not None and spec.loader is not None
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    assert control.MARKER == "stale!"

    dom_arm, _, _ = MODULE._load_harness(flow, tmp_path / "no-wheel", TAG, source)

    assert dom_arm.MARKER == "tagged"
    hybrid = sys.modules["benchmark.harness.hybrid_benchmark"]
    assert hybrid.MARKER == "tagged"
    assert flow not in Path(hybrid.__file__).resolve().parents
    assert getattr(hybrid, "__cached__", None) is None or not Path(hybrid.__cached__).exists()


def test_source_harness_is_not_shadowed_by_an_imported_benchmark_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Evals itself has a top-level ``benchmark`` package.
    flow, source = _monorepo_flow(tmp_path)
    monkeypatch.setitem(sys.modules, "benchmark", types.ModuleType("benchmark"))
    with pytest.raises(RuntimeError, match="already imported"):
        MODULE._load_harness(flow, tmp_path / "no-wheel", TAG, source)


def test_ignored_venv_copy_inside_benchmark_is_not_exported(tmp_path: Path) -> None:
    flow, source = _monorepo_flow(tmp_path)
    stale = flow / "benchmark" / ".venv" / "lib" / "benchmark"
    _write(stale, {**HARNESS, "harness/hybrid_benchmark.py": "MARKER = 'venv'\n"})
    assert _git(flow, "status", "--porcelain", "--untracked-files=all") == ""

    package, _ = MODULE._export_harness(flow, TAG, source)

    assert sorted(p.relative_to(package).as_posix() for p in package.rglob("*.py")) == sorted(
        HARNESS
    )


def test_harness_export_refuses_untracked_or_modified_files(tmp_path: Path) -> None:
    flow, source = _monorepo_flow(tmp_path)
    harness = flow / "benchmark" / "harness"

    (harness / "extra.py").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not clean"):
        MODULE._export_harness(flow, TAG, source)
    (harness / "extra.py").unlink()

    (harness / "dom_arm.py").write_text("MARKER = 'edited'\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not clean"):
        MODULE._export_harness(flow, TAG, source)


def test_harness_export_refuses_a_tracked_symlink(tmp_path: Path) -> None:
    flow, _ = _monorepo_flow(tmp_path)
    (flow / "benchmark" / "harness" / "link.py").symlink_to("dom_arm.py")
    _git(flow, "add", "-A")
    _git(flow, "commit", "-q", "-m", "symlink")
    _git(flow, "tag", "-f", TAG)
    source = MODULE._source_binding(flow)
    with pytest.raises(RuntimeError, match="non-regular entry"):
        MODULE._export_harness(flow, TAG, source)
    assert "benchmark" not in sys.modules


def test_harness_export_refuses_files_missing_from_the_archive(tmp_path: Path) -> None:
    # ``export-ignore`` silently drops tracked files from ``git archive``.
    flow, _ = _monorepo_flow(tmp_path)
    _write(flow.parent.parent, {".gitattributes": "dom_arm.py export-ignore\n"})
    _git(flow, "add", "-A")
    _git(flow, "commit", "-q", "-m", "export-ignore")
    _git(flow, "tag", "-f", TAG)
    source = MODULE._source_binding(flow)
    with pytest.raises(RuntimeError, match="is not the tagged"):
        MODULE._export_harness(flow, TAG, source)


def test_loaded_harness_module_outside_its_exact_path_is_refused(tmp_path: Path) -> None:
    flow, source = _monorepo_flow(tmp_path)
    MODULE._load_harness(flow, tmp_path / "no-wheel", TAG, source)
    package = Path(sys.modules["benchmark"].__path__[0])
    stray = types.ModuleType("benchmark.harness.dom_arm")
    stray.__file__ = str(flow / "benchmark" / "harness" / "dom_arm.py")
    sys.modules["benchmark.harness.dom_arm"] = stray
    with pytest.raises(RuntimeError, match="not from"):
        MODULE._check_harness_loaded("benchmark", package)


# Finding 3: Flow 1.x wheels ship their own harness.


def test_legacy_wheel_harness_is_loaded_from_the_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = (tmp_path / "wheel").resolve()
    _write(
        artifact / "openadapt_flow",
        {
            "__init__.py": "__version__ = '1.35.1'\n",
            "benchmark/__init__.py": "",
            "benchmark/hybrid_benchmark.py": "MARKER = 'wheel'\n",
            "benchmark/dom_arm.py": "from openadapt_flow.benchmark.hybrid_benchmark import MARKER\n",
            "benchmark/run_benchmark.py": "def _compiled_run():\n    return {}\n",
        },
    )
    monkeypatch.syspath_prepend(str(artifact))
    # A 1.35.1 checkout has no top-level benchmark/; it must not be consulted.
    flow = _flow_repo(tmp_path / "openadapt-flow", "", ("v1.35.1",))
    _git(flow, "rm", "-q", "-r", "benchmark")
    _git(flow, "commit", "-q", "-m", "1.x layout")

    source = MODULE._source_binding(flow)
    dom_arm, run_benchmark, provenance = MODULE._load_harness(flow, artifact, "v1.35.1", source)

    harness = artifact / "openadapt_flow" / "benchmark"
    assert Path(dom_arm.__file__).resolve() == harness / "dom_arm.py"
    assert Path(run_benchmark.__file__).resolve() == harness / "run_benchmark.py"
    assert dom_arm.MARKER == "wheel"
    assert "benchmark" not in sys.modules
    assert provenance["origin"] == "published wheel"
    assert provenance["package"] == "openadapt_flow.benchmark"
    assert len(provenance["tree_sha256"]) == 64


def test_harness_provenance_is_named_in_the_report() -> None:
    assert (
        MODULE._harness_line(
            {"origin": "published wheel", "package": "p", "path": "x", "tree_sha256": "a" * 64}
        )
        == f"`p` from the published wheel (`x`, tree SHA-256 `{'a' * 64}`)"
    )


# Finding 4: encryption provenance is Flow's effective sealing policy.


def _fake_at_rest(monkeypatch: pytest.MonkeyPatch, **attributes: object) -> None:
    def side_effect(*args: object, **kwargs: object) -> None:
        raise AssertionError("the provenance check must not write Flow's ledger")

    at_rest = types.ModuleType("openadapt_flow.at_rest")
    at_rest.OPT_OUT_ENV = "OPENADAPT_FLOW_PLAINTEXT_AT_REST"
    at_rest.KEY_STORE_ENV = "OPENADAPT_FLOW_KEY_STORE"
    for name in (
        "seal_new",
        "opt_out_reason",
        "plaintext_allowed",
        "unsealed_write",
        "record_plaintext",
        "_record",
    ):
        setattr(at_rest, name, side_effect)
    for name, value in attributes.items():
        setattr(at_rest, name, value)
    flow = types.ModuleType("openadapt_flow")
    flow.__path__ = []
    flow.at_rest = at_rest
    monkeypatch.setitem(sys.modules, "openadapt_flow", flow)
    monkeypatch.setitem(sys.modules, "openadapt_flow.at_rest", at_rest)


def _flow_420_encrypt_setting() -> bool:
    # Flow 4.2.0 ``at_rest.encrypt_setting``.
    value = (os.environ.get("OPENADAPT_ENCRYPT_AT_REST") or "").strip().lower()
    if value in ("", "1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"OPENADAPT_ENCRYPT_AT_REST takes 1 or 0, not {value!r}")


_DRAFT: contextvars.ContextVar[str | None] = contextvars.ContextVar("draft", default=None)


def _flow_420_at_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_at_rest(
        monkeypatch,
        strict=lambda: os.environ.get("OPENADAPT_FLOW_AT_REST") == "strict",
        encrypt_setting=_flow_420_encrypt_setting,
        DEFAULT_SEALS_ARTIFACTS=True,
        _PLAINTEXT_DRAFT=_DRAFT,
    )


def test_strict_mode_is_reported_sealed_despite_the_opt_outs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flow_420_at_rest(monkeypatch)
    monkeypatch.setenv("OPENADAPT_FLOW_AT_REST", "strict")
    monkeypatch.setenv("OPENADAPT_ENCRYPT_AT_REST", "0")
    monkeypatch.setenv("OPENADAPT_FLOW_PLAINTEXT_AT_REST", "testing")
    monkeypatch.setenv("OPENADAPT_FLOW_KEY_STORE", "file")
    assert MODULE._at_rest_mode() == "sealed (strict mode, key store file)"


def test_flow_4_default_mode_seals_unless_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _flow_420_at_rest(monkeypatch)
    for name in ("OPENADAPT_FLOW_AT_REST", "OPENADAPT_FLOW_PLAINTEXT_AT_REST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENADAPT_FLOW_KEY_STORE", "file")
    monkeypatch.delenv("OPENADAPT_ENCRYPT_AT_REST", raising=False)
    assert MODULE._at_rest_mode() == "sealed (default mode, key store file)"
    monkeypatch.setenv("OPENADAPT_ENCRYPT_AT_REST", "0")
    assert MODULE._at_rest_mode() == "plaintext (encryption at rest turned off)"


def test_active_plaintext_draft_is_reported_plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    # seal_new() returns False inside plaintext_draft(), before any opt-out.
    _flow_420_at_rest(monkeypatch)
    for name in ("OPENADAPT_FLOW_AT_REST", "OPENADAPT_FLOW_PLAINTEXT_AT_REST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENADAPT_ENCRYPT_AT_REST", "maybe")
    token = _DRAFT.set("jit draft")
    try:
        assert MODULE._at_rest_mode() == "plaintext (inside a plaintext_draft block)"
        monkeypatch.setenv("OPENADAPT_FLOW_AT_REST", "strict")
        assert MODULE._at_rest_mode().startswith("sealed (strict mode")
    finally:
        _DRAFT.reset(token)
    monkeypatch.delenv("OPENADAPT_FLOW_AT_REST")
    monkeypatch.delenv("OPENADAPT_ENCRYPT_AT_REST")
    assert MODULE._at_rest_mode().startswith("sealed (default mode")


def test_invalid_encrypt_setting_raises_even_with_the_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Flow's opt_out_reason() validates OPENADAPT_ENCRYPT_AT_REST first, so
    # seal_new() raises rather than honouring the reason.
    _flow_420_at_rest(monkeypatch)
    monkeypatch.delenv("OPENADAPT_FLOW_AT_REST", raising=False)
    monkeypatch.setenv("OPENADAPT_FLOW_PLAINTEXT_AT_REST", "testing")
    monkeypatch.setenv("OPENADAPT_ENCRYPT_AT_REST", "maybe")
    with pytest.raises(ValueError, match="takes 1 or 0"):
        MODULE._at_rest_mode()
    # Strict mode returns before the setting is read, as seal_new() does.
    monkeypatch.setenv("OPENADAPT_FLOW_AT_REST", "strict")
    assert MODULE._at_rest_mode().startswith("sealed (strict mode")


def test_flow_3_without_encrypt_setting_reports_plaintext_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Flow 3.3.0: no encrypt_setting(), and the default mode does not seal.
    _fake_at_rest(monkeypatch, strict=lambda: False, DEFAULT_SEALS_ARTIFACTS=False)
    monkeypatch.delenv("OPENADAPT_FLOW_PLAINTEXT_AT_REST", raising=False)
    monkeypatch.setenv("OPENADAPT_ENCRYPT_AT_REST", "0")
    assert MODULE._at_rest_mode() == "plaintext (this Flow release does not seal by default)"


def test_flow_without_at_rest_module_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = types.ModuleType("openadapt_flow")
    flow.__path__ = []
    monkeypatch.setitem(sys.modules, "openadapt_flow", flow)
    assert MODULE._at_rest_mode() == "no at-rest encryption in this Flow release"
