from __future__ import annotations

import importlib.util
import os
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
    _write(flow, {"openadapt_flow/__init__.py": "__version__ = '4.2.0'\n"})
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


def test_wheel_version_is_read_from_metadata_before_import(tmp_path: Path) -> None:
    _write(tmp_path, {"openadapt_flow-4.2.0.dist-info/METADATA": "Name: x\nVersion: 4.2.0\n"})
    assert MODULE._wheel_version(tmp_path) == "4.2.0"


# Finding 1: source-harness provenance.


def test_source_harness_loads_only_from_the_tagged_benchmark_tree(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))

    dom_arm, run_benchmark, provenance = MODULE._load_harness(flow, tmp_path / "no-wheel")

    harness = flow / "benchmark" / "harness"
    assert Path(dom_arm.__file__).resolve() == harness / "dom_arm.py"
    assert Path(run_benchmark.__file__).resolve() == harness / "run_benchmark.py"
    assert sys.modules["benchmark.harness.hybrid_benchmark"].MARKER == "tagged"
    assert sys.modules["benchmark"].__path__ == [str(flow / "benchmark")]
    assert provenance["origin"] == "release-tagged source checkout"
    assert provenance["git_tree"] == _git(flow, "rev-parse", "HEAD:./benchmark")


def test_source_harness_is_not_shadowed_by_an_imported_benchmark_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Evals itself has a top-level ``benchmark`` package.
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    monkeypatch.setitem(sys.modules, "benchmark", types.ModuleType("benchmark"))
    with pytest.raises(RuntimeError, match="already imported"):
        MODULE._load_harness(flow, tmp_path / "no-wheel")


def test_source_harness_refuses_an_ignored_venv_copy_inside_benchmark(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    stale = flow / "benchmark" / ".venv" / "lib" / "benchmark"
    _write(stale, HARNESS)
    assert _git(flow, "status", "--porcelain", "--untracked-files=all") == ""
    with pytest.raises(RuntimeError, match="untracked or ignored file in benchmark/"):
        MODULE._load_harness(flow, tmp_path / "no-wheel")
    assert "benchmark" not in sys.modules


def test_source_harness_refuses_untracked_modified_and_symlinked_files(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    harness = flow / "benchmark" / "harness"

    (harness / "extra.py").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not clean"):
        MODULE._check_harness_tracked(flow)
    (harness / "extra.py").unlink()

    (harness / "dom_arm.py").write_text("MARKER = 'edited'\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not clean"):
        MODULE._check_harness_tracked(flow)
    _git(flow, "checkout", "--", "benchmark")

    (flow / "benchmark" / ".venv").mkdir()
    (flow / "benchmark" / ".venv" / "harness").symlink_to(harness)
    with pytest.raises(RuntimeError, match="symlink in benchmark/"):
        MODULE._check_harness_tracked(flow)


def test_loaded_harness_module_outside_its_exact_path_is_refused(tmp_path: Path) -> None:
    flow = _flow_repo(tmp_path / "OpenAdapt", "packages/flow", ("openadapt-flow-v4.2.0",))
    MODULE._load_harness(flow, tmp_path / "no-wheel")
    stray = types.ModuleType("benchmark.harness.dom_arm")
    stray.__file__ = str(flow / "benchmark" / ".venv" / "harness" / "dom_arm.py")
    sys.modules["benchmark.harness.dom_arm"] = stray
    with pytest.raises(RuntimeError, match="not from"):
        MODULE._check_harness_loaded("benchmark", flow / "benchmark")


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

    dom_arm, run_benchmark, provenance = MODULE._load_harness(flow, artifact)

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
    for name in ("seal_new", "opt_out_reason", "plaintext_allowed", "unsealed_write"):
        setattr(at_rest, name, side_effect)
    for name, value in attributes.items():
        setattr(at_rest, name, value)
    flow = types.ModuleType("openadapt_flow")
    flow.__path__ = []
    flow.at_rest = at_rest
    monkeypatch.setitem(sys.modules, "openadapt_flow", flow)
    monkeypatch.setitem(sys.modules, "openadapt_flow.at_rest", at_rest)


def _flow_420_at_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_at_rest(
        monkeypatch,
        strict=lambda: os.environ.get("OPENADAPT_FLOW_AT_REST") == "strict",
        encrypt_setting=lambda: os.environ.get("OPENADAPT_ENCRYPT_AT_REST") != "0",
        DEFAULT_SEALS_ARTIFACTS=True,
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
