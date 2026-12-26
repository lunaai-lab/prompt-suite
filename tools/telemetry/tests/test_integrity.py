"""Prompt hash chain, verify, and external anchors."""
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import recording_on  # noqa: F401
from test_manage import DataCase

from promptsuite_telemetry import cli, db, integrity, manage


class IntegrityTests(DataCase):
    def seed(self, n=3):
        for i in range(n):
            self.prompt(f"p{i}", f"2026-01-0{i + 1}T00:00:00.000Z", preview=f"text {i}")
        self.conn.commit()

    def cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_canonical_form_is_unambiguous(self):
        self.assertNotEqual(integrity.record_hash(("ab", "c")), integrity.record_hash(("a", "bc")))
        self.assertNotEqual(integrity.record_hash(("a", None)), integrity.record_hash(("a", "")))

    def test_seal_is_incremental_and_idempotent(self):
        self.seed()
        self.assertEqual(integrity.seal(self.conn), 3)
        self.assertEqual(integrity.seal(self.conn), 0)
        h1 = integrity.head(self.conn)
        self.prompt("p9", "2026-02-01T00:00:00.000Z")
        self.assertEqual(integrity.seal(self.conn), 1)
        self.assertEqual(integrity.head(self.conn)[0], 4)
        self.assertNotEqual(integrity.head(self.conn)[1], h1[1])

    def test_untouched_chain_verifies(self):
        self.seed()
        integrity.seal(self.conn)
        r = integrity.verify(self.conn)
        self.assertTrue(r["ok"])
        self.assertEqual((r["sealed"], r["unsealed"], r["missing"]), (3, 0, 0))

    def test_later_status_and_token_updates_do_not_break_the_chain(self):
        self.seed()
        integrity.seal(self.conn)
        self.conn.execute("UPDATE prompts SET status='aborted', input_tokens=99, model='m', ended_at='x'")
        self.assertTrue(integrity.verify(self.conn)["ok"])

    def test_edited_prompt_or_user_is_detected(self):
        for sql in ("UPDATE prompts SET prompt_preview='forged' WHERE prompt_id='p1'",
                    "UPDATE prompts SET prompt_sha256='00' WHERE prompt_id='p1'",
                    "UPDATE prompts SET started_at='2020-01-01T00:00:00.000Z' WHERE prompt_id='p1'",
                    "UPDATE sessions SET username='mallory'"):
            with self.subTest(sql=sql):
                self.seed()
                integrity.seal(self.conn)
                self.conn.execute(sql)
                r = integrity.verify(self.conn)
                self.assertFalse(r["ok"])
                self.assertIn("changed", r["problems"][0])
                self.conn.execute("DELETE FROM integrity_log")
                self.conn.execute("DELETE FROM prompts")
                self.conn.execute("DELETE FROM sessions")

    def test_edited_or_removed_log_rows_break_the_chain(self):
        self.seed()
        integrity.seal(self.conn)
        self.conn.execute("DELETE FROM integrity_log WHERE seq=2")
        self.assertIn("chain broken", integrity.verify(self.conn)["problems"][0])

    def test_deleted_prompt_is_counted_as_missing(self):
        self.seed()
        integrity.seal(self.conn)
        self.conn.execute("DELETE FROM prompts WHERE prompt_id='p1'")
        r = integrity.verify(self.conn)
        self.assertTrue(r["ok"])
        self.assertEqual(r["missing"], 1)

    def test_rows_recorded_before_sealing_are_reported_not_certified(self):
        self.seed()
        r = integrity.verify(self.conn)
        self.assertEqual((r["sealed"], r["unsealed"]), (0, 3))

    def test_copilot_hook_rows_seal_at_once_and_open_traces_wait(self):
        self.prompt("cph:s:1", "2026-01-01T00:00:00.000Z", client="copilot-cli")
        self.prompt("t1", "2026-01-01T00:00:00.000Z", client="copilot-cli")
        self.conn.execute("UPDATE prompts SET status='open' WHERE prompt_id='t1'")
        self.assertEqual(integrity.seal(self.conn), 1)
        self.conn.execute("UPDATE prompts SET status='done' WHERE prompt_id='t1'")
        self.assertEqual(integrity.seal(self.conn), 1)
        self.conn.execute("DELETE FROM prompts WHERE prompt_id='cph:s:1'")  # merged into the trace row
        r = integrity.verify(self.conn)
        self.assertEqual((r["ok"], r["missing"]), (True, 1))

    def test_anchor_detects_rewritten_history_and_truncation(self):
        self.seed()
        anchor = str(self.tmp / "ext" / "anchors.jsonl")
        integrity.set_anchor(file=anchor)
        entry, written = integrity.write_anchor(self.conn)
        self.assertEqual((entry["seq"], written), (3, [anchor]))
        self.assertEqual(integrity.write_anchor(self.conn)[1], [])  # unchanged head: no duplicate line
        anchors = integrity.read_anchors(anchor)
        self.assertTrue(integrity.verify(self.conn, anchors)["ok"])
        # An attacker edits a prompt and recomputes the whole chain: only the anchor still disagrees.
        self.conn.execute("UPDATE prompts SET prompt_preview='forged' WHERE prompt_id='p0'")
        self.conn.execute("DELETE FROM integrity_log")
        self.conn.execute("DELETE FROM sqlite_sequence WHERE name='integrity_log'")
        integrity.seal(self.conn)
        self.assertTrue(integrity.verify(self.conn)["ok"])
        self.assertIn("rewritten", integrity.verify(self.conn, anchors)["problems"][0])
        self.conn.execute("DELETE FROM integrity_log WHERE seq > 1")
        self.assertIn("truncated", integrity.verify(self.conn, anchors)["problems"][0])

    def test_cli_verify_anchor_and_export(self):
        self.seed()
        self.conn.commit()
        rc, _, err = self.cli(["anchor"])
        self.assertEqual(rc, 2)
        self.assertIn("anchor set", err)
        self.assertEqual(self.cli(["anchor", "set", "--file", str(self.tmp / "a.jsonl")])[0], 0)
        rc, out, _ = self.cli(["anchor"])
        self.assertEqual(rc, 0)
        self.assertIn("anchored #3", out)
        rc, out, _ = self.cli(["verify"])
        self.assertEqual(rc, 0)
        self.assertIn("OK: chain intact", out)
        rc, out, _ = self.cli(["export", "--format", "json"])
        self.assertIn("chain_hash", json.loads(out)[0])
        self.conn.execute("UPDATE prompts SET prompt_preview='x' WHERE prompt_id='p0'")
        self.conn.commit()
        rc, out, _ = self.cli(["verify"])
        self.assertEqual(rc, 1)
        self.assertIn("MISMATCH", out)
        self.assertEqual(self.cli(["anchor", "clear"])[0], 0)

    def test_hook_seals_and_anchors_at_session_end(self):
        from promptsuite_telemetry import hook
        anchor = str(self.tmp / "a.jsonl")
        integrity.set_anchor(file=anchor)
        base = {"session_id": "s9", "transcript_path": str(self.tmp / "t.jsonl"), "cwd": str(self.tmp)}
        for ev in ({"hook_event_name": "UserPromptSubmit", "prompt_id": "h1", "prompt": "hi"},
                   {"hook_event_name": "SessionEnd", "reason": "exit"}):
            with mock.patch("sys.stdin", io.StringIO(json.dumps({**base, **ev}))):
                hook.run(["claude"])
        conn = db.connect()
        try:
            self.assertEqual(integrity.head(conn)[0], 1)
        finally:
            conn.close()
        self.assertEqual(len(integrity.read_anchors(anchor)), 1)

    def test_git_destination_commits_in_background(self):
        self.seed()
        repo = self.tmp / "repo"
        repo.mkdir()
        integrity.set_anchor(git=str(repo))
        with mock.patch("subprocess.Popen") as popen:
            entry, written = integrity.write_anchor(self.conn)
        self.assertEqual(written, [os.path.join(str(repo), integrity.ANCHOR_NAME)])
        cmd = popen.call_args[0][0]
        self.assertIsInstance(cmd, list)
        self.assertFalse(popen.call_args[1].get("shell", False))
        self.assertIn("promptsuite_telemetry.anchor_push", cmd[2:5])
        self.assertTrue(manage and entry)

    def test_git_publish_handles_shell_metachar_repo_and_logs_error(self):
        import subprocess as sp
        import tempfile
        import time
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            pwn = Path(td) / "pwned"
            repo = Path(td) / "repo$(touch $TEST_PWN)"
            repo.mkdir()
            sp.run(["git", "init", "-q", str(repo)], check=True)
            sp.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            sp.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            (repo / integrity.ANCHOR_NAME).write_text('{"seq":1,"head":"abc"}\n', encoding="utf-8")
            # The tests run from a source tree, which the real command refuses to import from.
            source_argv = mock.patch.object(integrity, "module_argv", lambda *args: [sys.executable, "-m", *args])
            env = {"PROMPTSUITE_TELEMETRY_HOME": str(home), "TEST_PWN": str(pwn)}
            with mock.patch.dict(os.environ, env), source_argv:
                integrity._git_publish(str(repo), {"seq": 1, "head": "abc"})
                deadline = time.monotonic() + 5.0
                log = Path(db.error_log_path())
                while time.monotonic() < deadline and not log.exists():
                    time.sleep(0.05)
            self.assertFalse(pwn.exists())
            log_text = sp.run(["git", "-C", str(repo), "log", "--oneline", "-n", "1"], capture_output=True, text=True, check=True).stdout
            self.assertIn("anchor #1", log_text)
            self.assertTrue(log.exists())
            self.assertIn("anchor git push:", log.read_text(encoding="utf-8"))

    def test_concurrent_seal_serializes_cleanly(self):
        import concurrent.futures
        import sqlite3
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            with mock.patch.dict(os.environ, {"PROMPTSUITE_TELEMETRY_HOME": str(home)}):
                db.ensure_dirs()
                conn = db.connect()
                conn.execute(
                    "INSERT INTO sessions(session_id,client,username,started_at) VALUES (?,?,?,?)",
                    ("s1", "claude", "u", db.now_iso()),
                )
                for idx in range(5):
                    conn.execute(
                        "INSERT INTO prompts(prompt_id,session_id,client,kind,started_at,prompt_sha256,prompt_preview) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (f"p{idx}", "s1", "claude", "user", db.now_iso(), f"h{idx}", f"hi {idx}"),
                    )
                conn.commit()
                conn.close()

                def worker():
                    c = sqlite3.connect(db.db_path(), timeout=5.0, isolation_level=None)
                    c.execute("PRAGMA busy_timeout=5000")
                    try:
                        return integrity.seal(c)
                    finally:
                        c.close()

                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    counts = list(pool.map(lambda _: worker(), range(4)))
                self.assertEqual(sum(counts), 5)
                check = db.connect()
                try:
                    self.assertTrue(integrity.verify(check, [])["ok"])
                finally:
                    check.close()

    def test_verify_fails_on_deleted_empty_and_corrupt_anchors(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path

        from promptsuite_telemetry import cli, settings

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            home.mkdir()
            anchor = Path(td) / "anchors.jsonl"
            with mock.patch.dict(os.environ, {"PROMPTSUITE_TELEMETRY_HOME": str(home)}):
                conn = db.connect()
                cfg = settings.load()
                cfg["anchor"] = {"file": str(anchor)}
                settings.save(cfg)
                # Empty DB with uncreated anchor still verifies cleanly
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = cli.main(["verify"])
                self.assertEqual(rc, 0)
                # Corrupted line fails even with 0 sealed prompts
                anchor.write_text("\n{broken\n", encoding="utf-8")
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli.main(["verify"]), 1)
                self.assertIn("MISMATCH", buf.getvalue())
                # Seed a sealed prompt
                conn.execute(
                    "INSERT INTO sessions(session_id,client,username,started_at) VALUES (?,?,?,?)",
                    ("s1", "claude", "u", db.now_iso()),
                )
                conn.execute(
                    "INSERT INTO prompts(prompt_id,session_id,client,kind,started_at,prompt_sha256,prompt_preview) "
                    "VALUES (?,?,?,?,?,?,?)",
                    ("p1", "s1", "claude", "user", db.now_iso(), "h1", "hello"),
                )
                conn.commit()
                integrity.seal(conn)
                conn.close()
                # Empty anchor with sealed prompts fails
                anchor.write_text("\n", encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli.main(["verify"]), 1)
                self.assertIn("is empty", buf.getvalue())
                # Deleted/unreadable anchor fails
                anchor.unlink()
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli.main(["verify"]), 1)
                self.assertIn("unreadable", buf.getvalue())
                # Line missing seq/head fails
                anchor.write_text('{"foo": 1}\n', encoding="utf-8")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    self.assertEqual(cli.main(["verify"]), 1)
                self.assertIn("missing seq or head", buf.getvalue())
                self.assertEqual(integrity.read_anchors(str(anchor)), [])


