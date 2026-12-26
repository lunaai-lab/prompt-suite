"""Tests for the Mission Control HTTP server (read-only, unlock, CSRF, SSE)."""

from __future__ import annotations

import http.client
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import FakeProc, cookie_of, request, running_server

from promptsuite.control import jobs, server


class TestReadPaths(unittest.TestCase):
    def test_page_headers_nonce_and_api(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked") as srv:
            status, hdrs, body = request(srv, "GET", "/")
            self.assertEqual(status, 200)
            self.assertEqual(hdrs["x-frame-options"], "DENY")
            csp = hdrs["content-security-policy"]
            nonce = re.search(r"'nonce-([^']+)'", csp)
            assert nonce is not None
            self.assertNotIn("unsafe-inline", csp)
            self.assertIn("form-action 'none'", csp)
            html = body.decode()
            self.assertIn(f'<script nonce="{nonce.group(1)}">', html)
            self.assertIn("Mission Control", html)
            self.assertNotIn("set-cookie", hdrs)
            _, h2, _ = request(srv, "GET", "/")
            self.assertNotEqual(re.search(r"'nonce-([^']+)'", h2["content-security-policy"]), nonce)

            self.assertEqual(request(srv, "HEAD", "/")[0], 200)
            s, _, b = request(srv, "GET", "/api/data?days=14")
            self.assertEqual(s, 200)
            self.assertIn("windows", json.loads(b))
            self.assertEqual(request(srv, "GET", "/api/data?days=0")[0], 400)
            self.assertEqual(request(srv, "GET", "/api/data?days=x")[0], 400)
            s, _, b = request(srv, "GET", "/api/activity")
            self.assertEqual(s, 200)
            self.assertEqual(json.loads(b)["in_flight"], [])
            s, _, b = request(srv, "GET", "/api/state")
            self.assertEqual(json.loads(b)["unlocked"], False)
            self.assertEqual(request(srv, "GET", "/nope")[0], 404)
            self.assertEqual(request(srv, "GET", "/api/nope")[0], 404)

    def test_host_origin_and_fetch_site_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked") as srv:
            self.assertEqual(request(srv, "GET", "/", host="evil.example:80")[0], 403)
            self.assertEqual(request(srv, "GET", "/api/data", host="evil.example")[0], 403)
            self.assertEqual(request(srv, "GET", "/api/data", origin="http://evil.example")[0], 403)
            self.assertEqual(request(srv, "GET", "/api/data", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(request(srv, "GET", "/api/data", headers={"Sec-Fetch-Site": "same-origin"})[0], 200)
            self.assertFalse(server._valid_host(None, 1))
            self.assertTrue(server._valid_origin(None, 1))
            self.assertFalse(server._valid_origin(None, 1, required=True))

    def test_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            server.create_server(default_days=0)
        with self.assertRaises(ValueError):
            server.create_server(port=70000)
        with self.assertRaises(ValueError):
            server.create_server(mode="bogus")

    def test_read_only_mode_rejects_every_write(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "read-only") as srv:
            for method in ("POST", "PUT", "DELETE", "PATCH"):
                status, hdrs, _ = request(srv, method, "/api/jobs", body={"action": "on"}, origin=True)
                self.assertEqual(status, 405, method)
                self.assertEqual(hdrs["allow"], "GET, HEAD")
            self.assertIsNone(srv.unlock_code)


class TestUnlockAndWrites(unittest.TestCase):
    def _unlock(self, srv: server.ControlServer) -> tuple[str, str]:
        code = srv.unlock_code
        assert code is not None
        status, hdrs, body = request(srv, "POST", "/api/unlock", body={"code": code}, origin=True)
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", hdrs["set-cookie"])
        self.assertIn("SameSite=Strict", hdrs["set-cookie"])
        return cookie_of(hdrs), json.loads(body)["csrf"]

    def test_locked_until_single_use_code(self) -> None:
        fake = FakeProc(["hello"])
        runner = jobs.JobRunner(popen=lambda *a, **k: fake)
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked", runner) as srv:
            body = {"action": "on", "params": {}}
            s, _, b = request(srv, "POST", "/api/jobs", body=body, origin=True)
            self.assertEqual(s, 403)
            self.assertIn("locked", json.loads(b)["error"])

            self.assertEqual(request(srv, "POST", "/api/unlock", body={"code": "nope"}, origin=True)[0], 403)
            self.assertEqual(request(srv, "POST", "/api/unlock", body={"code": 5}, origin=True)[0], 403)
            cookie, csrf = self._unlock(srv)
            # code is single-use
            self.assertEqual(request(srv, "POST", "/api/unlock", body={"code": "00000000"}, origin=True)[0], 403)
            self.assertIsNone(srv.unlock_code)

            hdr = {"Cookie": cookie, "X-CSRF-Token": csrf}
            s, _, b = request(srv, "GET", "/api/state", headers={"Cookie": cookie})
            self.assertTrue(json.loads(b)["unlocked"])
            self.assertEqual(request(srv, "POST", "/api/jobs", body=body, origin=True, headers={"Cookie": cookie})[0], 403)
            self.assertEqual(
                request(srv, "POST", "/api/jobs", body=body, origin=True, headers={**hdr, "X-CSRF-Token": "bad"})[0], 403
            )
            self.assertEqual(request(srv, "POST", "/api/jobs", body=body, headers=hdr)[0], 403)  # no Origin
            self.assertEqual(request(srv, "POST", "/api/jobs", body=body, origin="http://evil.example", headers=hdr)[0], 403)
            self.assertEqual(
                request(srv, "POST", "/api/jobs", body=body, origin=True, headers={**hdr, "Sec-Fetch-Site": "cross-site"})[0], 403
            )
            self.assertEqual(request(srv, "POST", "/api/jobs", body=body, origin=True, headers=hdr, host="evil:1")[0], 403)
            s, _, b = request(srv, "POST", "/api/jobs", body=body, origin=True, headers=hdr)
            self.assertEqual(s, 202)
            self.assertEqual(json.loads(b)["job"]["action"], "on")

    def test_refused_request_body_is_read_before_closing(self) -> None:
        handler = object.__new__(server.ControlHandler)
        for length, left in (("4", b"rest"), ("0", b"bodyrest"), ("x", b"bodyrest"), (str(server.MAX_BODY + 1), b"bodyrest")):
            with self.subTest(length=length):
                handler._body_read = False
                handler.headers = {"Content-Length": length}  # type: ignore[assignment]
                handler.rfile = io.BytesIO(b"bodyrest")
                handler._discard_body()
                handler._discard_body()  # a second call reads nothing more
                self.assertEqual(handler.rfile.read(), left)

    def test_unlock_failures_burn_the_code(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked") as srv:
            real = srv.unlock_code
            for _ in range(server.MAX_UNLOCK_FAILURES):
                request(srv, "POST", "/api/unlock", body={"code": "x"}, origin=True)
            s, _, _ = request(srv, "POST", "/api/unlock", body={"code": real}, origin=True)
            self.assertEqual(s, 403)

    def test_body_validation_and_job_errors(self) -> None:
        runner = jobs.JobRunner(popen=lambda *a, **k: FakeProc(["x"], block=True))
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "writable", runner) as srv:
            status, hdrs, _ = request(srv, "POST", "/api/unlock", body={"code": srv.unlock_code}, origin=True)
            self.assertEqual(status, 200)
            cookie = cookie_of(hdrs)
            _, _, b = request(srv, "GET", "/api/state", headers={"Cookie": cookie})
            csrf = json.loads(b)["csrf"]
            hdr = {"Cookie": cookie, "X-CSRF-Token": csrf}

            def post(path: str, body: object, extra: dict[str, str] | None = None) -> tuple[int, dict]:
                s, _, raw = request(srv, "POST", path, body=body, origin=True, headers={**hdr, **(extra or {})})
                return s, json.loads(raw)

            self.assertEqual(post("/api/jobs", b"{not json")[0], 400)
            self.assertEqual(post("/api/jobs", [1])[0], 400)
            self.assertEqual(post("/api/jobs", {"action": "rm -rf"})[0], 400)
            self.assertEqual(post("/api/jobs", {"action": "uninstall", "params": {}})[0], 400)
            self.assertEqual(post("/api/nope", {})[0], 404)
            s, _, _ = request(srv, "POST", "/api/jobs", body=b"{}", origin=True,
                              headers={**hdr, "Content-Type": "text/plain"})
            self.assertEqual(s, 415)
            s, _, _ = request(srv, "POST", "/api/jobs", body=b"x" * (server.MAX_BODY + 1), origin=True, headers=hdr)
            self.assertEqual(s, 413)
            s, _, _ = request(srv, "POST", "/api/jobs", body=b"{}", origin=True,
                              headers={**hdr, "Content-Length": "abc"})
            self.assertIn(s, (400, 413))

            self.assertEqual(post("/api/jobs", {"action": "on"})[0], 202)
            self.assertEqual(post("/api/jobs", {"action": "off"})[0], 409)
            self.assertTrue(post("/api/jobs/cancel", {})[1]["cancelled"])
            runner.wait_for_change(-1, 0.1)

    def test_sse_streams_job_and_activity(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked") as srv:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            conn.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{srv.server_port}"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type") or "")
            first = resp.fp.readline().decode()  # type: ignore[union-attr]
            self.assertEqual(first.strip(), "event: job")
            data_line = resp.fp.readline().decode()  # type: ignore[union-attr]
            self.assertIn('"seq"', data_line)
            conn.close()
            self.assertEqual(request(srv, "HEAD", "/api/events")[0], 200)

    def test_sse_emits_activity_frame_when_idle(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "locked") as srv:
            old = server.SSE_ACTIVITY_SECONDS
            server.SSE_ACTIVITY_SECONDS = 0.05
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                conn.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{srv.server_port}"})
                resp = conn.getresponse()
                events = []
                for _ in range(8):
                    line = resp.fp.readline().decode().strip()  # type: ignore[union-attr]
                    if line.startswith("event:"):
                        events.append(line)
                    if "event: activity" in events:
                        break
                self.assertIn("event: activity", events)
                conn.close()
            finally:
                server.SSE_ACTIVITY_SECONDS = old

    def test_session_eviction_and_sse_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td, running_server(Path(td), "writable") as srv:
            tokens = [srv.new_session()[0] for _ in range(server.MAX_SESSIONS + 5)]
            self.assertEqual(len(srv.sessions), server.MAX_SESSIONS)
            self.assertNotIn(tokens[0], srv.sessions)
            self.assertIn(tokens[-1], srv.sessions)

            with mock.patch.object(server, "MAX_SSE_CLIENTS", 1):
                c1 = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                c1.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{srv.server_port}"})
                r1 = c1.getresponse()
                self.assertEqual(r1.status, 200)
                try:
                    self.assertEqual(request(srv, "GET", "/api/events")[0], 503)
                finally:
                    c1.close()


if __name__ == "__main__":
    unittest.main()


class WritableHardening(unittest.TestCase):
    """--writable no longer skips the unlock code, and Mission Control never binds beyond loopback."""

    def test_writable_mode_still_issues_a_single_use_unlock_code(self) -> None:
        srv = server.ControlServer(("127.0.0.1", 0), mode="writable")
        try:
            self.assertIsNotNone(srv.unlock_code)
            self.assertEqual(len(srv.unlock_code or ""), 8)
        finally:
            srv.server_close()

    def test_non_loopback_address_is_refused(self) -> None:
        for host in ("0.0.0.0", "192.168.1.10", "::"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                server.ControlServer((host, 0), mode="writable")
