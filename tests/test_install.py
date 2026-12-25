"""APK validation, installation, uninstallation, and application lifecycle tests."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from tests.helpers import FIXTURE_APK, FakeAdb, StubToolchain, dev, result, run_main

from prootadb.apkfile import validate_apk_path
from prootadb.applications import (
    collect_logs,
    launch_app,
    list_packages,
    package_info,
    parse_package_info,
    restart_app,
    stop_app,
    validate_component,
)
from prootadb.config import Config
from prootadb.errors import ProotADBError
from prootadb.installer import install_apk, parse_install_failure, uninstall_package, validate_package_name


def make_zip(path: Path, names=("AndroidManifest.xml", "classes.dex")) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"data")
    return path


class ApkValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_fixture(self):
        apk = validate_apk_path(str(FIXTURE_APK))
        self.assertTrue(apk.path.endswith("sample.apk"))
        self.assertGreater(apk.size, 1000)

    def test_filename_with_spaces(self):
        spaced = self.root / "My Cool App 1.0.apk"
        shutil.copyfile(FIXTURE_APK, spaced)
        apk = validate_apk_path(str(spaced))
        self.assertEqual(apk.path, str(spaced))

    def test_missing_file(self):
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(self.root / "nope.apk"))
        self.assertEqual(ctx.exception.code, "APK_NOT_FOUND")

    def test_directory(self):
        directory = self.root / "dir.apk"
        directory.mkdir()
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(directory))
        self.assertEqual(ctx.exception.code, "APK_INVALID")

    def test_wrong_extension(self):
        path = self.root / "app.zip"
        make_zip(path)
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(path))
        self.assertEqual(ctx.exception.code, "APK_INVALID")
        self.assertIn(".apk", ctx.exception.message)

    def test_empty_file(self):
        path = self.root / "empty.apk"
        path.write_bytes(b"")
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(path))
        self.assertEqual(ctx.exception.code, "APK_INVALID")

    def test_not_a_zip(self):
        path = self.root / "fake.apk"
        path.write_bytes(b"this is not a zip file at all")
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(path))
        self.assertEqual(ctx.exception.code, "APK_INVALID")
        self.assertIn("not a valid APK/ZIP", ctx.exception.message)

    def test_zip_without_manifest(self):
        path = make_zip(self.root / "nomanifest.apk", names=("classes.dex",))
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path(str(path))
        self.assertEqual(ctx.exception.code, "APK_INVALID")
        self.assertIn("AndroidManifest.xml", ctx.exception.message)

    def test_null_byte_and_empty_path(self):
        with self.assertRaises(ProotADBError) as ctx:
            validate_apk_path("bad\x00name.apk")
        self.assertEqual(ctx.exception.code, "APK_INVALID")
        with self.assertRaises(ProotADBError) as ctx2:
            validate_apk_path("   ")
        self.assertEqual(ctx2.exception.code, "INVALID_ARGUMENT")


class PackageNameTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ("com.example.app", "a.b", "com.example.my_app2", "com.Example.App"):
            self.assertEqual(validate_package_name(name), name)

    def test_invalid_names(self):
        for bad in ("", "single", ".com.example", "com..example", "com.example;rm -rf /", "com.example.app\n", "1com.example", "com.example-app", "a" * 300):
            with self.assertRaises(ProotADBError) as ctx:
                validate_package_name(bad)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=bad)


class InstallFailureParsingTests(unittest.TestCase):
    def test_parses_failure_codes(self):
        parsed = parse_install_failure("Performing Streamed Install\nadb: failed to install app.apk: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: Package com.x signatures do not match previously installed version; ignoring!]\n")
        self.assertEqual(parsed["reason"], "INSTALL_FAILED_UPDATE_INCOMPATIBLE")
        self.assertIn("signatures do not match", parsed["detail"])
        self.assertIn("signing key", parsed["explanation"])

    def test_parse_failed_prefix(self):
        parsed = parse_install_failure("Failure [INSTALL_PARSE_FAILED_NOT_APK: Failed to parse /data/app/vmdl.tmp/base.apk]")
        self.assertEqual(parsed["reason"], "INSTALL_PARSE_FAILED_NOT_APK")
        self.assertIn("parse", parsed["explanation"].lower())

    def test_no_failure(self):
        self.assertIsNone(parse_install_failure("Performing Streamed Install\nSuccess\n"))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.config = Config.load(path=str(self.root / "config.json"))
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.spaced_apk = self.root / "My App with spaces.apk"
        shutil.copyfile(FIXTURE_APK, self.spaced_apk)
        self.pm_calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def _shell(self, serial, args):
        if args[:2] == ["pm", "path"]:
            self.pm_calls.append(args[2])
            return result(out="package:/data/app/~~abc/com.example.app/base.apk\n")
        return result()

    def test_install_success_verified_with_pm_path(self):
        self.adb.shell_fn = self._shell
        payload = install_apk(
            self.adb, self.config, None, str(self.spaced_apk),
            inspection={"package_name": "com.example.app"},
        )
        self.assertTrue(payload["installed"])
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["verification"], "pm_path")
        self.assertEqual(payload["package_name"], "com.example.app")
        self.assertEqual(payload["device"], "192.168.1.5:37000")
        install_call = self.adb.calls_named("install")[0]
        self.assertEqual(install_call[1], str(self.spaced_apk))  # path kept as one argument
        self.assertEqual(install_call[2], "192.168.1.5:37000")
        self.assertTrue(install_call[3])  # replace
        self.assertEqual(self.pm_calls, ["com.example.app"])

    def test_install_flags_forwarded(self):
        self.adb.shell_fn = self._shell
        install_apk(
            self.adb, self.config, None, str(self.spaced_apk), serial="192.168.1.5:37000",
            replace=False, allow_downgrade=True, grant_permissions=True, inspection={"package_name": "com.example.app"},
        )
        call = self.adb.calls_named("install")[0]
        self.assertFalse(call[3])
        self.assertTrue(call[4])
        self.assertTrue(call[5])

    def test_install_failure_update_incompatible(self):
        self.adb.install_fn = lambda apk, serial: result(
            rc=1, out="Performing Streamed Install\nadb: failed to install app.apk: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]\n"
        )
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
        err = ctx.exception
        self.assertEqual(err.code, "INSTALL_FAILED")
        self.assertEqual(err.details["reason"], "INSTALL_FAILED_UPDATE_INCOMPATIBLE")
        self.assertEqual(err.details["adb_exit_code"], 1)
        self.assertIn("prootadb uninstall", err.hint)
        self.assertEqual(self.adb.calls_named("shell"), [])

    def test_install_failure_variants(self):
        for code in (
            "INSTALL_FAILED_VERSION_DOWNGRADE",
            "INSTALL_FAILED_INSUFFICIENT_STORAGE",
            "INSTALL_FAILED_USER_RESTRICTED",
            "INSTALL_PARSE_FAILED_MANIFEST_MALFORMED",
        ):
            self.adb.install_fn = lambda apk, serial, code=code: result(rc=1, out=f"Failure [{code}: details]\n")
            with self.assertRaises(ProotADBError) as ctx:
                install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
            self.assertEqual(ctx.exception.code, "INSTALL_FAILED")
            self.assertEqual(ctx.exception.details["reason"], code)

    def test_install_timeout(self):
        self.adb.install_fn = lambda apk, serial: result(timed_out=True, duration=180.0)
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), timeout=5, inspection={"package_name": "com.example.app"})
        self.assertEqual(ctx.exception.code, "INSTALL_FAILED")
        self.assertTrue(ctx.exception.details["timed_out"])
        self.assertIn("timed out", ctx.exception.message)

    def test_install_without_success_marker(self):
        self.adb.install_fn = lambda apk, serial: result(rc=0, out="Performing Streamed Install\n")
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
        self.assertEqual(ctx.exception.code, "INSTALL_FAILED")
        self.assertIn("did not report a successful installation", ctx.exception.message)

    def test_install_reported_success_but_pm_path_missing(self):
        self.adb.shell_fn = lambda serial, args: result(rc=1, out="")
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
        self.assertEqual(ctx.exception.code, "INSTALL_FAILED")
        self.assertIn("not installed", ctx.exception.message)

    def test_install_without_inspection_warns_and_relies_on_adb_output(self):
        self.adb.install_fn = lambda apk, serial: result(out="Success\n")
        # StubToolchain has no real executables, so inspection fails with MISSING_DEPENDENCY.
        payload = install_apk(self.adb, self.config, None, str(self.spaced_apk), toolchain=StubToolchain())
        self.assertTrue(payload["installed"])
        self.assertFalse(payload["verified"])
        self.assertEqual(payload["verification"], "adb_output")
        self.assertTrue(any("Could not inspect APK" in w for w in payload["warnings"]))
        self.assertEqual(self.adb.calls_named("shell"), [])

    def test_install_refuses_ambiguous_devices(self):
        self.adb.devices_queue = [[dev("a:1"), dev("b:2")]]
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
        self.assertEqual(ctx.exception.code, "MULTIPLE_DEVICES")
        self.assertEqual(self.adb.calls_named("install"), [])

    def test_install_explicit_device_among_multiple(self):
        self.adb.devices_queue = [[dev("a:1"), dev("b:2")]]
        self.adb.shell_fn = self._shell
        payload = install_apk(
            self.adb, self.config, None, str(self.spaced_apk), serial="b:2", inspection={"package_name": "com.example.app"},
        )
        self.assertEqual(payload["device"], "b:2")

    def test_install_unauthorized_device(self):
        self.adb.devices_queue = [[dev("a:1", "unauthorized")]]
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.spaced_apk), inspection={"package_name": "com.example.app"})
        self.assertEqual(ctx.exception.code, "DEVICE_UNAUTHORIZED")
        self.assertEqual(self.adb.calls_named("install"), [])

    def test_install_invalid_apk_never_calls_adb(self):
        with self.assertRaises(ProotADBError) as ctx:
            install_apk(self.adb, self.config, None, str(self.root / "missing.apk"))
        self.assertEqual(ctx.exception.code, "APK_NOT_FOUND")
        self.assertEqual(self.adb.calls, [])

    def test_uninstall_success(self):
        self.adb.shell_fn = lambda serial, args: result(rc=0, out="")
        payload = uninstall_package(self.adb, self.config, None, "com.example.app")
        self.assertTrue(payload["uninstalled"])
        self.assertTrue(payload["verified"])
        self.assertEqual(self.adb.calls_named("uninstall")[0][1:3], ("com.example.app", "192.168.1.5:37000"))

    def test_uninstall_failure(self):
        self.adb.uninstall_fn = lambda pkg, serial: result(rc=1, out="Failure [DELETE_FAILED_INTERNAL_ERROR]\n")
        with self.assertRaises(ProotADBError) as ctx:
            uninstall_package(self.adb, self.config, None, "com.example.app")
        self.assertEqual(ctx.exception.code, "UNINSTALL_FAILED")
        self.assertEqual(ctx.exception.details["reason"], "DELETE_FAILED_INTERNAL_ERROR")

    def test_uninstall_not_installed(self):
        self.adb.uninstall_fn = lambda pkg, serial: result(rc=1, out="Failure [DELETE_FAILED_INTERNAL_ERROR]\n")
        with self.assertRaises(ProotADBError) as ctx:
            uninstall_package(self.adb, self.config, None, "com.example.app")
        self.assertEqual(ctx.exception.code, "UNINSTALL_FAILED")
        self.adb.uninstall_fn = lambda pkg, serial: result(rc=1, out="Failure [not installed for 0]\n")
        with self.assertRaises(ProotADBError) as ctx2:
            uninstall_package(self.adb, self.config, None, "com.example.app")
        self.assertEqual(ctx2.exception.code, "PACKAGE_NOT_FOUND")

    def test_uninstall_still_present_after_success(self):
        self.adb.shell_fn = lambda serial, args: result(out="package:/data/app/com.example.app/base.apk\n")
        with self.assertRaises(ProotADBError) as ctx:
            uninstall_package(self.adb, self.config, None, "com.example.app")
        self.assertEqual(ctx.exception.code, "UNINSTALL_FAILED")
        self.assertIn("still installed", ctx.exception.message)

    def test_uninstall_invalid_package(self):
        with self.assertRaises(ProotADBError) as ctx:
            uninstall_package(self.adb, self.config, None, "com.example; reboot")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        self.assertEqual(self.adb.calls, [])


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config.load(path=str(Path(self.tmp.name) / "config.json"))
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.handlers = {}

    def tearDown(self):
        self.tmp.cleanup()

    def _shell(self, serial, args):
        key = tuple(args[:3]) if args[0] == "am" and args[1] == "start" else tuple(args[:1])
        handler = self.handlers.get(key)
        if handler:
            return handler(serial, args)
        if args[:3] == ["cmd", "package", "resolve-activity"]:
            return result(out="priority=0 preferredOrder=0 match=0x108000 specificIndex=-1 isDefault=true\ncom.example.app/.MainActivity\n")
        if args[:3] == ["am", "start", "-W"]:
            return result(out="Starting: Intent { cmp=com.example.app/.MainActivity }\nStatus: ok\nActivity: com.example.app/.MainActivity\nComplete\n")
        if args[0] == "pidof":
            return result(out="4321\n")
        if args[:3] == ["dumpsys", "activity", "activities"]:
            return result(out="")
        return result()

    def test_validate_component(self):
        self.assertEqual(validate_component(".MainActivity", "com.example.app"), "com.example.app/.MainActivity")
        self.assertEqual(validate_component("com.example.app/.MainActivity", "com.example.app"), "com.example.app/.MainActivity")
        self.assertEqual(validate_component("com.example.app/com.example.app.ui.Main", "com.example.app"), "com.example.app/com.example.app.ui.Main")
        self.assertEqual(validate_component("MainActivity", "com.example.app"), "com.example.app/.MainActivity")
        for bad in ("", "other.pkg/.Main", "com.example.app/.Main; rm", "a/b/c", ".Bad Class"):
            with self.assertRaises(ProotADBError) as ctx:
                validate_component(bad, "com.example.app")
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=bad)

    def test_launch_resolves_component_and_verifies_pid(self):
        self.adb.shell_fn = self._shell
        payload = launch_app(self.adb, self.config, None, "com.example.app", sleep_fn=lambda s: None)
        self.assertTrue(payload["launched"])
        self.assertTrue(payload["running"])
        self.assertTrue(payload["verified_runtime"])
        self.assertEqual(payload["component"], "com.example.app/.MainActivity")
        self.assertEqual(payload["pid"], 4321)
        start_call = [c for c in self.adb.calls_named("shell") if c[2][:2] == ["am", "start"]][0]
        self.assertEqual(start_call[2], ["am", "start", "-W", "-n", "com.example.app/.MainActivity"])

    def test_launch_with_explicit_activity_skips_resolve(self):
        self.adb.shell_fn = self._shell
        payload = launch_app(self.adb, self.config, None, "com.example.app", activity=".UiMain", sleep_fn=lambda s: None)
        self.assertEqual(payload["component"], "com.example.app/.UiMain")
        resolve_calls = [c for c in self.adb.calls_named("shell") if c[2][:3] == ["cmd", "package", "resolve-activity"]]
        self.assertEqual(resolve_calls, [])

    def test_launch_error_output_fails(self):
        def start(_serial, _args):
            return result(rc=0, out="Starting: Intent { cmp=com.example.app/.MainActivity }\nError type 3\nError: Activity class {com.example.app/com.example.app.MainActivity} does not exist.\n")

        self.adb.shell_fn = lambda serial, args: start(serial, args) if args[:2] == ["am", "start"] else self._shell(serial, args)
        with self.assertRaises(ProotADBError) as ctx:
            launch_app(self.adb, self.config, None, "com.example.app", activity=".MainActivity", sleep_fn=lambda s: None)
        self.assertEqual(ctx.exception.code, "LAUNCH_FAILED")
        self.assertIn("does not exist", ctx.exception.details["output"])

    def test_launch_status_ok_but_no_process_is_failure(self):
        def shell(serial, args):
            if args[:2] == ["am", "start"]:
                return result(out="Status: ok\nComplete\n")
            if args[0] == "pidof":
                return result(rc=1, out="")
            if args[:3] == ["dumpsys", "activity", "activities"]:
                return result(out="ResumedActivity: ActivityRecord{1 u0 com.other/.Main t1}\n")
            return self._shell(serial, args)

        self.adb.shell_fn = shell
        with self.assertRaises(ProotADBError) as ctx:
            launch_app(self.adb, self.config, None, "com.example.app", activity=".MainActivity", sleep_fn=lambda s: None)
        err = ctx.exception
        self.assertEqual(err.code, "LAUNCH_FAILED")
        self.assertFalse(err.details["verified_runtime"])
        self.assertIn("not running", err.message)
        self.assertIn("prootadb logs --package com.example.app", err.hint)

    def test_launch_falls_back_to_resumed_activity_when_pidof_empty(self):
        def shell(serial, args):
            if args[0] == "pidof":
                return result(rc=1, out="")
            if args[:3] == ["dumpsys", "activity", "activities"]:
                return result(out="  topResumedActivity=ActivityRecord{9 u0 com.example.app/.MainActivity t1}\n")
            return self._shell(serial, args)

        self.adb.shell_fn = shell
        payload = launch_app(self.adb, self.config, None, "com.example.app", activity=".MainActivity", sleep_fn=lambda s: None)
        self.assertTrue(payload["running"])
        self.assertTrue(payload["resumed_activity_verified"])
        self.assertIsNone(payload["pid"])

    def test_launch_package_not_installed(self):
        def shell(serial, args):
            if args[:3] == ["cmd", "package", "resolve-activity"]:
                return result(rc=0, out="")
            return result()

        # resolve-activity with no component fails to resolve; missing package text maps to PACKAGE_NOT_FOUND.
        self.adb.shell_fn = lambda s, a: result(out="Unable to find package: com.example.app\n") if a[:3] == ["cmd", "package", "resolve-activity"] else result()
        with self.assertRaises(ProotADBError) as ctx:
            launch_app(self.adb, self.config, None, "com.example.app", sleep_fn=lambda s: None)
        self.assertEqual(ctx.exception.code, "PACKAGE_NOT_FOUND")

    def test_launch_no_launchable_activity(self):
        self.adb.shell_fn = lambda s, a: result(out="priority=0 preferredOrder=0\nNo activity found\n") if a[:3] == ["cmd", "package", "resolve-activity"] else result()
        with self.assertRaises(ProotADBError) as ctx:
            launch_app(self.adb, self.config, None, "com.example.app", sleep_fn=lambda s: None)
        self.assertEqual(ctx.exception.code, "LAUNCH_FAILED")
        self.assertIn("--activity", ctx.exception.hint)

    def test_launch_invalid_package_never_calls_adb(self):
        with self.assertRaises(ProotADBError) as ctx:
            launch_app(self.adb, self.config, None, "bad pkg; reboot")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        self.assertEqual(self.adb.calls, [])

    def test_stop_success_and_still_running(self):
        self.adb.shell_fn = lambda serial, args: result(out="") if args[0] == "am" else result(rc=1, out="")
        payload = stop_app(self.adb, self.config, None, "com.example.app")
        self.assertTrue(payload["stopped"])
        self.assertTrue(payload["verified"])

        def shell(serial, args):
            if args[0] == "am":
                return result(out="")
            if args[0] == "pidof":
                return result(out="555\n")
            return result()

        self.adb.shell_fn = shell
        with self.assertRaises(ProotADBError) as ctx:
            stop_app(self.adb, self.config, None, "com.example.app")
        self.assertEqual(ctx.exception.code, "STOP_FAILED")
        self.assertEqual(ctx.exception.details["pids"], [555])

    def test_restart_combines_stop_and_launch(self):
        state = {"running": True}

        def shell(serial, args):
            if args[:2] == ["am", "force-stop"]:
                state["running"] = False
                return result(out="")
            if args[:2] == ["am", "start"]:
                state["running"] = True
                return result(out="Status: ok\nComplete\n")
            if args[0] == "pidof":
                return result(out="4321\n") if state["running"] else result(rc=1, out="")
            return self._shell(serial, args)

        self.adb.shell_fn = shell
        payload = restart_app(self.adb, self.config, None, "com.example.app", activity=".MainActivity", sleep_fn=lambda s: None)
        self.assertTrue(payload["restarted"])
        self.assertTrue(payload["stop"]["stopped"])
        self.assertEqual(payload["launch"]["pid"], 4321)


class PackagesAndInfoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config.load(path=str(Path(self.tmp.name) / "config.json"))
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_packages_third_party_and_filter(self):
        self.adb.shell_fn = lambda s, a: result(out="package:com.zeta.app\npackage:com.example.app\npackage:com.android.settings\npackage:com.example.app\n")
        payload = list_packages(self.adb, self.config, None, filter_text="EXAMPLE")
        self.assertEqual(payload["packages"], ["com.example.app"])
        self.assertEqual(payload["count"], 1)
        self.assertIn("-3", self.adb.calls_named("shell")[0][2])
        self.assertTrue(payload["filter"]["third_party_only"])

    def test_list_packages_all_and_failure(self):
        self.adb.shell_fn = lambda s, a: result(out="package:com.android.settings\n")
        payload = list_packages(self.adb, self.config, None, all_packages=True)
        self.assertNotIn("-3", self.adb.calls_named("shell")[0][2])
        self.assertEqual(payload["packages"], ["com.android.settings"])
        self.adb.shell_fn = lambda s, a: result(rc=1, out="error: device offline\n")
        with self.assertRaises(ProotADBError) as ctx:
            list_packages(self.adb, self.config, None)
        self.assertEqual(ctx.exception.code, "PACKAGE_LIST_FAILED")

    SAMPLE_DUMPSYS = """Packages:
  Package [com.example.app] (abc):
    userId=10234
    codePath=/data/app/~~abc==/com.example.app-xyz==
    resourcePath=/data/app/~~abc==/com.example.app-xyz==
    versionCode=42 minSdk=24 targetSdk=34
    versionName=4.2.0
    firstInstallTime=2026-01-02 03:04:05
    lastUpdateTime=2026-02-03 04:05:06
    installerPackageName=com.android.vending
    dataDir=/data/user/0/com.example.app
    grantedPermissions:
      android.permission.INTERNET
      android.permission.POST_NOTIFICATIONS
    runtime permissions:
      android.permission.CAMERA: granted=true
      android.permission.READ_CONTACTS: granted=false
    User 0: ceDataInode=1 installed=true hidden=false suspended=false stopped=false notLaunched=false enabled=0 instant=false
