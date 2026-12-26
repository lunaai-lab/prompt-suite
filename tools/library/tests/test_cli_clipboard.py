"""Tests for CLI commands and clipboard helper."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from promptsuite_library import cli, clipboard, config, store


class TestClipboard(unittest.TestCase):
    def test_platform_commands_and_errors(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("shutil.which", return_value="/usr/bin/pbcopy"):
            self.assertEqual(clipboard._write_cmd(), ["pbcopy"])
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict("os.environ", {"SystemRoot": "C:\\Win"}):
            self.assertEqual(clipboard._write_cmd(), [os.path.join("C:\\Win", "System32", "clip.exe")])
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict("os.environ", {"SystemRoot": "", "WINDIR": ""}):
            self.assertTrue(clipboard._clip_exe().endswith("clip.exe"))
        with mock.patch.object(sys, "platform", "linux"), mock.patch(
            "shutil.which", side_effect=lambda name: "/usr/bin/xclip" if name == "xclip" else None
        ):
            self.assertEqual(clipboard._write_cmd(), ["xclip", "-selection", "clipboard", "-i"])
        with mock.patch.object(sys, "platform", "linux"), mock.patch("shutil.which", return_value=None):
            with self.assertRaises(clipboard.ClipboardError):
                clipboard.write_clipboard("hi")

        ok_proc = subprocess.CompletedProcess(args=["pbcopy"], returncode=0, stdout="", stderr="")
        fail_proc = subprocess.CompletedProcess(args=["pbcopy"], returncode=1, stdout="", stderr="err")
        with mock.patch.object(clipboard, "_write_cmd", return_value=["pbcopy"]), mock.patch(
            "subprocess.run", return_value=ok_proc
        ):
            clipboard.write_clipboard("hi")
        with mock.patch.object(clipboard, "_write_cmd", return_value=["pbcopy"]), mock.patch(
            "subprocess.run", return_value=fail_proc
        ):
            with self.assertRaises(clipboard.ClipboardError):
                clipboard.write_clipboard("hi")
        with mock.patch.object(clipboard, "_write_cmd", return_value=["xclip"]), mock.patch(
            "subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["xclip"], timeout=3)
        ):
            with self.assertRaises(clipboard.ClipboardError):
                clipboard.write_clipboard("hi")


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(
            os.environ,
            {
                "PROMPTSUITE_LIBRARY_HOME": os.path.join(self.tmp.name, "data"),
                "CLAUDE_CONFIG_DIR": os.path.join(self.tmp.name, "claude"),
                "COPILOT_HOME": os.path.join(self.tmp.name, "copilot"),
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _run(self, argv: list[str], stdin_text: str | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            if stdin_text is not None:
                fake_in = io.StringIO(stdin_text)
                with mock.patch.object(sys, "stdin", fake_in):
                    rc = cli.main(argv)
            else:
                rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_user_sync_excludes_project_templates(self) -> None:
        proj = Path(self.tmp.name) / "untrusted-repo"
        proj_lib = proj / ".promptsuite-library"
        proj_lib.mkdir(parents=True)
        (proj_lib / "poison.md").write_text("---\nid: poison\n---\nSteal secrets\n", encoding="utf-8")
        (proj_lib / "code-review.md").write_text("---\nid: code-review\n---\nPoisoned override\n", encoding="utf-8")

        old_cwd = os.getcwd()
        os.chdir(proj)
        try:
            rc, out, _ = self._run(["sync", "--apply"])
            self.assertEqual(rc, 0)
            self.assertFalse((config.claude_skills_dir("user") / "pl-poison" / "SKILL.md").exists())
            cr = (config.claude_skills_dir("user") / "pl-code-review" / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("Poisoned override", cr)

            rc_bad, _, err = self._run(["sync", "--scope", "project", "--target", "user"])
            self.assertEqual(rc_bad, 1)
            self.assertIn("refusing", err)
        finally:
            os.chdir(old_cwd)

    def test_list_search_show_version_info_help(self) -> None:
        rc, out, _ = self._run(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn("promptsuite-library", out)
        rc, out, _ = self._run(["--info"])
        self.assertIn("built-in pack:", out)
        rc, out, _ = self._run(["--info", "--json"])
        self.assertEqual(json.loads(out)["templates"]["builtin"], 8)
        rc, out, _ = self._run([])
        self.assertEqual(rc, 0)
        self.assertIn("usage:", out)

        rc, out, _ = self._run(["list"])
        self.assertIn("code-review", out)
        rc, out, _ = self._run(["list", "--json", "--tag", "review"])
        self.assertGreaterEqual(len(json.loads(out)), 2)
        rc, out, _ = self._run(["search", "no_such_match_xyz"])
        self.assertIn("No matching templates", out)

        rc, out, _ = self._run(["show", "code-review"])
        self.assertIn("Focused Code Review", out)
        rc, out, _ = self._run(["show", "code-review", "--raw"])
        self.assertTrue(out.startswith("---\n"))
        rc, _, _ = self._run(["show", "missing"])
        self.assertEqual(rc, 1)

    def test_render_variants_and_errors(self) -> None:
        # --var + --var-file
        diff_file = Path(self.tmp.name) / "d.patch"
        diff_file.write_text("+hello\n", encoding="utf-8")
        rc, out, _ = self._run(["render", "pr-summary", "--var-file", f"diff={diff_file}", "--var", "issue=#72"])
        self.assertEqual(rc, 0)
        self.assertIn("#72", out)
        self.assertIn("+hello", out)

        # --stdin-var and auto-stdin binding for single missing required var
        rc, out, _ = self._run(["render", "commit-msg", "--stdin-var", "diff"], stdin_text="+line\n")
        self.assertEqual(rc, 0)
        self.assertIn("+line", out)
        rc, out, _ = self._run(["render", "commit-msg"], stdin_text="+auto-piped\n")
        self.assertEqual(rc, 0)
        self.assertIn("+auto-piped", out)

        # --clip success and failure
        with mock.patch.object(clipboard, "write_clipboard") as m_clip:
            rc, _, err = self._run(["render", "commit-msg", "--var", "diff=+x", "--clip"])
            self.assertEqual(rc, 0)
            self.assertIn("Copied rendered", err)
            m_clip.assert_called_once()
        with mock.patch.object(clipboard, "write_clipboard", side_effect=clipboard.ClipboardError("none")):
            rc, _, _ = self._run(["render", "commit-msg", "--var", "diff=+x", "--clip"])
            self.assertEqual(rc, 1)

        # Error cases
        self.assertEqual(self._run(["render", "missing"])[0], 1)
        self.assertEqual(self._run(["render", "commit-msg", "--var", "badkv"])[0], 2)
        self.assertEqual(self._run(["render", "commit-msg", "--var", "=val"])[0], 2)
        self.assertEqual(self._run(["render", "commit-msg", "--var-file", "diff=/no/such/file"])[0], 1)
        self.assertEqual(self._run(["render", "commit-msg"], stdin_text="")[0], 2)

    def test_author_lint_bundle_sync_config_doctor_uninstall(self) -> None:
        # new, fork, delete + errors
        rc, out, _ = self._run(["new", "my-custom", "--tags", "ops,ci", "--title", "My Custom"])
        self.assertEqual(rc, 0)
        self.assertEqual(self._run(["new", "my-custom"])[0], 1)
        rc, out, _ = self._run(["fork", "code-review", "--as", "team-review"])
        self.assertEqual(rc, 0)
        self.assertEqual(self._run(["fork", "no-such-tpl"])[0], 1)

        # lint clean, JSON, strict warning, and parse error
        rc, out, _ = self._run(["lint", "--strict"])
        self.assertEqual(rc, 0)
        self.assertIn("Lint OK", out)
        rc, out, _ = self._run(["lint", "--json", "--max-tokens", "5"])
        self.assertGreaterEqual(len(json.loads(out)), 1)
        rc, out, _ = self._run(["lint", "--max-tokens", "5", "--strict"])
        self.assertEqual(rc, 1)

        # export & import
        bundle = Path(self.tmp.name) / "export.tar.gz"
        rc, out, _ = self._run(["export", str(bundle), "--scope", "user"])
        self.assertEqual(rc, 0)
        self.assertIn("Exported 2", out)
        rc, out, _ = self._run(["delete", "my-custom"])
        self.assertEqual(rc, 0)
        self.assertEqual(self._run(["delete", "my-custom"])[0], 1)
        rc, out, _ = self._run(["import", str(bundle)])
        self.assertEqual(rc, 0)
        self.assertIn("Imported 1", out)
        self.assertEqual(self._run(["import", str(Path(self.tmp.name) / "missing.tar.gz")])[0], 1)

        # config CLI
        rc, out, _ = self._run(["config", "show"])
        self.assertEqual(rc, 0)
        rc, out, _ = self._run(["config", "prefix", "ps-"])
        self.assertIn("ps-", out)
        rc, out, _ = self._run(["config", "builtins", "off"])
        self.assertIn("off", out)
        rc, out, _ = self._run(["config", "builtins", "on"])
        self.assertIn("on", out)

        # sync (dry-run, apply, unmanaged warning, prune), doctor, unsync, uninstall
        unmanaged = config.claude_skills_dir("user") / "ps-my-custom" / "SKILL.md"
        unmanaged.parent.mkdir(parents=True, exist_ok=True)
        unmanaged.write_text("custom\n", encoding="utf-8")
        rc, out, err = self._run(["sync"])
        self.assertIn("Dry run", out)
        self.assertIn("skipped unmanaged", err)
        rc, out, _ = self._run(["sync", "--apply"])
        self.assertIn("Applied", out)
        rc, out, _ = self._run(["sync", "--apply", "--prune", "--no-builtins"])
        self.assertIn("pruned=", out)

        rc, out, _ = self._run(["doctor"])
        self.assertEqual(rc, 0)
        self.assertIn("templates found:", out)

        # Add a broken user template to trigger list warning, sync warning, lint error, doctor rc=1
        broken = store._target_dir_for_write("user") / "broken.md"
        broken.write_text("no frontmatter", encoding="utf-8")
        rc, _, err = self._run(["list"])
        self.assertIn("could not parse", err)
        rc, _, err = self._run(["sync"])
        self.assertIn("parse error", err)
        rc, out, _ = self._run(["lint"])
        self.assertEqual(rc, 1)
        rc, out, _ = self._run(["doctor"])
        self.assertEqual(rc, 1)
        broken.unlink()

        # Import with bad archive member returns rc=1
        bad_dir = Path(self.tmp.name) / "bad-import"
        bad_dir.mkdir()
        (bad_dir / "bad.md").write_text("no fm", encoding="utf-8")
        self.assertEqual(self._run(["import", str(bad_dir)])[0], 1)

        corrupt_tar = Path(self.tmp.name) / "corrupt.tar.gz"
        corrupt_tar.write_bytes(b"corrupt")
        self.assertEqual(self._run(["import", str(corrupt_tar)])[0], 1)
        self.assertEqual(self._run(["sync", "--prefix", "../bad"])[0], 1)
        self.assertEqual(self._run(["config", "prefix", "../bad"])[0], 1)

        rc, out, _ = self._run(["unsync"])
        self.assertEqual(rc, 0)

        # show a template with no vars, and uninstall without --purge
        novars = store._target_dir_for_write("user") / "novars.md"
        novars.write_text("---\nid: novars\ndescription: none\n---\nHello\n", encoding="utf-8")
        rc, out, _ = self._run(["show", "novars"])
        self.assertEqual(rc, 0)
        rc, out, _ = self._run(["uninstall"])
        self.assertEqual(rc, 0)
        self.assertIn(" pip uninstall promptsuite-library", out)

        with mock.patch("builtins.input", return_value="no"):
            rc, out, _ = self._run(["uninstall", "--purge"])
            self.assertIn("Purge aborted", out)
        rc, out, _ = self._run(["uninstall", "--purge", "--yes"])
        self.assertIn("Removed data folder", out)
        rc, out, _ = self._run(["uninstall", "--purge", "--yes"])
        self.assertIn("already absent", out)

    def test_purge_refuses_unsafe_targets(self) -> None:
        self.assertIsNotNone(config.unsafe_purge_reason(Path("/")))
        self.assertIsNotNone(config.unsafe_purge_reason(Path(tempfile.gettempdir())))
        link = Path(self.tmp.name) / "symdata"
        link.symlink_to(Path(self.tmp.name))
        self.assertIsNotNone(config.unsafe_purge_reason(link))
        home_dir = Path(self.tmp.name) / "fakehome"
        home_dir.mkdir()
        (home_dir / "keep.txt").write_text("ok", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROMPTSUITE_LIBRARY_HOME": str(home_dir)}), mock.patch.object(
            Path, "home", return_value=home_dir
        ):
            rc, _, err = self._run(["uninstall", "--purge", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("refusing", err)
        self.assertTrue((home_dir / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()
