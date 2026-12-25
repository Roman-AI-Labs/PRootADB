"""APK inspection: parsers, tool fallbacks, real fixture, and CLI JSON tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FIXTURE_APK, StubTool, StubToolchain, run_main

from prootadb import toolchain as toolchain_module
from prootadb.errors import ProotADBError
from prootadb.inspector import (
    inspect_apk,
    parse_aapt_badging,
    parse_apksigner_output,
)
from prootadb.toolchain import ToolInfo, Toolchain, discover_toolchain

AAPT2_OUTPUT = """package: name='com.example.demo' versionCode='42' versionName='4.2.0' platformBuildVersionName='16' compileSdkVersion='36'
minSdkVersion:'24'
targetSdkVersion:'34'
application-label:'Bob\\'s Demo'
application: label='Bob\\'s Demo' icon='res/mipmap.png'
launchable-activity: name='com.example.demo.MainActivity'  label='' icon=''
"""

APKSIGNER_OUTPUT = """Verifies
Verified using v1 scheme (JAR signing): false
Verified using v2 scheme (APK Signature Scheme v2): true
Verified using v3 scheme (APK Signature Scheme v3): true
Verified using v3.1 scheme (APK Signature Scheme v3.1): false
Verified using v4 scheme (APK Signature Scheme v4): false
Verified for SourceStamp: false
Number of signers: 1
Signer #1 certificate DN: C=US, O=Android, CN=Android Debug
Signer #1 certificate SHA-256 digest: aabbccdd
Signer #1 certificate SHA-1 digest: 11223344
Signer #1 certificate MD5 digest: 55667788
Signer #1 key algorithm: RSA
Signer #1 key size (bits): 2048
"""


class ParserTests(unittest.TestCase):
    def test_parse_aapt_badging(self):
        parsed = parse_aapt_badging(AAPT2_OUTPUT)
        self.assertEqual(parsed["package_name"], "com.example.demo")
        self.assertEqual(parsed["version_name"], "4.2.0")
        self.assertEqual(parsed["version_code"], 42)
        self.assertEqual(parsed["min_sdk"], 24)
        self.assertEqual(parsed["target_sdk"], 34)
        self.assertEqual(parsed["application_label"], "Bob's Demo")
        self.assertEqual(parsed["launchable_activity"], "com.example.demo.MainActivity")

    def test_parse_aapt_badging_legacy_sdk_version(self):
        parsed = parse_aapt_badging("package: name='com.legacy.app' versionCode='1' versionName='1.0'\nsdkVersion:'21'\napplication: label='Legacy'\n")
        self.assertEqual(parsed["min_sdk"], 21)
        self.assertIsNone(parsed["target_sdk"])
        self.assertEqual(parsed["application_label"], "Legacy")

    def test_parse_aapt_badging_missing_values_are_none(self):
        parsed = parse_aapt_badging("package: name='com.x.y' versionCode='3'\n")
        self.assertEqual(parsed["package_name"], "com.x.y")
        self.assertIsNone(parsed["version_name"])
        self.assertEqual(parsed["version_code"], 3)
        self.assertIsNone(parsed["min_sdk"])
        self.assertIsNone(parsed["application_label"])
        self.assertIsNone(parsed["launchable_activity"])

    def test_parse_apksigner_output(self):
        parsed = parse_apksigner_output(APKSIGNER_OUTPUT)
        self.assertTrue(parsed["verified"])
        self.assertEqual(parsed["schemes"]["v1"], False)
        self.assertEqual(parsed["schemes"]["v2"], True)
        self.assertEqual(parsed["schemes"]["v3.1"], False)
        self.assertEqual(len(parsed["signers"]), 1)
        signer = parsed["signers"][0]
        self.assertEqual(signer["dn"], "C=US, O=Android, CN=Android Debug")
        self.assertEqual(signer["sha256"], "aabbccdd")
        self.assertEqual(signer["sha1"], "11223344")
        self.assertEqual(signer["md5"], "55667788")
        self.assertEqual(signer["key_algorithm"], "RSA")
        self.assertEqual(signer["key_size"], 2048)

    def test_parse_apksigner_new_v3_signer_format(self):
        output = """Verifies
