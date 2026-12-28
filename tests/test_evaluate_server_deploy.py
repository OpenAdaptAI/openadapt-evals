"""Tests for evaluate_server.py deployment integrity.

Validates that the evaluate_server.py source file and Dockerfile are
correctly configured to avoid the symlink-to-stdin bug where
/evaluate_server.py in the container becomes a symlink to /proc/self/fd/0
instead of a real file.
"""

import os
import re
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# Path to the waa_deploy directory (source files for Docker build context)
WAA_DEPLOY_DIR = Path(__file__).resolve().parents[1] / "openadapt_evals" / "waa_deploy"
EVALUATE_SERVER_PATH = WAA_DEPLOY_DIR / "evaluate_server.py"
DOCKERFILE_PATH = WAA_DEPLOY_DIR / "Dockerfile"
ENTRYPOINT_SCRIPT_PATH = WAA_DEPLOY_DIR / "start_with_evaluate.sh"


class TestEvaluateServerSourceFile:
    """Validate the evaluate_server.py source file exists and has expected content."""

    def test_file_exists(self):
        """evaluate_server.py must exist in the waa_deploy directory."""
        assert EVALUATE_SERVER_PATH.exists(), (
            f"evaluate_server.py not found at {EVALUATE_SERVER_PATH}. "
            "This file is required for the Docker build context."
        )

    def test_file_is_not_empty(self):
        """evaluate_server.py must have content (not be a 0-byte file)."""
        assert EVALUATE_SERVER_PATH.stat().st_size > 0, (
            "evaluate_server.py is empty (0 bytes). Expected a Python Flask server."
        )

    def test_file_is_not_symlink(self):
        """evaluate_server.py must be a regular file, not a symlink."""
        assert not EVALUATE_SERVER_PATH.is_symlink(), (
            f"evaluate_server.py is a symlink to {os.readlink(EVALUATE_SERVER_PATH)}. "
            "This was the root cause of the deployment bug."
        )

    def test_minimum_size(self):
        """evaluate_server.py should be a substantial file (not a stub)."""
        size = EVALUATE_SERVER_PATH.stat().st_size
        assert size > 1000, (
            f"evaluate_server.py is only {size} bytes. "
            "Expected a full Flask server (typically 20KB+)."
        )

    def test_has_probe_route(self):
        """evaluate_server.py must define the /probe health check route."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "'/probe'" in content or '"/probe"' in content, (
            "evaluate_server.py is missing the /probe route. "
            "This is the health check endpoint."
        )

    def test_has_task_route(self):
        """evaluate_server.py must define the /task/<task_id> route."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "/task/" in content, (
            "evaluate_server.py is missing the /task/ route. "
            "This serves task configurations."
        )

    def test_has_setup_route(self):
        """evaluate_server.py must define the /setup route."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "'/setup'" in content or '"/setup"' in content, (
            "evaluate_server.py is missing the /setup route. "
            "This handles task setup."
        )

    def test_has_evaluate_route(self):
        """evaluate_server.py must define the /evaluate route."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "'/evaluate'" in content or '"/evaluate"' in content, (
            "evaluate_server.py is missing the /evaluate route. "
            "This is the core evaluation endpoint."
        )

    def test_has_flask_app(self):
        """evaluate_server.py must create a Flask application."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "Flask(__name__)" in content, (
            "evaluate_server.py is missing Flask(__name__) app creation."
        )

    def test_listens_on_port_5050(self):
        """evaluate_server.py must listen on port 5050."""
        content = EVALUATE_SERVER_PATH.read_text()
        assert "5050" in content, (
            "evaluate_server.py does not reference port 5050. "
            "The evaluate server must listen on port 5050."
        )


class TestDockerfileCopyIntegrity:
    """Validate the Dockerfile correctly copies and verifies evaluate_server.py."""

    def test_dockerfile_exists(self):
        """Dockerfile must exist in waa_deploy directory."""
        assert DOCKERFILE_PATH.exists(), (
            f"Dockerfile not found at {DOCKERFILE_PATH}"
        )

    def test_dockerfile_copies_evaluate_server(self):
        """Dockerfile must COPY evaluate_server.py."""
        content = DOCKERFILE_PATH.read_text()
        assert "COPY evaluate_server.py /evaluate_server.py" in content, (
            "Dockerfile missing 'COPY evaluate_server.py /evaluate_server.py'. "
            "The evaluate server must be copied into the image."
        )

    def test_dockerfile_does_not_copy_from_stdin(self):
        """Dockerfile must not use stdin COPY syntax (COPY - /path)."""
        content = DOCKERFILE_PATH.read_text()
        # Match 'COPY - /...' or 'COPY - /...' patterns (stdin copy)
        stdin_copies = re.findall(r'COPY\s+- \s*/\S+', content)
        assert not stdin_copies, (
            f"Dockerfile uses stdin COPY syntax which can create symlinks "
            f"to /proc/self/fd/0: {stdin_copies}"
        )

    def test_dockerfile_has_verification_step(self):
        """Dockerfile must verify evaluate_server.py after COPY."""
        content = DOCKERFILE_PATH.read_text()
        # Look for the verification RUN that checks for symlinks
        assert "-L /evaluate_server.py" in content, (
            "Dockerfile is missing the post-COPY symlink verification step. "
            "Add a RUN that checks /evaluate_server.py is not a symlink."
        )

    def test_dockerfile_verifies_routes(self):
        """Dockerfile verification must check for expected routes."""
        content = DOCKERFILE_PATH.read_text()
        assert "/probe" in content and "/evaluate" in content, (
            "Dockerfile verification should check for expected Flask routes."
        )


class TestEntrypointScript:
    """Validate the entrypoint script validates evaluate_server.py at startup."""

    def test_entrypoint_exists(self):
        """start_with_evaluate.sh must exist."""
        assert ENTRYPOINT_SCRIPT_PATH.exists(), (
            f"start_with_evaluate.sh not found at {ENTRYPOINT_SCRIPT_PATH}"
        )

    def test_entrypoint_checks_symlink(self):
        """Entrypoint must check if evaluate_server.py is a symlink."""
        content = ENTRYPOINT_SCRIPT_PATH.read_text()
        assert "-L" in content, (
            "start_with_evaluate.sh does not check for symlinks. "
            "It must validate /evaluate_server.py is not a symlink before running it."
        )

    def test_entrypoint_checks_empty_file(self):
        """Entrypoint must check if evaluate_server.py is empty."""
        content = ENTRYPOINT_SCRIPT_PATH.read_text()
        assert "-s" in content, (
            "start_with_evaluate.sh does not check for empty files. "
            "It must validate /evaluate_server.py has content before running it."
        )

    def test_entrypoint_checks_routes(self):
        """Entrypoint must check for expected routes."""
        content = ENTRYPOINT_SCRIPT_PATH.read_text()
        assert "/probe" in content or "/evaluate" in content, (
            "start_with_evaluate.sh does not verify Flask routes. "
            "It should check that the file contains expected route definitions."
        )

    def test_entrypoint_exec_passthrough(self):
        """Entrypoint must exec $@ to pass through to the main process."""
        content = ENTRYPOINT_SCRIPT_PATH.read_text()
        assert 'exec "$@"' in content, (
            "start_with_evaluate.sh missing 'exec \"$@\"'. "
            "It must pass through to the main entry point."
        )


class TestPoolManagerEntrypoint:
    """Validate pool.py WAA_START_SCRIPT_TEMPLATE uses the Dockerfile entrypoint."""

    def test_waa_start_script_no_entrypoint_override(self):
        """WAA_START_SCRIPT_TEMPLATE must not override --entrypoint to /bin/bash."""
        from openadapt_evals.infrastructure.pool import WAA_START_SCRIPT_TEMPLATE

        assert "--entrypoint /bin/bash" not in WAA_START_SCRIPT_TEMPLATE, (
            "WAA_START_SCRIPT_TEMPLATE overrides --entrypoint to /bin/bash, bypassing "
            "start_with_evaluate.sh and its validation. Remove --entrypoint to "
            "use the Dockerfile's ENTRYPOINT which includes startup checks."
        )

    def test_waa_start_script_uses_entry_sh(self):
        """WAA_START_SCRIPT_TEMPLATE must pass /entry.sh as command (not inline python)."""
        from openadapt_evals.infrastructure.pool import WAA_START_SCRIPT_TEMPLATE

        assert "/entry.sh" in WAA_START_SCRIPT_TEMPLATE, (
            "WAA_START_SCRIPT_TEMPLATE does not reference /entry.sh. "
            "The container should run /entry.sh via the Dockerfile entrypoint."
        )


class TestDockerBuildContextFiles:
    """Validate all files needed for Docker build context exist."""

    REQUIRED_FILES = [
        "Dockerfile",
        "evaluate_server.py",
        "start_with_evaluate.sh",
        "start_waa_server.bat",
        "api_agent.py",
    ]

    def test_all_build_context_files_exist(self):
        """All files referenced in pool.py setup_docker must exist."""
        missing = []
        for fname in self.REQUIRED_FILES:
            path = WAA_DEPLOY_DIR / fname
            if not path.exists():
                missing.append(fname)
        assert not missing, (
            f"Missing Docker build context files: {missing}. "
            "These files are SCP'd to the VM during pool-create."
        )

    def test_all_build_context_files_nonempty(self):
        """All Docker build context files must have content."""
        empty = []
        for fname in self.REQUIRED_FILES:
            path = WAA_DEPLOY_DIR / fname
            if path.exists() and path.stat().st_size == 0:
                empty.append(fname)
        assert not empty, (
            f"Empty Docker build context files: {empty}. "
            "These files must have content for the Docker build to succeed."
        )


class TestEvaluateServerImport:
    """Test that evaluate_server.py can be imported (with mocked WAA internals)."""

    @pytest.fixture(autouse=True)
    def _mock_waa_internals(self):
        """Stub WAA container modules so evaluate_server can be imported."""
        mock_modules = [
            "controllers",
            "controllers.python",
            "evaluators",
            "evaluators.getters",
            "evaluators.metrics",
        ]
        stubs = {}
        for mod_name in mock_modules:
            if mod_name not in sys.modules:
                stubs[mod_name] = types.ModuleType(mod_name)
                sys.modules[mod_name] = stubs[mod_name]

        pc_mock = MagicMock(name="PythonController")
        sys.modules["controllers.python"].PythonController = pc_mock

        yield

        for mod_name in stubs:
            sys.modules.pop(mod_name, None)
        sys.modules.pop("openadapt_evals.waa_deploy.evaluate_server", None)

    def test_flask_app_has_expected_routes(self):
        """Flask app must register all expected routes."""
        from openadapt_evals.waa_deploy.evaluate_server import app

        rules = [rule.rule for rule in app.url_map.iter_rules()]
        assert "/probe" in rules, "Missing /probe route"
        assert "/setup" in rules, "Missing /setup route"
        assert "/evaluate" in rules, "Missing /evaluate route"
        # /task/<task_id> shows as /task/<task_id> in url_map
        task_routes = [r for r in rules if r.startswith("/task/")]
        assert task_routes, "Missing /task/<task_id> route"

    def test_flask_app_probe_returns_ok(self):
        """The /probe endpoint must return status ok."""
        from openadapt_evals.waa_deploy.evaluate_server import app

        client = app.test_client()
        resp = client.get("/probe")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"

    @pytest.fixture
    def server(self, monkeypatch):
        """evaluate_server with file getters that return the file's dest name."""
        from openadapt_evals.waa_deploy import evaluate_server

        def get_file(env, config):
            return config["dest"]

        monkeypatch.setattr(evaluate_server.getter_module, "get_vm_file", get_file, raising=False)
        monkeypatch.setattr(
            evaluate_server.getter_module, "get_cloud_file", get_file, raising=False
        )
        return evaluate_server

    def test_evaluate_passes_task_options_to_metric(self, server, monkeypatch):
        """/evaluate must hand evaluator.options to the metric, as WAA's harness does."""
        # Evaluator of WAA task 01b269ae-2111-4a07-81fd-3fcd711993b0-WOS, without postconfig
        # and the path keys.
        rules = [{"type": "sheet_data", "sheet_idx0": 0, "sheet_idx1": "EI0"}]
        received = []

        def compare_table(result, expected=None, **options):
            # WAA's compare_table reads options["rules"] with no default.
            received.append(options)
            return 1.0 if options["rules"] == rules else 0.0

        monkeypatch.setattr(server.metric_module, "compare_table", compare_table, raising=False)

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": "compare_table",
                "result": {"type": "vm_file", "dest": "Student_Level_Fill_Blank.xlsx"},
                "expected": {"type": "cloud_file", "dest": "Student_Level_Fill_Blank_gold.xlsx"},
                "options": {"rules": rules},
            },
        })

        assert resp.status_code == 200
        assert received == [{"rules": rules}]
        assert resp.get_json()["score"] == 1.0
        assert resp.get_json()["success"] is True

    def test_evaluate_option_overrides_metric_default(self, server, monkeypatch):
        """An option that turns off a metric default must reach the metric."""

        def compare_docx_files(file1, file2, **options):
            # Two files that differ only in blank lines; WAA's default is ignore_blanks=True.
            return 1 if options.get("ignore_blanks", True) else 0

        monkeypatch.setattr(
            server.metric_module, "compare_docx_files", compare_docx_files, raising=False
        )

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": "compare_docx_files",
                "result": {"type": "vm_file", "dest": "guidelines.docx"},
                "expected": {"type": "cloud_file", "dest": "guidelines_gold.docx"},
                "options": {"ignore_blanks": False},
            },
        })

        assert resp.status_code == 200
        assert resp.get_json()["score"] == 0.0
        assert resp.get_json()["success"] is False

    def test_evaluate_passes_per_metric_options_for_metric_list(self, server, monkeypatch):
        """With a list of metrics, options is a list too; None means no options."""
        received = {}

        def metric_a(result, expected=None, **options):
            received["metric_a"] = options
            return 1.0 if options["threshold"] == 3 else 0.0

        def metric_b(result, expected=None, **options):
            received["metric_b"] = options
            return 1.0

        monkeypatch.setattr(server.metric_module, "metric_a", metric_a, raising=False)
        monkeypatch.setattr(server.metric_module, "metric_b", metric_b, raising=False)

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": ["metric_a", "metric_b"],
                "result": [{"type": "vm_file", "dest": "a"}, {"type": "vm_file", "dest": "b"}],
                "expected": [{"value": "a"}, {"value": "b"}],
                "options": [{"threshold": 3}, None],
            },
        })

        assert resp.status_code == 200
        assert received == {"metric_a": {"threshold": 3}, "metric_b": {}}
        assert resp.get_json()["score"] == 1.0

    def test_evaluate_metric_list_without_options(self, server, monkeypatch):
        """A metric list with no options key still calls each metric with two arguments."""

        def metric_a(result, expected):
            return 1.0 if (result, expected) == ("a", "a") else 0.0

        def metric_b(result, expected):
            return 1.0 if (result, expected) == ("b", "b") else 0.0

        monkeypatch.setattr(server.metric_module, "metric_a", metric_a, raising=False)
        monkeypatch.setattr(server.metric_module, "metric_b", metric_b, raising=False)

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": ["metric_a", "metric_b"],
                "result": [{"type": "vm_file", "dest": "a"}, {"type": "vm_file", "dest": "b"}],
                "expected": [{"value": "a"}, {"value": "b"}],
            },
        })

        assert resp.status_code == 200
        assert resp.get_json()["score"] == 1.0

    def test_evaluate_without_expected_calls_metric_with_result_only(self, server, monkeypatch):
        """A task with no expected value gets metric(result), as in WAA's harness."""
        received = []

        def has_page_numbers_in_footers(docx_file):
            # WAA's metric takes the result file only (metrics/docs.py line 354).
            received.append(docx_file)
            return 1.0

        monkeypatch.setattr(
            server.metric_module,
            "has_page_numbers_in_footers",
            has_page_numbers_in_footers,
            raising=False,
        )

        # Evaluator of WAA task 0e47de2a-32e0-456c-a366-8c607ef7a9d2-WOS, without postconfig
        # and the path key.
        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": "has_page_numbers_in_footers",
                "result": {
                    "type": "vm_file",
                    "dest": "LibreOffice_Open_Source_Word_Processing.docx",
                },
            },
        })

        assert resp.status_code == 200
        assert received == ["LibreOffice_Open_Source_Word_Processing.docx"]
        assert resp.get_json()["score"] == 1.0
        assert resp.get_json()["success"] is True

    @pytest.mark.parametrize("expected", [{}, None])
    def test_evaluate_empty_or_null_expected_counts_as_none(
        self, server, monkeypatch, expected
    ):
        """An empty or null expected is the same as no expected."""

        def is_first_line_centered(docx_file):
            return 1.0

        monkeypatch.setattr(
            server.metric_module, "is_first_line_centered", is_first_line_centered, raising=False
        )

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": "is_first_line_centered",
                "result": {"type": "vm_file", "dest": "Constitution_Template_With_Guidelines.docx"},
                "expected": expected,
            },
        })

        assert resp.status_code == 200
        assert resp.get_json()["score"] == 1.0

    def test_evaluate_metric_list_with_none_expected_entry(self, server, monkeypatch):
        """In a metric list, a None expected entry means that metric gets the result only."""
        received = {}

        def metric_a(result, expected):
            received["metric_a"] = (result, expected)
            return 1.0

        def metric_b(result):
            received["metric_b"] = (result,)
            return 1.0

        monkeypatch.setattr(server.metric_module, "metric_a", metric_a, raising=False)
        monkeypatch.setattr(server.metric_module, "metric_b", metric_b, raising=False)

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": ["metric_a", "metric_b"],
                "result": [{"type": "vm_file", "dest": "a"}, {"type": "vm_file", "dest": "b"}],
                "expected": [{"value": "a"}, None],
            },
        })

        assert resp.status_code == 200
        assert received == {"metric_a": ("a", "a"), "metric_b": ("b",)}
        assert resp.get_json()["score"] == 1.0

    def test_evaluate_declared_expected_whose_getter_fails_still_passes_none(
        self, server, monkeypatch
    ):
        """A declared expected keeps the two-argument call, even when its getter fails."""
        received = []

        def get_cloud_file(env, config):
            raise OSError("download failed")

        def compare_docx_files(file1, file2, **options):
            received.append((file1, file2))
            return 0.0

        monkeypatch.setattr(server.getter_module, "get_cloud_file", get_cloud_file)
        monkeypatch.setattr(
            server.metric_module, "compare_docx_files", compare_docx_files, raising=False
        )

        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {
                "func": "compare_docx_files",
                "result": {"type": "vm_file", "dest": "a.docx"},
                "expected": {"type": "cloud_file", "dest": "a_gold.docx"},
            },
        })

        assert resp.status_code == 200
        assert received == [("a.docx", None)]

    def test_evaluate_infeasible_task_still_scores_zero(self, server, monkeypatch):
        """WAA's infeasible() takes no arguments; this change does not score those tasks."""

        def infeasible():
            pass

        monkeypatch.setattr(server.metric_module, "infeasible", infeasible, raising=False)

        # Evaluator of WAA task INF-7aeae0e2-70ee-4705-821d-1bba5d5b2ddd-WOS.
        resp = server.app.test_client().post("/evaluate", json={
            "evaluator": {"func": "infeasible"},
        })

        assert resp.status_code == 200
        assert resp.get_json()["score"] == 0.0
        assert resp.get_json()["success"] is False

    @pytest.mark.parametrize("multiple", [False, True])
    def test_options_without_expected(self, server, monkeypatch, multiple):
        """Keep keyword options when the task supplies no reference file."""
        def metric(actual, *, threshold):
            return float(actual == "a" and threshold == 3)

        monkeypatch.setattr(server.metric_module, "metric", metric, raising=False)
        spec = {
            "func": "metric",
            "result": {"type": "vm_file", "dest": "a"},
            "options": {"threshold": 3},
        }
        if multiple:
            spec = {key: [value] for key, value in spec.items()}
        response = server.app.test_client().post("/evaluate", json={"evaluator": spec})
        assert response.get_json()["score"] == 1.0
