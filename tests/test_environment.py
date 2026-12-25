"""Environment detection, SDK discovery, toolchain probing, and ADB discovery tests."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeAdb

from prootadb.adb import AdbClient, candidate_adb_paths, discover_adb, parse_adb_version, probe_adb
from prootadb.environment import detect_environment, format_environment_summary
from prootadb.errors import ProotADBError
from prootadb.toolchain import ToolInfo, candidate_sdk_roots, discover_toolchain


def write_script(path: Path, body: str, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    os.chmod(path, mode)
    return path


class EnvironmentDetectionTests(unittest.TestCase):
    def test_detects_termux_proot_android(self):
        env = {
            "PREFIX": "/data/data/com.termux/files/usr",
            "TERMUX_VERSION": "0.118.1",
            "PROOT_L2S_DIR": "/data/.../.l2s",
            "container": "proot-distro",
            "ANDROID_ROOT": "/system",
            "PATH": "/usr/bin:/bin",
        }
        os_release = 'PRETTY_NAME="Ubuntu 24.04.5 LTS"\nID=ubuntu\nVERSION_ID="24.04"\nID_LIKE=debian\n'
        build_prop = "ro.build.version.release=15\nro.build.version.sdk=35\nro.product.model=TestPhone\n"
        info = detect_environment(
            env=env,
            proc_version="Linux version 6.17.0-PRoot-Distro (proot@termux) #1 SMP",
            os_release_text=os_release,
            build_prop_text=build_prop,
            exists=lambda p: p in ("/data/data/com.termux/files/usr", "/system", "/system/bin"),
            machine="aarch64",
            home="/root",
        )
        self.assertTrue(info.is_termux)
        self.assertTrue(info.is_proot)
        self.assertTrue(info.is_proot_distro)
        self.assertTrue(info.is_android_host)
        self.assertEqual(info.architecture, "aarch64")
        self.assertEqual(info.distro_id, "ubuntu")
        self.assertEqual(info.android_version, "15")
        self.assertEqual(info.android_sdk, 35)
        self.assertEqual(info.termux_version, "0.118.1")
        self.assertIn("kernel_version", info.proot_indicators)
        self.assertIn("env:PROOT_L2S_DIR", info.proot_indicators)
        payload = info.to_dict()
        self.assertTrue(payload["proot"]["detected"])
        self.assertTrue(payload["termux"]["detected"])
        self.assertEqual(payload["android_host"]["sdk"], 35)

    def test_plain_linux(self):
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"}
        info = detect_environment(
            env=env,
            proc_version="Linux version 6.8.0-45-generic (buildd@lcy02) #45-Ubuntu",
            os_release_text='PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\nVERSION_ID="12"\n',
            build_prop_text="",
            exists=lambda p: p in ("/tmp",),
            machine="x86_64",
            home="/tmp",
        )
        self.assertFalse(info.is_proot)
        self.assertFalse(info.is_termux)
        self.assertFalse(info.is_android_host)
        self.assertEqual(info.distro_id, "debian")
        self.assertEqual(info.architecture, "x86_64")
        self.assertTrue(info.home_writable)
        self.assertIsNone(info.android_version)

    def test_guest_ubuntu_with_termux_host_accessible(self):
        env = {"PREFIX": "", "PATH": "/usr/bin:/bin"}
        info = detect_environment(
            env=env,
            proc_version="Linux version 6.17.0-PRoot (proot@termux) #1 SMP",
            os_release_text='ID=ubuntu\nPRETTY_NAME="Ubuntu 24.04.5 LTS"\n',
            build_prop_text="",
            exists=lambda p: p == "/data/data/com.termux/files/usr",
            machine="aarch64",
            home="/root",
        )
        # The guest itself is Ubuntu, not Termux, but the Termux host is reachable.
        self.assertFalse(info.is_termux)
        self.assertTrue(info.termux_prefix_available)
        self.assertTrue(info.is_proot)
        self.assertFalse(info.is_proot_distro)
        self.assertTrue(info.is_android_host)  # termux prefix implies Android host

    def test_real_environment_sanity(self):
        info = detect_environment()
        self.assertTrue(info.python_version.startswith("3."))
        self.assertTrue(info.architecture)
        self.assertTrue(info.os_name)
        self.assertIn("|", format_environment_summary(info) + "|")

    def test_os_release_parsing_with_quotes(self):
        info = detect_environment(
            env={"PATH": "/bin"},
            proc_version="",
            os_release_text='ID="ubuntu"\nNAME=\'Ubuntu\'\nVERSION_ID=24.04\n',
            build_prop_text="",
            exists=lambda p: False,
            machine="x86_64",
            home="/nonexistent",
        )
        self.assertEqual(info.distro_id, "ubuntu")
        self.assertEqual(info.distro_name, "Ubuntu")
        self.assertEqual(info.distro_version, "24.04")


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.sdk = self.root / "sdk"
        self.sdk.mkdir()
        (self.sdk / "platforms" / "android-34").mkdir(parents=True)
        (self.sdk / "platforms" / "android-34" / "android.jar").write_bytes(b"jar")
        (self.sdk / "platforms" / "android-36").mkdir(parents=True)
        (self.sdk / "platforms" / "android-36" / "android.jar").write_bytes(b"jar36")

    def tearDown(self):
        self.tmp.cleanup()

    def _base_env(self):
        return {"PATH": str(self.root / "empty-bin"), "HOME": str(self.home)}

    def test_sdk_candidate_order_and_selection(self):
        cands = candidate_sdk_roots(env={"ANDROID_HOME": str(self.sdk), "PATH": ""}, home=str(self.home))
        self.assertEqual(cands[0][0], str(self.sdk))
        self.assertEqual(cands[0][1], "env:ANDROID_HOME")
        sources = [s for _, s in cands]
        self.assertIn("home:~/android-sdk", sources)
        tc = discover_toolchain(env=self._base_env(), extra_sdk_root=str(self.sdk), home=str(self.home))
        self.assertEqual(tc.sdk_root, str(self.sdk))
        self.assertEqual(tc.sdk_source, "cli")
        self.assertEqual(tc.android_jar(), str(self.sdk / "platforms" / "android-36" / "android.jar"))

    def test_home_android_sdk_discovery(self):
        sdk = self.home / "android-sdk"
        (sdk / "build-tools" / "36.0.0").mkdir(parents=True)
        tc = discover_toolchain(env=self._base_env(), home=str(self.home))
        self.assertEqual(tc.sdk_root, str(sdk))

    def test_invalid_explicit_sdk_root_raises(self):
        with self.assertRaises(ProotADBError) as ctx:
            discover_toolchain(env=self._base_env(), extra_sdk_root=str(self.root / "nope"), home=str(self.home))
        self.assertEqual(ctx.exception.code, "INVALID_ARGUMENT")

    def test_tool_probing_with_fake_sdk_tools(self):
        bt = self.sdk / "build-tools" / "36.0.0"
        write_script(bt / "aapt2", '#!/bin/sh\necho "Android Asset Packaging Tool (aapt) 2.20-fake"\n')
        write_script(bt / "apksigner", '#!/bin/sh\necho "0.9"\n')
        ct = self.sdk / "cmdline-tools" / "latest" / "bin"
        write_script(ct / "apkanalyzer", '#!/bin/sh\necho "usage: apkanalyzer"\nexit 0\n')
        (self.sdk / "cmdline-tools" / "latest" / "source.properties").write_text("Pkg.Revision=12.0\n")
        tc = discover_toolchain(env=self._base_env(), extra_sdk_root=str(self.sdk), home=str(self.home))
        aapt2 = tc.get("aapt2")
        self.assertIsNotNone(aapt2)
        self.assertEqual(aapt2.path, str(bt / "aapt2"))
        self.assertEqual(aapt2.version, "Android Asset Packaging Tool (aapt) 2.20-fake")
        self.assertTrue(aapt2.source.startswith("sdk:build-tools/36.0.0"))
        apksigner = tc.get("apksigner")
        self.assertEqual(apksigner.version, "0.9")
        analyzer = tc.get("apkanalyzer")
        self.assertEqual(analyzer.version, "12.0")
        self.assertEqual(tc.any_metadata_tool().name, "aapt2")
        payload = tc.to_dict(resolve_all=True)
        self.assertTrue(payload["inspect_available"])
        self.assertIn("aapt2", payload["tools"])
        self.assertIn("java", payload["tools"])

    def test_broken_loader_binary_is_rejected_and_fallback_used(self):
        # Simulate an Android-linked SDK binary that cannot execute inside PRoot.
        bt = self.sdk / "build-tools" / "36.0.0"
        write_script(bt / "aapt2", "#!/nonexistent/apex/com.android.runtime/bin/linker64\necho nope\n")
        # A Termux-prefix aapt2 comes after SDK build-tools in the probe order.
        termux_prefix = self.root / "com.termux" / "files" / "usr"
        wrapper = write_script(termux_prefix / "bin" / "aapt2", '#!/bin/sh\necho "Android Asset Packaging Tool (aapt) 2.20-wrapper"\n')
        env = self._base_env()
        env["PREFIX"] = str(termux_prefix)
        tc = discover_toolchain(env=env, extra_sdk_root=str(self.sdk), home=str(self.home))
        selected = tc.get("aapt2")
        self.assertIsNotNone(selected)
        self.assertEqual(selected.path, str(wrapper))
        self.assertEqual(selected.source, "termux-prefix")
        rejected = tc.rejected("aapt2")
        broken = [r for r in rejected if r.path == str(bt / "aapt2")]
        self.assertEqual(len(broken), 1)
        self.assertIn("cannot execute", broken[0].error)

    def test_missing_tools_report_not_found(self):
        env = self._base_env()
        with mock.patch("prootadb.toolchain._probe_command", return_value=ToolInfo(name="x", runnable=False, error="not found")):
            tc = discover_toolchain(env=env, home=str(self.home))
            self.assertIsNone(tc.get("aapt2"))
            self.assertIsNone(tc.any_metadata_tool())
            self.assertFalse(tc.to_dict()["inspect_available"])


class AdbDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _working_adb(self, path: Path, version="37.0.1-test"):
        return write_script(
            path,
            "#!/bin/sh\n"
            'if [ "$1" = "version" ]; then\n'
            "  echo 'Android Debug Bridge version 1.0.41'\n"
            f"  echo 'Version {version}'\n"
            f"  echo 'Installed as {path}'\n"
            "  echo 'Running on Linux 6.17 (aarch64)'\n"
            "  exit 0\n"
            "fi\n"
            "exit 0\n",
        )

    def _broken_loader_adb(self, path: Path):
        return write_script(path, "#!/nonexistent/apex/linker64\necho broken\n")

    def test_parse_adb_version(self):
        parsed = parse_adb_version(
            "Android Debug Bridge version 1.0.41\nVersion 37.0.1-android-tools\n"
            "Installed as /data/data/com.termux/files/usr/bin/adb\nRunning on Linux 6.17 (aarch64)\n"
        )
        self.assertEqual(parsed["version_line"], "Android Debug Bridge version 1.0.41")
        self.assertEqual(parsed["version"], "37.0.1-android-tools")
        self.assertEqual(parsed["installed_as"], "/data/data/com.termux/files/usr/bin/adb")
        self.assertEqual(parsed["platform"], "Linux 6.17 (aarch64)")

    def test_discover_from_path(self):
        working = self._working_adb(self.bin / "adb")
        env = {"PATH": str(self.bin), "HOME": str(self.home)}
        discovery = discover_adb(env=env, home=str(self.home), required=True)
        self.assertIsNotNone(discovery.selected)
        self.assertEqual(discovery.selected.path, str(working))
        self.assertEqual(discovery.selected.version, "37.0.1-test")
        self.assertTrue(discovery.selected.runnable)

    def test_discover_skips_broken_sdk_adb_and_uses_termux_prefix(self):
        sdk = self.root / "sdk"
        self._broken_loader_adb(sdk / "platform-tools" / "adb")
        (sdk / "platforms").mkdir(parents=True)
        termux_prefix = self.root / "com.termux" / "files" / "usr"
        working = self._working_adb(termux_prefix / "bin" / "adb")
        # PREFIX is honored for Termux-hosted ADB discovery.
        env = {"PATH": str(self.root / "empty"), "HOME": str(self.home), "PREFIX": str(termux_prefix)}
        discovery = discover_adb(env=env, extra=None, home=str(self.home), required=True, probe_all=True)
        self.assertEqual(discovery.selected.path, str(working))
        self.assertEqual(discovery.selected.source, "termux-prefix")
        # SDK adb is not automatically in this env; add ANDROID_HOME to probe it as rejected.
        env["ANDROID_HOME"] = str(sdk)
        discovery = discover_adb(env=env, home=str(self.home), required=True, probe_all=True)
        rejected_paths = {c.path: c for c in discovery.rejected}
        self.assertIn(str(sdk / "platform-tools" / "adb"), rejected_paths)
        self.assertIn("cannot execute", rejected_paths[str(sdk / "platform-tools" / "adb")].error)

    def test_missing_adb_raises_when_required(self):
        env = {"PATH": str(self.root / "empty"), "HOME": str(self.home)}
        with mock.patch("prootadb.adb.TERMUX_PREFIX_DEFAULT", str(self.root / "no-termux")):
            with self.assertRaises(ProotADBError) as ctx:
                discover_adb(env=env, home=str(self.home), required=True)
            self.assertEqual(ctx.exception.code, "ADB_NOT_FOUND")
            self.assertIn("candidates", ctx.exception.details)
            discovery = discover_adb(env=env, home=str(self.home), required=False)
            self.assertIsNone(discovery.selected)

    def test_explicit_adb_must_be_runnable(self):
        broken = self._broken_loader_adb(self.bin / "adb")
        working = self._working_adb(self.bin / "adb-ok")
        env = {"PATH": str(self.bin), "HOME": str(self.home)}
        with self.assertRaises(ProotADBError) as ctx:
            discover_adb(env=env, extra=str(broken), home=str(self.home), required=True)
        self.assertEqual(ctx.exception.code, "ADB_NOT_FOUND")
        self.assertIn("Configured ADB executable is not runnable", ctx.exception.message)
        # A working explicit path wins over PATH.
        discovery = discover_adb(env=env, extra=str(working), home=str(self.home), required=True)
        self.assertEqual(discovery.selected.path, str(working))
        self.assertEqual(discovery.selected.source, "cli")

    def test_env_explicit_broken_adb_fails_even_if_path_works(self):
        working = self._working_adb(self.bin / "adb")
        broken = self._broken_loader_adb(self.bin / "adb-broken")
        env = {"PATH": str(self.bin), "HOME": str(self.home), "PROOTADB_ADB": str(broken)}
        with self.assertRaises(ProotADBError) as ctx:
            discover_adb(env=env, home=str(self.home), required=True)
        self.assertEqual(ctx.exception.code, "ADB_NOT_FOUND")
        self.assertIn("env:PROOTADB_ADB", str(ctx.exception.details))

    def test_explicit_name_without_separator_resolved_on_path(self):
        self._working_adb(self.bin / "adb")
        env = {"PATH": str(self.bin), "HOME": str(self.home)}
        discovery = discover_adb(env=env, extra="adb", home=str(self.home), required=True)
        self.assertEqual(discovery.selected.source, "cli")

    def test_candidate_order_prefers_cli_then_env_then_config(self):
        cli = self._working_adb(self.bin / "cli-adb")
        env_adb = self._working_adb(self.bin / "env-adb")

        class Cfg:
            def get(self, key):
                return None

        paths = candidate_adb_paths(
            env={"PATH": str(self.bin), "PROOTADB_ADB": str(env_adb), "HOME": str(self.home)},
            config=Cfg(),
            extra=str(cli),
            home=str(self.home),
        )
        self.assertEqual(paths[0][:2], (str(cli), "cli"))
        self.assertEqual(paths[1][:2], (str(env_adb), "env:PROOTADB_ADB"))


class AdbClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_run_preserves_argument_boundaries_without_shell(self):
        log = self.root / "args.txt"
        pwn = self.root / "pwned"
        fake = write_script(
            self.root / "fake-adb",
            "#!/bin/sh\n"
            f'for arg in "$@"; do printf "%s\\n" "$arg" >> "{log}"; done\n'
            "echo ok\n",
        )
        client = AdbClient(str(fake), env={"PATH": "/usr/bin:/bin"})
        dangerous = f"$(touch {pwn})"
        res = client.run(["shell", "echo", "a b", dangerous, "; rm -rf /"], timeout=5)
        self.assertTrue(res.ok)
        lines = log.read_text().splitlines()
        self.assertEqual(lines, ["shell", "echo", "a b", dangerous, "; rm -rf /"])
        self.assertFalse(pwn.exists())

    def test_run_timeout(self):
        fake = write_script(self.root / "slow-adb", "#!/bin/sh\nsleep 5\necho late\n")
        client = AdbClient(str(fake), env={"PATH": "/usr/bin:/bin"})
        res = client.run(["shell", "true"], timeout=0.3)
        self.assertTrue(res.timed_out)
        self.assertIsNone(res.returncode)
        self.assertIn("timed out", res.error)

    def test_run_missing_executable(self):
        client = AdbClient(str(self.root / "does-not-exist"), env={"PATH": "/usr/bin:/bin"})
        with self.assertRaises(ProotADBError) as ctx:
            client.run(["version"])
        self.assertEqual(ctx.exception.code, "ADB_NOT_FOUND")

    def test_unsafe_server_socket_rejected(self):
        with self.assertRaises(ProotADBError) as ctx:
            AdbClient("/bin/true", server_socket="tcp:0.0.0.0:5037")
        self.assertEqual(ctx.exception.code, "UNSAFE_SERVER_SOCKET")
        with self.assertRaises(ProotADBError) as ctx2:
            AdbClient("/bin/true", env={"ADB_SERVER_SOCKET": "tcp:192.168.1.9:5037"})
        self.assertEqual(ctx2.exception.code, "UNSAFE_SERVER_SOCKET")
        client = AdbClient("/bin/true", server_socket="tcp:localhost:5037")
        self.assertEqual(client.server_socket, "tcp:localhost:5037")
        self.assertEqual(client.env["ADB_SERVER_SOCKET"], "tcp:localhost:5037")
        self.assertTrue(client.server_socket_external)

    def test_pair_redacts_code_in_result_and_logs(self):
        fake = write_script(
            self.root / "echo-adb",
            "#!/bin/sh\n"
            'echo "Failed: Wrong password or connection was dropped. code=$3"\n'
            "exit 1\n",
        )
        log_file = self.root / "client.log"
        from prootadb.logging import setup_logging

        logger = setup_logging(verbose=2, log_file=str(log_file), stderr=open(os.devnull, "w"))
        client = AdbClient(str(fake), env={"PATH": "/usr/bin:/bin"}, logger=logger)
        res = client.pair("192.168.1.5:37000", "654321", timeout=5)
        self.assertNotIn("654321", res.combined)
        self.assertIn("******", res.combined)
        self.assertNotIn("654321", " ".join(res.args))
        self.assertNotIn("654321", log_file.read_text())


if __name__ == "__main__":
    unittest.main()
