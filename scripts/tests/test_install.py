"""scripts/install.py: sources, commands, prompts, hashlib verification. Stdlib unittest."""

from __future__ import annotations

import hashlib
import importlib.metadata as importlib_metadata
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("install_script", HERE.parent / "install.py")
assert spec and spec.loader
inst = importlib.util.module_from_spec(spec)
sys.modules["install_script"] = inst
spec.loader.exec_module(inst)


def done(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], rc, out, err)


class Recorder:
    def __init__(self, results: dict[str, int] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.results = results or {}

    def __call__(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        for needle, rc in self.results.items():
            if needle in " ".join(cmd):
                return done(rc, "", "boom")
        return done()


class SourceTests(unittest.TestCase):
    def test_checkout_and_bundle_layouts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "tools" / "shield").mkdir(parents=True)
            (root / "tools" / "shield" / "pyproject.toml").write_text("[project]\n")
            (root / "scripts").mkdir()
            self.assertEqual(inst.find_source(None, root / "scripts"), root / "tools")
            self.assertEqual(inst.target_for(root / "tools", "shield"), root / "tools" / "shield")
            self.assertIsNone(inst.target_for(root / "tools", "compact"))
            bundle = root / "bundle"
            bundle.mkdir()
            (bundle / "promptsuite_shield-1.0.0-py3-none-any.whl").write_bytes(b"x")
            (bundle / "promptsuite_shield-1.2.0-py3-none-any.whl").write_bytes(b"x")
            self.assertEqual(inst.find_source(str(bundle)), bundle)
            self.assertEqual(inst.target_for(bundle, "shield").name, "promptsuite_shield-1.2.0-py3-none-any.whl")
            with self.assertRaises(inst.InstallError):
                inst.find_source(str(root / "nope"))


class CommandTests(unittest.TestCase):
    def test_install_commands_never_use_tool_or_pipx(self) -> None:
        t = Path("/x/shield")
        w = Path("/x/promptsuite_shield-1.2.0-py3-none-any.whl")
        py = sys.executable
        self.assertEqual(
            inst.install_cmd("uv", t, force=True), ["uv", "pip", "install", "--python", py, "--reinstall", str(t)]
        )
        self.assertEqual(
            inst.install_cmd("uv", w, force=True),
            ["uv", "pip", "install", "--python", py, "--no-index", "--no-deps", "--reinstall", str(w)],
        )
        with mock.patch.object(inst, "in_virtualenv", return_value=True):
            self.assertEqual(inst.install_cmd("pip", t), [py, "-m", "pip", "install", str(t)])
            self.assertEqual(
                inst.install_cmd("pip", w),
                [py, "-m", "pip", "install", "--no-index", "--no-deps", "--disable-pip-version-check", str(w)],
            )
        with mock.patch.object(inst, "in_virtualenv", return_value=False):
            self.assertEqual(inst.install_cmd("pip", t, force=True), [py, "-m", "pip", "install", "--user", "--force-reinstall", str(t)])
            self.assertEqual(
                inst.install_cmd("pip", w, force=True),
                [
                    py, "-m", "pip", "install", "--no-index", "--no-deps", "--disable-pip-version-check",
                    "--user", "--force-reinstall", str(w),
                ],
            )
        self.assertEqual(
            inst.install_cmd("uv", t, no_build_isolation=True), ["uv", "pip", "install", "--python", py, "--no-build-isolation", str(t)]
        )
        self.assertIn("--no-build-isolation", inst.install_cmd("pip", t, no_build_isolation=True))
        self.assertEqual(inst.uninstall_cmd("uv", "promptsuite-shield"), ["uv", "pip", "uninstall", "--python", py, "promptsuite-shield"])
        self.assertEqual(inst.uninstall_cmd("pip", "promptsuite-shield"), [py, "-m", "pip", "uninstall", "-y", "promptsuite-shield"])

    def test_choose_installer(self) -> None:
        with mock.patch("shutil.which", return_value="/bin/uv"):
            self.assertEqual(inst.choose_installer("auto"), "uv")
            self.assertEqual(inst.choose_installer("pip"), "pip")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(inst.choose_installer("auto"), "pip")  # works without uv
            with self.assertRaises(inst.InstallError):
                inst.choose_installer("uv")

    def test_run_reports_missing_executable(self) -> None:
        self.assertEqual(inst.run(["definitely-not-a-real-program-xyz"]).returncode, 127)

    def test_in_virtualenv_and_is_installed(self) -> None:
        self.assertIsInstance(inst.in_virtualenv(), bool)
        self.assertFalse(inst.is_installed("no_such_tool_xyz"))
        with mock.patch("importlib.util.find_spec", side_effect=ValueError):
            self.assertFalse(inst.is_installed("shield"))


class InstallFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name)
        for tool in inst.TOOLS:
            (self.src / tool).mkdir()
            (self.src / tool / "pyproject.toml").write_text("[project]\n")
        self.lines: list[str] = []

    def out(self, line: str) -> None:
        self.lines.append(line)

    def test_installs_one_by_one_in_order_and_continues_after_a_failure(self) -> None:
        rec = Recorder({"compact": 1})
        res = inst.do_install(list(inst.TOOLS), self.src, "pip", force=False, dry_run=False, runner=rec, out=self.out)
        self.assertEqual(len(rec.calls), 7)
        self.assertEqual([Path(c[-1]).name for c in rec.calls], list(inst.TOOLS))
        self.assertEqual(res["compact"], "failed")
        self.assertEqual(res["shield"], "installed")
        self.assertTrue(any("[2/7]" in line and "FAILED" in line for line in self.lines))

    def test_missing_source_dry_run_and_pep668_hint(self) -> None:
        res = inst.do_install(["shield"], self.src / "empty", "pip", force=False, dry_run=False, runner=Recorder(), out=self.out)
        self.assertEqual(res, {"shield": "missing"})
        rec = Recorder()
        res = inst.do_install(["shield"], self.src, "uv", force=False, dry_run=True, runner=rec, out=self.out)
        self.assertEqual((res, rec.calls), ({"shield": "planned"}, []))
        bad = lambda cmd: done(1, "", "error: externally-managed-environment")
        inst.do_install(["shield"], self.src, "pip", force=False, dry_run=False, runner=bad, out=self.out)
        self.assertTrue(any("venv" in line for line in self.lines))
        nopip = lambda cmd: done(1, "", "No module named pip")
        inst.do_install(["shield"], self.src, "pip", force=False, dry_run=False, runner=nopip, out=self.out)
        self.assertTrue(any("ensurepip" in line for line in self.lines))

    def test_uninstall_removes_hooks_then_package_in_reverse_order(self) -> None:
        rec = Recorder()
        res = inst.do_uninstall(["shield", "suite"], "pip", dry_run=False, runner=rec, installed=lambda t: True, out=self.out)
        self.assertEqual(res, {"suite": "removed", "shield": "removed"})
        flat = [" ".join(c) for c in rec.calls]
        self.assertIn("promptsuite uninstall --keep-packages", flat[0])
        self.assertIn("pip uninstall -y promptsuite", flat[1])
        self.assertIn("promptsuite_shield uninstall", flat[2])
        self.assertIn("pip uninstall -y promptsuite-shield", flat[3])

    def test_uninstall_skips_absent_plans_and_reports_failure(self) -> None:
        self.assertEqual(
            inst.do_uninstall(["shield"], "pip", dry_run=False, runner=Recorder(), installed=lambda t: False, out=self.out),
            {"shield": "absent"},
        )
        rec = Recorder()
        res = inst.do_uninstall(["shield"], "uv", dry_run=True, runner=rec, installed=lambda t: True, out=self.out)
        self.assertEqual((res, rec.calls), ({"shield": "planned"}, []))
        res = inst.do_uninstall(["shield"], "pip", dry_run=False, runner=Recorder({"pip uninstall": 1}), installed=lambda t: True, out=self.out)
        self.assertEqual(res, {"shield": "failed"})
        res = inst.do_uninstall(["shield"], "pip", dry_run=False, runner=Recorder({"promptsuite_shield uninstall": 1}), installed=lambda t: True, out=self.out)
        self.assertEqual(res, {"shield": "removed"})  # a hook-removal hiccup does not block package removal

    def test_register_hooks(self) -> None:
        rec = Recorder()
        self.assertEqual(inst.register_hooks(dry_run=True, runner=rec, out=self.out), 0)
        self.assertEqual(rec.calls, [])
        self.assertEqual(inst.register_hooks(dry_run=False, runner=rec, out=self.out), 0)
        self.assertEqual(rec.calls[0][1:], ["-m", "promptsuite", "init", "--apply"])
        self.assertEqual(inst.register_hooks(dry_run=False, runner=Recorder({"init": 3}), out=self.out), 3)


