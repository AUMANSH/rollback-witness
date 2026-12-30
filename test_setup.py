"""Offline tests for the installation and CLI paths."""
import contextlib
import hashlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import setup_checks as setup


class SetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_install_two_files_in_an_unrelated_project(self):
        self.assertEqual(setup.install(self.root), 2)
        self.assertEqual(setup.install(self.root), 0)
        self.assertEqual({p.relative_to(self.root).as_posix() for p in self.root.rglob("*")
                          if p.is_file()}, set(setup.FILES))
        proc = subprocess.run([sys.executable, "-I", "-B", "checks/witness.py", "--all", "--ci"],
                              cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, b"", b""))

    def test_no_partial_copy_over_existing_checker(self):
        target = self.root / "checks/witness.py"
        target.parent.mkdir()
        target.write_bytes(b"custom check")
        with self.assertRaisesRegex(ValueError, "Merge it manually"):
            setup.install(self.root)
        self.assertEqual(target.read_bytes(), b"custom check")
        self.assertFalse((self.root / ".chainguard").exists())

    def test_existing_config_is_preserved(self):
        path = self.root / ".chainguard/ci.yaml"
        path.parent.mkdir()
        path.write_text("my other job")
        with self.assertRaisesRegex(ValueError, "already exists"):
            setup.install(self.root)
        self.assertEqual(path.read_text(), "my other job")
        self.assertFalse((self.root / "checks").exists())

    def test_platform_resolution(self):
        for osname, cpu, name in [
                ("Windows", "AMD64", "chainctl_windows_x86_64.exe"),
                ("Linux", "aarch64", "chainctl_linux_arm64"),
                ("Darwin", "arm64", "chainctl_darwin_arm64")]:
            digest = "c" * 64
            idx = f"{digest}  {name}.zip\n{digest}  {name}\n"
            self.assertEqual(setup.release(idx, osname, cpu), (name, digest))
            with self.assertRaises(ValueError):
                setup.release(idx + idx, osname, cpu)
        with self.assertRaises(ValueError):
            setup.release("a" * 64 + "  ../chainctl_linux_x86_64", "Linux", "x86_64")

    def test_invalid_checksum_never_executes(self):
        digest = hashlib.sha256(b"expected").hexdigest()
        idx = f"{digest}  chainctl_linux_x86_64".encode()
        with patch.object(setup.platform, "system", return_value="Linux"), \
             patch.object(setup.platform, "machine", return_value="x86_64"), \
             patch.object(setup.urllib.request, "urlopen", side_effect=[io.BytesIO(idx), io.BytesIO(b"bad")]), \
             patch.object(setup.shutil, "which", side_effect=lambda name: name if name == "git" else None), \
             patch.object(setup.subprocess, "run") as run, \
             contextlib.redirect_stderr(io.StringIO()) as errors, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(setup.main(["validate"]), 2)
            run.assert_not_called()
            self.assertIn("checksum mismatch", errors.getvalue())

    def test_missing_git_uses_session_path_and_restores_it_on_failure(self):
        git_dir = self.root / ".cache/codex-runtimes/codex-primary-runtime/dependencies/native/git/cmd"
        git_dir.mkdir(parents=True)
        (git_dir / "git.exe").touch()
        with patch.dict(os.environ, {"PATH": "unrelated", "ProgramFiles": "", "LOCALAPPDATA": ""}), \
             patch.object(setup.shutil, "which", return_value=None), \
             patch.object(setup.sys, "platform", "win32"), \
             patch.object(Path, "home", return_value=self.root), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with setup.git_path():
                    self.assertEqual(os.environ["PATH"], str(git_dir) + os.pathsep + "unrelated")
                    raise RuntimeError("interrupted")
            self.assertEqual(os.environ["PATH"], "unrelated")

    @staticmethod
    def sharing_error():
        exc = PermissionError("CLI is still in use")
        exc.winerror = 32
        return exc

    def test_windows_cli_cleanup_retries_only_the_cleanup(self):
        with patch.object(setup.shutil, "which", side_effect=lambda n: "git" if n == "git" else None), \
             patch.object(setup.tempfile, "TemporaryDirectory") as create, \
             patch.object(setup, "download", return_value=Path("chainctl.exe")) as download, \
             patch.object(setup.subprocess, "run") as run, patch.object(setup.time, "sleep") as sleep:
            cleanup = create.return_value.cleanup
            cleanup.side_effect = [self.sharing_error(), self.sharing_error(), None]
            self.assertEqual(setup.main(["validate"]), 0)
            self.assertEqual(cleanup.call_count, 3)
            self.assertEqual(sleep.call_count, 2)
            download.assert_called_once()
            run.assert_called_once()

    def test_persistent_lock_is_reported_and_retry_is_bounded(self):
        folder = unittest.mock.Mock()
        folder.cleanup.side_effect = self.sharing_error()
        with patch.object(setup.time, "sleep") as pause, self.assertRaises(PermissionError):
            setup.cleanup_cli(folder)
        self.assertEqual(folder.cleanup.call_count, 6)
        self.assertEqual(pause.call_count, 5)

    def test_cleanup_does_not_swallow_other_errors(self):
        folder = unittest.mock.Mock()
        folder.cleanup.side_effect = PermissionError("Access denied")
        with patch.object(setup.time, "sleep") as pause, self.assertRaises(PermissionError):
            setup.cleanup_cli(folder)
        pause.assert_not_called()
        folder.cleanup.assert_called_once()

    def test_validation_never_logs_in(self):
        with patch.object(setup, "cli", return_value=contextlib.nullcontext("chainctl")), \
             patch.object(setup.subprocess, "run") as run:
            self.assertEqual(setup.main(["validate"]), 0)
            run.assert_called_once_with(["chainctl", "checks", "validate", "."],
                                        cwd=setup.HERE, check=True)

    def test_enrollment_is_interactive_and_scoped(self):
        with patch.object(setup, "cli", return_value=contextlib.nullcontext("chainctl")), \
             patch.object(setup.subprocess, "run") as run, \
             patch.object(setup.sys.stdin, "isatty", return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(setup.main(["activate", "my-team"]), 0)
            self.assertEqual([call.args[0] for call in run.call_args_list], [
                ["chainctl", "checks", "validate", "."],
                ["chainctl", "develop", "init", "--parent", "my-team"]])


if __name__ == "__main__":
    unittest.main()
