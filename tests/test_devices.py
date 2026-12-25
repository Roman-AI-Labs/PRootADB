"""Device parsing and deterministic device selection tests."""

from __future__ import annotations

import unittest

from tests.helpers import FakeAdb, dev

from prootadb.devices import parse_devices, safe_devices, select_device, transport_for
from prootadb.errors import ProotADBError

SAMPLE = """* daemon not running; starting now at tcp:5037
* daemon started successfully
List of devices attached
192.168.1.50:37001      device product:panther model:Pixel_7 device:panther transport_id:1
emulator-5554           device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64a transport_id:2
R58M12345AB             unauthorized usb:1-1 transport_id:3
192.168.1.60:5555       offline transport_id:4
????????????            no permissions (user in plugdev group; are your udev rules wrong?); see [http://developer.android.com/tools/device.html] usb:1-2 transport_id:5
192.168.1.70:41235      authorizing transport_id:6

"""


class ParseDevicesTests(unittest.TestCase):
    def test_parse_long_output(self):
        devices = parse_devices(SAMPLE)
        self.assertEqual(len(devices), 6)
        wifi = devices[0]
        self.assertEqual(wifi.serial, "192.168.1.50:37001")
        self.assertEqual(wifi.state, "device")
        self.assertEqual(wifi.transport, "wifi")
        self.assertEqual(wifi.model, "Pixel_7")
        self.assertEqual(wifi.product, "panther")
        self.assertEqual(wifi.device, "panther")
        self.assertEqual(wifi.transport_id, "1")

        emulator = devices[1]
        self.assertEqual(emulator.transport, "emulator")

        usb = devices[2]
        self.assertEqual(usb.serial, "R58M12345AB")
        self.assertEqual(usb.state, "unauthorized")
        self.assertEqual(usb.transport, "usb")
        self.assertEqual(usb.usb, "1-1")

        self.assertEqual(devices[3].state, "offline")
        self.assertEqual(devices[3].transport, "wifi")
        self.assertEqual(devices[4].state, "no permissions")
        self.assertEqual(devices[5].state, "authorizing")

    def test_parse_short_output_without_props(self):
        devices = parse_devices("List of devices attached\n192.168.1.5:5555\tdevice\nemulator-5554\tdevice\n")
        self.assertEqual([d.serial for d in devices], ["192.168.1.5:5555", "emulator-5554"])
        self.assertEqual(devices[0].transport, "wifi")
        self.assertEqual(devices[1].transport, "emulator")

    def test_parse_empty_and_noise(self):
        self.assertEqual(parse_devices("List of devices attached\n\n"), [])
        self.assertEqual(parse_devices("adb server version (41) doesn't match this client (40); killing...\n"), [])
        self.assertEqual(parse_devices(""), [])

    def test_transport_detection(self):
        self.assertEqual(transport_for("192.168.1.5:5555"), "wifi")
        self.assertEqual(transport_for("adb-abc._adb-tls-connect._tcp"), "wifi")
        self.assertEqual(transport_for("emulator-5554"), "emulator")
        self.assertEqual(transport_for("R58M12345AB", {"usb": "1-1"}), "usb")
        self.assertEqual(transport_for("R58M12345AB"), "unknown")


class SelectDeviceTests(unittest.TestCase):
    def test_single_authorized_selected(self):
        chosen = select_device([dev("wifi:1", "device", "wifi"), dev("usb1", "unauthorized", "usb")])
        self.assertEqual(chosen.serial, "wifi:1")

    def test_explicit_serial_selected(self):
        chosen = select_device([dev("a:1"), dev("b:2")], serial="b:2")
        self.assertEqual(chosen.serial, "b:2")

    def test_multiple_devices_never_silently_selected(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1"), dev("b:2")])
        err = ctx.exception
        self.assertEqual(err.code, "MULTIPLE_DEVICES")
        self.assertEqual(len(err.details["devices"]), 2)
        self.assertIn("--device", err.hint)

    def test_explicit_unknown_serial(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1")], serial="missing")
        self.assertEqual(ctx.exception.code, "DEVICE_NOT_FOUND")
        self.assertEqual(ctx.exception.details["requested"], "missing")

    def test_explicit_unauthorized(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1", "unauthorized")], serial="a:1")
        self.assertEqual(ctx.exception.code, "DEVICE_UNAUTHORIZED")

    def test_explicit_offline(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1", "offline")], serial="a:1")
        self.assertEqual(ctx.exception.code, "DEVICE_OFFLINE")

    def test_no_devices(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([])
        self.assertEqual(ctx.exception.code, "DEVICE_NOT_FOUND")
        self.assertIn("prootadb pair", ctx.exception.hint)

    def test_only_unauthorized(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1", "unauthorized")])
        self.assertEqual(ctx.exception.code, "DEVICE_UNAUTHORIZED")
        self.assertIn("RSA", ctx.exception.hint)

    def test_only_offline(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("a:1", "offline"), dev("b:2", "authorizing")])
        self.assertEqual(ctx.exception.code, "DEVICE_OFFLINE")

    def test_no_authorized_but_recovery_state(self):
        with self.assertRaises(ProotADBError) as ctx:
            select_device([dev("abc", "recovery", "usb")])
        self.assertEqual(ctx.exception.code, "DEVICE_NOT_FOUND")


class SafeDevicesTests(unittest.TestCase):
    def test_restarts_server_once_on_failure(self):
        adb = FakeAdb()
        adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "server down"), [dev("a:1")]]
        devices = safe_devices(adb)
        self.assertEqual([d.serial for d in devices], ["a:1"])
        self.assertEqual(len(adb.calls_named("start_server")), 1)
        self.assertEqual(len(adb.calls_named("devices")), 2)

    def test_second_failure_propagates(self):
        adb = FakeAdb()
        adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "server down")]
        adb.start_server_error = ProotADBError("ADB_SERVER_FAILED", "cannot start")
        with self.assertRaises(ProotADBError) as ctx:
            safe_devices(adb)
        self.assertEqual(ctx.exception.code, "ADB_SERVER_FAILED")
        self.assertEqual(len(adb.calls_named("start_server")), 1)


if __name__ == "__main__":
    unittest.main()