class PromptTests(unittest.TestCase):
    def test_yes_no_defaults_and_retry(self) -> None:
        replies = iter(["maybe", "y"])
        with redirect_stdout(io.StringIO()):
            self.assertTrue(inst.ask_yes_no("ok?", input_fn=lambda _: next(replies)))
        self.assertFalse(inst.ask_yes_no("ok?", input_fn=lambda _: ""))
        self.assertTrue(inst.ask_yes_no("ok?", default=True, input_fn=lambda _: ""))
        self.assertFalse(inst.ask_yes_no("ok?", input_fn=lambda _: "No"))

        def eof(_: str) -> str:
            raise EOFError

        self.assertFalse(inst.ask_yes_no("ok?", input_fn=eof))
        self.assertEqual(inst.ask_mode(input_fn=eof), "quit")

    def test_mode(self) -> None:
        replies = iter(["x", "U"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(inst.ask_mode(input_fn=lambda _: next(replies)), "uninstall")
        self.assertEqual(inst.ask_mode(input_fn=lambda _: "i"), "install")
        self.assertEqual(inst.ask_mode(input_fn=lambda _: "g"), "upgrade")
        self.assertEqual(inst.ask_mode(input_fn=lambda _: "quit"), "quit")

    def test_parse_tools(self) -> None:
        self.assertEqual(inst.parse_tools(None), list(inst.TOOLS))
        self.assertEqual(inst.parse_tools("shield, promptsuite-compact"), ["compact", "shield"])
        with self.assertRaises(inst.InstallError):
            inst.parse_tools("bogus")


class VerifyTests(unittest.TestCase):
    def test_sha256_without_sha256sum(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "promptsuite-1.0.0.zip"
            f.write_bytes(b"hello")
            digest = hashlib.sha256(b"hello").hexdigest()
            self.assertEqual(inst.sha256_file(f), digest)
            sums = root / "SHA256SUMS"
            sums.write_text(f"{digest}  {f.name}\n{'0' * 64} *other.zip\n", encoding="utf-8")
            self.assertEqual(inst.expected_hash(sums, f.name), digest)
            self.assertEqual(inst.expected_hash(sums, "other.zip"), "0" * 64)
            self.assertIsNone(inst.expected_hash(sums, "missing.zip"))
            with redirect_stdout(io.StringIO()):
                self.assertTrue(inst.verify(f))
                f.write_bytes(b"tampered")
                self.assertFalse(inst.verify(f, sums))
            with self.assertRaises(inst.InstallError):
                inst.verify(root / "unlisted.zip", sums)
            with self.assertRaises(inst.InstallError):
                inst.expected_hash(root / "nope", "x")


REAL_DETECT = inst.detect_hosts


class MainTests(unittest.TestCase):
    detected: list[str] = []

    def setUp(self) -> None:
        # the real home may have hooks; every test starts with none unless it says otherwise
        patcher = mock.patch.object(inst, "detect_hosts", side_effect=lambda *a, **k: list(self.detected))
        patcher.start()
        self.addCleanup(patcher.stop)
        old = mock.patch.object(inst, "old_installation", return_value={"packages": [], "copilot_hooks": [], "claude_settings": [], "data": []})
        old.start()
        self.addCleanup(old.stop)

    def run_main(self, argv: list[str], replies: list[str] | None = None) -> tuple[int, str, str]:
        it = iter(replies or [])
        self._prompts: list[str] = []

        def ask(prompt: str) -> str:
            self._prompts.append(prompt)
            return next(it)

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = inst.main(argv, input_fn=ask)
        return rc, out.getvalue(), err.getvalue()

    def make_source(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for tool in inst.TOOLS:
            (root / tool).mkdir()
            (root / tool / "pyproject.toml").write_text("[project]\n")
        return root

    def test_quit_and_decline_change_nothing(self) -> None:
        with mock.patch.object(inst, "run") as run:
            rc, out, _ = self.run_main([], ["q"])
            self.assertEqual((rc, "Nothing changed" in out), (0, True))
            rc, out, _ = self.run_main(["--source", str(self.make_source())], ["i", "n"])
            self.assertEqual((rc, "Nothing changed" in out), (0, True))
            rc, out, _ = self.run_main([], ["u", "y", "y", "n"])
            self.assertEqual((rc, "Nothing changed" in out), (0, True))
            run.assert_not_called()

    def test_interactive_install_asks_yes_no_then_hooks(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip"], ["i", "y", "y", "y", "n"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(rec.calls), 8)  # seven tools, then promptsuite init --apply
        self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply"])
        self.assertIn("/promptsuite shield on", out)

    def test_yes_install_with_failure_and_no_hooks(self) -> None:
        rec = Recorder({"shield": 1})
        with mock.patch.object(inst, "run", rec):
            rc, out, _ = self.run_main(["--yes", "--no-hooks", "--source", str(self.make_source()), "--installer", "pip"])
        self.assertEqual(rc, 1)
        self.assertIn("Failed or missing: shield", out)
        self.assertEqual(len(rec.calls), 7)

    def test_hooks_skipped_when_suite_not_installed(self) -> None:
        with mock.patch.object(inst, "run", Recorder()), mock.patch.object(inst, "is_installed", return_value=False):
            rc, out, _ = self.run_main(["--yes", "--source", str(self.make_source()), "--installer", "pip", "--only", "shield"])
        self.assertEqual(rc, 0)
        self.assertIn("hooks were not registered", out)

    def test_upgrade_reinstalls_everything_and_refreshes_hooks(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--upgrade", "--yes", "--source", str(self.make_source()), "--installer", "pip"])
        self.assertEqual(rc, 0, out)
        installs = [c for c in rec.calls if "install" in c and "--force-reinstall" in c]
        self.assertEqual(len(installs), 7)
        self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply"])  # hooks refreshed, no question

    def test_upgrade_from_menu_and_no_hooks_flag(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip", "--no-hooks"], ["g", "y", "n"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(rec.calls), 7)
        rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip"], ["g", "n"])
        self.assertIn("Nothing changed", out)

    def test_uninstall_flow_and_dry_run(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--uninstall", "--yes", "--installer", "pip", "--only", "shield"])
        self.assertEqual((rc, len(rec.calls)), (0, 2))
        rec2 = Recorder({"pip uninstall": 1})
        with mock.patch.object(inst, "run", rec2), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--uninstall", "--yes", "--installer", "pip", "--only", "shield"])
        self.assertEqual(rc, 1)
        self.assertIn("could not be removed", out)
        with mock.patch.object(inst, "run") as run:
            rc, out, _ = self.run_main(["--yes", "--dry-run", "--source", str(self.make_source()), "--installer", "pip"])
            self.assertEqual(rc, 0)
            self.assertIn("would run", out)
            run.assert_not_called()

    # ---- per-host choice -------------------------------------------------------------------------

    def test_parse_hosts(self) -> None:
        self.assertIsNone(inst.parse_hosts(None))
        self.assertEqual(inst.parse_hosts("both"), ["claude", "copilot"])
        self.assertEqual(inst.parse_hosts("copilot,claude"), ["claude", "copilot"])
        self.assertEqual(inst.parse_hosts("none"), [])
        self.assertEqual(inst.parse_hosts("Claude"), ["claude"])
        with self.assertRaises(inst.InstallError):
            inst.parse_hosts("vscode")
        self.assertEqual((inst.host_flags(["claude"]), inst.host_flags(["copilot"])), (["--claude"], ["--copilot"]))
        self.assertEqual((inst.host_flags(["claude", "copilot"]), inst.host_flags([])), ([], []))

    def test_detect_hosts_reads_config_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {"CLAUDE_CONFIG_DIR": str(root / "c"), "COPILOT_HOME": str(root / "p")}
            self.assertEqual(self._real_detect(env), [])
            (root / "c").mkdir()
            (root / "c" / "settings.json").write_text('{"x": "python -m promptsuite_shield hook"}')
            self.assertEqual(self._real_detect(env), ["claude"])
            (root / "p" / "hooks").mkdir(parents=True)
            (root / "p" / "hooks" / "promptsuite_shield.json").write_text("{}")
            self.assertEqual(self._real_detect(env), ["claude", "copilot"])

    def _real_detect(self, env: dict[str, str]) -> list[str]:
        return REAL_DETECT(env)

    def test_only_one_host_install_passes_one_flag(self) -> None:
        for hosts, flag in (("claude", "--claude"), ("copilot", "--copilot")):
            rec = Recorder()
            with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
                rc, out, _ = self.run_main(["--yes", "--hosts", hosts, "--source", str(self.make_source()), "--installer", "pip"])
            self.assertEqual(rc, 0, out)
            self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply", flag])

    def test_hosts_none_registers_nothing(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--yes", "--hosts", "none", "--source", str(self.make_source()), "--installer", "pip"])
        self.assertEqual((rc, len(rec.calls)), (0, 7))
        self.assertIn("Hooks were not registered", out)

    def test_interactive_install_asks_per_host(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip"], ["i", "y", "n", "y", "n"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply", "--copilot"])  # Claude declined

    def test_enable_all_and_disable_all_flags(self) -> None:
        for flag, verb in (("--enable-all", "on"), ("--disable-all", "off")):
            rec = Recorder()
            with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
                rc, out, _ = self.run_main(["--yes", flag, "--source", str(self.make_source()), "--installer", "pip"])
            self.assertEqual(rc, 0, out)
            self.assertEqual(
                rec.calls[-1][1:], ["-m", "promptsuite", verb, "--only", "telemetry,compact,shield,estimate,flightlog"]
            )

    def test_enable_all_respects_only_and_dry_run(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec):
            rc, out, _ = self.run_main(
                ["--yes", "--enable-all", "--dry-run", "--only", "shield,library", "--source", str(self.make_source()), "--installer", "pip"]
            )
        self.assertEqual(rc, 0, out)
        self.assertEqual(rec.calls, [])
        self.assertIn("-m promptsuite on --only shield", out)

    def test_enable_and_disable_conflict_and_uninstall_rejected(self) -> None:
        with self.assertRaises(SystemExit):
            self.run_main(["--enable-all", "--disable-all"])
        rc, _, err = self.run_main(["--uninstall", "--yes", "--enable-all"])
        self.assertEqual(rc, 2)
        self.assertIn("not uninstall", err)

    def test_interactive_prompt_turns_tools_on(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip"], ["i", "y", "n", "n", "y"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(rec.calls[-1][1:3], ["-m", "promptsuite"])
        self.assertEqual(rec.calls[-1][3], "on")
        self.assertIn("Turn all tools on now?", " ".join(self._prompts))

    def test_hints_use_the_running_interpreter(self) -> None:
        flags = "-E -P -m" if sys.version_info >= (3, 11) else "-m"
        self.assertTrue(inst.py_cmd("promptsuite", "on").endswith(f" {flags} promptsuite on"))
        with mock.patch.object(sys, "executable", "/opt/my python/bin/python3"), mock.patch.object(os, "name", "posix"):
            self.assertEqual(
                inst.py_cmd("promptsuite", "on"), f"'{os.path.abspath('/opt/my python/bin/python3')}' {flags} promptsuite on"
            )

    def test_upgrade_defaults_to_the_previous_choice(self) -> None:
        self.detected = ["copilot"]
        self.addCleanup(setattr, self, "detected", [])
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--upgrade", "--yes", "--source", str(self.make_source()), "--installer", "pip"])
            self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply", "--copilot"])
            rec.calls.clear()
            # interactive: empty answers accept the defaults (Claude no, Copilot yes)
            rc, out, _ = self.run_main(["--source", str(self.make_source()), "--installer", "pip"], ["g", "y", "", "", "n"])
            self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply", "--copilot"])
            self.assertIn("Register hooks and /promptsuite for Claude Code? [y/N]", " ".join(self._prompts))

    def test_uninstall_one_host_keeps_hooks_and_packages_for_the_other(self) -> None:
        self.detected = ["claude", "copilot"]
        self.addCleanup(setattr, self, "detected", [])
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--uninstall", "--yes", "--hosts", "copilot", "--installer", "pip", "--only", "shield"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(rec.calls), 1)  # hooks only, no package removal
        self.assertEqual(rec.calls[0][1:], ["-m", "promptsuite_shield", "uninstall", "--copilot"])
        self.assertIn("packages are kept", out)

    def test_uninstall_both_hosts_removes_packages_and_keep_packages_flag(self) -> None:
        self.detected = ["claude", "copilot"]
        self.addCleanup(setattr, self, "detected", [])
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            self.run_main(["--uninstall", "--yes", "--installer", "pip", "--only", "shield"])
        self.assertEqual([" ".join(c[1:4]) for c in rec.calls], ["-m promptsuite_shield uninstall", "-m pip uninstall"])
        rec2 = Recorder()
        with mock.patch.object(inst, "run", rec2), mock.patch.object(inst, "is_installed", return_value=True):
            self.run_main(["--uninstall", "--yes", "--keep-packages", "--installer", "pip", "--only", "shield"])
        self.assertEqual(len(rec2.calls), 1)

    def test_interactive_uninstall_asks_only_hosts_that_have_hooks(self) -> None:
        self.detected = ["claude"]
        self.addCleanup(setattr, self, "detected", [])
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            rc, out, _ = self.run_main(["--installer", "pip", "--only", "shield"], ["u", "y", "y", "n"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(rec.calls[0][1:], ["-m", "promptsuite_shield", "uninstall", "--claude"])
        self.assertEqual(len(rec.calls), 2)

    def test_purge_passes_flags_and_removes_backups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "hooks").mkdir()
            keep = home / "settings.json"
            keep.write_text("{}")
            bak = [home / "settings.json.bak-20260101-000000", home / "hooks" / "promptsuite_shield.json.bak-20260101-000000"]
            for b in bak:
                b.write_text("old")
            env = {"CLAUDE_CONFIG_DIR": str(home), "COPILOT_HOME": str(home)}
            self.assertEqual(inst.remove_backups(env, dry_run=True, out=lambda *_: None), 2)
            self.assertTrue(all(b.exists() for b in bak))
            self.assertEqual(inst.remove_backups(env, out=lambda *_: None), 2)
            self.assertFalse(any(b.exists() for b in bak))
            self.assertTrue(keep.exists())
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True), \
                mock.patch.object(inst, "remove_backups") as rb, mock.patch.object(inst, "leftovers", return_value=[]):
            rc, out, _ = self.run_main(["--uninstall", "--yes", "--purge", "--installer", "pip", "--only", "shield"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(rec.calls[0][1:], ["-m", "promptsuite_shield", "uninstall", "--purge", "--yes"])
        rb.assert_called_once()

    def test_uninstall_without_purge_keeps_data_and_reports_leftovers(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True), \
                mock.patch.object(inst, "leftovers", return_value=["/x/hooks/prompt_a.json"]):
            rc, out, _ = self.run_main(["--uninstall", "--yes", "--installer", "pip", "--only", "shield"])
        self.assertEqual(rc, 1)
        self.assertNotIn("--purge", rec.calls[0])
        self.assertIn("Still present", out)
        self.assertIn("Your data was kept", out)
        rc, _, _err = self.run_main(["--yes", "--purge"])
        self.assertEqual(rc, 2)

    def test_leftovers_finds_hooks_and_skills(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "hooks").mkdir()
            (home / "skills" / "promptsuite").mkdir(parents=True)
            (home / "settings.json").write_text('{"x": "python -m promptsuite_shield hook"}')
            (home / "hooks" / "promptsuite_estimate.json").write_text("{}")
            (home / "hooks" / "promptsuite_flightlog.json").write_text("{}")
            env = {"CLAUDE_CONFIG_DIR": str(home), "COPILOT_HOME": str(home)}
            self.assertEqual(len(inst.leftovers(env)), 5)  # settings, 2 hook files, two identical skill paths
            for p in (
                home / "settings.json",
                home / "hooks" / "promptsuite_estimate.json",
                home / "hooks" / "promptsuite_flightlog.json",
            ):
                p.unlink()
            (home / "skills" / "promptsuite").rmdir()
            self.assertEqual(inst.leftovers(env), [])

    def test_hooks_flags_still_work(self) -> None:
        rec = Recorder()
        with mock.patch.object(inst, "run", rec), mock.patch.object(inst, "is_installed", return_value=True):
            self.run_main(["--yes", "--hooks", "--source", str(self.make_source()), "--installer", "pip"])
        self.assertEqual(rec.calls[-1][1:], ["-m", "promptsuite", "init", "--apply"])

    def test_errors_and_verify(self) -> None:
        rc, _, err = self.run_main(["--only", "bogus"])
        self.assertEqual((rc, "unknown tool" in err), (2, True))
        with mock.patch.object(inst, "MIN_PYTHON", (99, 0)):
            rc, _, err = self.run_main(["--yes"])
            self.assertEqual((rc, "required" in err), (2, True))
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "a.zip"
            f.write_bytes(b"z")
            (Path(td) / "SHA256SUMS").write_text(f"{hashlib.sha256(b'z').hexdigest()}  a.zip\n")
            self.assertEqual(self.run_main(["--verify", str(f)])[0], 0)
            f.write_bytes(b"y")
            self.assertEqual(self.run_main(["--verify", str(f)])[0], 1)
            self.assertEqual(self.run_main(["--verify", str(f), "--checksums", str(Path(td) / "none")])[0], 2)


class OldNamesTests(unittest.TestCase):
    """The one-off cleanup of a `prompt-*` install from before the promptsuite rename."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.env = {
            "CLAUDE_CONFIG_DIR": str(root / "c"), "COPILOT_HOME": str(root / "p"),
            "XDG_DATA_HOME": str(root / "d"), "LOCALAPPDATA": str(root / "d"),
        }
        (root / "c").mkdir()
        (root / "p" / "hooks").mkdir(parents=True)
        (root / "d" / "prompt-telemetry").mkdir(parents=True)
        (root / "d" / "prompt-telemetry" / "prompt-telemetry.db").write_text("db")
        (root / "d" / "prompt-suite").mkdir()
        (root / "p" / "hooks" / "prompt_shield.json").write_text("{}")
        (root / "p" / "hooks" / "promptsuite_shield.json").write_text("{}")
        old = {"type": "command", "command": "/py", "args": ["-m", "prompt_shield", "hook", "claude"]}
        new = {"type": "command", "command": "/py", "args": ["-m", "promptsuite_shield", "hook", "claude"]}
        foreign = {"type": "command", "command": "notify-send"}
        (root / "c" / "settings.json").write_text(json.dumps({
            "model": "opus", "statusLine": {"type": "command", "command": "/py -m prompt_telemetry statusline"},
            "hooks": {"Stop": [{"hooks": [old, foreign]}], "SessionEnd": [{"hooks": [old]}, {"hooks": [new]}]},
        }))

    def test_detects_only_old_names(self) -> None:
        with mock.patch("importlib.metadata.version", side_effect=lambda n: "1" if n == "prompt-shield" else (_ for _ in ()).throw(importlib_metadata.PackageNotFoundError(n))):
            found = inst.old_installation(self.env)
        self.assertEqual(found["packages"], ["prompt-shield"])
        self.assertEqual([Path(p).name for p in found["copilot_hooks"]], ["prompt_shield.json"])
        self.assertEqual(len(found["claude_settings"]), 1)
        self.assertEqual(sorted(Path(p).name for p in found["data"]), ["prompt-suite", "prompt-telemetry"])

    def test_migrate_cleans_hooks_files_packages_and_moves_data(self) -> None:
        rec, lines = Recorder(), []
        with mock.patch("importlib.metadata.version", side_effect=lambda n: "1" if n == "prompt-shield" else (_ for _ in ()).throw(importlib_metadata.PackageNotFoundError(n))):
            self.assertTrue(inst.migrate_old_names("pip", dry_run=False, runner=rec, environ=self.env, out=lines.append))
        root = Path(self.tmp.name)
        settings = json.loads((root / "c" / "settings.json").read_text())
        self.assertEqual(settings["model"], "opus")
        self.assertNotIn("statusLine", settings)
        self.assertEqual(settings["hooks"]["Stop"], [{"hooks": [{"type": "command", "command": "notify-send"}]}])
        self.assertEqual(len(settings["hooks"]["SessionEnd"]), 1)  # the new-name hook stays
        self.assertTrue((root / "c" / "settings.json.bak-promptsuite-rename").exists())
        if os.name != "nt":
            import stat

            self.assertEqual(stat.S_IMODE((root / "c" / "settings.json.bak-promptsuite-rename").stat().st_mode), 0o600)
        self.assertFalse((root / "p" / "hooks" / "prompt_shield.json").exists())
        self.assertTrue((root / "p" / "hooks" / "promptsuite_shield.json").exists())
        self.assertTrue((root / "d" / "promptsuite-telemetry" / "promptsuite-telemetry.db").exists())
        self.assertTrue((root / "d" / "promptsuite").is_dir())
        self.assertFalse((root / "d" / "prompt-telemetry").exists())
        self.assertEqual(len(rec.calls), 1)
        self.assertIn("prompt-shield", rec.calls[0])
        self.assertEqual(inst._strip_old_claude_hooks(root / "c" / "settings.json", write=False), 0)  # idempotent

        with tempfile.TemporaryDirectory() as td2:
            import stat

            s_path = Path(td2) / "settings.json"
            bak_path = Path(td2) / "settings.json.bak-promptsuite-rename"
            s_path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "prompt-telemetry hook"}]}]}}))
            if os.name != "nt":
                os.chmod(s_path, 0o640)
            bak_path.write_bytes(b"keep-existing")
            self.assertEqual(inst._strip_old_claude_hooks(s_path, write=True), 1)
            self.assertEqual(bak_path.read_bytes(), b"keep-existing")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(s_path.stat().st_mode), 0o640)

    def test_dry_run_changes_nothing_and_existing_new_folder_is_kept(self) -> None:
        root = Path(self.tmp.name)
        before = (root / "c" / "settings.json").read_text()
        with mock.patch("importlib.metadata.version", side_effect=importlib_metadata.PackageNotFoundError):
            inst.migrate_old_names("pip", dry_run=True, environ=self.env, out=lambda *_: None)
        self.assertEqual((root / "c" / "settings.json").read_text(), before)
        self.assertTrue((root / "d" / "prompt-telemetry").is_dir())
        (root / "d" / "promptsuite-telemetry").mkdir()
        self.assertIn("kept", inst._move_old_data(root / "d" / "prompt-telemetry"))
        self.assertTrue((root / "d" / "prompt-telemetry" / "prompt-telemetry.db").exists())

    def test_nothing_found_in_a_clean_home(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch("importlib.metadata.version", side_effect=importlib_metadata.PackageNotFoundError):
            env = {"CLAUDE_CONFIG_DIR": td, "COPILOT_HOME": td, "XDG_DATA_HOME": td, "LOCALAPPDATA": td}
            self.assertFalse(any(inst.old_installation(env).values()))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()


class RepairTests(unittest.TestCase):
    def make_pkg(self, root: Path, name: str, body: str = "X = 1\n") -> Path:
        pkg = root / "src" / "shield" / "promptsuite_shield"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text(body)
        (root / "src" / "shield" / "pyproject.toml").write_text("[project]\n")
        return root / "src" / "shield"

    def test_check_package_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = self.make_pkg(root, "shield")
            inst_dir = root / "site" / "promptsuite_shield"
            inst_dir.mkdir(parents=True)
            (inst_dir / "__init__.py").write_text("X = 1\n")
            with mock.patch.object(inst, "installed_dir", return_value=inst_dir):
                self.assertEqual(inst.check_package("shield", src)[0], "ok")
                (inst_dir / "__init__.py").write_text("X = 2  # tampered\n")
                state, changed, _ = inst.check_package("shield", src)
                self.assertEqual((state, changed), ("modified", ["__init__.py"]))
                (inst_dir / "__init__.py").write_text("X = 1\n")
                (inst_dir / "planted.py").write_text("evil")
                self.assertEqual(inst.check_package("shield", src)[2], ["planted.py"])
            with mock.patch.object(inst, "installed_dir", return_value=None):
                self.assertEqual(inst.check_package("shield", src)[0], "missing")

    def test_wheel_source_is_compared_too(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            whl = Path(td) / "promptsuite_shield-1.0-py3-none-any.whl"
            with zipfile.ZipFile(whl, "w") as z:
                z.writestr("promptsuite_shield/__init__.py", "X = 1\n")
                z.writestr("promptsuite_shield-1.0.dist-info/METADATA", "m")
            self.assertEqual(list(inst.expected_files(whl, "shield")), ["__init__.py"])

    def test_repair_reinstalls_only_broken_then_rewrites_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = self.make_pkg(root, "shield")
            site = root / "site" / "promptsuite_shield"
            site.mkdir(parents=True)
            (site / "__init__.py").write_text("tampered")
            (site / "planted.py").write_text("evil")
            rec = Recorder()
            with mock.patch.object(inst, "installed_dir", return_value=site), \
                    mock.patch.object(inst, "is_installed", return_value=True):
                rc = inst.do_repair(["shield"], src.parent, "pip", ["claude"], dry_run=False, runner=rec, out=lambda *_: None)
            self.assertEqual(rc, 0)
            self.assertFalse((site / "planted.py").exists())
            cmds = [" ".join(c[1:]) for c in rec.calls]
            self.assertTrue(any("pip install" in c and "--force-reinstall" in c for c in cmds), cmds)
            self.assertIn("-m promptsuite_shield uninstall --claude", cmds)
            self.assertEqual(cmds[-1], "-m promptsuite init --apply --claude")

    def test_repair_clean_install_only_rewrites_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = self.make_pkg(root, "shield")
            site = root / "site" / "promptsuite_shield"
            site.mkdir(parents=True)
            (site / "__init__.py").write_text("X = 1\n")
            rec = Recorder()
            with mock.patch.object(inst, "installed_dir", return_value=site), \
                    mock.patch.object(inst, "is_installed", return_value=True):
                inst.do_repair(["shield"], src.parent, "pip", ["claude", "copilot"], dry_run=False, runner=rec, out=lambda *_: None)
            self.assertFalse(any("pip" in c and "install" in c for c in (" ".join(x) for x in rec.calls)))
            self.assertIn(["-m", "promptsuite", "init", "--apply"], [c[1:] for c in rec.calls])


class PrerequisiteTests(unittest.TestCase):
    def test_all_present_passes(self) -> None:
        rows, ok = inst.check_prerequisites(pip_ok=lambda: True, which=lambda _: "/bin/uv")
        self.assertTrue(ok)
        self.assertEqual([r[1] for r in rows], ["OK", "OK", "OK"])

    def test_missing_pip_fails_with_link(self) -> None:
        rows, ok = inst.check_prerequisites(pip_ok=lambda: False, which=lambda _: None)
        self.assertFalse(ok)
        pip = next(r for r in rows if r[0] == "pip")
        self.assertEqual(pip[1], "FAIL")
        self.assertEqual(pip[3], inst.PREREQ_LINKS["pip"])

    def test_missing_uv_is_optional_not_a_failure(self) -> None:
        rows, ok = inst.check_prerequisites(pip_ok=lambda: True, which=lambda _: None)
        self.assertTrue(ok)
        uv = next(r for r in rows if r[0] == "uv")
        self.assertEqual(uv[1], "optional")
        self.assertIn("pip", uv[2])

    def test_old_python_fails(self) -> None:
        with mock.patch.object(inst, "sys") as fake_sys:
            fake_sys.version_info = (3, 9, 0)
            fake_sys.version = "3.9.0 (x)"
            rows, ok = inst.check_prerequisites(pip_ok=lambda: True, which=lambda _: "/bin/uv")
        self.assertFalse(ok)
        self.assertEqual(rows[0][1], "FAIL")

    def test_print_shows_install_link_only_for_problems(self) -> None:
        lines: list[str] = []
        inst.print_prerequisites([("Python", "OK", "3.14", "L1"), ("pip", "FAIL", "no", "L2")], out=lines.append)
        text = "\n".join(lines)
        self.assertIn("OK       Python", text)
        self.assertIn("install: L2", text)
        self.assertNotIn("L1", text)

    def test_check_flag_exits_without_installing(self) -> None:
        with mock.patch.object(inst, "check_prerequisites", return_value=([], True)), \
                mock.patch.object(inst, "print_prerequisites"), \
                mock.patch.object(inst, "run") as run, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(inst.main(["--check"]), 0)
        run.assert_not_called()

    def test_failed_prerequisites_stop_before_any_change(self) -> None:
        with mock.patch.object(inst, "check_prerequisites", return_value=([], False)), \
                mock.patch.object(inst, "print_prerequisites"), \
                mock.patch.object(inst, "run") as run, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(inst.main(["--yes"]), 1)
        run.assert_not_called()
        self.assertIn("Nothing changed", out.getvalue())


@unittest.skipIf(os.name == "nt", "POSIX file modes only")
class FileModeWarningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.claude = self.root / "claude"
        self.copilot = self.root / "copilot"
        self.data = self.root / "data"
        for folder in (self.claude, self.copilot / "hooks", self.data):
            folder.mkdir(parents=True)
        self.env = {"CLAUDE_CONFIG_DIR": str(self.claude), "COPILOT_HOME": str(self.copilot), "XDG_DATA_HOME": str(self.data)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _warnings(self) -> list[str]:
        return inst.file_mode_warnings(self.env)

    def test_private_files_have_no_warnings(self) -> None:
        settings = self.claude / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        os.chmod(settings, 0o600)
        folder = self.data / "promptsuite-shield"
        folder.mkdir()
        os.chmod(folder, 0o700)
        self.assertEqual(self._warnings(), [])

    def test_group_or_world_writable_hook_settings_are_warned(self) -> None:
        settings = self.claude / "settings.json"
        settings.write_text("{}", encoding="utf-8")
        os.chmod(settings, 0o664)
        hook = self.copilot / "hooks" / "promptsuite_shield.json"
        hook.write_text("{}", encoding="utf-8")
        os.chmod(hook, 0o666)
        warnings = self._warnings()
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("writable by other accounts" in w for w in warnings))

    def test_world_readable_data_folder_is_warned(self) -> None:
        folder = self.data / "promptsuite-telemetry"
        folder.mkdir()
        os.chmod(folder, 0o755)
        warnings = self._warnings()
        self.assertEqual(len(warnings), 1)
        self.assertIn("readable by other accounts", warnings[0])
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o755)  # never changes a mode

    def test_missing_paths_are_ignored(self) -> None:
        self.assertEqual(self._warnings(), [])