class IntegrityEdgeTests(IntegrityTests):
    def test_cli_edges(self):
        self.assertEqual(self.cli(["anchor", "set"])[0], 2)
        rc, out, _ = self.cli(["anchor", "set", "--git", str(self.tmp / "g")])
        self.assertIn("anchor git:", out)
        self.assertEqual(self.cli(["anchor", "show"])[0], 0)
        self.cli(["anchor", "clear"])
        self.cli(["anchor", "set", "--file", str(self.tmp / "a.jsonl")])
        rc, out, _ = self.cli(["anchor"])  # nothing sealed yet
        self.assertIn("nothing to anchor", out)
        self.seed()
        self.conn.commit()
        self.cli(["anchor"])
        rc, out, _ = self.cli(["anchor"])
        self.assertIn("unchanged since the last anchor", out)
        rc, out, _ = self.cli(["verify", "--strict"])
        self.assertEqual(rc, 0)

    def test_verify_without_database_and_strict_missing(self):
        self.conn.close()
        os.remove(db.db_path())
        for ext in ("-wal", "-shm"):
            if os.path.exists(db.db_path() + ext):
                os.remove(db.db_path() + ext)
        self.assertEqual(self.cli(["verify"])[0], 2)
        self.conn = db.connect()
        self.addCleanup(self.conn.close)
        self.seed()
        integrity.seal(self.conn)
        self.conn.execute("DELETE FROM prompts WHERE prompt_id='p1'")
        self.conn.commit()
        rc, out, _ = self.cli(["verify", "--strict"])
        self.assertEqual(rc, 1)
        self.assertIn("not anchored", self.cli(["verify"])[1])

    def test_read_anchors_skips_junk_and_missing_files(self):
        p = self.tmp / "j.jsonl"
        p.write_text('not json\n[1]\n{"seq": 1, "head": "h"}\n', encoding="utf-8")
        self.assertEqual(len(integrity.read_anchors(str(p))), 1)
        self.assertEqual(integrity.read_anchors(str(self.tmp / "none")), [])

    def test_git_launch_failure_is_logged_not_raised(self):
        self.seed()
        integrity.set_anchor(git=str(self.tmp))
        with mock.patch("subprocess.Popen", side_effect=OSError("no git")), \
                mock.patch.object(db, "log_error") as logged:
            integrity.write_anchor(self.conn)
        logged.assert_called_once()
        self.assertIsNone(integrity.write_anchor(self.conn, {})[0])

    def test_anchor_permissions_git_delimiter_and_prefix_match(self):
        import stat

        from promptsuite_telemetry import anchor_push

        self.seed()
        integrity.seal(self.conn)
        _, h = integrity.head(self.conn)

        repo = os.path.join(self.tmp, "repo")
        os.makedirs(repo, exist_ok=True)
        git_anchor = os.path.join(repo, integrity.ANCHOR_NAME)
        with open(git_anchor, "w", encoding="utf-8") as gf:
            gf.write(json.dumps({"seq": 1, "head": h}) + "\n")

        prefixed = os.path.join(self.tmp, "repo-extra", "anchors.jsonl")
        a = {"file": prefixed, "git": repo}
        with mock.patch("subprocess.Popen") as m_popen:
            entry, written = integrity.write_anchor(self.conn, a, push=True)
        self.assertIsNotNone(entry)
        self.assertEqual(written, [prefixed])
        m_popen.assert_not_called()
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(prefixed).st_mode), 0o600)

        log_path = db.error_log_path()
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")) as m_run:
            rc = anchor_push.run(repo, "-weird-name.jsonl", "msg", log_path)
            self.assertEqual(anchor_push.main([repo, "a.jsonl", "msg", log_path]), 0)
        self.assertEqual(rc, 0)
        self.assertEqual(m_run.call_args_list[0].args[0], ["git", "-C", repo, "add", "--", "-weird-name.jsonl"])
        self.assertEqual(anchor_push.main([]), 2)

        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1, stdout="", stderr="rejected\n")):
            self.assertEqual(anchor_push.run(repo, "a.jsonl", "msg", log_path), 1)
        with mock.patch("subprocess.run", side_effect=OSError("no git")):
            self.assertEqual(anchor_push.run(repo, "a.jsonl", "msg", log_path), 1)
        with open(log_path, encoding="utf-8") as lf:
            err_txt = lf.read()
        self.assertIn("rejected", err_txt)
        self.assertIn("no git", err_txt)

        sub_log = os.path.join(self.tmp, "pushlogs", "push.log")
        with mock.patch.object(db, "_append_bounded_log", side_effect=OSError("ro")):
            anchor_push._log(sub_log, "boom")
        self.assertTrue(os.path.isdir(os.path.dirname(sub_log)))
