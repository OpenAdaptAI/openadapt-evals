"""Zero-Docker local SQLite-backed HTTP server for enterprise web-desktop packs.

Serves a real, interactive HTML form/table web UI over ``http://127.0.0.1:<port>``
backed by the worker's seeded ``app_state.sqlite`` database. Any headless or
Xvfb Chromium session can search records, edit fields, save changes, and
reopen records in an independent session to verify persistence—with zero Docker
or external network dependencies on Google Colab.
"""

from __future__ import annotations

import html
import json
import sqlite3
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class LocalSQLiteWebApp:
    """Thread-backed local HTTP server over a worker's seeded SQLite database."""

    def __init__(
        self,
        db_path: Path,
        *,
        title: str = "Local SQLite Sandbox",
        port: int = 0,
        color_scheme: str = "light",
        font_scale: float = 1.0,
    ) -> None:
        self.db_path = db_path
        self.title = title
        self.color_scheme = color_scheme
        self.font_scale = font_scale
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._make_handler())
        self.port: int = self._server.server_address[1]
        self._thread: threading.Thread | None = None

    def _style_block(self) -> str:
        dark = self.color_scheme.lower() == "dark"
        bg = "#121417" if dark else "#ffffff"
        fg = "#e8eaed" if dark else "#1a1a1a"
        border = "#3c4043" if dark else "#dadce0"
        px = max(12, int(round(16 * self.font_scale)))
        return (
            f"<style>body{{background:{bg};color:{fg};font-family:sans-serif;font-size:{px}px;padding:16px;}}"
            f"table,th,td{{border:1px solid {border};border-collapse:collapse;padding:6px 10px;}}"
            f"input,button{{font-size:{px}px;padding:4px 8px;margin:4px 0;background:{bg};color:{fg};border:1px solid {border};}}"
            f"a{{color:{'#8ab4f8' if dark else '#1a73e8'};}}</style>"
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> str:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _list_tables(self) -> list[str]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'prism_meta' ORDER BY name"
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    def _get_rows(self, table: str, query: str = "") -> list[dict[str, Any]]:
        safe = "".join(ch for ch in table if ch.isalnum() or ch == "_")
        conn = sqlite3.connect(str(self.db_path))
        try:
            rows = conn.execute(f"SELECT id, payload_json FROM {safe} ORDER BY row_idx").fetchall()
        finally:
            conn.close()
        out: list[dict[str, Any]] = []
        q = query.strip().lower()
        for rid, payload_str in rows:
            payload = json.loads(payload_str)
            payload.setdefault("id", rid)
            if not q or q in json.dumps(payload).lower():
                out.append(payload)
        return out

    def _update_row(self, table: str, record_id: str, updates: dict[str, Any]) -> bool:
        safe = "".join(ch for ch in table if ch.isalnum() or ch == "_")
        conn = sqlite3.connect(str(self.db_path))
        try:
            row = conn.execute(
                f"SELECT row_idx, payload_json FROM {safe} WHERE id = ?", (record_id,)
            ).fetchone()
            if row is None:
                return False
            row_idx, payload_str = row
            payload = json.loads(payload_str)
            payload.update(updates)
            conn.execute(
                f"UPDATE {safe} SET payload_json = ? WHERE row_idx = ?",
                (json.dumps(payload), row_idx),
            )
            conn.commit()
            return True
        finally:
            conn.close()

    def render_record_html(self, table: str, record_id: str) -> str | None:
        """Render the record detail HTML page directly from SQLite (independent read)."""
        rows = [r for r in self._get_rows(table) if str(r.get("id")) == record_id]
        if not rows:
            return None
        rec = rows[0]
        inputs = "".join(
            f'<label>{html.escape(str(k))}: '
            f'<input name="{html.escape(str(k))}" value="{html.escape(str(v))}" /></label><br/>'
            for k, v in rec.items()
            if k != "id"
        )
        return (
            f"<html><head>{self._style_block()}</head><body><h1>{html.escape(self.title)} — {html.escape(record_id)}</h1>"
            f'<form method="POST" action="/record?table={urllib.parse.quote(table)}&id={urllib.parse.quote(record_id)}">'
            f"{inputs}<button type='submit'>Save</button></form>"
            f'<p><a href="/?table={urllib.parse.quote(table)}">Back to list</a></p></body></html>'
        )

    def submit_update(self, table: str, record_id: str, updates: dict[str, Any]) -> bool:
        """Persist a form update directly to SQLite (shared by HTTP POST and tests)."""
        return self._update_row(table, record_id, updates)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return  # keep worker stdout clean

            def _send_html(self, body: str, status: int = 200) -> None:
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                tables = app._list_tables()
                if not tables:
                    self._send_html("<h1>Empty Database</h1>")
                    return
                table = qs.get("table", [tables[0]])[0]
                if table not in tables:
                    self._send_html(f"<h1>Table not found: {html.escape(table)}</h1>", status=404)
                    return

                if parsed.path == "/record":
                    rid = qs.get("id", [""])[0]
                    rows = [r for r in app._get_rows(table) if str(r.get("id")) == rid]
                    if not rows:
                        self._send_html("<h1>Record not found</h1>", status=404)
                        return
                    rec = rows[0]
                    inputs = "".join(
                        f'<label>{html.escape(str(k))}: '
                        f'<input name="{html.escape(str(k))}" value="{html.escape(str(v))}" /></label><br/>'
                        for k, v in rec.items()
                        if k != "id"
                    )
                    self._send_html(
                        f"<html><head>{app._style_block()}</head><body><h1>{html.escape(app.title)} — {html.escape(rid)}</h1>"
                        f'<form method="POST" action="/record?table={urllib.parse.quote(table)}&id={urllib.parse.quote(rid)}">'
                        f"{inputs}<button type='submit'>Save</button></form>"
                        f'<p><a href="/?table={urllib.parse.quote(table)}">Back to list</a></p></body></html>'
                    )
                    return

                q = qs.get("q", [""])[0]
                rows = app._get_rows(table, q)
                trs = "".join(
                    f"<tr><td><a href='/record?table={urllib.parse.quote(table)}&id={urllib.parse.quote(str(r.get('id', '')))}'>"
                    f"{html.escape(str(r.get('id', '')))}</a></td>"
                    f"<td>{html.escape(json.dumps(r))}</td></tr>"
                    for r in rows
                )
                self._send_html(
                    f"<html><head>{app._style_block()}</head><body><h1>{html.escape(app.title)} ({html.escape(table)})</h1>"
                    f'<form method="GET"><input type="hidden" name="table" value="{html.escape(table)}" />'
                    f'<input name="q" value="{html.escape(q)}" placeholder="Search..." />'
                    f"<button type='submit'>Filter</button></form>"
                    f"<table border='1'><tr><th>ID</th><th>Fields</th></tr>{trs}</table></body></html>"
                )

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                form = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
                table = qs.get("table", [""])[0]
                rid = qs.get("id", [""])[0]
                ok = app._update_row(table, rid, form)
                if not ok:
                    self._send_html("<h1>Update failed</h1>", status=404)
                    return
                self.send_response(303)
                self.send_header(
                    "Location",
                    f"/record?table={urllib.parse.quote(table)}&id={urllib.parse.quote(rid)}",
                )
                self.end_headers()

        return _Handler
