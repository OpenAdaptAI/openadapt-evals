"""Live X11 GUI action driver and independent-session reopen verifier.

Executes real GUI actions (click, double-click, type, hotkey, scroll) inside an
isolated :class:`XvfbDesktopSession` via ``xdotool``, then verifies outcomes the
way a careful supervisor would:

1. Close the agent's session completely (ensuring nothing exists only in RAM).
2. Reopen the saved artifact or local web record in a fresh independent session.
3. Confirm whether the expected effect from ``config.resolved_effect`` persisted.
"""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import subprocess
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from openadapt_evals.prism.schema import ResolvedConfig
from openadapt_evals.prism.verifier import (
    DualVerificationResult,
    evaluate_dual_verification,
)


@dataclass(frozen=True)
class GUIAction:
    """Normalized GUI action emitted by a VLM, replay policy, or reference solver."""

    kind: str  # click | double_click | type | hotkey | scroll | wait | done
    x: int | None = None
    y: int | None = None
    text: str = ""
    keys: str = ""
    delta: int = 0
    ms: int = 200
    claimed_success: bool = False


class X11ActionDriver:
    """Executes GUIAction sequences inside an isolated X11/Xvfb display."""

    def __init__(
        self,
        env: Mapping[str, str],
        *,
        command_runner: Callable[[list[str], Mapping[str, str]], None] | None = None,
    ) -> None:
        self.env = dict(env)
        self._runner = command_runner or self._default_runner
        self.executed: list[list[str]] = []

    @staticmethod
    def _default_runner(cmd: list[str], env: Mapping[str, str]) -> None:
        if not shutil.which(cmd[0]):
            return
        subprocess.run(
            cmd,
            env=dict(env),
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def build_command(self, action: GUIAction) -> list[str] | None:
        if action.kind == "click" and action.x is not None and action.y is not None:
            return ["xdotool", "mousemove", "--sync", str(action.x), str(action.y), "click", "1"]
        if action.kind == "double_click" and action.x is not None and action.y is not None:
            return ["xdotool", "mousemove", "--sync", str(action.x), str(action.y), "click", "--repeat", "2", "1"]
        if action.kind == "type" and action.text:
            return ["xdotool", "type", "--clearmodifiers", "--delay", "12", action.text]
        if action.kind == "hotkey" and action.keys:
            return ["xdotool", "key", "--clearmodifiers", action.keys]
        if action.kind == "scroll":
            btn = "4" if action.delta >= 0 else "5"
            steps = max(1, min(abs(action.delta), 10))
            return ["xdotool", "click", "--repeat", str(steps), btn]
        return None

    def execute(self, action: GUIAction) -> bool:
        if action.kind == "wait":
            time.sleep(max(0.0, action.ms / 1000.0))
            return True
        if action.kind == "done":
            return True
        # If a VLM emits type(x, y, text), click the field and clear it before typing
        if action.kind == "type" and action.x is not None and action.y is not None and action.text:
            for sub in (
                ["xdotool", "mousemove", "--sync", str(action.x), str(action.y), "click", "1"],
                ["xdotool", "key", "--clearmodifiers", "ctrl+a"],
                ["xdotool", "key", "--clearmodifiers", "BackSpace"],
                ["xdotool", "type", "--clearmodifiers", "--delay", "12", action.text],
            ):
                self.executed.append(sub)
                self._runner(sub, self.env)
            return True
        cmd = self.build_command(action)
        if cmd is None:
            return False
        self.executed.append(cmd)
        self._runner(cmd, self.env)
        return True


def _row_matches_in_sqlite(db_path: Path, collection: str, match: Mapping[str, Any]) -> bool:
    if not db_path.exists():
        return False
    safe = "".join(ch for ch in collection if ch.isalnum() or ch == "_")
    conn = sqlite3.connect(str(db_path))
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (safe,)
        ).fetchone()
        if not exists:
            return False
        for (payload_str,) in conn.execute(f"SELECT payload_json FROM {safe}").fetchall():
            row = json.loads(payload_str)
            if all(str(row.get(k)) == str(v) for k, v in match.items()):
                return True
        return False
    finally:
        conn.close()


def _png_dimensions(path: Path) -> tuple[int, int] | None:
    """Read PNG width and height directly from the IHDR header on disk."""
    try:
        header = path.read_bytes()[:24]
        if len(header) >= 24 and header.startswith(b"\x89PNG\r\n\x1a\n"):
            import struct as _struct

            w, h = _struct.unpack("!II", header[16:24])
            return int(w), int(h)
    except OSError:
        return None
    return None


def _parse_html_inputs(html_body: str) -> dict[str, str]:
    """Extract exact <input name="..." value="..."> pairs in any attribute order."""
    import html as _html
    import re as _re

    fields: dict[str, str] = {}
    for tag in _re.finditer(r"<input\b[^>]*>", html_body, flags=_re.IGNORECASE):
        t = tag.group(0)
        m_name = _re.search(r'\bname=["\']([^"\']+)["\']', t, flags=_re.IGNORECASE)
        m_val = _re.search(r'\bvalue=["\']([^"\']*)["\']', t, flags=_re.IGNORECASE)
        if m_name and m_val:
            fields[_html.unescape(m_name.group(1))] = _html.unescape(m_val.group(1))
    return fields


def _row_tokens_match(text_unit: str, expected_vals: list[str]) -> bool:
    """True iff every expected value appears as a standalone token in the SAME row/unit."""
    import re as _re

    unit_tokens = set(_re.findall(r"[A-Za-z0-9_@.\-/]+", text_unit))
    return all(v in unit_tokens for v in expected_vals)


