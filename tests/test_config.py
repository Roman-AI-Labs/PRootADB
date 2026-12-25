"""Configuration loading, saving, permissions, and CLI config command tests."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from tests.helpers import run_main

from prootadb.config import Config, DEFAULT_CONFIG, config_path, default_config
from prootadb.errors import ProotADBError


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "cfg" / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_when_missing(self):
        cfg = Config.load(path=str(self.path))
        self.assertEqual(cfg.get("connect_attempts"), 3)
        self.assertEqual(cfg.get("connect_timeout"), 10)
        self.assertIsNone(cfg.get("adb_path"))
        self.assertEqual(cfg.saved_devices(), [])
        self.assertFalse(self.path.exists())

    def test_save_and_load_roundtrip_with_private_permissions(self):
        cfg = Config.load(path=str(self.path))
        cfg.set("connect_attempts", "5")
        cfg.set("connect_timeout", "12.5")
        cfg.set("adb_path", "/opt/adb")
        cfg.set("adb_server_socket", "tcp:127.0.0.1:5037")
        cfg.set("default_device", "192.168.1.5:37000")
        cfg.save()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        loaded = Config.load(path=str(self.path))
        self.assertEqual(loaded.get("connect_attempts"), 5)
        self.assertEqual(loaded.get("connect_timeout"), 12.5)
        self.assertEqual(loaded.get("adb_path"), "/opt/adb")
        self.assertEqual(loaded.get("adb_server_socket"), "tcp:127.0.0.1:5037")
        self.assertEqual(loaded.get("default_device"), "192.168.1.5:37000")

    def test_corrupt_json_raises_config_error(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ProotADBError) as ctx:
            Config.load(path=str(self.path))
        self.assertEqual(ctx.exception.code, "CONFIG_ERROR")
        self.assertIn("not valid JSON", ctx.exception.message)

    def test_non_object_json_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(ProotADBError) as ctx:
            Config.load(path=str(self.path))
        self.assertEqual(ctx.exception.code, "CONFIG_ERROR")

    def test_invalid_individual_values_fall_back_to_defaults(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"connect_attempts": 999, "connect_timeout": "oops", "adb_server_socket": "tcp:0.0.0.0:5037", "version": 1}),
            encoding="utf-8",
        )
        cfg = Config.load(path=str(self.path))
        self.assertEqual(cfg.get("connect_attempts"), 3)
        self.assertEqual(cfg.get("connect_timeout"), 10)
        self.assertIsNone(cfg.get("adb_server_socket"))

    def test_unknown_and_secret_fields_are_not_persisted(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "pairing_code": "123456",
                    "devices": {
                        "192.168.1.5": {
                            "host": "192.168.1.5",
                            "address": "192.168.1.5:37000",
                            "paired": True,
                            "pairing_code": "654321",
                            "secret": "leak",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        cfg = Config.load(path=str(self.path))
        public = cfg.to_public_dict()
        self.assertNotIn("pairing_code", public)
        self.assertNotIn("pairing_code", public["devices"]["192.168.1.5"])
        self.assertNotIn("secret", public["devices"]["192.168.1.5"])
        cfg.save()
        text = self.path.read_text()
        self.assertNotIn("123456", text)
        self.assertNotIn("654321", text)
        self.assertNotIn("leak", text)

    def test_set_validation(self):
        cfg = Config.load(path=str(self.path))
        for key, value in (
            ("connect_attempts", "0"),
            ("connect_attempts", "11"),
            ("connect_attempts", "abc"),
            ("connect_timeout", "0"),
            ("connect_timeout", "121"),
            ("default_device", "bad serial with spaces"),
            ("unknown_key", "x"),
        ):
            with self.assertRaises(ProotADBError) as ctx:
                cfg.set(key, value)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=f"{key}={value}")
        for value in ("tcp:0.0.0.0:5037", "tcp:192.168.1.5:5037", "http://127.0.0.1:5037"):
            with self.assertRaises(ProotADBError) as ctx:
                cfg.set("adb_server_socket", value)
            self.assertEqual(ctx.exception.code, "UNSAFE_SERVER_SOCKET")
        self.assertEqual(cfg.set("adb_path", "null"), None)
        self.assertEqual(cfg.set("adb_path", ""), None)
        self.assertEqual(cfg.set("connect_attempts", "10"), 10)
        self.assertEqual(cfg.set("connect_timeout", "1"), 1)

    def test_device_bookkeeping_and_forget(self):
        cfg = Config.load(path=str(self.path))
        entry = cfg.record_paired("192.168.1.5")
        self.assertIsNone(entry["address"])
        self.assertTrue(entry["paired"])
        cfg.record_connected("192.168.1.5:41235")
        cfg.record_connected("10.0.0.9:5555")
        cfg.mark_state("10.0.0.9:5555", "offline")
        saved = cfg.saved_devices()
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]["host"], "10.0.0.9")
        self.assertEqual(saved[0]["last_state"], "offline")
        self.assertEqual(cfg.saved_addresses(), ["10.0.0.9:5555", "192.168.1.5:41235"])
        removed = cfg.forget_device("10.0.0.9")
        self.assertEqual(len(removed), 1)
        self.assertEqual([d["host"] for d in cfg.saved_devices()], ["192.168.1.5"])
        removed2 = cfg.forget_device("192.168.1.5:41235")
        self.assertEqual(len(removed2), 1)
        self.assertEqual(cfg.saved_devices(), [])
        with self.assertRaises(ProotADBError) as ctx:
            cfg.forget_device(None)
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_forget_all_and_reset(self):
        cfg = Config.load(path=str(self.path))
        cfg.record_connected("192.168.1.5:37000")
        cfg.record_connected("10.0.0.9:5555")
        cfg.set("connect_attempts", "7")
        removed = cfg.forget_device(all_devices=True)
        self.assertEqual(len(removed), 2)
        self.assertEqual(cfg.saved_devices(), [])
        cfg.record_connected("192.168.1.5:37000")
        cfg.reset(keep_devices=True)
        self.assertEqual(cfg.get("connect_attempts"), 3)
        self.assertEqual(len(cfg.saved_devices()), 1)
        cfg.reset()
        self.assertEqual(cfg.saved_devices(), [])

    def test_symlink_config_refused_for_write(self):
        self.path.parent.mkdir(parents=True)
        real = self.root / "real.json"
        real.write_text(json.dumps(default_config()), encoding="utf-8")
        os.symlink(real, self.path)
        cfg = Config.load(path=str(self.path))
        with self.assertRaises(ProotADBError) as ctx:
            cfg.save()
        self.assertEqual(ctx.exception.code, "CONFIG_ERROR")
        self.assertIn("symlink", ctx.exception.message)

    def test_config_path_honors_env(self):
        self.assertEqual(config_path({"PROOTADB_CONFIG": "/x/y.json"}), Path("/x/y.json"))
        self.assertEqual(
            config_path({"XDG_CONFIG_HOME": "/xdg"}),
            Path("/xdg") / "prootadb" / "config.json",
        )


class ConfigCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_config_set_get_show_forget(self):
        rc, out, err = run_main(["config", "set", "connect_attempts", "4", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(out)["value"], 4)
        rc, out, _ = run_main(["config", "get", "connect_attempts", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["value"], 4)
        rc, out, _ = run_main(["config", "set", "adb_server_socket", "tcp:0.0.0.0:5037", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 29)
        self.assertEqual(json.loads(out)["error"]["code"], "UNSAFE_SERVER_SOCKET")
        rc, out, _ = run_main(["config", "show", "--json"], config_path=self.cfg)
        payload = json.loads(out)
        self.assertEqual(payload["config"]["connect_attempts"], 4)
        self.assertEqual(payload["config"]["devices"], {})

    def test_config_forget_device(self):
        cfg = Config.load(path=str(self.cfg))
        cfg.record_connected("192.168.1.5:37000")
        cfg.save()
        rc, out, _ = run_main(["config", "forget", "192.168.1.5", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertEqual(len(payload["removed"]), 1)
        self.assertEqual(payload["remaining"], [])
        rc2, out2, _ = run_main(["config", "forget", "--all", "--json"], config_path=self.cfg)
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(out2)["removed"], [])

    def test_config_reset_requires_confirmation_and_keeps_backup(self):
        cfg = Config.load(path=str(self.cfg))
        cfg.set("connect_attempts", "9")
        cfg.record_connected("192.168.1.5:37000")
        cfg.save()
        rc, out, err = run_main(["config", "reset", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 22)
        self.assertEqual(json.loads(out)["error"]["code"], "CONFIRMATION_REQUIRED")
        rc, out, err = run_main(["config", "reset", "--yes", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertIsNotNone(payload["backup"])
        self.assertEqual(payload["config"]["connect_attempts"], 3)
        self.assertEqual(payload["config"]["devices"], {})
        backup = json.loads(Path(payload["backup"]).read_text())
        self.assertEqual(backup["connect_attempts"], 9)
        self.assertEqual(stat.S_IMODE(Path(payload["backup"]).stat().st_mode), 0o600)

    def test_config_reset_recovers_from_corrupt_file(self):
        self.cfg.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.write_text("{broken", encoding="utf-8")
        rc, out, err = run_main(["config", "show", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 27)
        self.assertEqual(json.loads(out)["error"]["code"], "CONFIG_ERROR")
        rc, out, err = run_main(["config", "reset", "--yes", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(Path(payload["backup"]).read_text() == "{broken")
        rc, out, _ = run_main(["config", "show", "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["config"]["connect_attempts"], 3)


if __name__ == "__main__":
    unittest.main()
