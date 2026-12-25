"""CLI parsing, JSON envelopes, exit codes, and stream separation tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeAdb, REPO_ROOT, dev, result, run_main


class CliSubprocessTests(unittest.TestCase):
    def _run(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PROOTADB_NO_LOG"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "prootadb", *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    def test_version(self):
        proc = self._run("--version")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("PRootADB 1.0.0", proc.stdout)
        self.assertIn("Roman-AI-Labs", proc.stdout)

    def test_help(self):
        proc = self._run("--help")
        self.assertEqual(proc.returncode, 0)
        for command in ("doctor", "pair", "connect", "install", "launch", "logs", "inspect", "deploy", "agent", "config"):
            self.assertIn(command, proc.stdout)

    def test_subcommand_help(self):
        for command in ("pair", "connect", "install", "logs", "deploy", "agent", "config"):
            proc = self._run(command, "--help")
            self.assertEqual(proc.returncode, 0, msg=command)
            self.assertIn("usage:", proc.stdout)


class CliParsingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_args_prints_help(self):
        rc, out, err = run_main([], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertIn("usage: prootadb", out)
        self.assertEqual(err, "")

    def test_unknown_command_json_error(self):
        rc, out, err = run_main(["frobnicate", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")

    def test_invalid_argument_json_error(self):
        rc, out, err = run_main(["connect", "--port", "notanint", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")
        self.assertIn("--port", payload["error"]["message"])

    def test_missing_subcommand_action_json_error(self):
        rc, out, err = run_main(["agent", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertFalse(payload["success"])

    def test_json_flag_before_and_after_subcommand(self):
        rc1, out1, _ = run_main(["--json", "config", "path"], config_path=self.cfg)
        rc2, out2, _ = run_main(["config", "path", "--json"], config_path=self.cfg)
        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        p1, p2 = json.loads(out1), json.loads(out2)
        self.assertTrue(p1["success"])
        self.assertTrue(p2["success"])
        self.assertEqual(p1["operation"], "config.path")
        self.assertEqual(p1["path"], p2["path"])
        self.assertIsNone(p1["error"])

    def test_explicit_config_path(self):
        custom = Path(self.tmp.name) / "nested" / "custom.json"
        rc, out, _ = run_main(["--config", str(custom), "config", "path", "--json"], config_path=None)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["path"], str(custom))

    def test_verbose_and_quiet_combined(self):
        rc, out, _ = run_main(["-v", "config", "path", "-q", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["success"])


class CliDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"
        self.adb = FakeAdb()

    def tearDown(self):
        self.tmp.cleanup()

    def test_devices_json(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi", "Pixel 8"), dev("emulator-5554", "device", "emulator")]]
        rc, out, err = run_main(["devices", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "devices")
        self.assertIsNone(payload["error"])
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["devices"][0]["serial"], "192.168.1.5:37000")
        self.assertEqual(payload["devices"][0]["transport"], "wifi")
        self.assertEqual(payload["devices"][0]["model"], "Pixel 8")

    def test_devices_human_empty(self):
        self.adb.devices_queue = [[]]
        rc, out, err = run_main(["devices", "--no-color"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertIn("No devices connected.", out)
        self.assertIn("prootadb pair", out)

    def test_error_envelope_for_adb_not_found(self):
        from prootadb.errors import ProotADBError

        def boom(*_args, **_kwargs):
            raise ProotADBError("ADB_NOT_FOUND", "No working ADB executable was found.")

        rc, out, err = run_main(["devices", "--json"], config_path=self.cfg, patches={"prootadb.cli._make_adb": boom})
        self.assertEqual(rc, 3)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["operation"], "devices")
        self.assertEqual(payload["error"]["code"], "ADB_NOT_FOUND")

    def test_json_stdout_stays_clean_with_progress(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi")]]
        self.adb.connect_fn = lambda address: result(out=f"connected to {address}\n")
        rc, out, err = run_main(
            ["connect", "192.168.1.5:37000", "--json", "-v"],
            fake_adb=self.adb,
            config_path=self.cfg,
        )
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["connected"])
        self.assertEqual(payload["address"], "192.168.1.5:37000")
        # Progress messages (if any) went to stderr, never stdout.
        self.assertIn("Connecting to", err)
        self.assertNotIn("Connecting to", out)

    def test_connect_failure_exit_code_and_hint(self):
        self.adb.connect_fn = lambda address: result(out=f"failed to connect to '{address}': Connection refused\n")
        rc, out, err = run_main(["connect", "192.168.1.5:37000", "--attempts", "1", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 12)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "CONNECTION_FAILED")
        self.assertIn("hint", payload["error"])

    def test_keyboard_interrupt(self):
        def interrupt(*_a, **_k):
            raise KeyboardInterrupt()

        rc, out, err = run_main(["devices", "--json"], config_path=self.cfg, patches={"prootadb.cli.cmd_devices": interrupt})
        self.assertEqual(rc, 130)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "INTERRUPTED")

    def test_unexpected_exception_is_structured(self):
        def boom(*_a, **_k):
            raise RuntimeError("kaboom")

        rc, out, err = run_main(["devices", "--json"], config_path=self.cfg, patches={"prootadb.cli.cmd_devices": boom})
        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "GENERAL_ERROR")
        self.assertIn("RuntimeError", payload["error"]["message"])

    def test_doctor_json_envelope(self):
        fake_result = {
            "status": "ok",
            "version": "1.0.0",
            "environment": {},
            "architecture": {"mode": "A", "description": "test", "server_socket": None},
            "adb": {"found": True},
            "server": {"running": True},
            "mdns": {"supported": False},
            "devices": [],
            "saved_devices": [],
            "sdk": {},
            "checks": [],
            "recommendations": [],
        }
        rc, out, err = run_main(
            ["doctor", "--json"],
            config_path=self.cfg,
            patches={"prootadb.cli.run_doctor": lambda **_k: fake_result},
        )
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "doctor")
        self.assertEqual(payload["status"], "ok")
        self.assertIsNone(payload["error"])
        self.assertEqual(err, "")

    def test_quiet_suppresses_progress(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi")]]
        self.adb.connect_fn = lambda address: result(out=f"connected to {address}\n")
        rc, out, err = run_main(["connect", "192.168.1.5:37000", "--json", "-q"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