Verified using v2 scheme (APK Signature Scheme v2): true
Verified using v3 scheme (APK Signature Scheme v3): true
Verified using v3.2 scheme (APK Signature Scheme v3.2): false
Number of signers: 1
V3.0 Signer: certificate DN: C=US, O=Android, CN=Android Debug
V3.0 Signer: certificate SHA-256 digest: aabbccdd
V3.0 Signer: certificate SHA-1 digest: 11223344
V3.0 Signer: certificate MD5 digest: 55667788
V3.0 Signer: key algorithm: RSA
V3.0 Signer: key size (bits): 2048
WARNING: A restricted method in java.lang.System has been called
ERROR: example error
"""
        parsed = parse_apksigner_output(output)
        self.assertTrue(parsed["verified"])
        self.assertEqual(parsed["schemes"]["v3.2"], False)
        self.assertEqual(len(parsed["signers"]), 1)
        signer = parsed["signers"][0]
        self.assertEqual(signer["dn"], "C=US, O=Android, CN=Android Debug")
        self.assertEqual(signer["sha256"], "aabbccdd")
        self.assertEqual(signer["sha1"], "11223344")
        self.assertEqual(signer["md5"], "55667788")
        self.assertEqual(signer["key_algorithm"], "RSA")
        self.assertEqual(signer["key_size"], 2048)
        self.assertEqual(parsed["warnings"], ["WARNING: A restricted method in java.lang.System has been called"])
        self.assertEqual(parsed["errors"], ["ERROR: example error"])

    def test_parse_apksigner_new_format_multiple_signers(self):
        output = """Verifies
