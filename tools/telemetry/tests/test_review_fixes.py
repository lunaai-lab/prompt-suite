"""Regression tests for the 2026-12-03 review fixes."""
import contextlib
import io
import json
import unittest
from unittest import mock

import recording_on  # noqa: F401  (recording on for hook tests)
from support import HomeCase

from promptsuite_telemetry import (
    __version__,
    budget,
    claude,
    cli,
    copilot,
    db,
    mcp_server,
    report,
)


class HomeTestCase(HomeCase):
    CONNECT = True


def assistant(mid, ts, tools=(), out=5):
    return json.dumps({
        "type": "assistant", "sessionId": "s1", "timestamp": ts, "requestId": "r",
        "message": {"id": mid, "model": "claude-sonnet-5-5",
                    "content": [{"type": "tool_use", "id": t} for t in tools],
                    "usage": {"input_tokens": 10, "output_tokens": out}}})


class TailTests(HomeTestCase):
    def test_tail_hides_pending_hook_placeholders_but_shows_timed_out_ones(self):
        copilot.handle_hook({"sessionId": "cs", "prompt": "fresh placeholder"})  # still waiting for a trace
        copilot.handle_hook({"sessionId": "cs", "prompt": "old unmatched", "timestamp": 1_700_000_000_000})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            report.tail(self.conn, 5)
        self.assertNotIn("fresh placeholder", buf.getvalue())
        self.assertIn("old unmatched", buf.getvalue())

    def test_tail_rejects_non_positive_n(self):
        for n in ("0", "-1"):
            with self.subTest(n=n), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                cli.main(["tail", "-n", n])


class ClaudeStopRaceTests(HomeTestCase):
    def test_async_stop_after_next_prompt_closes_the_right_prompt(self):
        tp = self.tmp / "t.jsonl"
        tp.write_text("")
        base = {"session_id": "s1", "transcript_path": str(tp), "cwd": str(self.tmp)}
        claude.handle_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "a"})
        (a,) = self.conn.execute("SELECT prompt_id FROM prompts").fetchone()
        a_start = self.conn.execute("SELECT started_at FROM prompts").fetchone()[0]
        reply_ts = db.add_seconds(a_start, 0.001)
        stop_received = db.add_seconds(a_start, 0.002)
        tp.write_text(assistant("m1", reply_ts) + "\n")
        # The next prompt is recorded before the async Stop for prompt A gets to run.
        with mock.patch.object(db, "now_iso", return_value=db.add_seconds(a_start, 1)):
            claude.handle_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "b"})
        self.assertEqual(self.conn.execute("SELECT status FROM prompts WHERE prompt_id=?", (a,)).fetchone()[0],
                         "aborted")
        with mock.patch.object(db, "now_iso", return_value=stop_received):
            claude.handle_hook({**base, "hook_event_name": "Stop"})
        rows = dict(self.conn.execute("SELECT prompt_id, status FROM prompts").fetchall())
        self.assertEqual(rows.pop(a), "done")
        self.assertEqual(list(rows.values()), ["open"])  # prompt B is still running

    def test_tool_uses_counted_across_batches(self):
        tp = self.tmp / "t.jsonl"
        tp.write_text("")
        base = {"session_id": "s1", "transcript_path": str(tp), "cwd": str(self.tmp)}
        claude.handle_hook({**base, "hook_event_name": "UserPromptSubmit", "prompt": "a"})
        ts = db.now_iso()
        with open(tp, "a") as f:
            f.write(assistant("m1", ts, ["t1"]) + "\n")
        claude.ingest_transcript(self.conn, str(tp))
        with open(tp, "a") as f:
            f.write(assistant("m1", ts, ["t2"]) + "\n")
        claude.ingest_transcript(self.conn, str(tp))
        claude.ingest_transcript(self.conn, str(tp))  # no new lines: count must not change
        self.assertEqual(self.conn.execute("SELECT tool_uses FROM llm_calls").fetchone()[0], 2)


