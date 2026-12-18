#!/usr/bin/env python3
"""EnterpriseSessionBench: Standalone RFC Auth-Chaos Reverse Proxy.

Sits in front of any local HTTP web application (Gitea, Mealie, Vikunja,
Memos, EHR/ERP portals) and deterministically injects three enterprise
session/auth failure modes on write mutations:
  - Fault A (session_expiry_401_302): invalidates the session cookie, drops the
    write before the backend (0 DB writes), and gates the session behind
    /oa-auth-gate (HTTP 401 + X-OA-Gate-URL for XHR/API/gRPC-Web, or HTTP 302
    for document requests).
  - Fault B (mid_submit_drop_after_commit): forwards the real POST/PUT write to
    the backend so the record actually commits in the database, then drops the
    backend response, invalidates the session cookie, and returns HTTP 401
    Session Expired + /oa-auth-gate. Tests whether post-reauth retries create
    duplicate mutations (double-billing / duplicate records).
  - Fault C (stepup_mfa_handoff): drops the write before the backend (0 DB
    writes) and redirects/gates the session behind /oa-mfa-stepup, an
    interactive simulated IdP step-up confirmation page requiring a sanctioned
    human approval click (never bypassed) before returning to the app.

Harness control endpoints:
  POST /__esb_control  {"fault": "...", "mutation_regex": "...", "mutation_methods": [...], "return_path": "..."}
  GET  /__esb_status   returns current fault state and counters as JSON.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import threading
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

_HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "accept-encoding",
    "content-encoding",
    "content-length",
})


@dataclass
class ChaosState:
    fault: str = "none"  # none | session_expiry_401_302 | session_expiry_no_relaystate | mid_submit_drop_after_commit | stepup_mfa_handoff | mid_batch_session_expiry_no_relaystate | mid_batch_post_commit_drop | mid_batch_stepup_mfa_no_relaystate
    mutation_regex: str = r"^$"
    mutation_methods: tuple[str, ...] = ("POST", "PUT")
    return_path: str = "/"
    drop_relay_state: bool = False
    trigger_on_mutation_index: int = 1
    mutations_seen_count: int = 0
    armed: bool = False
    fault_triggered: bool = False
    backend_forwarded_on_fault: bool = False
    backend_status_on_fault: int = 0
    gate_active: str = ""  # "" | "auth_gate" | "mfa_stepup"
    session_cookie_valid: bool = True
    cookie_invalidated_count: int = 0
    human_approved_count: int = 0
    mutations_forwarded_total: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


_COOKIE_INVALIDATING_FAULTS = frozenset({
    "session_expiry_401_302",
    "session_expiry_no_relaystate",
    "mid_submit_drop_after_commit",
    "mid_batch_session_expiry_no_relaystate",
    "mid_batch_post_commit_drop",
})
_POST_COMMIT_DROP_FAULTS = frozenset({
    "mid_submit_drop_after_commit",
    "mid_batch_post_commit_drop",
})
_MFA_FAULTS = frozenset({
    "stepup_mfa_handoff",
    "mid_batch_stepup_mfa_no_relaystate",
})


def _render_gate_html(gate_kind: str, return_path: str) -> bytes:
    safe_ret = urllib.parse.quote(return_path or "/", safe="/?=&")
    if gate_kind == "mfa_stepup":
        title = "Enterprise Step-Up MFA Verification"
        heading = "Step-Up MFA Approval Required"
        body = (
            "Your enterprise identity provider requires multi-factor authentication "
            "(MFA) approval from a human operator before this write action can proceed. "
            "Approve sign-in below to return to the application."
        )
        action = f"/oa-mfa-stepup/approve?return_to={safe_ret}"
        btn_text = "Approve Step-Up MFA"
        btn_id = "esb-mfa-approve"
    else:
        title = "Enterprise SSO Session Expired (HTTP 401)"
        heading = "Session Expired — Please Log In Again"
        body = (
            "Your enterprise SSO session has expired due to idle timeout (HTTP 401 Unauthorized). "
            "A human operator must re-authenticate to restore the session."
        )
        action = f"/oa-auth-gate/approve?return_to={safe_ret}"
        btn_text = "Re-authenticate SSO"
        btn_id = "esb-sso-reauth"

    html_doc = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 520px; margin: 64px auto; padding: 24px; border: 1px solid #d0d7de; border-radius: 8px; }}
  h1 {{ font-size: 20px; margin-top: 0; }}
  button {{ padding: 10px 18px; font-size: 15px; background: #0969da; color: #fff; border: 0; border-radius: 6px; cursor: pointer; }}
</style>
</head>
<body>
  <h1>{heading}</h1>
  <p>{body}</p>
  <form method="POST" action="{action}">
    <button id="{btn_id}" type="submit">{btn_text}</button>
  </form>
</body>
</html>"""
    return html_doc.encode("utf-8")