"""

    def test_parse_package_info(self):
        info = parse_package_info(self.SAMPLE_DUMPSYS)
        self.assertEqual(info["version_name"], "4.2.0")
        self.assertEqual(info["version_code"], 42)
        self.assertEqual(info["min_sdk"], 24)
        self.assertEqual(info["target_sdk"], 34)
        self.assertEqual(info["installer"], "com.android.vending")
        self.assertEqual(info["first_install_time"], "2026-01-02 03:04:05")
        self.assertEqual(info["code_path"], "/data/app/~~abc==/com.example.app-xyz==")
        self.assertEqual(info["data_dir"], "/data/user/0/com.example.app")
        self.assertIsNone(info["enabled"])
        self.assertEqual(info["granted_permissions"], ["android.permission.CAMERA", "android.permission.INTERNET", "android.permission.POST_NOTIFICATIONS"])

    def test_parse_package_info_disabled_and_missing(self):
        self.assertIsNone(parse_package_info("Unable to find package: com.missing"))
        info = parse_package_info("versionName=1.0\nUser 0: enabled=3\n")
        self.assertFalse(info["enabled"])

    def test_package_info(self):
        self.adb.shell_fn = lambda s, a: result(out=self.SAMPLE_DUMPSYS)
        payload = package_info(self.adb, self.config, None, "com.example.app")
        self.assertEqual(payload["package"], "com.example.app")
        self.assertEqual(payload["version_code"], 42)
        self.assertEqual(payload["device"], "192.168.1.5:37000")

    def test_package_info_not_found(self):
        self.adb.shell_fn = lambda s, a: result(out="Unable to find package: com.missing\n")
        with self.assertRaises(ProotADBError) as ctx:
            package_info(self.adb, self.config, None, "com.missing")
        self.assertEqual(ctx.exception.code, "PACKAGE_NOT_FOUND")


class FakeStream:
    def __init__(self, lines, interrupt_after=None):
        self.lines = lines
        self.interrupt_after = interrupt_after
        self.terminated = False
        self.killed = False

        def generator():
            for index, line in enumerate(lines):
                yield line
                if interrupt_after is not None and index + 1 >= interrupt_after:
                    raise KeyboardInterrupt

        self.stdout = generator()

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class LogsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = Config.load(path=str(Path(self.tmp.name) / "config.json"))
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]

    def tearDown(self):
        self.tmp.cleanup()

    def test_logs_dump_with_pid_filter(self):
        self.adb.shell_fn = lambda s, a: result(out="4321\n") if a[0] == "pidof" else result()
        self.adb.run_fn = lambda serial, args: result(out="12-25 10:00:00.000  4321  4321 I Demo: hello\n12-25 10:00:01.000  4321  4321 E Demo: oops\n")
        payload = collect_logs(self.adb, self.config, None, package="com.example.app", lines=50)
        self.assertEqual(payload["filter"], "pid")
        self.assertEqual(payload["pid"], 4321)
        self.assertEqual(payload["buffers"], ["main"])
        self.assertEqual(payload["line_count"], 2)
        self.assertEqual(payload["lines"][0], "12-25 10:00:00.000  4321  4321 I Demo: hello")
        args = self.adb.calls_named("run")[0][2]
        self.assertEqual(args, ["logcat", "-d", "-t", "50", "--pid=4321"])

    def test_logs_package_not_running_filters_and_includes_crash_buffer(self):
        self.adb.shell_fn = lambda s, a: result(rc=1, out="") if a[0] == "pidof" else result()

        def run_fn(serial, args):
            if "-b" in args and "crash" in args:
                return result(out="12-25 E AndroidRuntime: Process: com.example.app, PID: 111\n12-25 E AndroidRuntime: other app crash\n")
            return result(out="12-25 I ActivityManager: Start proc com.example.app\n12-25 I Other: unrelated\n")

        self.adb.run_fn = run_fn
        payload = collect_logs(self.adb, self.config, None, package="com.example.app", lines=20)
        self.assertEqual(payload["filter"], "package_text")
        self.assertIsNone(payload["pid"])
        self.assertEqual(payload["buffers"], ["main", "crash"])
        self.assertEqual(payload["line_count"], 2)
        self.assertTrue(payload["lines"][0].startswith("12-25 E AndroidRuntime: Process: com.example.app"))
        self.assertIn("Start proc com.example.app", payload["lines"][1])
        self.assertNotIn("unrelated", payload["text"])

    def test_logs_pid_flag_fallback_for_old_logcat(self):
        self.adb.shell_fn = lambda s, a: result(out="4321\n") if a[0] == "pidof" else result()
        calls = []

        def run_fn(serial, args):
            calls.append(args)
            if "--pid=4321" in args:
                return result(rc=1, out="logcat: Unknown option --pid\n")
            return result(out="12-25 I Demo: com.example.app line\n12-25 I Demo: other\n")

        self.adb.run_fn = run_fn
        payload = collect_logs(self.adb, self.config, None, package="com.example.app", lines=10)
        self.assertEqual(payload["filter"], "package_text")
        self.assertEqual(payload["line_count"], 1)
        self.assertNotIn("--pid=4321", calls[1])
        # Third call reads the crash buffer for the non-running package.
        self.assertEqual(len(calls), 3)
        self.assertIn("-b", calls[2])
        self.assertIn("crash", calls[2])

    def test_logs_level_and_tag_filter_spec(self):
        self.adb.run_fn = lambda serial, args: result(out="line\n")
        payload = collect_logs(self.adb, self.config, None, level="e", tag="MyTag", lines=5)
        self.assertEqual(payload["lines"], ["line"])
        args = self.adb.calls_named("run")[0][2]
        self.assertEqual(args, ["logcat", "-d", "-t", "5", "MyTag:E"])
        self.assertEqual(payload["level"], "E")
        self.assertEqual(payload["tag"], "MyTag")

    def test_logs_clear(self):
        self.adb.shell_fn = lambda s, a: result(out="")
        payload = collect_logs(self.adb, self.config, None, clear=True)
        self.assertTrue(payload["cleared"])
        self.assertEqual(self.adb.calls_named("shell")[0][2], ["logcat", "-c"])

    def test_logs_validation(self):
        for kwargs in (
            {"lines": 0},
            {"lines": 100001},
            {"level": "X"},
            {"tag": "bad tag"},
            {"package": "bad pkg"},
        ):
            with self.assertRaises(ProotADBError) as ctx:
                collect_logs(self.adb, self.config, None, **kwargs)
            self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT", msg=str(kwargs))
        self.assertEqual(self.adb.calls, [])

    def test_logs_failure_and_timeout(self):
        self.adb.run_fn = lambda serial, args: result(rc=1, out="error: closed\n")
        with self.assertRaises(ProotADBError) as ctx:
            collect_logs(self.adb, self.config, None)
        self.assertEqual(ctx.exception.code, "LOGS_FAILED")
        self.adb.run_fn = lambda serial, args: result(timed_out=True)
        with self.assertRaises(ProotADBError) as ctx2:
            collect_logs(self.adb, self.config, None, timeout=1)
        self.assertEqual(ctx2.exception.code, "LOGS_FAILED")
        self.assertIn("timed out", ctx2.exception.message)

    def test_logs_follow_streams_and_handles_interrupt(self):
        stream = FakeStream(["line one\n", "line two\n"], interrupt_after=2)
        self.adb.stream_factory = lambda serial, args: stream
        dest = io.StringIO()
        payload = collect_logs(self.adb, self.config, None, follow=True, stream_out=dest)
        self.assertEqual(dest.getvalue(), "line one\nline two\n")
        self.assertTrue(payload["follow"])
        self.assertTrue(payload["interrupted"])
        self.assertTrue(stream.terminated)

    def test_logs_follow_json_rejected_by_cli(self):
        rc, out, err = run_main(["logs", "--follow", "--json"], fake_adb=self.adb, config_path=Path(self.tmp.name) / "c.json")
        self.assertEqual(rc, 2)
        payload = __import__("json").loads(out)
        self.assertEqual(payload["error"]["code"], "INVALID_ARGUMENT")
        self.assertIn("--lines", payload["error"]["hint"])


class LifecycleCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_install_uninstall_launch_stop_restart_packages_info_logs(self):
        state = {"running": True}

        def shell(serial, args):
            if args[:2] == ["pm", "path"]:
                return result(out="package:/data/app/com.example.app/base.apk\n")
            if args[:3] == ["cmd", "package", "resolve-activity"]:
                return result(out="com.example.app/.MainActivity\n")
            if args[:2] == ["am", "start"]:
                state["running"] = True
                return result(out="Status: ok\nComplete\n")
            if args[:2] == ["am", "force-stop"]:
                state["running"] = False
                return result(out="")
            if args[0] == "pidof":
                return result(out="777\n") if state["running"] else result(rc=1, out="")
            if args[:2] == ["pm", "list"]:
                return result(out="package:com.example.app\npackage:com.other.app\n")
            if args[:2] == ["dumpsys", "package"]:
                return result(out=PackagesAndInfoTests.SAMPLE_DUMPSYS)
            return result()

        self.adb.shell_fn = shell
        self.adb.run_fn = lambda serial, args: result(out="12-25 I Demo: hello\n")
        toolchain_patch = {"prootadb.cli.discover_toolchain": lambda **k: StubToolchain()}
        inspect_patch = {"prootadb.installer.inspect_apk": lambda *a, **k: {"package_name": "com.example.app"}}

        rc, out, err = run_main(["install", str(FIXTURE_APK), "--json"], fake_adb=self.adb, config_path=self.cfg, patches={**toolchain_patch, **inspect_patch})
        self.assertEqual(rc, 0, msg=err)
        payload = __import__("json").loads(out)
        self.assertTrue(payload["verified"])
        self.assertEqual(payload["package_name"], "com.example.app")

        rc, out, err = run_main(["launch", "com.example.app", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(__import__("json").loads(out)["verified_runtime"])

        rc, out, err = run_main(["restart", "com.example.app", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(__import__("json").loads(out)["restarted"])

        rc, out, err = run_main(["packages", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(__import__("json").loads(out)["count"], 2)

        rc, out, err = run_main(["info", "com.example.app", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(__import__("json").loads(out)["version_name"], "4.2.0")

        rc, out, err = run_main(["logs", "--package", "com.example.app", "--lines", "10", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(__import__("json").loads(out)["lines"], ["12-25 I Demo: hello"])

        rc, out, err = run_main(["stop", "com.example.app", "--json"], fake_adb=self.adb, config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(__import__("json").loads(out)["stopped"])


if __name__ == "__main__":
    unittest.main()
