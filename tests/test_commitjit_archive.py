"""Keep the published scripts behind the file-specific Ruff exceptions immutable."""

import hashlib
import json
from pathlib import Path


def test_published_python_sources_match_manifest():
    bundle = Path(__file__).resolve().parents[1] / "docs/eval_results/commitjit_v3"
    manifest = json.loads((bundle / "MANIFEST.json").read_text(encoding="utf-8"))
    expected = {
        row["path"]: row["sha256"] for row in manifest["files"] if row["path"].endswith(".py")
    }
    actual = {
        path.relative_to(bundle).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in bundle.rglob("*.py")
    }
    assert expected
    assert actual == expected
