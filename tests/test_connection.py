"""Connection manager, bounded recovery, backoff, and status tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.helpers import FakeAdb, dev, result

from prootadb.config import Config
from prootadb.connection import ConnectionManager, classify_connect_result
from prootadb.errors import ProotADBError


class ConnectClassificationTests(unittest.TestCase):
    def test_classification(self):
        cases = [
            ("connected to 192.168.1.5:37000", 0, "connected"),
            ("already connected to 192.168.1.5:37000", 0, "connected"),
            ("failed to connect to '192.168.1.5:37000': Connection refused", 0, "refused"),
            ("cannot connect to 192.168.1.5:37000: Connection refused", 0, "refused"),
            ("failed to authenticate to 192.168.1.5:37000", 0, "auth_failed"),
            ("failed to connect to '192.168.1.5:37000': No route to host", 0, "unreachable"),
            ("failed to connect to '192.168.1.5:37000'", 0, "failed"),
            ("cannot connect to daemon at tcp:5037: Connection refused", 1, "server_error"),
            ("something unexpected", 1, "failed"),
        ]
        for output, rc, expected in cases:
            kind, _message = classify_connect_result(result(rc=rc, out=output + "\n"))
            self.assertEqual(kind, expected, msg=output)
        kind, _ = classify_connect_result(result(timed_out=True))
        self.assertEqual(kind, "timeout")


class ConnectionManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.config = Config.load(path=str(self.cfg_path))
        self.adb = FakeAdb()
        self.sleeps = []

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self, **kwargs):
        options = dict(
            config=self.config,
            sleep_fn=self.sleeps.append,
            poll_interval=0.0,
            poll_attempts=2,
            backoff_base=0.8,
            backoff_max=6.0,
        )
        options.update(kwargs)
        return ConnectionManager(self.adb, **options)

    def test_connect_success_and_record(self):
        self.adb.devices_queue = [[], [dev("192.168.1.5:37000", "device", "wifi")]]
        self.adb.connect_fn = lambda address: result(out=f"connected to {address}\n")
        res = self.manager().connect(address="192.168.1.5:37000")
        self.assertEqual(res.state, "device")
        self.assertEqual(res.attempts, 1)
        self.assertEqual(res.address, "192.168.1.5:37000")
        self.assertEqual(res.discovered_by, "explicit")
        self.assertEqual(self.adb.calls_named("connect")[0][1], "192.168.1.5:37000")
        saved = self.config.saved_devices()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["address"], "192.168.1.5:37000")
        self.assertEqual(saved[0]["last_state"], "device")
        self.assertTrue(self.cfg_path.exists())

    def test_connect_via_host_and_port(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        res = self.manager().connect(host="192.168.1.5", port=37000)
        self.assertEqual(res.address, "192.168.1.5:37000")
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect(host="192.168.1.5")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        with self.assertRaises(ProotADBError) as ctx2:
            self.manager().connect(address="192.168.1.5:37000", host="192.168.1.5", port=37000)
        self.assertEqual(ctx2.exception.code, "INVALID_ARGUMENT")

    def test_unauthorized_device_stops_without_retry(self):
        self.adb.devices_queue = [[], [dev("192.168.1.5:37000", "unauthorized", "wifi")]]
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "DEVICE_UNAUTHORIZED")
        self.assertEqual(len(self.adb.calls_named("connect")), 1)
        self.assertEqual(self.sleeps, [])
        self.assertEqual(self.config.saved_devices(), [])

    def test_authentication_failure_stops_without_retry(self):
        self.adb.connect_fn = lambda address: result(out=f"failed to authenticate to {address}\n")
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "DEVICE_UNAUTHORIZED")
        self.assertIn("pair again", ctx.exception.hint)
        self.assertEqual(len(self.adb.calls_named("connect")), 1)
        self.assertEqual(self.sleeps, [])

    def test_bounded_retries_with_exponential_backoff(self):
        self.adb.connect_fn = lambda address: result(out=f"failed to connect to '{address}': Connection refused\n")
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=3).connect(address="192.168.1.5:37000")
        err = ctx.exception
        self.assertEqual(err.code, "CONNECTION_FAILED")
        self.assertEqual(len(self.adb.calls_named("connect")), 3)
        self.assertEqual(err.details["attempts"], 3)
        self.assertEqual(self.sleeps, [0.8, 1.6])
        self.assertEqual(err.details["candidates"][0]["kind"], "refused")
        self.assertIn("connection port", err.hint)
        self.assertIn("changed", err.hint)

    def test_backoff_is_capped(self):
        self.adb.connect_fn = lambda address: result(out="failed to connect: Connection refused\n")
        with self.assertRaises(ProotADBError):
            self.manager(attempts=5, backoff_base=2.0, backoff_max=5.0).connect(address="192.168.1.5:37000")
        self.assertEqual(self.sleeps, [2.0, 4.0, 5.0, 5.0])

    def test_timeout_is_retried_and_reported(self):
        self.adb.connect_fn = lambda address: result(timed_out=True)
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=2).connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "CONNECTION_FAILED")
        self.assertEqual(ctx.exception.details["candidates"][0]["kind"], "timeout")
        self.assertEqual(len(self.adb.calls_named("connect")), 2)

    def test_stale_offline_record_is_disconnected_and_retried(self):
        self.adb.devices_queue = [[], [dev("192.168.1.5:37000", "offline", "wifi")], [dev("192.168.1.5:37000", "device", "wifi")]]
        res = self.manager(attempts=3).connect(address="192.168.1.5:37000")
        self.assertEqual(res.attempts, 2)
        self.assertEqual(len(self.adb.calls_named("disconnect")), 1)
        self.assertEqual(self.adb.calls_named("disconnect")[0][1], "192.168.1.5:37000")
        self.assertEqual(res.state, "device")
        self.assertEqual(self.sleeps, [0.8])
        # The device was never re-paired or had its key removed.
        self.assertEqual(self.adb.calls_named("pair"), [])

    def test_stale_offline_record_exhausts_bounded_attempts(self):
        self.adb.devices_queue = [[], [dev("192.168.1.5:37000", "offline", "wifi")]]
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=2).connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "CONNECTION_FAILED")
        self.assertEqual(ctx.exception.details["candidates"][0]["kind"], "offline")
        self.assertEqual(len(self.adb.calls_named("disconnect")), 2)

    def test_connected_but_not_listed_fails_after_retries(self):
        self.adb.devices_queue = [[]]
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=2).connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "CONNECTION_FAILED")
        self.assertEqual(ctx.exception.details["candidates"][0]["kind"], "not_listed")
        self.assertEqual(len(self.adb.calls_named("connect")), 2)

    def test_server_failure_recovered_once_at_start(self):
        self.adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "down"), [], [dev("192.168.1.5:37000")]]
        res = self.manager().connect(address="192.168.1.5:37000")
        self.assertEqual(res.state, "device")
        self.assertEqual(len(self.adb.calls_named("start_server")), 1)

    def test_server_failure_during_connect_recovered_once(self):
        responses = [
            result(out="cannot connect to daemon at tcp:5037: Connection refused\n", rc=1),
            result(out="connected to 192.168.1.5:37000\n"),
        ]
        self.adb.connect_fn = lambda address: responses.pop(0) if responses else result(out="connected to 192.168.1.5:37000\n")
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        res = self.manager(attempts=2).connect(address="192.168.1.5:37000")
        self.assertEqual(res.state, "device")
        self.assertEqual(len(self.adb.calls_named("start_server")), 1)
        self.assertEqual(res.attempts, 2)

    def test_server_failure_not_retried_forever(self):
        self.adb.connect_fn = lambda address: result(out="cannot connect to daemon at tcp:5037: Connection refused\n", rc=1)
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=4).connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "ADB_SERVER_FAILED")
        self.assertEqual(len(self.adb.calls_named("start_server")), 1)
        self.assertLessEqual(len(self.adb.calls_named("connect")), 4)

    def test_external_server_socket_is_not_auto_started(self):
        self.adb.server_socket_external = True
        self.adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "down")]
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect(address="192.168.1.5:37000")
        self.assertEqual(ctx.exception.code, "ADB_SERVER_FAILED")
        self.assertEqual(self.adb.calls_named("start_server"), [])

    def test_pairing_required_when_no_saved_and_mdns_unsupported(self):
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect()
        err = ctx.exception
        self.assertEqual(err.code, "PAIRING_REQUIRED")
        self.assertIn("mDNS discovery is unavailable", err.message)
        self.assertIn("PAIRING_PORT", err.hint)
        self.assertEqual(self.adb.calls_named("connect"), [])

    def test_pairing_required_when_mdns_supported_but_empty(self):
        self.adb.mdns_services_result = {"supported": True, "services": [], "message": ""}
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().connect()
        self.assertEqual(ctx.exception.code, "PAIRING_REQUIRED")
        self.assertIn("found no devices", ctx.exception.message)

    def test_saved_device_port_change_resolved_via_mdns(self):
        self.config.record_connected("192.168.1.5:37000")
        self.adb.mdns_services_result = {
            "supported": True,
            "services": [
                {"instance": "adb-x._adb-tls-connect._tcp.", "service_type": "connect", "address": "192.168.1.5:41235", "host": "192.168.1.5", "port": 41235}
            ],
            "message": "",
        }
        self.adb.connect_fn = lambda address: (
            result(out=f"connected to {address}\n")
            if address == "192.168.1.5:41235"
            else result(out=f"failed to connect to '{address}': Connection refused\n")
        )
        self.adb.devices_queue = [[], [dev("192.168.1.5:41235", "device", "wifi")]]
        res = self.manager(attempts=1).connect()
        self.assertEqual(res.address, "192.168.1.5:41235")
        self.assertEqual(res.discovered_by, "mdns")
        self.assertEqual(res.attempts, 2)
        self.assertEqual([c[1] for c in self.adb.calls_named("connect")], ["192.168.1.5:37000", "192.168.1.5:41235"])
        saved = self.config.saved_devices()
        self.assertEqual(saved[0]["address"], "192.168.1.5:41235")

    def test_explicit_address_uses_mdns_same_host_fallback(self):
        self.adb.mdns_services_result = {
            "supported": True,
            "services": [
                {"instance": "adb-x", "service_type": "connect", "address": "192.168.1.5:41235", "host": "192.168.1.5", "port": 41235},
                {"instance": "adb-other", "service_type": "connect", "address": "192.168.1.9:5555", "host": "192.168.1.9", "port": 5555},
            ],
            "message": "",
        }
        self.adb.connect_fn = lambda address: (
            result(out=f"connected to {address}\n")
            if address == "192.168.1.5:41235"
            else result(out=f"failed to connect to '{address}': Connection refused\n")
        )
        self.adb.devices_queue = [[], [dev("192.168.1.5:41235")]]
        res = self.manager(attempts=1).connect(address="192.168.1.5:37000")
        self.assertEqual(res.address, "192.168.1.5:41235")
        self.assertEqual(res.discovered_by, "mdns")
        self.assertNotIn("192.168.1.9:5555", [c[1] for c in self.adb.calls_named("connect")])

    def test_no_mdns_flag_disables_discovery(self):
        self.adb.mdns_services_result = {
            "supported": True,
            "services": [{"instance": "adb-x", "service_type": "connect", "address": "192.168.1.5:41235", "host": "192.168.1.5", "port": 41235}],
            "message": "",
        }
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(mdns_enabled=False).connect()
        self.assertEqual(ctx.exception.code, "PAIRING_REQUIRED")
        self.assertEqual(self.adb.calls_named("mdns_services"), [])

    def test_invalid_address_rejected_before_adb(self):
        for bad in ("not a host:1234", "192.168.1.5:99999", "192.168.1.5", "host:abc", "192.168.1.5:37000;rm"):
            with self.assertRaises(ProotADBError) as ctx:
                self.manager().connect(address=bad)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=bad)
        self.assertEqual(self.adb.calls_named("connect"), [])

    def test_disconnect_all_wireless_and_saved(self):
        self.config.record_connected("192.168.1.5:37000")
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi"), dev("R58M1", "device", "usb"), dev("192.168.1.9:5555", "device", "wifi")]]
        payload = self.manager().disconnect()
        self.assertEqual(payload["disconnected"], ["192.168.1.5:37000", "192.168.1.9:5555"])
        self.assertNotIn("R58M1", [c[1] for c in self.adb.calls_named("disconnect")])
        self.assertEqual(self.config.saved_devices()[0]["last_state"], "disconnected")
        # Saved preferences are kept, not deleted.
        self.assertEqual(len(self.config.saved_devices()), 1)

    def test_disconnect_explicit_and_nothing_connected(self):
        payload = self.manager().disconnect("192.168.1.5:37000")
        self.assertEqual(payload["disconnected"], ["192.168.1.5:37000"])
        self.assertEqual(self.adb.calls_named("disconnect")[0][1], "192.168.1.5:37000")
        self.adb.devices_queue = [[]]
        payload2 = self.manager().disconnect()
        self.assertEqual(payload2["disconnected"], [])
        self.assertEqual(payload2["message"], "No wireless devices were connected.")
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().disconnect("bad address")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_disconnect_reports_not_connected(self):
        self.adb.disconnect_fn = lambda address: result(out=f"error: no such device '{address}'\n")
        payload = self.manager().disconnect("192.168.1.5:37000")
        self.assertEqual(payload["disconnected"], [])
        self.assertEqual(payload["not_connected"], ["192.168.1.5:37000"])

    def test_reconnect_explicit_disconnects_then_connects(self):
        self.adb.devices_queue = [[], [dev("192.168.1.5:41235")]]
        self.adb.mdns_services_result = {
            "supported": True,
            "services": [
                {"instance": "adb-x", "service_type": "connect", "address": "192.168.1.5:41235", "host": "192.168.1.5", "port": 41235}
            ],
            "message": "",
        }
        self.adb.connect_fn = lambda address: (
            result(out=f"connected to {address}\n")
            if address == "192.168.1.5:41235"
            else result(out=f"failed to connect to '{address}': Connection refused\n")
        )
        payload = self.manager(attempts=1).reconnect("192.168.1.5:37000")
        self.assertTrue(payload["reconnected"])
        self.assertEqual(payload["address"], "192.168.1.5:41235")
        self.assertEqual(self.adb.calls_named("disconnect")[0][1], "192.168.1.5:37000")

    def test_reconnect_saved_partial_success(self):
        self.config.record_connected("192.168.1.5:37000")
        self.config.record_connected("192.168.1.9:5555")
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.adb.connect_fn = lambda address: (
            result(out=f"connected to {address}\n")
            if address == "192.168.1.5:37000"
            else result(out=f"failed to connect to '{address}': Connection refused\n")
        )
        payload = self.manager(attempts=1).reconnect()
        self.assertEqual(len(payload["reconnected"]), 1)
        self.assertEqual(payload["reconnected"][0]["address"], "192.168.1.5:37000")
        self.assertEqual(len(payload["failed"]), 1)
        self.assertEqual(payload["failed"][0]["address"], "192.168.1.9:5555")

    def test_reconnect_all_fail_raises(self):
        self.config.record_connected("192.168.1.5:37000")
        self.adb.connect_fn = lambda address: result(out=f"failed to connect to '{address}': Connection refused\n")
        with self.assertRaises(ProotADBError) as ctx:
            self.manager(attempts=1).reconnect()
        self.assertEqual(ctx.exception.code, "CONNECTION_FAILED")

    def test_reconnect_no_candidates(self):
        with self.assertRaises(ProotADBError) as ctx:
            self.manager().reconnect()
        self.assertEqual(ctx.exception.code, "PAIRING_REQUIRED")

    def test_status_payload(self):
        self.adb.devices_queue = [[dev("192.168.1.5:37000", "device", "wifi", "Pixel 8"), dev("R58M1", "device", "usb")]]
        self.config.record_connected("192.168.1.5:37000")
        payload = self.manager().status()
        self.assertTrue(payload["server"]["running"])
        self.assertIsNone(payload["server"]["error"])
        self.assertTrue(payload["connected"])
        self.assertEqual(payload["adb"]["version"]["version"], "fake-1.0")
        self.assertFalse(payload["mdns"]["supported"])
        self.assertEqual(len(payload["devices"]), 2)
        self.assertEqual(len(payload["wireless_devices"]), 1)
        self.assertEqual(len(payload["saved_devices"]), 1)

    def test_status_when_server_fails(self):
        self.adb.devices_queue = [ProotADBError("ADB_SERVER_FAILED", "server down")]
        payload = self.manager().status()
        self.assertFalse(payload["server"]["running"])
        self.assertIn("server down", payload["server"]["error"])
        self.assertEqual(payload["devices"], [])


if __name__ == "__main__":
    unittest.main()
