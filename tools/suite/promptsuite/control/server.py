"""Loopback HTTP server for Mission Control (`127.0.0.1` only).

Read-only by default. Writes need an unlocked session: a single-use terminal code (or
`--writable`) yields an HttpOnly, SameSite=Strict cookie, and every write additionally passes
Host, Origin, Sec-Fetch-Site, Content-Type and `X-CSRF-Token` checks. With `--read-only` the
server answers 405 to every write and never issues a session.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import activity, data, jobs, ui

COOKIE_NAME = "ps_session"
MAX_BODY = 16 * 1024
MAX_UNLOCK_FAILURES = 5
MAX_SESSIONS = 32
MAX_SSE_CLIENTS = 16
REQUEST_TIMEOUT_SECONDS = 15.0
SSE_ACTIVITY_SECONDS = 5.0
_JSON = "application/json; charset=utf-8"


def _valid_origin(origin_header: str | None, server_port: int, *, required: bool = False) -> bool:
    """Accept a missing Origin on reads (same-origin GET) or one of our own loopback origins."""
    if origin_header is None:
        return not required
    return origin_header.strip().lower() in {
        f"http://127.0.0.1:{server_port}",
        f"http://localhost:{server_port}",
    }


def _valid_host(host_header: str | None, server_port: int) -> bool:
    if not host_header:
        return False
    norm = host_header.strip().lower()
    return norm in {f"127.0.0.1:{server_port}", f"localhost:{server_port}"}


def _same_site(sec_fetch_site: str | None) -> bool:
    if not sec_fetch_site:
        return True
    return sec_fetch_site.strip().lower() in {"same-origin", "none"}


class ControlServer(ThreadingHTTPServer):
    """ThreadingHTTPServer bound to 127.0.0.1 holding Mission Control state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        *,
        default_days: int = 7,
        cwd: str | Path | None = None,
        mode: str = "locked",
        runner: jobs.JobRunner | None = None,
    ) -> None:
        if mode not in ("read-only", "locked", "writable"):
            raise ValueError("mode must be read-only, locked or writable")
        if server_address[0] != "127.0.0.1":
            # Defence in depth: Mission Control never listens beyond loopback, whatever the caller passes.
            raise ValueError("Mission Control binds to 127.0.0.1 only")
        self.default_days = default_days
        self.cwd = cwd
        self.mode = mode
        self.runner = runner or jobs.JobRunner()
        self.unlock_code: str | None = None
        if mode in ("locked", "writable"):
            # Both modes need the single-use unlock code before any action can run.
            self.unlock_code = f"{secrets.randbelow(10**8):08d}"
        self.unlock_failures = 0
        self.sessions: dict[str, str] = {}  # session token -> csrf token
        self.active_sse = 0
        self.state_lock = threading.Lock()
        self.stopping = threading.Event()
        super().__init__(server_address, ControlHandler)

    def new_session(self) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.state_lock:
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token] = csrf
        return token, csrf

    def try_unlock(self, code: str) -> bool:
        """Consume the single-use code. Too many failures burn it."""
        with self.state_lock:
            expected = self.unlock_code
            if expected is None:
                return False
            if hmac.compare_digest(code.encode("utf-8"), expected.encode("utf-8")):
                self.unlock_code = None
                return True
            self.unlock_failures += 1
            if self.unlock_failures >= MAX_UNLOCK_FAILURES:
                self.unlock_code = None
            return False

    def shutdown(self) -> None:
        self.stopping.set()
        super().shutdown()