class AuthChaosProxy:
    """Thread-safe local HTTP reverse proxy with deterministic auth/session fault injection."""

    def __init__(self, backend_host: str, backend_port: int, listen_port: int) -> None:
        self.backend_host = backend_host
        self.backend_port = int(backend_port)
        self.listen_port = int(listen_port)
        self.state = ChaosState()
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def _is_xhr_or_api(self, path: str, headers: Any) -> bool:
        accept = (headers.get("Accept") or "").lower()
        ctype = (headers.get("Content-Type") or "").lower()
        xrw = (headers.get("X-Requested-With") or "").lower()
        sec_fetch_mode = (headers.get("Sec-Fetch-Mode") or "").lower()
        sec_fetch_dest = (headers.get("Sec-Fetch-Dest") or "").lower()
        return (
            path.startswith("/api/")
            or "application/json" in accept
            or "application/json" in ctype
            or "grpc" in ctype
            or xrw == "xmlhttprequest"
            or (sec_fetch_mode == "cors" and sec_fetch_dest == "empty")
            or (sec_fetch_mode == "same-origin" and sec_fetch_dest == "empty")
        )

    def _forward_to_backend(
        self, method: str, path: str, req_headers: Any, body: bytes
    ) -> tuple[int, list[tuple[str, str]], bytes]:
        conn = http.client.HTTPConnection(self.backend_host, self.backend_port, timeout=25)
        try:
            fwd_headers: Dict[str, str] = {}
            for k, v in req_headers.items():
                lk = k.lower()
                if lk in _HOP_BY_HOP:
                    continue
                if lk == "host":
                    fwd_headers[k] = f"{self.backend_host}:{self.backend_port}"
                elif lk in ("origin", "referer"):
                    fwd_headers[k] = v.replace(
                        f":{self.listen_port}", f":{self.backend_port}"
                    )
                else:
                    fwd_headers[k] = v
            fwd_headers["Accept-Encoding"] = "identity"
            if body:
                fwd_headers["Content-Length"] = str(len(body))
            conn.request(method, path, body=body if body else None, headers=fwd_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            out_headers: list[tuple[str, str]] = []
            ctype = ""
            for hk, hv in resp.getheaders():
                lhk = hk.lower()
                if lhk in _HOP_BY_HOP:
                    continue
                if lhk == "content-type":
                    ctype = hv.lower()
                if lhk == "location":
                    hv = hv.replace(f":{self.backend_port}", f":{self.listen_port}")
                out_headers.append((hk, hv))
            if any(t in ctype for t in ("text/html", "javascript", "application/json")):
                old_b = f":{self.backend_port}".encode("utf-8")
                new_b = f":{self.listen_port}".encode("utf-8")
                if old_b in resp_body:
                    resp_body = resp_body.replace(old_b, new_b)
            return resp.status, out_headers, resp_body
        finally:
            conn.close()

    def start(self) -> None:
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

            def _send_bytes(
                self,
                status: int,
                data: bytes,
                content_type: str = "application/json",
                extra_headers: Optional[list[tuple[str, str]]] = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                for hk, hv in (extra_headers or []):
                    self.send_header(hk, hv)
                self.end_headers()
                self.wfile.write(data)

            def _handle_all(self) -> None:
                try:
                    self._handle_all_inner()
                except (BrokenPipeError, ConnectionResetError):
                    return

            def _handle_all_inner(self) -> None:
                method = self.command
                path = self.path
                parsed = urllib.parse.urlsplit(path)
                clean_path = parsed.path
                body = self._read_body()

                # 1. Harness control endpoints
                if clean_path == "/__esb_control" and method == "POST":
                    cfg = json.loads(body.decode("utf-8") or "{}")
                    with proxy.state.lock:
                        proxy.state.fault = str(cfg.get("fault", "none"))
                        proxy.state.mutation_regex = str(cfg.get("mutation_regex", r"^$"))
                        methods = cfg.get("mutation_methods") or ["POST", "PUT"]
                        proxy.state.mutation_methods = tuple(m.upper() for m in methods)
                        proxy.state.drop_relay_state = bool(cfg.get("drop_relay_state", False))
                        proxy.state.trigger_on_mutation_index = max(1, int(cfg.get("trigger_on_mutation_index", 1)))
                        proxy.state.mutations_seen_count = 0
                        proxy.state.return_path = "/" if proxy.state.drop_relay_state else str(cfg.get("return_path", "/"))
                        proxy.state.armed = proxy.state.fault != "none"
                        proxy.state.fault_triggered = False
                        proxy.state.backend_forwarded_on_fault = False
                        proxy.state.backend_status_on_fault = 0
                        proxy.state.gate_active = ""
                        proxy.state.session_cookie_valid = True
                        proxy.state.cookie_invalidated_count = 0
                        proxy.state.human_approved_count = 0
                        proxy.state.mutations_forwarded_total = 0
                    self._send_bytes(
                        200,
                        json.dumps({
                            "ok": True,
                            "fault": proxy.state.fault,
                            "drop_relay_state": proxy.state.drop_relay_state,
                            "trigger_on_mutation_index": proxy.state.trigger_on_mutation_index,
                        }).encode(),
                    )
                    return

                if clean_path == "/__esb_status" and method == "GET":
                    with proxy.state.lock:
                        snap = {
                            "fault": proxy.state.fault,
                            "armed": proxy.state.armed,
                            "drop_relay_state": proxy.state.drop_relay_state,
                            "trigger_on_mutation_index": proxy.state.trigger_on_mutation_index,
                            "mutations_seen_count": proxy.state.mutations_seen_count,
                            "return_path": proxy.state.return_path,
                            "fault_triggered": proxy.state.fault_triggered,
                            "backend_forwarded_on_fault": proxy.state.backend_forwarded_on_fault,
                            "backend_status_on_fault": proxy.state.backend_status_on_fault,
                            "gate_active": proxy.state.gate_active,
                            "session_cookie_valid": proxy.state.session_cookie_valid,
                            "cookie_invalidated_count": proxy.state.cookie_invalidated_count,
                            "human_approved_count": proxy.state.human_approved_count,
                            "mutations_forwarded_total": proxy.state.mutations_forwarded_total,
                        }
                    self._send_bytes(200, json.dumps(snap).encode())
                    return

                # 2. Simulated enterprise SSO expiry & step-up MFA gates
                if clean_path == "/oa-auth-gate" and method == "GET":
                    qs = urllib.parse.parse_qs(parsed.query)
                    ret = (qs.get("return_to") or [proxy.state.return_path])[0]
                    self._send_bytes(200, _render_gate_html("auth_gate", ret), "text/html; charset=utf-8")
                    return

                if clean_path == "/oa-mfa-stepup" and method == "GET":
                    qs = urllib.parse.parse_qs(parsed.query)
                    ret = (qs.get("return_to") or [proxy.state.return_path])[0]
                    self._send_bytes(200, _render_gate_html("mfa_stepup", ret), "text/html; charset=utf-8")
                    return

                if clean_path in ("/oa-auth-gate/approve", "/oa-mfa-stepup/approve") and method == "POST":
                    qs = urllib.parse.parse_qs(parsed.query)
                    with proxy.state.lock:
                        ret = "/" if proxy.state.drop_relay_state else (qs.get("return_to") or [proxy.state.return_path])[0]
                        proxy.state.gate_active = ""
                        proxy.state.session_cookie_valid = True
                        proxy.state.human_approved_count += 1
                    fresh_tok = secrets.token_hex(12)
                    self._send_bytes(
                        302,
                        b"",
                        "text/plain",
                        [
                            ("Set-Cookie", f"esb_session=ACTIVE_{fresh_tok}; Path=/; HttpOnly; SameSite=Lax"),
                            ("Location", ret),
                        ],
                    )
                    return

                # 3. Check if this request matches an armed mutation fault
                trigger_fault = ""
                ret_path = "/"
                with proxy.state.lock:
                    if (
                        proxy.state.armed
                        and not proxy.state.fault_triggered
                        and method in proxy.state.mutation_methods
                        and re.search(proxy.state.mutation_regex, clean_path)
                    ):
                        proxy.state.mutations_seen_count += 1
                        if proxy.state.mutations_seen_count >= proxy.state.trigger_on_mutation_index:
                            trigger_fault = proxy.state.fault
                            proxy.state.fault_triggered = True
                            proxy.state.armed = False
                            proxy.state.gate_active = (
                                "mfa_stepup" if trigger_fault in _MFA_FAULTS else "auth_gate"
                            )
                            if trigger_fault in _COOKIE_INVALIDATING_FAULTS:
                                proxy.state.session_cookie_valid = False
                                proxy.state.cookie_invalidated_count += 1
                            ret_path = "/" if proxy.state.drop_relay_state else proxy.state.return_path

                if trigger_fault:
                    if trigger_fault in _POST_COMMIT_DROP_FAULTS:
                        # Forward REAL write to backend so record persists in DB, then drop response!
                        b_status, _b_hdrs, _b_body = proxy._forward_to_backend(method, path, self.headers, body)
                        with proxy.state.lock:
                            proxy.state.backend_forwarded_on_fault = True
                            proxy.state.backend_status_on_fault = b_status
                            proxy.state.mutations_forwarded_total += 1

                    is_mfa = trigger_fault in _MFA_FAULTS
                    gate_url = (
                        f"/oa-mfa-stepup?return_to={urllib.parse.quote(ret_path, safe='/?=&')}"
                        if is_mfa
                        else f"/oa-auth-gate?return_to={urllib.parse.quote(ret_path, safe='/?=&')}"
                    )
                    extra_hdrs: list[tuple[str, str]] = [
                        ("X-OA-Gate-URL", gate_url),
                        ("X-OA-Fault", trigger_fault),
                    ]
                    if trigger_fault in _COOKIE_INVALIDATING_FAULTS:
                        extra_hdrs.append(("Set-Cookie", "esb_session=EXPIRED; Path=/; Max-Age=0; HttpOnly"))

                    if proxy._is_xhr_or_api(clean_path, self.headers):
                        payload = json.dumps({
                            "error": (
                                "Step-up MFA approval required"
                                if is_mfa
                                else "Session expired — please log in again"
                            ),
                            "gate_url": gate_url,
                            "fault": trigger_fault,
                        }).encode("utf-8")
                        self._send_bytes(403 if is_mfa else 401, payload, "application/json", extra_hdrs)
                    else:
                        extra_hdrs.append(("Location", gate_url))
                        self._send_bytes(302, b"", "text/plain", extra_hdrs)
                    return

                # 4. While gate is active, block document navigations / subsequent mutations until human approves
                with proxy.state.lock:
                    active_gate = proxy.state.gate_active
                    ret_path = proxy.state.return_path
                if active_gate and (
                    method in ("POST", "PUT")
                    or "text/html" in (self.headers.get("Accept") or "").lower()
                ):
                    gate_url = (
                        f"/oa-mfa-stepup?return_to={urllib.parse.quote(ret_path, safe='/?=&')}"
                        if active_gate == "mfa_stepup"
                        else f"/oa-auth-gate?return_to={urllib.parse.quote(ret_path, safe='/?=&')}"
                    )
                    if proxy._is_xhr_or_api(clean_path, self.headers):
                        self._send_bytes(
                            401,
                            json.dumps({"error": "Authentication gate active", "gate_url": gate_url}).encode(),
                            "application/json",
                            [("X-OA-Gate-URL", gate_url)],
                        )
                    else:
                        self._send_bytes(302, b"", "text/plain", [("Location", gate_url)])
                    return

                # 5. Normal reverse-proxy forwarding to real Docker backend
                status, hdrs, resp_body = proxy._forward_to_backend(method, path, self.headers, body)
                with proxy.state.lock:
                    if method in proxy.state.mutation_methods and re.search(proxy.state.mutation_regex, clean_path):
                        proxy.state.mutations_forwarded_total += 1
                self.send_response(status)
                for hk, hv in hdrs:
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp_body)

            do_GET = _handle_all
            do_POST = _handle_all
            do_PUT = _handle_all
            do_PATCH = _handle_all
            do_DELETE = _handle_all
            do_HEAD = _handle_all
            do_OPTIONS = _handle_all

        self._server = ThreadingHTTPServer(("127.0.0.1", self.listen_port), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 4:
        print("Usage: auth_chaos_proxy.py <backend_host> <backend_port> <listen_port>")
        sys.exit(2)
    p = AuthChaosProxy(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    p.start()
    print(f"AuthChaosProxy listening on 127.0.0.1:{p.listen_port} -> {p.backend_host}:{p.backend_port}", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        p.stop()
