"""End-to-end tests for scripts/install.sh and scripts/uninstall.sh in a sandbox HOME."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import REPO_ROOT

INSTALL = REPO_ROOT / "scripts" / "install.sh"
UNINSTALL = REPO_ROOT / "scripts" / "uninstall.sh"


class InstallerScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.install_dir = self.home / "share" / "prootadb"
        self.bin_dir = self.home / "bin"
        self.launcher = self.bin_dir / "prootadb"
        self.config_file = self.home / ".config" / "prootadb" / "config.json"
        self.env = {
            "HOME": str(self.home),
            "PATH": "/usr/bin:/bin",
            "PROOTADB_BIN_DIR": str(self.bin_dir),
            "PROOTADB_INSTALL_DIR": str(self.install_dir),
            "PROOTADB_NO_LOG": "1",
            "LC_ALL": "C",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, script: Path, *args, env_extra=None, timeout=150):
        env = dict(self.env)
        env.update(env_extra or {})
        return subprocess.run(
            ["bash", str(script), *args],
            cwd=str(self.home),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def write_sentinel_config(self):
        self.config_file.parent.mkdir(parents=True, exist_ok=True)
        sentinel = '{\n  "version": 1,\n  "connect_attempts": 7\n}\n'
        self.config_file.write_text(sentinel)
        os.chmod(self.config_file, 0o600)
        return sentinel

    def test_clean_install_verify_and_uninstall_preserves_config(self):
        sentinel = self.write_sentinel_config()
        proc = self.run_script(INSTALL)
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("PRootADB 1.0.0 installer", proc.stdout)
        self.assertIn("PRootADB 1.0.0 installed successfully", proc.stdout)
        self.assertIn("Python dependencies: none required", proc.stdout)
        self.assertTrue(self.launcher.is_file())
        self.assertTrue(os.access(self.launcher, os.X_OK))
        manifest = json.loads((self.install_dir / "install.json").read_text())
        self.assertEqual(manifest["name"], "PRootADB")
        self.assertEqual(manifest["version"], "1.0.0")
        self.assertEqual(manifest["author"], "Roman-AI-Labs")
        self.assertEqual(manifest["launcher"], str(self.launcher))
        # Existing configuration is untouched by installation.
        self.assertEqual(self.config_file.read_text(), sentinel)
        # PATH block was added to the created profile because bin_dir was not on PATH.
        profile = (self.home / ".profile").read_text()
        self.assertIn("# >>> prootadb PATH >>>", profile)
        self.assertIn(str(self.bin_dir), profile)

        # Launcher works from any directory.
        version = subprocess.run([str(self.launcher), "--version"], cwd="/", capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(version.returncode, 0, msg=version.stderr)
        self.assertIn("PRootADB 1.0.0", version.stdout)
        self.assertIn("Roman-AI-Labs", version.stdout)
        help_proc = subprocess.run([str(self.launcher), "--help"], cwd="/", capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(help_proc.returncode, 0)
        for command in ("doctor", "pair", "connect", "install", "launch", "logs", "deploy", "agent"):
            self.assertIn(command, help_proc.stdout)
        doctor = subprocess.run([str(self.launcher), "doctor", "--json"], cwd="/", capture_output=True, text=True, env=self.env, timeout=90)
        self.assertEqual(doctor.returncode, 0, msg=doctor.stderr)
        payload = json.loads(doctor.stdout)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "doctor")
        self.assertIsNone(payload["error"])

        # Uninstall removes launcher, package, and PATH block; config stays.
        uninstall = self.run_script(UNINSTALL)
        self.assertEqual(uninstall.returncode, 0, msg=uninstall.stdout + uninstall.stderr)
        self.assertIn("PRootADB was uninstalled.", uninstall.stdout)
        self.assertFalse(self.launcher.exists())
        self.assertFalse(self.install_dir.exists())
        self.assertFalse((self.home / ".profile").exists())
        self.assertEqual(self.config_file.read_text(), sentinel)

    def test_install_is_repeatable_and_preserves_existing_profile(self):
        (self.home / ".bashrc").write_text("# my bashrc\nexport FOO=bar\n")
        first = self.run_script(INSTALL)
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        second = self.run_script(INSTALL)
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        bashrc = (self.home / ".bashrc").read_text()
        self.assertEqual(bashrc.count("# >>> prootadb PATH >>>"), 1)
        self.assertIn("export FOO=bar", bashrc)
        self.assertTrue((self.install_dir / "install.json").is_file())
        uninstall = self.run_script(UNINSTALL)
        self.assertEqual(uninstall.returncode, 0, msg=uninstall.stderr)
        self.assertNotIn("prootadb PATH", (self.home / ".bashrc").read_text())
        self.assertIn("export FOO=bar", (self.home / ".bashrc").read_text())
        self.assertFalse(self.launcher.exists())

    def test_uninstall_purge_removes_config_and_logs(self):
        self.assertEqual(self.run_script(INSTALL).returncode, 0)
        self.write_sentinel_config()
        state_dir = self.home / ".local" / "state" / "prootadb"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "dummy.log").write_text("log")
        proc = self.run_script(UNINSTALL, "--purge")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Purged configuration", proc.stdout)
        self.assertFalse(self.config_file.parent.exists())
        self.assertFalse(state_dir.exists())
        self.assertFalse(self.install_dir.exists())

    def test_uninstall_without_install_is_harmless(self):
        proc = self.run_script(UNINSTALL)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Nothing was uninstalled", proc.stdout)

    def test_install_refuses_to_overwrite_foreign_launcher(self):
        self.bin_dir.mkdir(parents=True)
        self.launcher.write_text("#!/bin/sh\necho 'unrelated tool'\n")
        proc = self.run_script(INSTALL)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Refusing to overwrite existing file not owned by PRootADB", proc.stderr)
        self.assertEqual(self.launcher.read_text(), "#!/bin/sh\necho 'unrelated tool'\n")
        self.assertFalse((self.install_dir / "prootadb").exists())

    def test_install_refuses_to_overwrite_foreign_install_dir(self):
        self.install_dir.mkdir(parents=True)
        (self.install_dir / "other.txt").write_text("keep me")
        proc = self.run_script(INSTALL)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Refusing to overwrite non-PRootADB files", proc.stderr)
        self.assertEqual((self.install_dir / "other.txt").read_text(), "keep me")
        self.assertFalse(self.launcher.exists())

    def test_uninstall_refuses_to_remove_foreign_launcher(self):
        self.assertEqual(self.run_script(INSTALL).returncode, 0)
        self.launcher.write_text("#!/bin/sh\necho replaced by user\n")
        proc = self.run_script(UNINSTALL)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Refusing to remove", proc.stderr)
        self.assertTrue(self.launcher.exists())
        self.assertEqual(self.launcher.read_text(), "#!/bin/sh\necho replaced by user\n")
        self.assertFalse(self.install_dir.exists())

    def test_scripts_are_syntax_valid_and_helpful(self):
        help_proc = self.run_script(UNINSTALL, "--help")
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("--purge", help_proc.stdout)
        bad = self.run_script(UNINSTALL, "--bogus")
        self.assertEqual(bad.returncode, 2)


if __name__ == "__main__":
    unittest.main()