class ControlHandler(BaseHTTPRequestHandler):
    server: ControlServer
    timeout = REQUEST_TIMEOUT_SECONDS
    _body_read = False

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # -- low level ---------------------------------------------------------
    def _send_common_headers(self, *, csp: str | None = None, vary_fetch: bool = False) -> None:
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
        self.send_header("Cache-Control", "no-store")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        if vary_fetch:
            self.send_header("Vary", "Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")

    def _write_response(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        head_only: bool = False,
        csp: str | None = None,
        vary_fetch: bool = False,
        allow: str | None = None,
        cookie: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if allow:
            self.send_header("Allow", allow)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self._send_common_headers(csp=csp, vary_fetch=vary_fetch)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)
        self._discard_body()

    def _discard_body(self) -> None:
        """Read a small unread request body. Closing with unread data can reset the connection and lose the reply."""
        length = self.headers.get("Content-Length") or ""
        if not self._body_read and length.isdecimal() and 0 < int(length) <= MAX_BODY:
            self._body_read = True
            with contextlib.suppress(OSError):
                self.rfile.read(int(length))

    def _json(self, status: int, obj: Any, *, head_only: bool = False, cookie: str | None = None) -> None:
        self._write_response(
            status, _JSON, json.dumps(obj).encode("utf-8"), head_only=head_only, vary_fetch=True, cookie=cookie
        )

    def _session(self) -> tuple[str, str] | None:
        """Return `(session, csrf)` for a valid cookie, else None."""
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME:
                with self.server.state_lock:
                    csrf = self.server.sessions.get(value)
                return (value, csrf) if csrf else None
        return None

    def _cookie_for(self, token: str) -> str:
        return f"{COOKIE_NAME}={token}; HttpOnly; SameSite=Strict; Path=/"

    def _read_guard(self, *, head_only: bool) -> bool:
        """Host + cross-site checks shared by every API read. Returns True when allowed."""
        port = self.server.server_port
        if not _valid_host(self.headers.get("Host"), port):
            self._write_response(403, _JSON, b'{"error":"forbidden host"}', head_only=head_only)
            return False
        return True

    def _api_guard(self, *, head_only: bool = False) -> bool:
        if not self._read_guard(head_only=head_only):
            return False
        port = self.server.server_port
        if not _same_site(self.headers.get("Sec-Fetch-Site")) or not _valid_origin(self.headers.get("Origin"), port):
            self._write_response(
                403, _JSON, b'{"error":"cross-site request blocked"}', head_only=head_only, vary_fetch=True
            )
            return False
        return True

    # -- GET ---------------------------------------------------------------
    def _handle_read(self, *, head_only: bool) -> None:
        if not self._read_guard(head_only=head_only):
            return
        srv = self.server
        parsed = urllib.parse.urlsplit(self.path)

        if parsed.path == "/":
            nonce = secrets.token_urlsafe(16)
            cookie = None
            session = self._session()
            payload = data.collect_dashboard_payload(days=srv.default_days, cwd=srv.cwd)
            body = ui.render_page(
                payload,
                nonce=nonce,
                mode=srv.mode,
                unlocked=session is not None,
                csrf=session[1] if session else None,
            ).encode("utf-8")
            csp = (
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "img-src data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
                "form-action 'none'; frame-ancestors 'none'"
            )
            self._write_response(
                200, "text/html; charset=utf-8", body, head_only=head_only, csp=csp, cookie=cookie
            )
            return

        if not parsed.path.startswith("/api/"):
            self._write_response(404, _JSON, b'{"error":"not found"}', head_only=head_only)
            return
        if not self._api_guard(head_only=head_only):
            return

        if parsed.path == "/api/data":
            days = srv.default_days
            qs = urllib.parse.parse_qs(parsed.query)
            if "days" in qs:
                try:
                    days = int(qs["days"][0])
                except ValueError:
                    days = 0
                if days < 1 or days > 365:
                    self._json(400, {"error": "days must be an integer between 1 and 365"}, head_only=head_only)
                    return
            payload = data.collect_dashboard_payload(days=days, cwd=srv.cwd)
            self._json(200, {**payload, "serve_mode": True}, head_only=head_only)
        elif parsed.path == "/api/activity":
            self._json(200, activity.collect_activity(), head_only=head_only)
        elif parsed.path == "/api/state":
            session = self._session()
            self._json(
                200,
                {
                    "mode": srv.mode,
                    "unlocked": session is not None,
                    "csrf": session[1] if session else None,
                    "job": srv.runner.snapshot(),
                },
                head_only=head_only,
            )
        elif parsed.path == "/api/events":
            self._sse(head_only=head_only)
        else:
            self._write_response(404, _JSON, b'{"error":"not found"}', head_only=head_only)

    def _sse(self, *, head_only: bool) -> None:
        """Server-Sent Events: `job` frames when the runner changes, `activity` frames on a timer."""
        if head_only:
            self._write_response(200, "text/event-stream", b"", head_only=True)
            return
        srv = self.server
        with srv.state_lock:
            if srv.active_sse >= MAX_SSE_CLIENTS:
                self._json(503, {"error": "too many active event streams"})
                return
            srv.active_sse += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self._send_common_headers(vary_fetch=True)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.connection.settimeout(None)

            def emit(event: str, payload: Any) -> None:
                self.wfile.write(f"event: {event}\ndata: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()

            seq = -1
            while not srv.stopping.is_set():
                new_seq = srv.runner.wait_for_change(seq, timeout=SSE_ACTIVITY_SECONDS)
                if new_seq != seq:
                    seq = new_seq
                    emit("job", srv.runner.snapshot())
                else:
                    emit("activity", activity.collect_activity())
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            with srv.state_lock:
                srv.active_sse -= 1

    # -- writes ------------------------------------------------------------
    def _method_not_allowed(self) -> None:
        self._write_response(
            405,
            _JSON,
            b'{"error":"method not allowed (read-only server)"}',
            allow="GET, HEAD",
        )

    def _read_json_body(self) -> dict[str, Any] | None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json(415, {"error": "content-type must be application/json"})
            return None
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._json(413, {"error": "request body too large"})
            return None
        self._body_read = True
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"error": "invalid JSON"})
            return None
        if not isinstance(body, dict):
            self._json(400, {"error": "JSON body must be an object"})
            return None
        return body

    def do_POST(self) -> None:
        srv = self.server
        if srv.mode == "read-only":
            self._method_not_allowed()
            return
        if not _valid_host(self.headers.get("Host"), srv.server_port):
            self._write_response(403, _JSON, b'{"error":"forbidden host"}')
            return
        if not _same_site(self.headers.get("Sec-Fetch-Site")) or not _valid_origin(
            self.headers.get("Origin"), srv.server_port, required=True
        ):
            self._json(403, {"error": "cross-site request blocked"})
            return
        path = urllib.parse.urlsplit(self.path).path

        if path == "/api/unlock":
            body = self._read_json_body()
            if body is None:
                return
            code = body.get("code")
            if not isinstance(code, str) or not srv.try_unlock(code.strip()):
                self._json(403, {"error": "invalid or expired unlock code"})
                return
            token, csrf = srv.new_session()
            self._json(200, {"unlocked": True, "csrf": csrf}, cookie=self._cookie_for(token))
            return

        session = self._session()
        if session is None:
            self._json(403, {"error": "locked: unlock with the code printed in the terminal"})
            return
        supplied = self.headers.get("X-CSRF-Token") or ""
        if not hmac.compare_digest(supplied.encode("utf-8"), session[1].encode("utf-8")):
            self._json(403, {"error": "bad CSRF token"})
            return

        if path == "/api/jobs":
            body = self._read_json_body()
            if body is None:
                return
            action = body.get("action")
            params = body.get("params")
            try:
                job = srv.runner.start(str(action), params if isinstance(params, dict) else {})
            except jobs.ActionError as exc:
                self._json(400, {"error": str(exc)})
            except jobs.JobBusyError as exc:
                self._json(409, {"error": str(exc)})
            else:
                self._json(202, {"job": job})
        elif path == "/api/jobs/cancel":
            self._json(200, {"cancelled": srv.runner.cancel()})
        else:
            self._json(404, {"error": "not found"})

    def do_GET(self) -> None:
        self._handle_read(head_only=False)

    def do_HEAD(self) -> None:
        self._handle_read(head_only=True)

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()


