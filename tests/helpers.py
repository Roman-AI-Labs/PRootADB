"""Shared helpers for PRootADB's automated tests (standard library only)."""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from prootadb.adb import AdbDiscovery, AdbInfo, CommandResult  # noqa: E402
from prootadb.devices import Device  # noqa: E402

FIXTURE_APK = REPO_ROOT / "tests" / "fixtures" / "sample.apk"


def result(rc: int = 0, out: str = "", err: str = "", timed_out: bool = False, duration: float = 0.0, args=None) -> CommandResult:
    return CommandResult(
        args=list(args or []),
        returncode=rc,
        stdout=out,
        stderr=err,
        timed_out=timed_out,
        duration=duration,
    )


def dev(serial: str = "192.168.1.5:37000", state: str = "device", transport: str = "wifi", model=None) -> Device:
    return Device(serial=serial, state=state, transport=transport, model=model)


def make_discovery(path: str = "/fake/adb") -> AdbDiscovery:
    info = AdbInfo(
        path=path,
        source="test",
        runnable=True,
        version="1.0.41-test",
        version_line="Android Debug Bridge version 1.0.41",
        installed_as=path,
        platform="Linux (test)",
    )
    return AdbDiscovery(selected=info, candidates=[info], rejected=[])


class FakeAdb:
    """Scriptable stand-in for prootadb.adb.AdbClient."""

    def __init__(self) -> None:
        self.path = "/fake/adb"
        self.server_socket = None
        self.server_socket_external = False
        self.calls = []
        self.devices_queue = []
        self.connect_fn = None
        self.disconnect_fn = None
        self.pair_fn = None
        self.install_fn = None
        self.uninstall_fn = None
        self.shell_fn = None
        self.run_fn = None
        self.start_server_error = None
        self.mdns_services_result = {
            "supported": False,
            "services": [],
            "message": "adb: mdns is not supported by this version of adb.",
        }
        self.mdns_check_result = {
            "supported": False,
            "message": "adb: mdns is not supported by this version of adb.",
        }
        self.version_info_result = {
            "version_line": "Android Debug Bridge version 1.0.41",
            "version": "fake-1.0",
            "installed_as": self.path,
            "platform": "Linux (test)",
            "path": self.path,
        }
        self.stream_factory = None

    def _call(self, name, *args):
        self.calls.append((name,) + args)

    def calls_named(self, name):
        return [c for c in self.calls if c[0] == name]

    def version_info(self, timeout=None):
        self._call("version_info", timeout)
        if isinstance(self.version_info_result, Exception):
            raise self.version_info_result
        return dict(self.version_info_result)

    def start_server(self, timeout=None):
        self._call("start_server", timeout)
        if self.start_server_error is not None:
            raise self.start_server_error
        return result(out="* daemon started successfully\n")

    def devices(self, timeout=None):
        self._call("devices", timeout)
        if not self.devices_queue:
            return []
        item = self.devices_queue.pop(0) if len(self.devices_queue) > 1 else self.devices_queue[0]
        if isinstance(item, Exception):
            raise item
        return list(item)

    def mdns_check(self, timeout=None):
        self._call("mdns_check", timeout)
        return dict(self.mdns_check_result)

    def mdns_services(self, timeout=None):
        self._call("mdns_services", timeout)
        return dict(self.mdns_services_result)

    def pair(self, host_port, code, timeout=None):
        self._call("pair", host_port, code, timeout)
        if self.pair_fn:
            return self.pair_fn(host_port, code)
        return result(out=f"Successfully paired to {host_port} [guid=adb-test]\n")

    def connect(self, address, timeout=None):
        self._call("connect", address, timeout)
        if self.connect_fn:
            return self.connect_fn(address)
        return result(out=f"connected to {address}\n")

    def disconnect(self, address=None, timeout=None):
        self._call("disconnect", address, timeout)
        if self.disconnect_fn:
            return self.disconnect_fn(address)
        return result(out=(f"disconnected {address}\n" if address else ""))

    def reconnect(self, mode=None, timeout=None):
        self._call("reconnect", mode, timeout)
        return result(out="")

    def install(self, apk_path, serial, replace=True, allow_downgrade=False, grant_permissions=False, timeout=None):
        self._call("install", apk_path, serial, replace, allow_downgrade, grant_permissions, timeout)
        if self.install_fn:
            return self.install_fn(apk_path, serial)
        return result(out="Performing Streamed Install\nSuccess\n")

    def uninstall(self, package, serial, keep_data=False, timeout=None):
        self._call("uninstall", package, serial, keep_data, timeout)
        if self.uninstall_fn:
            return self.uninstall_fn(package, serial)
        return result(out="Success\n")

    def shell(self, serial, args, timeout=None):
        args = list(args)
        self._call("shell", serial, args, timeout)
        if self.shell_fn:
            return self.shell_fn(serial, args)
        return result(out="")

    def run(self, args, timeout=None, serial=None, secrets=None, input_text=None):
        args = list(args)
        self._call("run", serial, args, timeout)
        if self.run_fn:
            return self.run_fn(serial, args)
        return result(out="")

    def popen_stream(self, args, serial=None):
        args = list(args)
        self._call("popen_stream", serial, args)
        if self.stream_factory:
            return self.stream_factory(serial, args)
        raise AssertionError("popen_stream not configured")


