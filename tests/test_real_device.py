"""Optional real-device integration tests.

These tests are skipped unless ``PROOTADB_REAL_DEVICE=1`` is set and an
authorized Android device is already connected (see README "Testing").
They exercise the real CLI against real ADB and a real device; they are not
run by the default unit test suite.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from tests.helpers import FIXTURE_APK, REPO_ROOT

REAL = os.environ.get("PROOTADB_REAL_DEVICE") == "1"


def run_cli(*args, timeout=240):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PROOTADB_NO_LOG", "1")
    return subprocess.run(
        [sys.executable, "-m", "prootadb", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@unittest.skipUnless(REAL, "Real-device tests require PROOTADB_REAL_DEVICE=1 and an authorized device")
class RealDeviceTests(unittest.TestCase):
    def test_doctor_and_devices(self):
        doctor = run_cli("doctor", "--json")
        self.assertEqual(doctor.returncode, 0, msg=doctor.stderr)
        payload = json.loads(doctor.stdout)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["adb"]["found"])
        self.assertIn(payload["status"], ("ok", "degraded"))
        devices = run_cli("devices", "--json")
        self.assertEqual(devices.returncode, 0, msg=devices.stderr)
        listed = json.loads(devices.stdout)
        self.assertTrue(listed["success"])
        self.assertGreaterEqual(listed["count"], 1)
        self.assertTrue(any(d["state"] == "device" for d in listed["devices"]))

    def test_inspect_fixture_apk(self):
        inspect = run_cli("inspect", str(FIXTURE_APK), "--json")
        if inspect.returncode == 23:
            self.skipTest("APK inspection tools are not available on this machine")
        self.assertEqual(inspect.returncode, 0, msg=inspect.stderr)
        payload = json.loads(inspect.stdout)
        self.assertEqual(payload["apk"]["package_name"], "com.example.prootadb.demo")

    def test_install_launch_logs_restart_uninstall(self):
        apk = os.environ.get("PROOTADB_REAL_APK")
        if not apk:
            self.skipTest("Set PROOTADB_REAL_APK to an installable APK path for install/launch/logs tests")
        package = os.environ.get("PROOTADB_REAL_PACKAGE", "com.example.prootadb.demo")
        devices = json.loads(run_cli("devices", "--json").stdout)
        authorized = [d["serial"] for d in devices["devices"] if d["state"] == "device"]
        if len(authorized) != 1:
            self.skipTest("Real-device install test requires exactly one authorized device")
        serial = authorized[0]

        install = run_cli("install", apk, "--device", serial, "--json")
        self.assertEqual(install.returncode, 0, msg=install.stdout + install.stderr)
        installed = json.loads(install.stdout)
        self.assertTrue(installed["success"])
        self.assertTrue(installed["verified"])
        self.assertEqual(installed["package_name"], package)

        launch = run_cli("launch", package, "--device", serial, "--json")
        self.assertEqual(launch.returncode, 0, msg=launch.stdout + launch.stderr)
        launched = json.loads(launch.stdout)
        self.assertTrue(launched["verified_runtime"])
        self.assertTrue(launched["running"])

        logs = run_cli("logs", "--package", package, "--lines", "50", "--device", serial, "--json")
        self.assertEqual(logs.returncode, 0, msg=logs.stderr)
        log_payload = json.loads(logs.stdout)
        self.assertTrue(log_payload["success"])
        self.assertIn("lines", log_payload)

        restart = run_cli("restart", package, "--device", serial, "--json")
        self.assertEqual(restart.returncode, 0, msg=restart.stdout + restart.stderr)
        self.assertTrue(json.loads(restart.stdout)["launch"]["verified_runtime"])

        info = run_cli("info", package, "--device", serial, "--json")
        self.assertEqual(info.returncode, 0, msg=info.stderr)
        self.assertEqual(json.loads(info.stdout)["package"], package)

        stop = run_cli("stop", package, "--device", serial, "--json")
        self.assertEqual(stop.returncode, 0, msg=stop.stdout + stop.stderr)
        self.assertTrue(json.loads(stop.stdout)["stopped"])

        uninstall = run_cli("uninstall", package, "--device", serial, "--json")
        self.assertEqual(uninstall.returncode, 0, msg=uninstall.stdout + uninstall.stderr)
        self.assertTrue(json.loads(uninstall.stdout)["verified"])


if __name__ == "__main__":
    unittest.main()