def create_server(
    port: int = 0,
    *,
    default_days: int = 7,
    cwd: str | Path | None = None,
    mode: str = "locked",
    runner: jobs.JobRunner | None = None,
) -> ControlServer:
    """Create a ControlServer bound strictly to 127.0.0.1."""
    if default_days < 1 or default_days > 365:
        raise ValueError("days must be between 1 and 365")
    if port < 0 or port > 65535:
        raise ValueError("port must be between 0 and 65535")
    return ControlServer(("127.0.0.1", port), default_days=default_days, cwd=cwd, mode=mode, runner=runner)


def serve_control(
    *,
    port: int = 0,
    days: int = 7,
    open_browser: bool = False,
    mode: str = "locked",
    cwd: str | Path | None = None,
) -> int:
    """Start Mission Control on 127.0.0.1 until Ctrl+C."""
    server = create_server(port=port, default_days=days, cwd=cwd, mode=mode)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"PromptSuite Mission Control listening on {url} (Ctrl+C to stop)", flush=True)
    if mode == "read-only":
        print("Mode: read-only (no actions can be run).", flush=True)
    elif mode == "writable":
        print("Mode: writable (--writable, this run only). Actions still need the unlock code "
              f"(single use): {server.unlock_code}. Run this only on your own machine.", flush=True)
    else:
        print(f"Mode: read-only until unlocked. Unlock code: {server.unlock_code} (single use)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping.set()
        server.server_close()
    return 0