class StubTool:
    def __init__(self, name, path="/stub/tool", version="1.0", source="stub", runnable=True, error=None):
        self.name = name
        self.path = path
        self.version = version
        self.source = source
        self.runnable = runnable
        self.error = error

    def to_dict(self):
        return {
            "name": self.name,
            "available": self.runnable,
            "path": self.path,
            "version": self.version,
            "source": self.source,
            "error": self.error,
        }


class StubToolchain:
    """Minimal toolchain stub for diagnostics and deploy tests."""

    def __init__(self, sdk_root="/sdk", metadata_tool="aapt2", apksigner=True, java=True, sdk_source="stub"):
        self.sdk_root = sdk_root
        self.sdk_source = sdk_source
        self.tools = {}
        for name in ("aapt2", "aapt", "apkanalyzer", "apksigner", "java"):
            if name == metadata_tool:
                self.tools[name] = StubTool(name, path=f"/stub/{name}", version="stub-1.0")
            elif name == "apksigner" and apksigner:
                self.tools[name] = StubTool(name, path="/stub/apksigner", version="0.9")
            elif name == "java" and java:
                self.tools[name] = StubTool(name, path="/stub/jdk/bin/java", version="17")
            else:
                self.tools[name] = None

    def get(self, name):
        return self.tools.get(name)

    def rejected(self, name):
        return []

    def any_metadata_tool(self):
        for name in ("aapt2", "aapt", "apkanalyzer"):
            if self.tools.get(name):
                return self.tools[name]
        return None

    def android_jar(self):
        return "/sdk/platforms/android-34/android.jar" if self.sdk_root else None

    def java_home(self):
        return "/stub/jdk" if self.tools.get("java") else None

    def to_dict(self, resolve_all=True):
        tools = {}
        for name, tool in self.tools.items():
            tools[name] = {
                "available": tool is not None,
                "selected": tool.to_dict() if tool else None,
                "rejected": [],
            }
        meta = self.any_metadata_tool()
        return {
            "sdk_root": self.sdk_root,
            "sdk_source": self.sdk_source,
            "sdk_candidates": [{"path": self.sdk_root, "source": self.sdk_source}] if self.sdk_root else [],
            "sdk_rejected": [],
            "android_jar": self.android_jar(),
            "java_home": self.java_home(),
            "metadata_tool": meta.name if meta else None,
            "inspect_available": meta is not None,
            "tools": tools,
            "warnings": [],
        }


def run_main(argv, fake_adb=None, config_path=None, extra_env=None, patches=None):
    """Run prootadb.cli.main with captured stdout/stderr and isolated config."""
    from prootadb import cli as cli_module

    env = {"PROOTADB_NO_LOG": "1"}
    if config_path is not None:
        env["PROOTADB_CONFIG"] = str(config_path)
    if extra_env:
        env.update(extra_env)
    stdout = io.StringIO()
    stderr = io.StringIO()
    stack = contextlib.ExitStack()
    with stack:
        stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
        stack.enter_context(contextlib.redirect_stdout(stdout))
        stack.enter_context(contextlib.redirect_stderr(stderr))
        if fake_adb is not None:
            stack.enter_context(mock.patch("prootadb.cli._make_adb", return_value=fake_adb))
        for target, replacement in (patches or {}).items():
            stack.enter_context(mock.patch(target, replacement))
        rc = cli_module.main(list(argv))
    return rc, stdout.getvalue(), stderr.getvalue()
