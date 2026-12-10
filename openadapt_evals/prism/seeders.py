"""Deterministic real-artifact seeders for PRISM-Desktop sandboxes.

Materializes declarative :class:`DataProfile` records into real, openable
files and local SQLite databases inside each worker's isolated ``$HOME``
in milliseconds (stdlib-only: valid ODS spreadsheets, ODT documents,
RFC-5322 mbox files, PNG images, SVG files, JSON/SQLite stores).

Dispatch is driven by declarative ``seed_kind`` metadata rather than
hard-coded application names.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import struct
import xml.sax.saxutils as saxutils
import zipfile
import zlib
from pathlib import Path
from typing import Any, Callable, Mapping

from openadapt_evals.prism.schema import DataProfile


def _write_minimal_ods(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    """Write a valid OpenDocument Spreadsheet (.ods) file."""
    def _cell(val: Any) -> str:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return (
                f'<table:table-cell office:value-type="float" office:value="{val}">'
                f"<text:p>{val}</text:p></table:table-cell>"
            )
        escaped = saxutils.escape(str(val))
        return (
            '<table:table-cell office:value-type="string">'
            f"<text:p>{escaped}</text:p></table:table-cell>"
        )

    xml_rows = [
        "<table:table-row>" + "".join(_cell(h) for h in headers) + "</table:table-row>"
    ]
    for row in rows:
        xml_rows.append(
            "<table:table-row>" + "".join(_cell(v) for v in row) + "</table:table-row>"
        )

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'office:version="1.2">'
        "<office:body><office:spreadsheet>"
        '<table:table table:name="Sheet1">'
        + "".join(xml_rows)
        + "</table:table></office:spreadsheet></office:body></office:document-content>"
    )
    manifest_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
        '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet", compress_type=zipfile.ZIP_STORED)
        zf.writestr("content.xml", content_xml)
        zf.writestr("META-INF/manifest.xml", manifest_xml)


def _write_minimal_odt(path: Path, title: str, paragraphs: list[str]) -> None:
    """Write a valid OpenDocument Text (.odt) file."""
    body_parts = [f"<text:h text:outline-level=\"1\">{saxutils.escape(title)}</text:h>"]
    for para in paragraphs:
        body_parts.append(f"<text:p>{saxutils.escape(para)}</text:p>")

    content_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
        'office:version="1.2">'
        "<office:body><office:text>"
        + "".join(body_parts)
        + "</office:text></office:body></office:document-content>"
    )
    manifest_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
        '<manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.text"/>'
        '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=zipfile.ZIP_STORED)
        zf.writestr("content.xml", content_xml)
        zf.writestr("META-INF/manifest.xml", manifest_xml)


def _write_png(path: Path, width: int, height: int, *, grayscale: bool = False, seed_byte: int = 96) -> None:
    """Write a valid PNG image using only stdlib zlib + struct."""
    width = max(16, min(width, 1024))
    height = max(16, min(height, 1024))
    color_type = 0 if grayscale else 2
    bpp = 1 if grayscale else 3

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw_rows = bytearray()
    for y in range(height):
        raw_rows.append(0)  # filter type 0
        if grayscale:
            val = (seed_byte + y) % 256
            raw_rows.extend(bytes([val]) * width)
        else:
            r = (seed_byte + y) % 256
            g = (seed_byte * 2 + y // 2) % 256
            b = (seed_byte * 3) % 256
            raw_rows.extend(bytes([r, g, b]) * width)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), level=1))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png_bytes)


def _write_svg(path: Path, width: int, height: int, label: str) -> None:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
        f'<rect width="100%" height="100%" fill="#f4f6f8"/>'
        f'<text x="24" y="48" font-family="Sans" font-size="24" fill="#1a1a1a">{saxutils.escape(label)}</text>'
        "</svg>\n"
    )
    path.write_text(svg, encoding="utf-8")


def _seed_tabular(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    for coll_name, rows in profile.collections.items():
        if not rows:
            continue
        headers = list(rows[0].keys())
        csv_path = out_dir / f"{coll_name}.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)
        created.append(csv_path)

        ods_path = out_dir / f"{coll_name}.ods"
        _write_minimal_ods(ods_path, headers, [[r.get(h, "") for h in headers] for r in rows])
        created.append(ods_path)
    return created


def _seed_document(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    for coll_name, rows in profile.collections.items():
        paragraphs = [
            " | ".join(f"{k}: {v}" for k, v in row.items()) for row in rows
        ]
        odt_path = out_dir / f"{coll_name}.odt"
        _write_minimal_odt(odt_path, f"{profile.user.get('name', 'Document')} - {coll_name}", paragraphs)
        created.append(odt_path)
    return created


def _seed_mbox(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    user_email = str(profile.user.get("email", "user@example.org"))
    for coll_name, rows in profile.collections.items():
        mbox_path = out_dir / f"{coll_name}.mbox"
        lines: list[str] = []
        for idx, row in enumerate(rows, start=1):
            sender = str(row.get("sender", f"sender{idx}@example.org"))
            subj = str(row.get("subject", f"Message {idx}"))
            lines.append(f"From {sender} Thu Dec 10 09:00:{idx % 60:02d} 2026")
            lines.append(f"From: {sender}")
            lines.append(f"To: {user_email}")
            lines.append(f"Subject: {subj}")
            lines.append(f"X-PRISM-ID: {row.get('id', idx)}")
            lines.append(f"X-PRISM-Folder: {row.get('folder', 'Inbox')}")
            lines.append(f"X-PRISM-Tag: {row.get('tag', 'normal')}")
            lines.append("")
            lines.append(f"Record payload: {json.dumps(dict(row))}")
            lines.append("")
        mbox_path.write_text("\n".join(lines), encoding="utf-8")
        created.append(mbox_path)
    return created


def _seed_raster_images(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    for _coll_name, rows in profile.collections.items():
        for idx, row in enumerate(rows[:10], start=1):
            fname = str(row.get("id", f"asset_{idx}.png"))
            if not fname.endswith(".png"):
                fname += ".png"
            w = int(row.get("width", 256))
            h = max(64, int(w * 0.75))
            gray = str(row.get("mode", "RGB")).lower() == "grayscale"
            img_path = out_dir / fname
            _write_png(img_path, w, h, grayscale=gray, seed_byte=(idx * 37) % 255)
            created.append(img_path)
    return created


def _seed_vector_svg(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    for _coll_name, rows in profile.collections.items():
        for idx, row in enumerate(rows[:10], start=1):
            fname = str(row.get("id", f"vector_{idx}.svg"))
            if not fname.endswith(".svg"):
                fname += ".svg"
            w = int(row.get("width", 512))
            h = int(row.get("height", 384))
            svg_path = out_dir / fname
            _write_svg(svg_path, w, h, str(row.get("title", fname)))
            created.append(svg_path)
    return created


def _seed_sqlite_store(profile: DataProfile, out_dir: Path) -> list[Path]:
    db_path = out_dir / "app_state.sqlite"
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS prism_meta (key TEXT PRIMARY KEY, value TEXT)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO prism_meta (key, value) VALUES (?, ?)",
            ("profile_id", profile.profile_id),
        )
        conn.execute(
            "INSERT OR REPLACE INTO prism_meta (key, value) VALUES (?, ?)",
            ("user_json", json.dumps(dict(profile.user))),
        )
        conn.execute(
            "INSERT OR REPLACE INTO prism_meta (key, value) VALUES (?, ?)",
            ("scalars_json", json.dumps(dict(profile.scalars))),
        )
        for coll_name, rows in profile.collections.items():
            safe_table = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in coll_name)
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {safe_table} (row_idx INTEGER PRIMARY KEY, id TEXT, payload_json TEXT)"
            )
            for idx, row in enumerate(rows, start=1):
                conn.execute(
                    f"INSERT INTO {safe_table} (row_idx, id, payload_json) VALUES (?, ?, ?)",
                    (idx, str(row.get("id", idx)), json.dumps(dict(row))),
                )
        conn.commit()
    finally:
        conn.close()
    return [db_path]


def _seed_workspace_files(profile: DataProfile, out_dir: Path) -> list[Path]:
    created: list[Path] = []
    for coll_name, rows in profile.collections.items():
        sub = out_dir / coll_name
        sub.mkdir(parents=True, exist_ok=True)
        for idx, row in enumerate(rows[:25], start=1):
            fname = str(row.get("filename", row.get("id", f"item_{idx}.txt")))
            fpath = sub / fname
            fpath.write_text(json.dumps(dict(row), indent=2) + "\n", encoding="utf-8")
            created.append(fpath)
    return created


SEEDERS: Mapping[str, Callable[[DataProfile, Path], list[Path]]] = {
    "tabular": _seed_tabular,
    "document": _seed_document,
    "mbox": _seed_mbox,
    "raster_image": _seed_raster_images,
    "vector_svg": _seed_vector_svg,
    "sqlite_store": _seed_sqlite_store,
    "workspace_files": _seed_workspace_files,
}

DOMAIN_DEFAULT_SEED_KIND: Mapping[str, str] = {
    "office_spreadsheet": "tabular",
    "office_document": "document",
    "communication_email": "mbox",
    "creative_image": "raster_image",
    "creative_vector": "vector_svg",
    "enterprise_ehr": "sqlite_store",
    "enterprise_billing": "sqlite_store",
    "enterprise_files": "sqlite_store",
    "developer_ide": "workspace_files",
    "os_file_manager": "workspace_files",
}


def materialize_profile_artifacts(
    profile: DataProfile,
    target_dir: Path,
    *,
    domain: str = "",
    seed_kind: str | None = None,
) -> list[Path]:
    """Materialize real on-disk artifacts + SQLite snapshot for a DataProfile."""
    target_dir.mkdir(parents=True, exist_ok=True)
    kind = seed_kind or DOMAIN_DEFAULT_SEED_KIND.get(domain, "sqlite_store")
    seeder = SEEDERS.get(kind, _seed_sqlite_store)
    created = list(seeder(profile, target_dir))
    # Always write a compact manifest so any runner/verifier can inspect profile state
    manifest = target_dir / "prism_profile_manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "profile_id": profile.profile_id,
                "seed_kind": kind,
                "user": dict(profile.user),
                "scalars": dict(profile.scalars),
                "artifact_count": len(created),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    created.append(manifest)
    return created
