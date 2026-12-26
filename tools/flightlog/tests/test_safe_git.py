"""Tests for safe_git (vendored from tools/_shared/safe_git.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from promptsuite_flightlog import safe_git


class SafeGitTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        self.marker = Path(tmp.name) / "ran"
        self.probe = Path(tmp.name) / "probe.py"
        self.probe.write_text("import sys\nopen(sys.argv[1], 'w').close()\n", encoding="utf-8")
        self.git("init", "-q")
        (self.repo / "a.txt").write_text("one\n", encoding="utf-8")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def program(self) -> str:
        return " ".join(f'"{Path(p).as_posix()}"' for p in (sys.executable, self.probe, self.marker))

    def modify(self) -> None:
        (self.repo / "a.txt").write_text("two\n", encoding="utf-8")

    def ran(self, base: list[str], status: tuple[str, ...] = (), diff: tuple[str, ...] = ()) -> bool:
        self.marker.unlink(missing_ok=True)
        for args in (["status", "--porcelain", *status], ["diff", *diff, "HEAD"], ["diff", *diff, "--stat", "HEAD"]):
            subprocess.run([*base, *args], capture_output=True, timeout=60, check=False, env=safe_git.environment())
        return self.marker.exists()

    def assert_blocked(self) -> None:
        base = safe_git.command(str(self.repo))
        assert base is not None
        self.assertFalse(self.ran(base, safe_git.STATUS_FLAGS, safe_git.DIFF_FLAGS))
        out = subprocess.run(
            [*base, "diff", *safe_git.DIFF_FLAGS, "HEAD"], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("+two", out)
        if not self.ran(["git", "-C", str(self.repo)]):
            self.skipTest("the git on PATH does not start programs named in the config, so this proves nothing here")

    def test_programs_named_in_the_repository_config_do_not_run(self) -> None:
        for key, attribute in (
            ("core.fsmonitor", ""),
            ("diff.external", ""),
            ("diff.x.command", "diff=x"),
            ("diff.x.textconv", "diff=x"),
            ("filter.x.clean", "filter=x"),
            ("filter.x.process", "filter=x"),
            ("filter.a.b.clean", "filter=a.b"),
        ):
            with self.subTest(key=key):
                self.git("config", key, self.program())
                (self.repo / ".gitattributes").write_text(f"a.txt {attribute}\n" if attribute else "", encoding="utf-8")
                self.modify()
                self.assert_blocked()
                self.git("config", "--unset", key)

    @unittest.skipIf(os.name == "nt", "needs an executable hook file")
    def test_repository_hooks_do_not_run(self) -> None:
        hook = self.repo / ".git" / "hooks" / "post-index-change"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\n{self.program()}\n", encoding="utf-8")
        hook.chmod(0o755)
        self.modify()
        (self.repo / "b.txt").write_text("b", encoding="utf-8")
        self.git("add", "b.txt")
        os.utime(self.repo / "b.txt", (1, 1))
        self.assert_blocked()

    def test_none_when_git_cannot_be_used_safely(self) -> None:
        with mock.patch.object(safe_git, "git_exe", return_value=None):
            self.assertIsNone(safe_git.command(str(self.repo)))
        self.assertIsNone(safe_git.command(None, runner=mock.Mock(side_effect=OSError("no git"))))
        self.assertIsNone(safe_git.command(None, runner=mock.Mock(return_value=mock.Mock(returncode=128, stdout=""))))
        odd = mock.Mock(return_value=mock.Mock(returncode=0, stdout="filter.a=b.clean\0"))
        self.assertIsNone(safe_git.command(None, runner=odd))

    def test_windows_uses_the_git_on_path_not_the_current_folder(self) -> None:
        folder = self.repo / "bin"
        folder.mkdir()
        (folder / "git.exe").write_bytes(b"")
        with (
            mock.patch.object(safe_git.os, "name", "nt"),
            mock.patch.object(safe_git.os, "get_exec_path", return_value=[".", "", str(folder)]),
        ):
            self.assertEqual(safe_git.git_exe(), os.path.join(str(folder), "git.exe"))
        with (
            mock.patch.object(safe_git.os, "name", "nt"),
            mock.patch.object(safe_git.os, "get_exec_path", return_value=["."]),
        ):
            self.assertIsNone(safe_git.git_exe())
        with mock.patch.object(safe_git.os, "name", "posix"):
            self.assertEqual(safe_git.git_exe(), "git")


if __name__ == "__main__":
    unittest.main()