class CopilotOpenTraceTests(HomeTestCase):
    def test_root_still_sets_final_status_after_incomplete(self):
        old = 1_000_000_000_000_000_000  # 2001
        with db.tx(self.conn):
            copilot._ensure_trace(self.conn, "t" * 32, copilot.CLI, None, db.ns_to_iso(old))
            copilot.join_pending(self.conn)
        st = lambda: self.conn.execute("SELECT status FROM prompts").fetchone()[0]  # noqa: E731
        self.assertEqual(st(), "incomplete")
        root = {"traceId": "t" * 32, "spanId": "root", "name": "invoke_agent x",
                "startTimeUnixNano": str(old), "endTimeUnixNano": str(old + 10**9), "attributes": []}
        with db.tx(self.conn):
            copilot._handle_batch(self.conn, [json.dumps(root)], copilot.CLI, {"unknown": 0, "bad": 0})
        self.assertEqual(st(), "done")


    def test_join_gives_an_otel_only_session_the_hook_repo(self):
        t = db.now_iso()
        db.upsert_session(self.conn, "hook-s", copilot.CLI, t, "/w/repo-a", "repo-a", "feat/x")
        db.upsert_session(self.conn, "conv-1", copilot.CLI, t)
        for pid, sid in (("cph:1", "hook-s"), ("cp:" + "a" * 32, "conv-1")):
            self.conn.execute("INSERT INTO prompts (prompt_id, session_id, client, started_at, input_tokens) "
                              "VALUES (?, ?, ?, ?, 500)", (pid, sid, copilot.CLI, t))
        with db.tx(self.conn):
            copilot.join_pending(self.conn)
        self.assertEqual(self.conn.execute("SELECT repo, git_branch, cwd FROM sessions WHERE session_id='conv-1'")
                         .fetchone(), ("repo-a", "feat/x", "/w/repo-a"))
        self.assertEqual(budget._used_sqlite(self.conn, "2000-01-01", "repo-a"), 500)


class CopilotHookConfigTests(HomeTestCase):
    def test_each_hook_passes_its_event_name(self):
        for ev, entries in cli.COPILOT_HOOKS["hooks"].items():
            with self.subTest(ev=ev):
                e = entries[0]  # exec/args, or `powershell` on Windows
                self.assertTrue((e.get("powershell") or " ".join(e["args"])).endswith(f" promptsuite_telemetry hook copilot {ev}"))

    def test_explicit_event_beats_payload_inference(self):
        # A sessionEnd-looking payload (has `reason`) sent by the agentStop hook must not end the session.
        hook_run = __import__("promptsuite_telemetry.hook", fromlist=["run"]).run
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"sessionId": "cs", "reason": "x"}))):
            hook_run(["copilot", "agentStop"])
        self.assertIsNone(self.conn.execute("SELECT ended_at FROM sessions WHERE session_id='cs'").fetchone())
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"sessionId": "cs", "prompt": "hi"}))):
            hook_run(["copilot", "userPromptSubmitted"])
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"sessionId": "cs", "reason": "complete"}))):
            hook_run(["copilot", "sessionEnd"])
        self.assertEqual(self.conn.execute("SELECT end_reason FROM sessions WHERE session_id='cs'").fetchone()[0],
                         "complete")


class McpTests(HomeTestCase):
    def test_daily_usage_includes_ai_units(self):
        with mock.patch.object(mcp_server, "_sync"):
            self.conn.execute("INSERT INTO sessions (session_id, client, started_at) VALUES ('s','copilot-cli',?)",
                              (db.now_iso(),))
            self.conn.execute("INSERT INTO prompts (prompt_id, session_id, client, started_at, ai_units) "
                              "VALUES ('cp:x','s','copilot-cli',?,2.5)", (db.now_iso(),))
            rows = mcp_server.call_tool(self.conn, "daily_usage", {"days": 1})
        self.assertEqual(rows[0]["ai_units"], 2.5)

    def test_server_version_matches_package(self):
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, self.conn)
        self.assertEqual(r["result"]["serverInfo"]["version"], __version__)


if __name__ == "__main__":
    unittest.main()
