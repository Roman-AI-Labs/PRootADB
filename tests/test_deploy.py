"""Gradle project detection, build-and-deploy workflow, and confirmation tests."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FIXTURE_APK, FakeAdb, StubToolchain, dev, result, run_main

from prootadb.config import Config
from prootadb.deploy import (
    confirm_build,
    detect_project,
    find_built_apk,
    parse_settings_modules,
    run_deploy,
)
from prootadb.errors import ProotADBError
from prootadb.output import Output

DEFAULT_GRADLEW = """#!/bin/sh
set -e
printf 'ARGS=%s\\nANDROID_HOME=%s\\nANDROID_SDK_ROOT=%s\\nJAVA_HOME=%s\\n' "$*" "$ANDROID_HOME" "$ANDROID_SDK_ROOT" "$JAVA_HOME" > build-invocation.txt
mkdir -p app/build/outputs/apk/debug
cp "{fixture}" app/build/outputs/apk/debug/app-debug.apk
echo "BUILD SUCCESSFUL"
""".format(fixture=FIXTURE_APK)

INSPECTION = {
    "path": str(FIXTURE_APK),
    "file_size": 8619,
    "package_name": "com.example.prootadb.demo",
    "version_name": "1.2.3",
    "version_code": 7,
    "min_sdk": 24,
    "target_sdk": 34,
    "application_label": "Hello PRoot",
    "launchable_activity": "com.example.prootadb.demo.MainActivity",
    "signing": {"available": True, "verified": True, "signers": [], "schemes": {}, "errors": []},
    "metadata_tool": "aapt2",
    "missing_dependencies": [],
    "warnings": [],
}


def make_project(
    root,
    modules=("app",),
    app_modules=("app",),
    gradlew_body=None,
    wrapper_jar=True,
    settings_text=None,
    gradlew_executable=True,
):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "gradle" / "wrapper").mkdir(parents=True, exist_ok=True)
    if settings_text is None:
        settings_text = "include " + ", ".join(f"':{m}'" for m in modules) + "\n"
    (root / "settings.gradle").write_text(settings_text)
    for module in modules:
        directory = root / module
        directory.mkdir(parents=True, exist_ok=True)
        plugin = "com.android.application" if module in app_modules else "com.android.library"
        (directory / "build.gradle").write_text(f"plugins {{ id '{plugin}' }}\n")
    if wrapper_jar:
        (root / "gradle" / "wrapper" / "gradle-wrapper.jar").write_text("dummy")
    gradlew = root / "gradlew"
    gradlew.write_text(gradlew_body if gradlew_body is not None else DEFAULT_GRADLEW)
    os.chmod(gradlew, 0o755 if gradlew_executable else 0o644)
    return root


class ProjectDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_standard_project(self):
        proj = make_project(self.root / "proj", modules=("app", "lib"), app_modules=("app",))
        info = detect_project(str(proj))
        self.assertEqual(info["module"], "app")
        self.assertEqual(info["module_label"], ":app")
        self.assertEqual(info["app_modules"], [":app"])
        self.assertEqual(info["project_dir"], str(proj))
        self.assertEqual(info["wrapper"], str(proj / "gradlew"))
        self.assertEqual(info["settings_file"], str(proj / "settings.gradle"))
        self.assertEqual(info["module_dir"], str(proj / "app"))

    def test_parse_settings_modules_groovy_and_kts(self):
        self.assertEqual(parse_settings_modules("include ':app', ':lib'\n"), ["app", "lib"])
        self.assertEqual(parse_settings_modules('include(":app", ":feature:login")\n'), ["app", "feature:login"])
        self.assertEqual(parse_settings_modules("include(\n  ':app',\n  ':core'\n)\n"), ["app", "core"])
        self.assertEqual(parse_settings_modules("rootProject.name = 'x'\n"), [])

    def test_multiple_app_modules_require_selection(self):
        proj = make_project(self.root / "multi", modules=("app", "app2"), app_modules=("app", "app2"))
        with self.assertRaises(ProotADBError) as ctx:
            detect_project(str(proj))
        self.assertEqual(ctx.exception.code, "AMBIGUOUS_MODULE")
        self.assertEqual(ctx.exception.details["app_modules"], [":app", ":app2"])
        self.assertIn("--module", ctx.exception.hint)
        info = detect_project(str(proj), module=":app2")
        self.assertEqual(info["module"], "app2")

    def test_module_selection_errors(self):
        proj = make_project(self.root / "proj", modules=("app", "lib"), app_modules=("app",))
        with self.assertRaises(ProotADBError) as ctx:
            detect_project(str(proj), module="nope")
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_PROJECT")
        with self.assertRaises(ProotADBError) as ctx2:
            detect_project(str(proj), module="lib")
        self.assertEqual(ctx2.exception.code, "UNSUPPORTED_PROJECT")
        self.assertIn("com.android.application", ctx2.exception.message)

    def test_no_application_module(self):
        proj = make_project(self.root / "libonly", modules=("lib",), app_modules=())
        with self.assertRaises(ProotADBError) as ctx:
            detect_project(str(proj))
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_PROJECT")
        self.assertIn("No Android application module", ctx.exception.message)

    def test_unsupported_project_conditions(self):
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(ProotADBError) as ctx:
            detect_project(str(empty))
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_PROJECT")
        with self.assertRaises(ProotADBError) as ctx2:
            detect_project(str(self.root / "does-not-exist"))
        self.assertEqual(ctx2.exception.code, "UNSUPPORTED_PROJECT")

        no_wrapper = make_project(self.root / "nowrapper")
        (no_wrapper / "gradlew").unlink()
        with self.assertRaises(ProotADBError) as ctx3:
            detect_project(str(no_wrapper))
        self.assertIn("gradlew", ctx3.exception.message)
        self.assertIn("gradle wrapper", ctx3.exception.hint)

        non_exec = make_project(self.root / "nonexec", gradlew_executable=False)
        with self.assertRaises(ProotADBError) as ctx4:
            detect_project(str(non_exec))
        self.assertIn("not executable", ctx4.exception.message)

        no_jar = make_project(self.root / "nojar", wrapper_jar=False)
        with self.assertRaises(ProotADBError) as ctx5:
            detect_project(str(no_jar))
        self.assertIn("gradle-wrapper.jar", ctx5.exception.message)


class FindApkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.module = self.root / "app"
        (self.module / "build" / "outputs" / "apk" / "debug").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _put(self, rel, src=FIXTURE_APK):
        dest = self.module / "build" / "outputs" / "apk" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return dest

    def test_finds_debug_apk_ignoring_tests_and_unsigned(self):
        expected = self._put("debug/app-debug.apk")
        self._put("androidTest/debug/app-debug-androidTest.apk")
        unsigned = self.module / "build" / "outputs" / "apk" / "release" / "app-release-unsigned.apk"
        unsigned.parent.mkdir(parents=True, exist_ok=True)
        unsigned.write_bytes(b"not an apk")
        found = find_built_apk(str(self.module), "debug")
        self.assertEqual(found, expected)

    def test_flavor_variant_matching(self):
        expected = self._put("free/debug/app-free-debug.apk")
        self._put("paid/debug/app-paid-debug.apk")
        found = find_built_apk(str(self.module), "freeDebug")
        self.assertEqual(found, expected)

    def test_single_candidate_fallback(self):
        expected = self._put("production/release/app-release.apk")
        found = find_built_apk(str(self.module), "release")
        self.assertEqual(found, expected)

    def test_multiple_matching_apks_raises(self):
        self._put("debug/app-debug.apk")
        self._put("debug/app-debug-universal.apk")
        with self.assertRaises(ProotADBError) as ctx:
            find_built_apk(str(self.module), "debug")
        self.assertEqual(ctx.exception.code, "MULTIPLE_APKS")
        self.assertEqual(len(ctx.exception.details["apks"]), 2)

    def test_no_matching_apk(self):
        with self.assertRaises(ProotADBError) as ctx:
            find_built_apk(str(self.module), "debug")
        self.assertEqual(ctx.exception.code, "APK_NOT_FOUND")
        self._put("debug/app-debug.apk")
        with self.assertRaises(ProotADBError) as ctx2:
            find_built_apk(str(self.module), "release")
        self.assertEqual(ctx2.exception.code, "APK_NOT_FOUND")

    def test_stale_apk_rejected(self):
        self._put("debug/app-debug.apk")
        with self.assertRaises(ProotADBError) as ctx:
            find_built_apk(str(self.module), "debug", built_after=10**12)
        self.assertEqual(ctx.exception.code, "BUILD_FAILED")
        self.assertIn("stale", ctx.exception.message)

    def test_only_unsigned_apk_rejected(self):
        dest = self.module / "build" / "outputs" / "apk" / "release" / "app-release-unsigned.apk"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(FIXTURE_APK, dest)
        with self.assertRaises(ProotADBError) as ctx:
            find_built_apk(str(self.module), "release")
        self.assertEqual(ctx.exception.code, "BUILD_FAILED")
        self.assertIn("unsigned", ctx.exception.message)

    def test_invalid_apk_file_rejected(self):
        dest = self.module / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
        dest.write_bytes(b"not a zip")
        with self.assertRaises(ProotADBError) as ctx:
            find_built_apk(str(self.module), "debug")
        self.assertEqual(ctx.exception.code, "APK_INVALID")


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.out = Output(json_mode=False, stdout=__import__("io").StringIO(), stderr=__import__("io").StringIO(), color=False)
        self.json_out = Output(json_mode=True, stdout=__import__("io").StringIO(), stderr=__import__("io").StringIO(), color=False)

    def test_assume_yes(self):
        self.assertTrue(confirm_build(self.out, assume_yes=True, stdin_isatty=False))

    def test_non_interactive_requires_yes(self):
        for out in (self.out, self.json_out):
            with self.assertRaises(ProotADBError) as ctx:
                confirm_build(out, assume_yes=False, stdin_isatty=False)
            self.assertEqual(ctx.exception.code, "CONFIRMATION_REQUIRED")
            self.assertIn("--yes", ctx.exception.hint)

    def test_interactive_prompt_accept_and_decline(self):
        with mock.patch("builtins.input", return_value="y"):
            self.assertTrue(confirm_build(self.out, assume_yes=False, stdin_isatty=True))
        with mock.patch("builtins.input", return_value="n"):
            with self.assertRaises(ProotADBError) as ctx:
                confirm_build(self.out, assume_yes=False, stdin_isatty=True)
            self.assertEqual(ctx.exception.code, "CONFIRMATION_REQUIRED")
        with mock.patch("builtins.input", side_effect=EOFError):
            with self.assertRaises(ProotADBError):
                confirm_build(self.out, assume_yes=False, stdin_isatty=True)

    def test_json_mode_never_prompts(self):
        with mock.patch("builtins.input", side_effect=AssertionError("must not prompt")):
            with self.assertRaises(ProotADBError) as ctx:
                confirm_build(self.json_out, assume_yes=False, stdin_isatty=True)
            self.assertEqual(ctx.exception.code, "CONFIRMATION_REQUIRED")

    def test_confirm_fn(self):
        self.assertTrue(confirm_build(self.out, confirm_fn=lambda: True))
        with self.assertRaises(ProotADBError):
            confirm_build(self.out, confirm_fn=lambda: False)


class DeployWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proj = make_project(self.root / "proj")
        self.config = Config.load(path=str(self.root / "config.json"))
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        self.state = {"running": False}

        def shell(serial, args):
            if args[:2] == ["pm", "path"]:
                return result(out="package:/data/app/~~x/com.example.prootadb.demo/base.apk\n")
            if args[:3] == ["cmd", "package", "resolve-activity"]:
                return result(out="priority=0\ncom.example.prootadb.demo/.MainActivity\n")
            if args[:2] == ["am", "start"]:
                self.state["running"] = True
                return result(out="Starting: Intent\nStatus: ok\nComplete\n")
            if args[:2] == ["am", "force-stop"]:
                self.state["running"] = False
                return result(out="")
            if args[0] == "pidof":
                return result(out="4321\n") if self.state["running"] else result(rc=1, out="")
            return result()

        self.adb.shell_fn = shell

    def tearDown(self):
        self.tmp.cleanup()

    def run_deploy_patched(self, **kwargs):
        options = dict(
            project_dir=str(self.proj),
            assume_yes=True,
            toolchain=StubToolchain(),
            stdin_isatty=False,
            sleep_fn=lambda s: None,
        )
        options.update(kwargs)
        with mock.patch("prootadb.deploy.inspect_apk", return_value=dict(INSPECTION)):
            return run_deploy(self.adb, self.config, None, **options)

    def test_deploy_success_end_to_end(self):
        res = self.run_deploy_patched()
        self.assertEqual(res["stages"], {"build": "ok", "install": "ok", "launch": "ok"})
        self.assertEqual(res["project"]["module"], ":app")
        self.assertEqual(res["project"]["task"], ":app:assembleDebug")
        self.assertEqual(res["build"]["success"], True)
        self.assertEqual(res["build"]["exit_code"], 0)
        apk_path = Path(res["build"]["apk"])
        self.assertTrue(apk_path.is_file())
        self.assertTrue(str(apk_path).endswith("app/build/outputs/apk/debug/app-debug.apk"))
        self.assertTrue(Path(res["build"]["log_file"]).is_file())
        self.assertEqual(res["apk"]["package_name"], "com.example.prootadb.demo")
        self.assertTrue(res["apk"]["signing_verified"])
        self.assertTrue(res["install"]["verified"])
        self.assertEqual(res["install"]["verification"], "pm_path")
        self.assertEqual(res["launch"]["component"], "com.example.prootadb.demo/.MainActivity")
        self.assertEqual(res["launch"]["pid"], 4321)
        self.assertTrue(res["launch"]["verified_runtime"])
        invocation = (self.proj / "build-invocation.txt").read_text()
        self.assertIn("ARGS=:app:assembleDebug --console=plain", invocation)
        self.assertIn("ANDROID_HOME=/sdk", invocation)
        self.assertIn("ANDROID_SDK_ROOT=/sdk", invocation)
        self.assertIn("JAVA_HOME=/stub/jdk", invocation)

    def test_deploy_no_launch(self):
        res = self.run_deploy_patched(launch=False)
        self.assertEqual(res["stages"], {"build": "ok", "install": "ok", "launch": "skipped"})
        self.assertIsNone(res["launch"])
        start_calls = [c for c in self.adb.calls_named("shell") if c[2][:2] == ["am", "start"]]
        self.assertEqual(start_calls, [])
        self.assertTrue(res["install"]["verified"])

    def test_deploy_requires_confirmation_and_does_not_run_gradlew(self):
        with mock.patch("prootadb.deploy.inspect_apk", return_value=dict(INSPECTION)):
            with self.assertRaises(ProotADBError) as ctx:
                run_deploy(self.adb, self.config, None, project_dir=str(self.proj), assume_yes=False, toolchain=StubToolchain(), stdin_isatty=False)
        self.assertEqual(ctx.exception.code, "CONFIRMATION_REQUIRED")
        self.assertFalse((self.proj / "build-invocation.txt").exists())
        self.assertEqual(self.adb.calls_named("install"), [])

    def test_deploy_build_failure(self):
        failing = make_project(
            self.root / "failing",
            gradlew_body="#!/bin/sh\necho 'FAILURE: Build failed with an exception.' >&2\necho 'error: cannot find symbol'\nexit 2\n",
        )
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched(project_dir=str(failing))
        err = ctx.exception
        self.assertEqual(err.code, "BUILD_FAILED")
        build = err.details["build"]
        self.assertFalse(build["success"])
        self.assertEqual(build["exit_code"], 2)
        self.assertIn("cannot find symbol", build["output_tail"])
        self.assertTrue(Path(build["log_file"]).is_file())
        self.assertEqual(self.adb.calls_named("install"), [])

    def test_deploy_build_timeout(self):
        slow = make_project(self.root / "slow", gradlew_body="#!/bin/sh\nsleep 5\necho done\n")
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched(project_dir=str(slow), timeout=0.4)
        self.assertEqual(ctx.exception.code, "BUILD_FAILED")
        self.assertTrue(ctx.exception.details["build"]["timed_out"])

    def test_deploy_install_failure_preserves_build_stage(self):
        self.adb.install_fn = lambda apk, serial: result(
            rc=1, out="Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]\n"
        )
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched()
        err = ctx.exception
        self.assertEqual(err.code, "INSTALL_FAILED")
        self.assertTrue(err.details["build"]["success"])
        self.assertEqual(err.details["reason"], "INSTALL_FAILED_UPDATE_INCOMPATIBLE")
        start_calls = [c for c in self.adb.calls_named("shell") if c[2][:2] == ["am", "start"]]
        self.assertEqual(start_calls, [])

    def test_deploy_launch_failure_preserves_build_and_install_stages(self):
        # Replace shell handler but keep the install verification path working.
        original = self.adb.shell_fn

        def combined(serial, args):
            if args[:2] == ["am", "start"]:
                return result(out="Starting: Intent\nError type 3\nError: Activity class does not exist.\n")
            return original(serial, args)

        self.adb.shell_fn = combined
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched()
        err = ctx.exception
        self.assertEqual(err.code, "LAUNCH_FAILED")
        self.assertTrue(err.details["build"]["success"])
        self.assertTrue(err.details["install"]["verified"])

    def test_deploy_invalid_variant(self):
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched(variant="debug; rm -rf /")
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")
        self.assertFalse((self.proj / "build-invocation.txt").exists())

    def test_deploy_variant_release_task(self):
        release_proj = make_project(
            self.root / "rel",
            gradlew_body="#!/bin/sh\nmkdir -p app/build/outputs/apk/release\ncp '{f}' app/build/outputs/apk/release/app-release.apk\necho ok\n".format(f=FIXTURE_APK),
        )
        res = self.run_deploy_patched(project_dir=str(release_proj), variant="release", launch=False)
        self.assertEqual(res["project"]["task"], ":app:assembleRelease")
        self.assertTrue(res["build"]["apk"].endswith("app-release.apk"))

    def test_deploy_gradle_args_forwarded(self):
        res = self.run_deploy_patched(gradle_args=["--stacktrace", "-Pfoo=bar"])
        self.assertTrue(res["build"]["success"])
        invocation = (self.proj / "build-invocation.txt").read_text()
        self.assertIn("--stacktrace -Pfoo=bar", invocation)

    def test_deploy_multiple_devices_requires_selection(self):
        self.adb.devices_queue = [[dev("a:1"), dev("b:2")]]
        with self.assertRaises(ProotADBError) as ctx:
            self.run_deploy_patched()
        self.assertEqual(ctx.exception.code, "MULTIPLE_DEVICES")
        self.assertFalse((self.proj / "build-invocation.txt").exists())


class DeployCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.proj = make_project(self.root / "proj")
        self.cfg = self.root / "config.json"
        self.adb = FakeAdb()
        self.adb.devices_queue = [[dev("192.168.1.5:37000")]]
        state = {"running": False}

        def shell(serial, args):
            if args[:2] == ["pm", "path"]:
                return result(out="package:/data/app/com.example.prootadb.demo/base.apk\n")
            if args[:3] == ["cmd", "package", "resolve-activity"]:
                return result(out="com.example.prootadb.demo/.MainActivity\n")
            if args[:2] == ["am", "start"]:
                state["running"] = True
                return result(out="Status: ok\nComplete\n")
            if args[0] == "pidof":
                return result(out="4321\n") if state["running"] else result(rc=1, out="")
            return result()

        self.adb.shell_fn = shell
        self.patches = {
            "prootadb.cli.discover_toolchain": lambda **k: StubToolchain(),
            "prootadb.deploy.inspect_apk": lambda *a, **k: dict(INSPECTION),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_deploy_json_success(self):
        rc, out, err = run_main(
            ["deploy", "--project", str(self.proj), "--yes", "--json"],
            fake_adb=self.adb, config_path=self.cfg, patches=self.patches,
        )
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "deploy")
        self.assertEqual(payload["stages"], {"build": "ok", "install": "ok", "launch": "ok"})
        self.assertIsNone(payload["error"])
        self.assertIn("Building :app:assembleDebug", err)
        self.assertNotIn("Building :app:assembleDebug", out)

    def test_cli_deploy_requires_yes_in_json_mode(self):
        rc, out, err = run_main(
            ["deploy", "--project", str(self.proj), "--json"],
            fake_adb=self.adb, config_path=self.cfg, patches=self.patches,
        )
        self.assertEqual(rc, 22)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "CONFIRMATION_REQUIRED")
        self.assertFalse((self.proj / "build-invocation.txt").exists())

    def test_cli_deploy_no_launch_json(self):
        rc, out, err = run_main(
            ["deploy", "--project", str(self.proj), "--yes", "--no-launch", "--json"],
            fake_adb=self.adb, config_path=self.cfg, patches=self.patches,
        )
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertEqual(payload["stages"]["launch"], "skipped")
        self.assertIsNone(payload["launch"])


if __name__ == "__main__":
    unittest.main()
