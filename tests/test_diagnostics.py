"""Doctor diagnostics tests: environment, ADB, server recovery, SDK, and JSON output."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeAdb, StubToolchain, dev, make_discovery, result, run_main

from prootadb.adb import AdbDiscovery, AdbInfo
from prootadb.diagnostics import render_doctor_human, run_doctor
from prootadb.errors import ProotADBError
from prootadb.output import Output


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"
        self.env = {"PATH": "/usr/bin:/bin", "HOME": self.tmp.name}
        self.adb = FakeAdb()

    def tearDown(self):
        self.tmp.cleanup()

    def run_doctor_with(self, adb=None, discovery=None, toolchain=None, **kwargs):
        adb = adb or self.adb
        discovery = discovery if discovery is not None else make_discovery()
        toolchain = toolchain if toolchain is not None else StubToolchain()
        with mock.patch("prootadb.diagnostics.discover_adb", return_value=discovery), \
             mock.patch("prootadb.diagnostics.AdbClient", side_effect=lambda *a, **k: adb), \
             mock.patch("prootadb.diagnostics.discover_toolchain", return_value=toolchain):
            return run_doctor(config_path=str(self.cfg), env=self.env, **kwargs)

    def checks_by_name(self, result_dict):
        return {c["name"]: c for c in result_dict["checks"]}

    def test_doctor_ok_with_connected_device(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi", "Pixel 8")]]
        res = self.run_doctor_with()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["architecture"]["mode"], "A")
        self.assertTrue(res["adb"]["found"])
        self.assertEqual(res["adb"]["path"], "/fake/adb")
        self.assertEqual(res["adb"]["version"], "1.0.41-test")
        self.assertTrue(res["server"]["running"])
        self.assertFalse(res["server"]["started_by_doctor"])
        self.assertFalse(res["mdns"]["supported"])
        self.assertEqual(len(res["devices"]), 1)
        self.assertEqual(res["devices"][0]["serial"], "192.168.1.5:37000")
        self.assertTrue(res["sdk"]["inspect_available"])
        self.assertEqual(res["sdk"]["metadata_tool"], "aapt2")
        self.assertEqual(res["recommendations"], [])
        checks = self.checks_by_name(res)
        for name in ("python", "environment", "config", "server_socket", "adb", "adb_version", "server", "mdns", "devices", "sdk", "apk_metadata", "apksigner", "java", "deploy"):
            self.assertIn(name, checks)
        self.assertEqual(checks["adb"]["status"], "ok")
        self.assertEqual(checks["server"]["status"], "ok")
        self.assertEqual(checks["devices"]["status"], "ok")
        self.assertEqual(checks["mdns"]["status"], "info")
        self.assertEqual(checks["apk_metadata"]["status"], "ok")
        # JSON-serializable
        json.dumps(res)

    def test_doctor_no_devices_recommends_pairing(self):
        self.adb.devices_queue = [[]]
        res = self.run_doctor_with()
        self.assertEqual(res["status"], "ok")
        checks = self.checks_by_name(res)
        self.assertEqual(checks["devices"]["status"], "info")
        self.assertTrue(any("prootadb pair" in r for r in res["recommendations"]))

    def test_doctor_missing_adb(self):
        rejected = [AdbInfo(path="/usr/bin/adb", source="PATH", runnable=False, error="not found")]
        discovery = AdbDiscovery(selected=None, candidates=rejected, rejected=rejected)
        res = self.run_doctor_with(discovery=discovery)
        self.assertEqual(res["status"], "unusable")
        self.assertFalse(res["adb"]["found"])
        self.assertEqual(res["architecture"]["mode"], "unknown")
        checks = self.checks_by_name(res)
        self.assertEqual(checks["adb"]["status"], "fail")
        self.assertTrue(any("pkg install android-tools" in r for r in res["recommendations"]))

    def test_doctor_explicit_adb_error_is_reported(self):
        with mock.patch("prootadb.diagnostics.discover_adb", side_effect=ProotADBError("ADB_NOT_FOUND", "Configured ADB executable is not runnable: /bad")), \
             mock.patch("prootadb.diagnostics.discover_toolchain", return_value=StubToolchain()):
            res = run_doctor(config_path=str(self.cfg), env=self.env)
        self.assertEqual(res["status"], "unusable")
        self.assertFalse(res["adb"]["found"])
        self.assertEqual(res["adb"]["error"]["code"], "ADB_NOT_FOUND")
        self.assertEqual(self.checks_by_name(res)["adb"]["status"], "fail")

    def test_doctor_unauthorized_device_warns(self):
        self.adb.devices_queue = [[dev("R58M1", "unauthorized", "usb")]]
        res = self.run_doctor_with()
        checks = self.checks_by_name(res)
        self.assertEqual(checks["devices"]["status"], "warn")
        self.assertTrue(any("RSA" in r for r in res["recommendations"]))

    def test_doctor_offline_device_warns(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "offline", "wifi")]]
        res = self.run_doctor_with()
        self.assertEqual(self.checks_by_name(res)["devices"]["status"], "warn")
        self.assertTrue(any("reconnect" in r for r in res["recommendations"]))

    def test_doctor_restarts_server_once(self):
        self.adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "server down"), [dev("192.168.1.5:37000")]]
        res = self.run_doctor_with()
        self.assertTrue(res["server"]["running"])
        self.assertTrue(res["server"]["started_by_doctor"])
        self.assertEqual(len(self.adb.calls_named("start_server")), 1)
        self.assertEqual(res["status"], "ok")

    def test_doctor_server_unrecoverable(self):
        self.adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "server down")]
        self.adb.start_server_error = ProotADBError("ADB_SERVER_FAILED", "cannot start server")
        res = self.run_doctor_with()
        self.assertFalse(res["server"]["running"])
        self.assertIn("cannot start server", res["server"]["error"])
        self.assertEqual(self.checks_by_name(res)["server"]["status"], "fail")
        self.assertEqual(res["status"], "degraded")
        self.assertTrue(any("ADB server" in r for r in res["recommendations"]))

    def test_doctor_mdns_supported(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.adb.mdns_check_result = {"supported": True, "message": "mdns daemon is running"}
        res = self.run_doctor_with()
        self.assertTrue(res["mdns"]["supported"])
        self.assertEqual(self.checks_by_name(res)["mdns"]["status"], "ok")

    def test_doctor_external_loopback_socket_mode_b(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.adb.server_socket_external = True
        self.adb.server_socket = "tcp:127.0.0.1:5037"
        res = self.run_doctor_with(cli_server_socket="tcp:127.0.0.1:5037")
        self.assertEqual(res["architecture"]["mode"], "B")
        self.assertEqual(res["architecture"]["server_socket"], "tcp:127.0.0.1:5037")
        self.assertEqual(self.checks_by_name(res)["server_socket"]["status"], "ok")

    def test_doctor_rejects_non_loopback_socket(self):
        res = self.run_doctor_with(cli_server_socket="tcp:0.0.0.0:5037")
        self.assertEqual(res["status"], "unusable")
        self.assertEqual(self.checks_by_name(res)["server_socket"]["status"], "fail")
        self.assertTrue(any("loopback" in r.lower() for r in res["recommendations"]))
        self.assertEqual(self.adb.calls_named("devices"), [])

    def test_doctor_unsafe_env_socket_rejected(self):
        self.env["ADB_SERVER_SOCKET"] = "tcp:192.168.1.50:5037"
        res = self.run_doctor_with()
        self.assertEqual(self.checks_by_name(res)["server_socket"]["status"], "fail")

    def test_doctor_missing_optional_tools_warns(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        toolchain = StubToolchain(sdk_root=None, metadata_tool=None, apksigner=False, java=False)
        res = self.run_doctor_with(toolchain=toolchain)
        checks = self.checks_by_name(res)
        self.assertEqual(checks["sdk"]["status"], "warn")
        self.assertEqual(checks["apk_metadata"]["status"], "warn")
        self.assertEqual(checks["apksigner"]["status"], "warn")
        self.assertEqual(checks["java"]["status"], "warn")
        self.assertEqual(res["status"], "ok")
        self.assertTrue(any("aapt2" in r for r in res["recommendations"]))
        self.assertTrue(any("Java" in r for r in res["recommendations"]))

    def test_doctor_corrupt_config_reported_not_fatal(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.cfg.write_text("{broken", encoding="utf-8")
        res = self.run_doctor_with()
        checks = self.checks_by_name(res)
        self.assertEqual(checks["config"]["status"], "fail")
        self.assertEqual(res["status"], "degraded")
        self.assertTrue(any("config reset" in r for r in res["recommendations"]))

    def test_doctor_saved_devices_not_connected_recommends_reconnect(self):
        from prootadb.config import Config

        cfg = Config.load(path=str(self.cfg))
        cfg.record_connected("192.168.1.5:37000")
        cfg.save()
        self.adb.devices_queue = [[]]
        res = self.run_doctor_with()
        self.assertEqual(len(res["saved_devices"]), 1)
        self.assertTrue(any("prootadb reconnect" in r for r in res["recommendations"]))

    def test_doctor_human_renderer(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi", "Pixel 8")]]
        res = self.run_doctor_with()
        buf = io.StringIO()
        out = Output(json_mode=False, stdout=buf, stderr=io.StringIO(), color=False)
        render_doctor_human(res, out)
        text = buf.getvalue()
        for section in ("PRootADB doctor", "Environment", "Architecture", "ADB", "Devices", "SDK and tools", "Checks", "192.168.1.5:37000"):
            self.assertIn(section, text)
        self.assertIn("OK", text)

    def test_doctor_cli_json(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi")]]
        patches = {
            "prootadb.diagnostics.discover_adb": lambda **k: make_discovery(),
            "prootadb.diagnostics.AdbClient": lambda *a, **k: self.adb,
            "prootadb.diagnostics.discover_toolchain": lambda **k: StubToolchain(),
        }
        rc, out, err = run_main(["doctor", "--json"], config_path=self.cfg, extra_env={"HOME": self.tmp.name}, patches=patches)
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "doctor")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["devices"][0]["serial"], "192.168.1.5:37000")
        self.assertIsNone(payload["error"])


if __name__ == "__main__":
    unittest.main()
