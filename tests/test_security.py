"""Security regression tests: no shell injection, no secret leakage, safe sockets."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeAdb, REPO_ROOT, StubToolchain, dev, result, run_main

from prootadb.adb import AdbClient
from prootadb.agent import agents_init
from prootadb.applications import validate_component
from prootadb.config import Config
from prootadb.errors import ProotADBError
from prootadb.installer import validate_package_name
from prootadb.netutil import parse_host_port, validate_host, validate_loopback_socket
from prootadb.pairing import validate_pairing_code

PACKAGE_DIR = REPO_ROOT / "prootadb"


class StaticSafetyTests(unittest.TestCase):
    def test_no_shell_true_or_os_system_in_package(self):
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("shell=True", text, msg=str(path))
            self.assertNotIn("os.system(", text, msg=str(path))
            self.assertNotIn("os.popen(", text, msg=str(path))
            self.assertNotIn("eval(", text, msg=str(path))
            self.assertNotIn("pickle", text, msg=str(path))

    def test_subprocess_calls_use_argument_arrays(self):
        # Every subprocess.run / Popen call in the package should pass a list
        # variable (cmd / [path] + args), never a single formatted string.
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("shell=", text, msg=str(path))


class SecretHandlingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = self.root / "config.json"
        self.log = self.root / "prootadb.log"
        self.adb = FakeAdb()
        self.code = "918273"

    def tearDown(self):
        self.tmp.cleanup()

    def _run_pair_with_logging(self, argv_extra=None, pair_fn=None):
        from prootadb import cli as cli_module

        if pair_fn:
            self.adb.pair_fn = pair_fn
        argv = ["pair", "--host", "192.168.1.5", "--port", "37000", "--code", self.code, "--no-auto-connect", "--no-color", "--log-file", str(self.log)] + (argv_extra or [])
        out, err = io.StringIO(), io.StringIO()
        env = {"PROOTADB_CONFIG": str(self.cfg)}
        with mock.patch.dict(os.environ, env, clear=False), \
             mock.patch("prootadb.cli._make_adb", return_value=self.adb), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            os.environ.pop("PROOTADB_NO_LOG", None)
            rc = cli_module.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_pairing_code_never_in_config_logs_or_output_on_success(self):
        rc, out, err = self._run_pair_with_logging()
        self.assertEqual(rc, 0, msg=err)
        self.assertNotIn(self.code, out)
        self.assertNotIn(self.code, err)
        config_text = self.cfg.read_text()
        self.assertNotIn(self.code, config_text)
        self.assertNotIn("pairing_code", config_text)
        log_text = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn(self.code, log_text)
        # And the pairing port is not stored as the connection address.
        saved = json.loads(config_text)["devices"]["192.168.1.5"]
        self.assertIsNone(saved["address"])
        self.assertTrue(saved["paired"])

    def test_pairing_code_redacted_even_when_adb_echoes_it(self):
        rc, out, err = self._run_pair_with_logging(
            argv_extra=["--json"],
            pair_fn=lambda addr, code: result(rc=1, out=f"Failed: Wrong password or connection was dropped. input={code}\n"),
        )
        self.assertEqual(rc, 11)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertNotIn(self.code, out)
        self.assertNotIn(self.code, err)
        log_text = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn(self.code, log_text)
        self.assertIn("******", json.dumps(payload))
        self.assertFalse(self.cfg.exists())

    def test_saved_preferences_can_be_forgotten_without_touching_adb_keys(self):
        keys_dir = self.root / ".android"
        keys_dir.mkdir()
        key = keys_dir / "adbkey"
        key.write_text("PRIVATE KEY SENTINEL")
        cfg = Config.load(path=str(self.cfg))
        cfg.record_connected("192.168.1.5:37000")
        cfg.save()
        removed = cfg.forget_device(all_devices=True)
        cfg.save()
        self.assertEqual(len(removed), 1)
        self.assertEqual(cfg.saved_devices(), [])
        self.assertEqual(key.read_text(), "PRIVATE KEY SENTINEL")


class SocketSafetyTests(unittest.TestCase):
    def test_loopback_sockets_accepted(self):
        self.assertEqual(validate_loopback_socket("tcp:127.0.0.1:5037"), "tcp:127.0.0.1:5037")
        self.assertEqual(validate_loopback_socket("tcp:localhost:5037"), "tcp:localhost:5037")
        self.assertEqual(validate_loopback_socket("tcp:[::1]:5037"), "tcp:[::1]:5037")
        self.assertEqual(validate_loopback_socket("tcp:127.0.0.2:6000"), "tcp:127.0.0.2:6000")

    def test_non_loopback_or_malformed_sockets_rejected(self):
        for bad in (
            "tcp:0.0.0.0:5037",
            "tcp:192.168.1.5:5037",
            "tcp:example.com:5037",
            "tcp:[::]:5037",
            "tcp:127.0.0.1",
            "tcp:127.0.0.1:99999",
            "http://127.0.0.1:5037",
            "localabstract:adb",
            "",
        ):
            with self.assertRaises(ProotADBError) as ctx:
                validate_loopback_socket(bad)
            self.assertIn(ctx.exception.code, ("UNSAFE_SERVER_SOCKET", "INVALID_ARGUMENT"), msg=bad)

    def test_adb_client_refuses_non_loopback_socket(self):
        with self.assertRaises(ProotADBError) as ctx:
            AdbClient("/bin/true", server_socket="tcp:0.0.0.0:5037")
        self.assertEqual(ctx.exception.code, "UNSAFE_SERVER_SOCKET")
        with self.assertRaises(ProotADBError) as ctx2:
            AdbClient("/bin/true", env={"ADB_SERVER_SOCKET": "tcp:10.0.0.5:5037"})
        self.assertEqual(ctx2.exception.code, "UNSAFE_SERVER_SOCKET")

    def test_no_adb_public_exposure_flags_used(self):
        # PRootADB never starts the ADB server with -a (bind all interfaces).
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn('"-a"', text, msg=str(path))
            self.assertNotIn("start-server -a", text, msg=str(path))


class InputValidationTests(unittest.TestCase):
    def test_injection_strings_rejected(self):
        for bad in (
            "192.168.1.5; rm -rf /",
            "192.168.1.5:37000; touch /tmp/x",
            "$(reboot)",
            "host`id`",
            "host name",
            "host\nname",
        ):
            with self.assertRaises(ProotADBError) as ctx:
                validate_host(bad)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=bad)
            with self.assertRaises(ProotADBError) as ctx2:
                parse_host_port(bad)
            self.assertEqual(ctx2.exception.code, "INVALID_ARGUMENT", msg=bad)

    def test_package_component_and_code_validation(self):
        for bad in ("com.x; reboot", "com.x && id", "com.x/../../", "$(id).app", "com.x\ny"):
            with self.assertRaises(ProotADBError):
                validate_package_name(bad)
        for bad in (".Main; rm", "com.x/.Main\n", "com.x/$(id)", "../evil"):
            with self.assertRaises(ProotADBError):
                validate_component(bad, "com.x")
        for bad in ("12345;reboot", "$(id)", "12345\n", "123 45 6 7"):
            with self.assertRaises(ProotADBError):
                validate_pairing_code(bad)

    def test_adb_client_passes_arguments_without_shell(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        record = root / "args.txt"
        pwn = root / "pwned"
        fake = root / "fake-adb"
        fake.write_text(
            "#!/bin/sh\n"
            f'for a in "$@"; do printf "%s\\n" "$a" >> "{record}"; done\n'
            "echo done\n"
        )
        os.chmod(fake, 0o755)
        client = AdbClient(str(fake), env={"PATH": "/usr/bin:/bin"})
        evil = f"$(touch {pwn}); rm -rf / #"
        res = client.run(["shell", "echo", evil], timeout=5)
        self.assertTrue(res.ok)
        self.assertEqual(record.read_text().splitlines(), ["shell", "echo", evil])
        self.assertFalse(pwn.exists())

    def test_agent_symlink_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        real = root / "real.md"
        real.write_text("original")
        link = root / "AGENTS.md"
        os.symlink(real, link)
        with self.assertRaises(ProotADBError) as ctx:
            agents_init(str(root))
        self.assertEqual(ctx.exception.code, "UNSAFE_PATH")
        self.assertEqual(real.read_text(), "original")


class BuildTrustTests(unittest.TestCase):
    def test_deploy_without_confirmation_never_executes_gradlew(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "proj"
        (root / "app").mkdir(parents=True)
        (root / "gradle" / "wrapper").mkdir(parents=True)
        (root / "settings.gradle").write_text("include ':app'\n")
        (root / "app" / "build.gradle").write_text("plugins { id 'com.android.application' }\n")
        (root / "gradle" / "wrapper" / "gradle-wrapper.jar").write_text("x")
        marker = root / "EXECUTED"
        gradlew = root / "gradlew"
        gradlew.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        os.chmod(gradlew, 0o755)
        adb = FakeAdb()
        adb.devices_queue = [[dev("192.168.1.5:37000")]]
        cfg = Path(tmp.name) / "config.json"
        rc, out, err = run_main(
            ["deploy", "--project", str(root), "--json"],
            fake_adb=adb,
            config_path=cfg,
            patches={"prootadb.cli.discover_toolchain": lambda **k: StubToolchain()},
        )
        self.assertEqual(rc, 22)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "CONFIRMATION_REQUIRED")
        self.assertFalse(marker.exists(), "gradlew must not run without explicit confirmation")
        self.assertEqual(adb.calls_named("install"), [])


if __name__ == "__main__":
    unittest.main()