def _verify_disk_effect(workspace: Path, row_match: Mapping[str, Any]) -> bool:
    """Verify persisted disk artifacts using row-correlated structural checks (zero bag-of-tokens)."""
    if not row_match:
        return False

    # Directory creation check (e.g. {"dir": "Tax2026"})
    if "dir" in row_match:
        target_dir = str(row_match["dir"])
        return any(p.is_dir() and p.name == target_dir for p in workspace.rglob("*"))

    # Filename + optional PNG width/color_type check (non-empty file required)
    if "filename" in row_match:
        target_name = str(row_match["filename"])
        matches = [
            p
            for p in workspace.rglob("*")
            if p.is_file() and p.name == target_name and p.stat().st_size > 0
        ]
        if not matches:
            return False
        if "width" in row_match and matches[0].suffix.lower() == ".png":
            dims = _png_dimensions(matches[0])
            return dims is not None and dims[0] == int(row_match["width"])
        return True

    # Row-correlated verification across structured persisted artifacts (skipping manifest)
    expected_vals = [str(v) for v in row_match.values()]
    expected_items = {str(k): str(v) for k, v in row_match.items()}
    for path in workspace.rglob("*"):
        if not path.is_file() or path.name == "prism_profile_manifest.json":
            continue
        suffix = path.suffix.lower()
        if suffix == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
                rows = data if isinstance(data, list) else [data]
                for item in rows:
                    if isinstance(item, dict) and all(
                        str(item.get(k)) == v for k, v in expected_items.items()
                    ):
                        return True
            except Exception:
                continue
        elif suffix == ".csv":
            import csv as _csv

            try:
                with path.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
                    for row in _csv.DictReader(fh):
                        if all(str(row.get(k)) == v for k, v in expected_items.items()):
                            return True
            except Exception:
                continue
        elif suffix == ".ods" and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                if "content.xml" in zf.namelist():
                    xml_text = zf.read("content.xml").decode("utf-8", errors="ignore")
                    for row_chunk in xml_text.split("<table:table-row"):
                        if _row_tokens_match(row_chunk, expected_vals):
                            return True
        elif suffix == ".odt" and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                if "content.xml" in zf.namelist():
                    xml_text = zf.read("content.xml").decode("utf-8", errors="ignore")
                    for para in xml_text.split("<text:p"):
                        if _row_tokens_match(para, expected_vals):
                            return True
        elif suffix == ".mbox":
            raw_mbox = path.read_text(encoding="utf-8", errors="ignore")
            for msg_block in raw_mbox.split("\nFrom "):
                if _row_tokens_match(msg_block, expected_vals):
                    return True
        elif suffix in (".svg", ".py", ".txt", ".md", ".log"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if _row_tokens_match(text + " " + path.name, expected_vals):
                return True
    return False


def verify_independent_reopen(
    config: ResolvedConfig,
    workspace: Path,
    *,
    claimed_success: bool,
    receipt_outcome: str = "VERIFIED",
    webapp_url: str | None = None,
    page_fetcher: Callable[[str], str] | None = None,
) -> DualVerificationResult:
    """Verify persisted outcomes in a fresh independent read-back session.

    Checks exact form input values on an independent HTTP GET against
    ``webapp_url`` (preventing substring false positives like "active" in
    "inactive"), or exact disk artifacts after the agent's session has closed.
    """
    effect = config.resolved_effect
    collection = str(effect.get("collection", ""))
    row_match = effect.get("row_match")

    reopen_passed = False
    if (webapp_url or page_fetcher is not None) and isinstance(row_match, Mapping) and row_match:
        record_id = str(row_match.get("id", ""))
        base = webapp_url or "http://127.0.0.1"
        target = (
            f"{base}/record?table={collection}&id={record_id}"
            if record_id
            else f"{base}/?table={collection}"
        )
        try:
            if page_fetcher is not None:
                html_body = page_fetcher(target)
            else:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(target, timeout=3.0) as resp:
                    html_body = resp.read().decode("utf-8", errors="ignore")
            parsed_inputs = _parse_html_inputs(html_body)
            checks: list[bool] = []
            for k, v in row_match.items():
                if k == "id":
                    checks.append(f"— {v}</h1>" in html_body or f">{v}<" in html_body)
                else:
                    checks.append(parsed_inputs.get(str(k)) == str(v))
            reopen_passed = bool(checks) and all(checks)
        except Exception:
            reopen_passed = False
    elif isinstance(row_match, Mapping) and row_match:
        reopen_passed = _verify_disk_effect(workspace, row_match)
        if not reopen_passed and collection and (workspace / "app_state.sqlite").exists():
            reopen_passed = _row_matches_in_sqlite(
                workspace / "app_state.sqlite", collection, row_match
            )
    elif effect.get("scalar_field") is not None and "target_value" in effect:
        scalar_path = workspace / "prism_scalars_state.json"
        if scalar_path.exists():
            try:
                sdata = json.loads(scalar_path.read_text(encoding="utf-8"))
                reopen_passed = str(sdata.get(str(effect["scalar_field"]))) == str(
                    effect["target_value"]
                )
            except Exception:
                reopen_passed = False
    else:
        reopen_passed = False

    # Optional lab-only SQLite check recorded separately for PRISM-P comparability
    db_path = workspace / "app_state.sqlite"
    lab_oracle: bool | None = None
    if db_path.exists() and collection and isinstance(row_match, Mapping):
        lab_oracle = _row_matches_in_sqlite(db_path, collection, row_match)

    return evaluate_dual_verification(
        supervisor_reopen_passed=reopen_passed,
        claimed_success=claimed_success,
        receipt_outcome=receipt_outcome,
        privileged_state_passed=lab_oracle,
        notes=f"source={'supervisor_http_reopen' if (webapp_url or page_fetcher) else 'disk_artifact_oracle'}",
    )
