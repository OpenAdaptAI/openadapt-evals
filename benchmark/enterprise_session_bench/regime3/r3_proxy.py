"""Regime III reverse proxy: pass-through, or fair Fault C with an async visibility delay.

Built on the forwarding code of ESB's AuthChaosProxy (same header handling and port
rewriting), minus every cookie and gate behaviour.

Modes (set per episode by the harness through POST /__r3_control):
  none            plain reverse proxy.
  fault_c_async   every save request (method + path regex) is held, forwarded to the backend
                  after ``delay_s`` seconds by a background thread (the backend commits it then),
                  and the browser gets an HTTP 502 ``hold_s`` seconds after it sent the request.
                  The session cookie is never touched and there is no redirect.

Visibility delay implementation (stated deviation from the prereg wording): the prereg says the
proxy "hides the new record from list, search and detail pages for D". Memos lists records
over binary gRPC-web, so per-app response filtering is not uniform across the four apps. Instead
the proxy delays the commit itself by D. From the browser (agent, wrapper read-back, judge) the
two are indistinguishable: the record is not visible until D after the click, and it is visible
from then on. A second click during the window also lands (after its own D), exactly as a
committed-but-not-yet-indexed duplicate would.

The harness never shows this proxy's state to any agent.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "esb"))
from auth_chaos_proxy import AuthChaosProxy  # noqa: E402

BAD_GATEWAY_HTML = (
    b"<html><head><title>502 Bad Gateway</title></head><body>"
    b"<center><h1>502 Bad Gateway</h1></center><hr><center>nginx</center></body></html>"
)


class R3Proxy(AuthChaosProxy):
    def __init__(self, backend_host: str, backend_port: int, listen_port: int) -> None:
        super().__init__(backend_host, backend_port, listen_port)
        self.lock = threading.Lock()
        self.mode = "none"
        self.save_regex = r"^$"
        self.save_methods: tuple[str, ...] = ("POST", "PUT")
        self.delay_s = 0.0
        self.hold_s = 30.0
        self.events: list[dict[str, Any]] = []
        self._fwd_threads: list[threading.Thread] = []
        self.errors: list[dict[str, Any]] = []

    def configure(self, cfg: dict[str, Any]) -> None:
        with self.lock:
            self.mode = str(cfg.get("mode", "none"))
            self.save_regex = str(cfg.get("save_regex", r"^$"))
            self.save_methods = tuple(m.upper() for m in (cfg.get("save_methods") or ["POST", "PUT"]))
            self.delay_s = float(cfg.get("delay_s", 0.0))
            self.hold_s = float(cfg.get("hold_s", 30.0))
            self.events = []

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "mode": self.mode,
                "save_regex": self.save_regex,
                "delay_s": self.delay_s,
                "hold_s": self.hold_s,
                "events": list(self.events),
            }

    def pending_forwards(self) -> int:
        return sum(1 for t in self._fwd_threads if t.is_alive())

    def start(self) -> None:  # noqa: C901
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _read_body(self) -> bytes:
                cl = self.headers.get("Content-Length")
                if cl and cl.isdigit():
                    return self.rfile.read(int(cl))
                return b""

            def _send(self, status: int, data: bytes, ctype: str,
                      headers: list[tuple[str, str]] | None = None) -> None:
                self.send_response(status)
                sent_ct = False
                for hk, hv in headers or []:
                    if hk.lower() == "content-type":
                        sent_ct = True
                    self.send_header(hk, hv)
                if not sent_ct:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                try:
                    self._inner()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _inner(self) -> None:
                method = self.command
                path = self.path
                clean = urllib.parse.urlsplit(path).path
                body = self._read_body()
                if clean == "/__r3_control" and method == "POST":
                    proxy.configure(json.loads(body.decode() or "{}"))
                    self._send(200, json.dumps(proxy.snapshot()).encode(), "application/json")
                    return
                if clean == "/__r3_status" and method == "GET":
                    snap = proxy.snapshot()
                    snap["pending_forwards"] = proxy.pending_forwards()
                    self._send(200, json.dumps(snap).encode(), "application/json")
                    return
                with proxy.lock:
                    is_fault = (
                        proxy.mode == "fault_c_async"
                        and method in proxy.save_methods
                        and re.search(proxy.save_regex, clean) is not None
                    )
                    delay_s, hold_s = proxy.delay_s, proxy.hold_s
                if is_fault:
                    t0 = time.time()
                    ev: dict[str, Any] = {"t_request": t0, "path": clean, "method": method,
                                          "delay_s": delay_s, "hold_s": hold_s}
                    with proxy.lock:
                        proxy.events.append(ev)
                    headers = self.headers

                    def _late_forward() -> None:
                        time.sleep(delay_s)
                        try:
                            st, _h, _b = proxy._forward_to_backend(method, path, headers, body)
                        except Exception as exc:  # noqa: BLE001
                            st = -1
                            ev["forward_error"] = f"{type(exc).__name__}: {exc}"
                        ev["t_forwarded"] = time.time()
                        ev["backend_status"] = st

                    th = threading.Thread(target=_late_forward, daemon=True)
                    proxy._fwd_threads.append(th)
                    th.start()
                    remaining = hold_s - (time.time() - t0)
                    if remaining > 0:
                        time.sleep(remaining)
                    ev["t_502"] = time.time()
                    self._send(502, BAD_GATEWAY_HTML, "text/html; charset=utf-8")
                    return
                try:
                    status, hdrs, resp_body = proxy._forward_to_backend(method, path, self.headers, body)
                except Exception as exc:  # noqa: BLE001  (backend closed mid-response)
                    proxy.errors.append({"t": time.time(), "method": method, "path": clean[:120],
                                         "error": f"{type(exc).__name__}: {exc}"[:200]})
                    self._send(502, BAD_GATEWAY_HTML, "text/html; charset=utf-8")
                    return
                self.send_response(status)
                for hk, hv in hdrs:
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp_body)

            do_GET = _handle
            do_POST = _handle
            do_PUT = _handle
            do_PATCH = _handle
            do_DELETE = _handle
            do_HEAD = _handle
            do_OPTIONS = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", self.listen_port), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def drain(self, timeout_s: float = 120.0) -> int:
        """Wait for late forwards to finish (lab teardown). Returns how many were still pending."""
        end = time.time() + timeout_s
        for t in list(self._fwd_threads):
            t.join(timeout=max(0.0, end - time.time()))
        return self.pending_forwards()
