"""Pairing validation, command construction, redaction, and guided-wizard tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.helpers import FakeAdb, dev, result, run_main

from prootadb import logging as plog
from prootadb.config import Config
from prootadb.errors import ProotADBError
from prootadb.pairing import (
    classify_pair_result,
    pair_device,
    resolve_pair_inputs,
    validate_pairing_code,
)


class PairingCodeTests(unittest.TestCase):
    def test_valid_codes(self):
        self.assertEqual(validate_pairing_code("123456"), "123456")
        self.assertEqual(validate_pairing_code(" 123 456 "), "123456")
        self.assertEqual(validate_pairing_code("123-456"), "123456")
        self.assertEqual(validate_pairing_code(654321), "654321")

    def test_invalid_codes_do_not_echo_input(self):
        for bad in ("12345", "1234567", "abcdef", "", None, True, "12 34 56 78", "12345;rm"):
            with self.assertRaises(ProotADBError) as ctx:
                validate_pairing_code(bad)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
            if isinstance(bad, str) and len(bad) >= 4 and bad != "abcdef":
                self.assertNotIn(bad, ctx.exception.message)


class PairDeviceTests(unittest.TestCase):
    def setUp(self):
        self.adb = FakeAdb()

    def test_command_construction_and_success(self):
        self.adb.pair_fn = lambda addr, code: result(out=f"Successfully paired to {addr} [guid=adb-ABC123-xyz]\n")
        outcome = pair_device(self.adb, "192.168.1.5", 37000, "654321", timeout=12)
        self.assertTrue(outcome["paired"])
        self.assertEqual(outcome["host"], "192.168.1.5")
        self.assertEqual(outcome["pairing_port"], 37000)
        self.assertEqual(outcome["pairing_address"], "192.168.1.5:37000")
        self.assertEqual(outcome["guid"], "adb-ABC123-xyz")
        self.assertEqual(self.adb.calls_named("pair"), [("pair", "192.168.1.5:37000", "654321", 12.0)])
        self.assertNotIn("654321", json.dumps(outcome))

    def test_ipv6_pairing_address(self):
        self.adb.pair_fn = lambda addr, code: result(out=f"Successfully paired to {addr}\n")
        outcome = pair_device(self.adb, "fe80::1", 37000, "123456")
        self.assertEqual(outcome["pairing_address"], "[fe80::1]:37000")

    def test_wrong_code_failure_redacts_code(self):
        self.adb.pair_fn = lambda addr, code: result(
            rc=1, out=f"Failed: Wrong password or connection was dropped. (code {code})\n"
        )
        with self.assertRaises(ProotADBError) as ctx:
            pair_device(self.adb, "192.168.1.5", 37000, "654321")
        err = ctx.exception
        self.assertEqual(err.code, "PAIRING_FAILED")
        self.assertEqual(err.details["kind"], "wrong_code")
        self.assertIn("fresh 6-digit code", err.hint)
        serialized = json.dumps(err.to_dict())
        self.assertNotIn("654321", serialized)
        self.assertIn("******", serialized)

    def test_unreachable_pairing_port(self):
        self.adb.pair_fn = lambda addr, code: result(rc=1, out="Failed: Unable to start pairing client.\n")
        with self.assertRaises(ProotADBError) as ctx:
            pair_device(self.adb, "192.168.1.5", 37000, "123456")
        self.assertEqual(ctx.exception.details["kind"], "client_failed")
        self.adb.pair_fn = lambda addr, code: result(rc=1, out="error: Connection refused\n")
        with self.assertRaises(ProotADBError) as ctx2:
            pair_device(self.adb, "192.168.1.5", 37000, "123456")
        self.assertEqual(ctx2.exception.details["kind"], "unreachable")
        self.assertIn("pairing port", ctx2.exception.hint)

    def test_timeout_failure(self):
        self.adb.pair_fn = lambda addr, code: result(timed_out=True)
        with self.assertRaises(ProotADBError) as ctx:
            pair_device(self.adb, "192.168.1.5", 37000, "123456", timeout=5)
        self.assertEqual(ctx.exception.details["kind"], "timeout")
        self.assertIn("timed out", ctx.exception.message)

    def test_generic_failure(self):
        self.adb.pair_fn = lambda addr, code: result(rc=1, out="something odd happened\n")
        with self.assertRaises(ProotADBError) as ctx:
            pair_device(self.adb, "192.168.1.5", 37000, "123456")
        self.assertEqual(ctx.exception.details["kind"], "failed")

    def test_classify_pair_result_success_variants(self):
        ok, info = classify_pair_result(result(out="Successfully paired to 1.2.3.4:5555 [guid=adb-x]\n"), "123456")
        self.assertTrue(ok)
        self.assertEqual(info["guid"], "adb-x")
        ok2, _ = classify_pair_result(result(out="Paired successfully\n"), "123456")
        self.assertTrue(ok2)

    def test_invalid_host_and_port(self):
        with self.assertRaises(ProotADBError) as ctx:
            pair_device(self.adb, "1.2.3.4; rm -rf /", 37000, "123456")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        with self.assertRaises(ProotADBError):
            pair_device(self.adb, "192.168.1.5", 99999, "123456")
        self.assertEqual(self.adb.calls_named("pair"), [])


class PairInputTests(unittest.TestCase):
    def test_resolve_from_flags(self):
        host, port, code = resolve_pair_inputs(host="192.168.1.5", port=37000, code="123456")
        self.assertEqual((host, port, code), ("192.168.1.5", 37000, "123456"))

    def test_resolve_from_positional_address(self):
        host, port, code = resolve_pair_inputs(address="192.168.1.5:37000", code="123456")
        self.assertEqual((host, port, code), ("192.168.1.5", 37000, "123456"))

    def test_address_and_host_conflict(self):
        with self.assertRaises(ProotADBError) as ctx:
            resolve_pair_inputs(address="192.168.1.5:37000", host="192.168.1.5", port=37000, code="123456")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_non_interactive_missing_inputs(self):
        with self.assertRaises(ProotADBError) as ctx:
            resolve_pair_inputs(json_mode=True)
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        self.assertIn("--code", ctx.exception.hint)

    def test_prompts_with_suggested_host(self):
        prompts = []
        secrets = []

        answers = iter(["", "37000"])

        def fake_input(prompt):
            prompts.append(prompt)
            return next(answers)

        def fake_getpass(prompt):
            secrets.append(prompt)
            return "123456"

        out = SimpleNamespace(info=lambda msg: None)
        host, port, code = resolve_pair_inputs(
            json_mode=False, output=out, input_fn=fake_input, getpass_fn=fake_getpass, suggested_host="192.168.1.77"
        )
        self.assertEqual((host, port, code), ("192.168.1.77", 37000, "123456"))
        self.assertIn("[192.168.1.77]", prompts[0])
        self.assertEqual(secrets, ["Pairing code (hidden): "])

    def test_prompt_without_suggestion(self):
        answers = iter(["10.0.0.5", "40000"])
        host, port, code = resolve_pair_inputs(
            json_mode=False,
            input_fn=lambda prompt: next(answers),
            getpass_fn=lambda prompt: "123456",
        )
        self.assertEqual((host, port, code), ("10.0.0.5", 40000, "123456"))


class PairingCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"
        self.adb = FakeAdb()

    def tearDown(self):
        self.tmp.cleanup()

    def test_pair_json_with_auto_connect_and_no_code_stored(self):
        self.adb.connect_fn = lambda address: result(out=f"connected to {address}\n")
        self.adb.devices_queue = [[dev("192.168.1.5:41235", "device", "wifi")]]
        rc, out, err = run_main(
            [
                "pair", "--host", "192.168.1.5", "--port", "37000", "--code", "654321",
                "--connect-port", "41235", "--json",
            ],
            fake_adb=self.adb,
            config_path=self.cfg,
        )
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertTrue(payload["paired"])
        self.assertEqual(payload["pairing_port"], 37000)
        self.assertTrue(payload["connection"]["connected"])
        self.assertEqual(payload["connection"]["address"], "192.168.1.5:41235")
        self.assertIsNone(payload["next_step"])
        config_text = self.cfg.read_text()
        self.assertNotIn("654321", config_text)
        self.assertIn("41235", config_text)
        saved = json.loads(config_text)["devices"]["192.168.1.5"]
        self.assertEqual(saved["address"], "192.168.1.5:41235")
        self.assertTrue(saved["paired"])
        # Pairing used the pairing port; connection used the connection port.
        self.assertEqual(self.adb.calls_named("pair")[0][1], "192.168.1.5:37000")
        self.assertEqual(self.adb.calls_named("connect")[0][1], "192.168.1.5:41235")

    def test_pair_without_connect_port_gives_next_step(self):
        rc, out, err = run_main(
            ["pair", "192.168.1.5:37000", "--code", "654321", "--no-auto-connect", "--json"],
            fake_adb=self.adb,
            config_path=self.cfg,
        )
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["paired"])
        self.assertIsNone(payload["connection"])
        self.assertIn("prootadb connect 192.168.1.5:CONNECTION_PORT", payload["next_step"])
        self.assertIn("not the connection port", payload["next_step"])

    def test_pair_json_wrong_code_fails_without_retry(self):
        self.adb.pair_fn = lambda addr, code: result(rc=1, out="Failed: Wrong password or connection was dropped.\n")
        rc, out, err = run_main(
            ["pair", "--host", "192.168.1.5", "--port", "37000", "--code", "654321", "--json"],
            fake_adb=self.adb,
            config_path=self.cfg,
        )
        self.assertEqual(rc, 11)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "PAIRING_FAILED")
        self.assertEqual(payload["error"]["details"]["kind"], "wrong_code")
        self.assertEqual(len(self.adb.calls_named("pair")), 1)
        self.assertNotIn("654321", out)
        self.assertNotIn("654321", err)
        self.assertFalse(self.cfg.exists())

    def test_pair_json_missing_inputs(self):
        rc, out, err = run_main(["pair", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 2)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.adb.calls_named("pair"), [])

    def test_pair_json_auto_connect_failure_reports_partial_success(self):
        self.adb.connect_fn = lambda address: result(out=f"failed to connect to '{address}': Connection refused\n")
        rc, out, err = run_main(
            ["pair", "--host", "192.168.1.5", "--port", "37000", "--code", "123456", "--connect-port", "41235", "--json", "--timeout", "1"],
            fake_adb=self.adb,
            config_path=self.cfg,
        )
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["paired"])
        self.assertFalse(payload["connection"]["connected"])
        self.assertIn("41235", payload["next_step"])
        self.assertIn("Paired successfully, but connecting", err)

    def test_pair_interactive_retries_wrong_code_then_skips_connect(self):
        self.adb.pair_fn = lambda addr, code: (
            result(rc=1, out="Failed: Wrong password or connection was dropped.\n")
            if code == "111111"
            else result(out=f"Successfully paired to {addr} [guid=adb-ok]\n")
        )
        fake_stdin = SimpleNamespace(isatty=lambda: True)
        with mock.patch("prootadb.cli.sys.stdin", fake_stdin), \
             mock.patch("prootadb.cli._android_host_detected", return_value=False), \
             mock.patch("builtins.input", side_effect=["192.168.1.5", "37000", ""]), \
             mock.patch("getpass.getpass", side_effect=["111111", "222222"]):
            rc, out, err = run_main(["pair", "--no-color"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("Paired successfully with 192.168.1.5", out)
        self.assertIn("Pairing code was rejected", err)
        self.assertEqual([c[2] for c in self.adb.calls_named("pair")], ["111111", "222222"])
        self.assertNotIn("111111", out + err)
        self.assertNotIn("222222", out + err)
        saved = json.loads(self.cfg.read_text())["devices"]["192.168.1.5"]
        self.assertIsNone(saved["address"])  # pairing port is never saved as connection address

    def test_pair_interactive_suggests_phone_ip_on_android_host(self):
        fake_stdin = SimpleNamespace(isatty=lambda: True)
        with mock.patch("prootadb.cli.sys.stdin", fake_stdin), \
             mock.patch("prootadb.cli._android_host_detected", return_value=True), \
             mock.patch("prootadb.cli.detect_local_ipv4", return_value="192.168.1.77"), \
             mock.patch("builtins.input", side_effect=["", "37000", ""]), \
             mock.patch("getpass.getpass", return_value="123456"):
            rc, out, err = run_main(["pair", "--no-color"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(self.adb.calls_named("pair")[0][1], "192.168.1.77:37000")

    def test_pair_interactive_stops_after_three_wrong_codes(self):
        self.adb.pair_fn = lambda addr, code: result(rc=1, out="Failed: Wrong password or connection was dropped.\n")
        fake_stdin = SimpleNamespace(isatty=lambda: True)
        with mock.patch("prootadb.cli.sys.stdin", fake_stdin), \
             mock.patch("prootadb.cli._android_host_detected", return_value=False), \
             mock.patch("builtins.input", side_effect=["192.168.1.5", "37000"]), \
             mock.patch("getpass.getpass", side_effect=["111111", "222222", "333333"]):
            rc, out, err = run_main(["pair", "--no-color"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 11)
        self.assertEqual(len(self.adb.calls_named("pair")), 3)


class LoggingRedactionTests(unittest.TestCase):
    def test_secret_redacted_in_console_and_file(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log_file = Path(tmp.name) / "log.txt"
        err = open(os.devnull, "w")
        self.addCleanup(err.close)
        logger = plog.setup_logging(verbose=2, log_file=str(log_file), stderr=err)
        plog.register_secret("777888")
        try:
            logger.info("pairing code is %s", "777888")
            logger.error("raw echo: 777888")
            self.assertEqual(plog.redact("code=777888"), "code=******")
        finally:
            plog.unregister_secret("777888")
        content = log_file.read_text()
        self.assertNotIn("777888", content)
        self.assertIn("******", content)
        # File permissions are private.
        self.assertEqual(os.stat(log_file).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