Number of signers: 2
V3.0 Signer: certificate DN: CN=First
V3.0 Signer: certificate SHA-256 digest: 1111
V3.0 Signer: certificate DN: CN=Second
V3.0 Signer: certificate SHA-256 digest: 2222
"""
        parsed = parse_apksigner_output(output)
        self.assertEqual([s["dn"] for s in parsed["signers"]], ["CN=First", "CN=Second"])
        self.assertEqual([s["sha256"] for s in parsed["signers"]], ["1111", "2222"])

    def test_parse_apksigner_does_not_verify(self):
        parsed = parse_apksigner_output("DOES NOT VERIFY\nERROR: JAR signer CERT.RSA: JAR signature META-INF/CERT.SF indicates the APK is signed using APK Signature Scheme v2 but no signature was found\n")
        self.assertFalse(parsed["verified"])
        self.assertEqual(len(parsed["errors"]), 1)
        self.assertIn("JAR signature", parsed["errors"][0])


class RealToolInspectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_inspect_real_fixture_with_real_tools(self):
        tc = discover_toolchain()
        if tc.any_metadata_tool() is None:
            self.skipTest("No APK metadata tool (aapt2/aapt/apkanalyzer) available on this machine")
        result = inspect_apk(str(FIXTURE_APK), toolchain=tc)
        self.assertEqual(result["package_name"], "com.example.prootadb.demo")
        self.assertEqual(result["version_name"], "1.2.3")
        self.assertEqual(result["version_code"], 7)
        self.assertEqual(result["min_sdk"], 24)
        self.assertEqual(result["target_sdk"], 34)
        self.assertEqual(result["application_label"], "Hello PRoot")
        self.assertEqual(result["launchable_activity"], "com.example.prootadb.demo.MainActivity")
        self.assertIn(result["metadata_tool"], ("aapt2", "aapt", "apkanalyzer"))
        self.assertEqual(result["missing_dependencies"], [])
        signing = result["signing"]
        if tc.get("apksigner") is not None:
            self.assertTrue(signing["available"])
            self.assertTrue(signing["verified"])
            self.assertGreaterEqual(len(signing["signers"]), 1)
            self.assertIn("Android Debug", signing["signers"][0]["dn"])
            self.assertEqual(len(signing["signers"][0]["sha256"]), 64)
        else:
            self.assertFalse(signing["available"])
            self.assertIn("apksigner", result["missing_dependencies"])

    def test_cli_inspect_json_real_tools(self):
        tc = discover_toolchain()
        if tc.any_metadata_tool() is None:
            self.skipTest("No APK metadata tool available on this machine")
        rc, out, err = run_main(["inspect", str(FIXTURE_APK), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 0, msg=err)
        payload = json.loads(out)
        self.assertTrue(payload["success"])
        self.assertEqual(payload["operation"], "inspect")
        self.assertIsNone(payload["error"])
        apk = payload["apk"]
        self.assertEqual(apk["package_name"], "com.example.prootadb.demo")
        self.assertEqual(apk["version_code"], 7)
        self.assertEqual(apk["version_name"], "1.2.3")
        self.assertEqual(apk["min_sdk"], 24)
        self.assertEqual(apk["target_sdk"], 34)
        self.assertEqual(apk["application_label"], "Hello PRoot")

    def test_cli_inspect_missing_file_json(self):
        rc, out, err = run_main(["inspect", str(Path(self.tmp.name) / "missing.apk"), "--json"], config_path=self.cfg)
        self.assertEqual(rc, 13)
        payload = json.loads(out)
        self.assertFalse(payload["success"])
        self.assertEqual(payload["error"]["code"], "APK_NOT_FOUND")


class FallbackInspectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _script(self, path: Path, body: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        os.chmod(path, 0o755)
        return path

    def test_apkanalyzer_fallback_when_aapt2_fails(self):
        analyzer = self._script(
            self.bin / "apkanalyzer",
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  *"--help"*) echo "usage: apkanalyzer"; exit 0;;\n'
            '  *"manifest application-id"*) echo "com.example.fallback";;\n'
            '  *"manifest version-name"*) echo "9.9.9";;\n'
            '  *"manifest version-code"*) echo "99";;\n'
            '  *"manifest min-sdk"*) echo "26";;\n'
            '  *"manifest target-sdk"*) echo "35";;\n'
            '  *"manifest print"*) printf \'<?xml version="1.0"?>\\n<manifest package="com.example.fallback"><application android:label="@ref/0x7f010000"><activity android:name=".MainActivity"><intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity></application></manifest>\\n\';;\n'
            '  *"apk summary"*) printf "com.example.fallback\\t99\\t9.9.9\\n";;\n'
            '  *) exit 1;;\n'
            "esac\n",
        )
        broken_aapt2 = self._script(self.bin / "broken-aapt2", "#!/bin/sh\necho 'error: failed to parse APK' >&2\nexit 1\n")
        env = {
            "PATH": str(self.root / "empty"),
            "HOME": str(self.home),
            "PROOTADB_AAPT2": str(broken_aapt2),
            "PROOTADB_APKANALYZER": str(analyzer),
        }
        with mock.patch.object(toolchain_module, "TERMUX_AAPT2_WRAPPERS", ()):
            tc = discover_toolchain(env=env, home=str(self.home))
            self.assertIsNotNone(tc.get("apkanalyzer"))
            self.assertIsNone(tc.get("aapt2"))
            result = inspect_apk(str(FIXTURE_APK), toolchain=tc)
        self.assertEqual(result["metadata_tool"], "apkanalyzer")
        self.assertEqual(result["package_name"], "com.example.fallback")
        self.assertEqual(result["version_name"], "9.9.9")
        self.assertEqual(result["version_code"], 99)
        self.assertEqual(result["min_sdk"], 26)
        self.assertEqual(result["target_sdk"], 35)
        self.assertIsNone(result["application_label"])
        self.assertEqual(result["launchable_activity"], "com.example.fallback.MainActivity")
        self.assertTrue(any("resource reference" in w for w in result["warnings"]))
        self.assertFalse(result["signing"]["available"])
        self.assertIn("apksigner", result["missing_dependencies"])

    def test_missing_metadata_tools_reports_dependency(self):
        with mock.patch("prootadb.toolchain._probe_command", return_value=ToolInfo(name="x", runnable=False, error="not found")):
            tc = discover_toolchain(env={"PATH": str(self.root / "empty"), "HOME": str(self.home)}, home=str(self.home))
            with self.assertRaises(ProotADBError) as ctx:
                inspect_apk(str(FIXTURE_APK), toolchain=tc)
        err = ctx.exception
        self.assertEqual(err.code, "MISSING_DEPENDENCY")
        self.assertEqual(set(err.details["missing_dependencies"]), {"aapt2", "aapt", "apkanalyzer"})
        self.assertIn("PROOTADB_AAPT2", err.hint)

    def test_tools_exist_but_fail_to_parse(self):
        tc = StubToolchain(metadata_tool="aapt2", apksigner=False, java=False)
        tc.tools["aapt2"] = StubTool(name="aapt2", path=str(self.root / "does-not-exist"))
        tc.tools["aapt"] = None
        tc.tools["apkanalyzer"] = None
        with self.assertRaises(ProotADBError) as ctx:
            inspect_apk(str(FIXTURE_APK), toolchain=tc)
        self.assertEqual(ctx.exception.code, "INSPECTION_FAILED")
        self.assertTrue(ctx.exception.details["attempts"])

    def test_invalid_apk_rejected_before_tools(self):
        tc = StubToolchain()
        with self.assertRaises(ProotADBError) as ctx:
            inspect_apk(str(self.root / "nope.apk"), toolchain=tc)
        self.assertEqual(ctx.exception.code, "APK_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
