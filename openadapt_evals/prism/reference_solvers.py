"""Real executable reference solvers for PRISM-Desktop artifact verification.

Proves offline and live solvability by actually mutating/exporting the seeded
on-disk artifacts (.ods, .odt, .csv, .png, .svg, directories, SQLite) to
satisfy ``config.resolved_effect``, then verifying through the exact same
``verify_independent_reopen`` path used for agent evaluations.

Dispatched declaratively by ``resolved_effect`` schema (zero per-app names).
"""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from openadapt_evals.prism.live_executor import verify_independent_reopen
from openadapt_evals.prism.schema import ResolvedConfig
from openadapt_evals.prism.seeders import _write_minimal_ods, _write_minimal_odt, _write_png, _write_svg
from openadapt_evals.prism.verifier import DualVerificationResult


def execute_reference_solution(
    config: ResolvedConfig,
    workspace: Path,
    *,
    webapp_url: str | None = None,
) -> DualVerificationResult:
    """Apply a real deterministic artifact mutation for ``config`` and verify reopen."""
    effect = config.resolved_effect
    collection = str(effect.get("collection", ""))
    row_match = effect.get("row_match")
    scalar_field = effect.get("scalar_field")
    if scalar_field is not None and "target_value" in effect:
        (workspace / "prism_scalars_state.json").write_text(
            json.dumps({str(scalar_field): effect["target_value"]}, indent=2) + "\n",
            encoding="utf-8",
        )
        return verify_independent_reopen(
            config, workspace, claimed_success=True, receipt_outcome="VERIFIED", webapp_url=webapp_url
        )
    if not isinstance(row_match, Mapping) or not row_match:
        return verify_independent_reopen(
            config, workspace, claimed_success=False, receipt_outcome="REFUSED"
        )

    # 1. Directory creation tasks
    if "dir" in row_match:
        (workspace / str(row_match["dir"])).mkdir(parents=True, exist_ok=True)

    # 2. Export / file creation tasks (.csv, .ods, .odt, .pdf, .png, .jpg, .webp, .svg, .zip)
    elif "filename" in row_match:
        fname = str(row_match["filename"])
        out_path = workspace / fname
        suffix = out_path.suffix.lower()
        if suffix == ".png":
            w = int(row_match.get("width", 512))
            _write_png(out_path, w, max(64, int(w * 0.75)))
        elif suffix == ".svg":
            _write_svg(out_path, int(row_match.get("width", 512)), 384, fname)
        elif suffix == ".ods":
            _write_minimal_ods(out_path, list(row_match.keys()), [list(row_match.values())])
        elif suffix == ".odt":
            _write_minimal_odt(out_path, fname, [json.dumps(dict(row_match))])
        elif suffix == ".csv":
            with out_path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=list(row_match.keys()))
                writer.writeheader()
                writer.writerow(dict(row_match))
        else:
            out_path.write_text(json.dumps(dict(row_match), indent=2) + "\n", encoding="utf-8")

    # 3. SQLite record update tasks
    elif (workspace / "app_state.sqlite").exists() and collection:
        db_path = workspace / "app_state.sqlite"
        safe = "".join(ch for ch in collection if ch.isalnum() or ch == "_")
        conn = sqlite3.connect(str(db_path))
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (safe,)
            ).fetchone()
            if exists and "id" in row_match:
                rid = str(row_match["id"])
                row = conn.execute(
                    f"SELECT row_idx, payload_json FROM {safe} WHERE id = ?", (rid,)
                ).fetchone()
                if row is not None:
                    row_idx, payload_str = row
                    payload = json.loads(payload_str)
                    payload.update({str(k): v for k, v in row_match.items()})
                    conn.execute(
                        f"UPDATE {safe} SET payload_json = ? WHERE row_idx = ?",
                        (json.dumps(payload), row_idx),
                    )
                    conn.commit()
            else:
                # Write structured artifact when target collection is a derived output
                (workspace / f"{collection}_output.json").write_text(
                    json.dumps(dict(row_match), indent=2) + "\n", encoding="utf-8"
                )
        finally:
            conn.close()

    # 4. General structured file-state updates (metadata, edits, answers, configs)
    else:
        (workspace / f"{collection or 'result'}_output.json").write_text(
            json.dumps(dict(row_match), indent=2) + "\n", encoding="utf-8"
        )

    return verify_independent_reopen(
        config,
        workspace,
        claimed_success=True,
        receipt_outcome="VERIFIED",
        webapp_url=webapp_url,
    )
