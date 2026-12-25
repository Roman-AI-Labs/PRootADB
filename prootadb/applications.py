"""Application lifecycle: launch, stop, restart, packages, info, and logs.

Launch success requires runtime verification: the activity must start with
``Status: ok`` and the app process (or resumed activity) must actually be
present on the device afterwards.  An installed APK is never assumed to work.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from .devices import safe_devices, select_device
from .errors import ProotADBError
from .installer import validate_package_name

_COMPONENT_LINE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+/[A-Za-z0-9_.$]+$")
_CLASS_RE = re.compile(r"^(\.)?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(\$[A-Za-z0-9_$]+)?$")
_TAG_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_LEVELS = ("V", "D", "I", "W", "E", "F", "S")


def _tail(text: str, limit: int = 1200) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def _effective_serial(serial: Optional[str], config: Any) -> Optional[str]:
    if serial:
        return serial
    if config is not None:
        return config.get("default_device")
    return None


def _require_device(adb: Any, config: Any, serial: Optional[str], output: Any = None):
    devices = safe_devices(adb, output=output)
    return select_device(devices, _effective_serial(serial, config))


def validate_component(component: str, package: str) -> str:
    """Validate an activity component and return ``package/activity`` form."""
    if not isinstance(component, str) or not component.strip():
        raise ProotADBError("INVALID_ARGUMENT", "Activity component must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in component):
        raise ProotADBError("INVALID_ARGUMENT", "Invalid activity component. Expected PACKAGE/.Activity or PACKAGE/full.Class.")
    text = component
    if "/" in text:
        if text.count("/") != 1:
            raise ProotADBError("INVALID_ARGUMENT", "Invalid activity component. Expected PACKAGE/.Activity or PACKAGE/full.Class.")
        pkg_part, act_part = text.split("/", 1)
        if pkg_part != package:
            raise ProotADBError(
                "INVALID_ARGUMENT",
                f"Activity component package '{pkg_part}' does not match package '{package}'.",
            )
        if not _CLASS_RE.match(act_part):
            raise ProotADBError("INVALID_ARGUMENT", "Invalid activity class name in component.")
        return f"{package}/{act_part}"
    if text.startswith("."):
        if not _CLASS_RE.match(text):
            raise ProotADBError("INVALID_ARGUMENT", "Invalid activity class name in component.")
        return f"{package}/{text}"
    if "." not in text:
        if not _CLASS_RE.match(text):
            raise ProotADBError("INVALID_ARGUMENT", "Invalid activity class name in component.")
        return f"{package}/.{text}"
    if text.startswith(package + "."):
        suffix = text[len(package) :]
        if not _CLASS_RE.match(suffix):
            raise ProotADBError("INVALID_ARGUMENT", "Invalid activity class name in component.")
        return f"{package}/{text}"
    raise ProotADBError(
        "INVALID_ARGUMENT",
        "Invalid activity component. Use --activity PACKAGE/.Activity or --activity .Activity.",
    )


def resolve_launch_component(adb: Any, serial: str, package: str, timeout: float = 20.0) -> str:
    result = adb.shell(serial, ["cmd", "package", "resolve-activity", "--brief", package], timeout=timeout)
    combined = result.combined
    lowered = combined.lower()
    if result.timed_out:
        raise ProotADBError(
            "LAUNCH_FAILED",
            "Timed out while resolving the launchable activity.",
            details={"package": package, "timed_out": True},
            hint="Retry, or pass --activity PACKAGE/.Activity explicitly.",
        )
    if "unable to find package" in lowered or "unknown package" in lowered or "does not exist" in lowered:
        raise ProotADBError(
            "PACKAGE_NOT_FOUND",
            f"Package {package} is not installed on {serial}.",
            details={"package": package, "device": serial, "output": _tail(combined)},
            hint="Install the APK first (`prootadb install app.apk`), then retry.",
        )
    for line in reversed([l.strip() for l in combined.splitlines() if l.strip()]):
        if line.startswith("priority="):
            continue
        candidate = line[len("package:") :] if line.startswith("package:") else line
        if _COMPONENT_LINE_RE.match(candidate):
            return candidate
    raise ProotADBError(
        "LAUNCH_FAILED",
        f"Could not resolve a launchable activity for package {package}.",
        details={"package": package, "device": serial, "output": _tail(combined), "adb_exit_code": result.returncode},
        hint="Check that the app has a MAIN/LAUNCHER activity, or pass --activity PACKAGE/.Activity explicitly.",
    )


def get_pids(adb: Any, serial: str, package: str, timeout: float = 15.0) -> List[int]:
    result = adb.shell(serial, ["pidof", package], timeout=timeout)
    if result.timed_out or result.returncode != 0:
        return []
    pids = []
    for token in result.stdout.split():
        if token.isdigit():
            pids.append(int(token))
    return pids


def launch_app(
    adb: Any,
    config: Any,
    output: Any,
    package: str,
    serial: Optional[str] = None,
    activity: Optional[str] = None,
    timeout: float = 30.0,
    verify_runtime: bool = True,
    verify_delay: float = 0.8,
    sleep_fn: Any = time.sleep,
) -> Dict[str, Any]:
    package = validate_package_name(package)
    device = _require_device(adb, config, serial, output)
    component = validate_component(activity, package) if activity else resolve_launch_component(adb, device.serial, package)
    if output is not None:
        output.info(f"Launching {package} on {device.serial} ({component})...")
    result = adb.shell(device.serial, ["am", "start", "-W", "-n", component], timeout=timeout)
    combined = result.combined
    lowered = combined.lower()
    if result.timed_out:
        raise ProotADBError(
            "LAUNCH_FAILED",
            f"Launch of {package} timed out after {timeout:g}s.",
            details={"package": package, "device": device.serial, "component": component, "timed_out": True, "output": _tail(combined)},
            hint="Check `prootadb logs --package " + package + "` and retry with a larger --timeout.",
        )
    error_markers = ("error type", "error:", "exception", "permission denial", "does not exist", "unable to find", "securityexception")
    failed = any(marker in lowered for marker in error_markers) or "status: ok" not in lowered
    if failed:
        hint = "Check `prootadb logs --package " + package + "` for details."
        if "does not exist" in lowered or "unable to find" in lowered:
            hint = "The activity or package does not exist on the device. Reinstall the APK or pass the correct --activity component."
        raise ProotADBError(
            "LAUNCH_FAILED",
            f"Could not launch {package} ({component}).",
            details={
                "package": package,
                "device": device.serial,
                "component": component,
                "adb_exit_code": result.returncode,
                "output": _tail(combined),
            },
            hint=hint,
        )

    pids: List[int] = []
    resumed_verified = False
    if verify_runtime:
        if verify_delay > 0:
            sleep_fn(verify_delay)
        pids = get_pids(adb, device.serial, package)
        if not pids:
            dump = adb.shell(device.serial, ["dumpsys", "activity", "activities"], timeout=min(max(timeout, 10.0), 30.0))
            if not dump.timed_out:
                for line in dump.stdout.splitlines():
                    if package in line and ("ResumedActivity" in line or "topResumedActivity" in line or "mResumedActivity" in line):
                        resumed_verified = True
                        break
        if not pids and not resumed_verified:
            raise ProotADBError(
                "LAUNCH_FAILED",
                f"{package} reported a successful start but its process is not running (it may have crashed on startup).",
                details={
                    "package": package,
                    "device": device.serial,
                    "component": component,
                    "verified_runtime": False,
                    "am_output": _tail(combined),
                },
                hint="Run `prootadb logs --package " + package + "` to inspect the startup crash.",
            )

    return {
        "package": package,
        "device": device.serial,
        "component": component,
        "launched": True,
        "running": bool(pids) or resumed_verified,
        "verified_runtime": bool(verify_runtime),
        "pid": pids[0] if pids else None,
        "pids": pids,
        "resumed_activity_verified": resumed_verified,
        "message": f"Launched {component}",
    }


def stop_app(
    adb: Any,
    config: Any,
    output: Any,
    package: str,
    serial: Optional[str] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    package = validate_package_name(package)
    device = _require_device(adb, config, serial, output)
    if output is not None:
        output.info(f"Stopping {package} on {device.serial}...")
    result = adb.shell(device.serial, ["am", "force-stop", package], timeout=timeout)
    combined = result.combined
    lowered = combined.lower()
    if result.timed_out or result.returncode != 0 or "error" in lowered or "exception" in lowered:
        raise ProotADBError(
            "STOP_FAILED",
            f"Could not stop {package}.",
            details={
                "package": package,
                "device": device.serial,
                "adb_exit_code": result.returncode,
                "timed_out": result.timed_out,
                "output": _tail(combined),
            },
            hint="Check that the device is still connected (`prootadb devices`) and retry.",
        )
    pids = get_pids(adb, device.serial, package)
    if pids:
        raise ProotADBError(
            "STOP_FAILED",
            f"force-stop reported success but {package} is still running (pids: {pids}).",
            details={"package": package, "device": device.serial, "pids": pids},
            hint="The app may be a persistent/system app or restart itself; check with `prootadb info " + package + "`.",
        )
    return {
        "package": package,
        "device": device.serial,
        "stopped": True,
        "verified": True,
        "message": f"Stopped {package}",
    }


def restart_app(
    adb: Any,
    config: Any,
    output: Any,
    package: str,
    serial: Optional[str] = None,
    activity: Optional[str] = None,
    timeout: float = 30.0,
    verify_delay: float = 0.8,
    sleep_fn: Any = time.sleep,
) -> Dict[str, Any]:
    package = validate_package_name(package)
    stop_result = stop_app(adb, config, output, package, serial=serial, timeout=min(timeout, 20.0))
    launch_result = launch_app(
        adb,
        config,
        output,
        package,
        serial=serial,
        activity=activity,
        timeout=timeout,
        verify_delay=verify_delay,
        sleep_fn=sleep_fn,
    )
    return {
        "package": package,
        "device": launch_result["device"],
        "restarted": True,
        "stop": stop_result,
        "launch": launch_result,
        "message": f"Restarted {package}",
    }


def list_packages(
    adb: Any,
    config: Any,
    output: Any,
    serial: Optional[str] = None,
    all_packages: bool = False,
    third_party_only: bool = True,
    filter_text: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    device = _require_device(adb, config, serial, output)
    args = ["pm", "list", "packages"]
    if third_party_only and not all_packages:
        args.append("-3")
    result = adb.shell(device.serial, args, timeout=timeout)
    if result.timed_out or result.returncode != 0:
        raise ProotADBError(
            "PACKAGE_LIST_FAILED",
            "Could not list packages on the device.",
            details={
                "device": device.serial,
                "adb_exit_code": result.returncode,
                "timed_out": result.timed_out,
                "output": _tail(result.combined),
            },
            hint="Check the device connection (`prootadb devices`) and retry.",
        )
    packages = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            name = line[len("package:") :].strip()
            if name:
                packages.append(name)
    packages = sorted(set(packages))
    if filter_text:
        needle = filter_text.lower()
        packages = [p for p in packages if needle in p.lower()]
    return {
        "device": device.serial,
        "packages": packages,
        "count": len(packages),
        "filter": {
            "third_party_only": bool(third_party_only and not all_packages),
            "substring": filter_text,
        },
    }


def parse_package_info(output: str) -> Optional[Dict[str, Any]]:
    """Parse the useful subset of ``dumpsys package <pkg>`` output."""
    lowered = output.lower()
    if "unable to find package" in lowered or "unknown package" in lowered:
        return None
    info: Dict[str, Any] = {
        "version_name": None,
        "version_code": None,
        "min_sdk": None,
        "target_sdk": None,
        "first_install_time": None,
        "last_update_time": None,
        "installer": None,
        "code_path": None,
        "data_dir": None,
        "enabled": None,
        "granted_permissions": [],
    }
    for key, pattern, cast in (
        ("version_name", r"versionName=(\S+)", str),
        ("version_code", r"versionCode=(\d+)", int),
        ("min_sdk", r"minSdk=(\d+)", int),
        ("target_sdk", r"targetSdk=(\d+)", int),
        ("first_install_time", r"firstInstallTime=([^\n]+)", lambda s: s.strip()),
        ("last_update_time", r"lastUpdateTime=([^\n]+)", lambda s: s.strip()),
        ("installer", r"installerPackageName=(\S+)", str),
        ("code_path", r"codePath=(\S+)", str),
        ("data_dir", r"dataDir=(\S+)", str),
    ):
        match = re.search(pattern, output)
        if match:
            try:
                info[key] = cast(match.group(1))
            except (TypeError, ValueError):
                info[key] = match.group(1)
    # PackageManager component states: 0=default, 1=enabled, 2/3/4=disabled.
    enabled_match = re.search(r"(?m)^\s*enabled=(true|false|\d+)\b", output)
    if enabled_match:
        value = enabled_match.group(1)
        if value in ("true", "false"):
            info["enabled"] = value == "true"
        elif value == "1":
            info["enabled"] = True
        elif value == "0":
            info["enabled"] = None  # default state (not explicitly disabled)
        else:
            info["enabled"] = False
    granted = set()
    for match in re.finditer(r"(android\.permission\.[A-Z0-9_]+): granted=true", output):
        granted.add(match.group(1))
    in_granted_section = False
    for line in output.splitlines():
        stripped = line.strip()
        if stripped == "grantedPermissions:":
            in_granted_section = True
            continue
        if in_granted_section:
            if not stripped:
                continue
            if stripped.startswith("android.permission."):
                granted.add(stripped.split(":")[0].strip())
            else:
                in_granted_section = False
    info["granted_permissions"] = sorted(granted)
    return info


def package_info(
    adb: Any,
    config: Any,
    output: Any,
    package: str,
    serial: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    package = validate_package_name(package)
    device = _require_device(adb, config, serial, output)
    result = adb.shell(device.serial, ["dumpsys", "package", package], timeout=timeout)
    if result.timed_out:
        raise ProotADBError(
            "INFO_FAILED",
            f"Timed out while reading package information for {package}.",
            details={"package": package, "device": device.serial, "timed_out": True},
            hint="Retry; if the device is slow, increase --timeout.",
        )
    parsed = parse_package_info(result.combined) if result.returncode == 0 else None
    if parsed is None:
        if result.returncode != 0 and "unable to find package" not in result.combined.lower():
            raise ProotADBError(
                "INFO_FAILED",
                f"Could not read package information for {package}.",
                details={"package": package, "device": device.serial, "adb_exit_code": result.returncode, "output": _tail(result.combined)},
                hint="Check the device connection (`prootadb devices`) and retry.",
            )
        raise ProotADBError(
            "PACKAGE_NOT_FOUND",
            f"Package {package} is not installed on {device.serial}.",
            details={"package": package, "device": device.serial},
            hint="Run `prootadb packages --all` to list installed packages.",
        )
    payload = {"package": package, "device": device.serial}
    payload.update(parsed)
    return payload


def collect_logs(
    adb: Any,
    config: Any,
    output: Any,
    package: Optional[str] = None,
    serial: Optional[str] = None,
    lines: int = 200,
    follow: bool = False,
    level: Optional[str] = None,
    tag: Optional[str] = None,
    clear: bool = False,
    timeout: float = 30.0,
    stream_out: Any = None,
) -> Dict[str, Any]:
    if package:
        package = validate_package_name(package)
    if not isinstance(lines, int) or isinstance(lines, bool) or not 1 <= lines <= 100000:
        raise ProotADBError("INVALID_ARGUMENT", "--lines must be an integer between 1 and 100000.")
    level_clean: Optional[str] = None
    if level:
        level_clean = str(level).strip().upper()
        if level_clean not in _LEVELS:
            raise ProotADBError("INVALID_ARGUMENT", "Log level must be one of V, D, I, W, E, F, S.")
    tag_clean: Optional[str] = None
    if tag:
        tag_clean = str(tag).strip()
        if not _TAG_RE.match(tag_clean):
            raise ProotADBError("INVALID_ARGUMENT", "Invalid log tag; use letters, digits, underscore, dot, or hyphen.")

    device = _require_device(adb, config, serial, output)
    if clear:
        result = adb.shell(device.serial, ["logcat", "-c"], timeout=timeout)
        if result.timed_out or result.returncode != 0:
            raise ProotADBError(
                "LOGS_FAILED",
                "Could not clear the device logcat buffers.",
                details={"device": device.serial, "adb_exit_code": result.returncode, "output": _tail(result.combined)},
                hint="Check the device connection and retry.",
            )
        return {"device": device.serial, "cleared": True, "message": "Logcat buffers cleared."}

    pid: Optional[int] = None
    filter_mode = "none"
    if package:
        pids = get_pids(adb, device.serial, package)
        if pids:
            pid = pids[0]
            filter_mode = "pid"
        else:
            filter_mode = "package_text"
            if output is not None:
                output.info(f"Package {package} is not running; filtering logcat lines by package name.")

    filter_spec: Optional[str] = None
    if tag_clean and level_clean:
        filter_spec = f"{tag_clean}:{level_clean}"
    elif level_clean:
        filter_spec = f"*:{level_clean}"
    elif tag_clean:
        filter_spec = f"{tag_clean}:*"

    def build_args(with_pid: bool, dump: bool) -> List[str]:
        args = ["logcat"]
        if dump:
            args.extend(["-d", "-t", str(lines)])
        if with_pid and pid is not None:
            args.append(f"--pid={pid}")
        if filter_spec:
            args.append(filter_spec)
        return args

    if not follow:
        result = adb.run(build_args(True, True), serial=device.serial, timeout=timeout)
        if pid is not None and result.returncode != 0 and any(
            marker in result.combined.lower() for marker in ("unknown option", "invalid option", "usage:")
        ):
            # Older logcat builds lack --pid; fall back to client-side filtering.
            pid = None
            filter_mode = "package_text"
            result = adb.run(build_args(False, True), serial=device.serial, timeout=timeout)
        if result.timed_out:
            raise ProotADBError(
                "LOGS_FAILED",
                f"logcat timed out after {timeout:g}s.",
                details={"device": device.serial, "package": package, "timed_out": True},
                hint="Increase --timeout or reduce --lines.",
            )
        if result.returncode != 0:
            raise ProotADBError(
                "LOGS_FAILED",
                "Could not read logs from the device.",
                details={
                    "device": device.serial,
                    "package": package,
                    "adb_exit_code": result.returncode,
                    "output": _tail(result.combined),
                },
                hint="Check the device connection (`prootadb devices`) and retry.",
            )
        text_lines = result.stdout.splitlines()
        if filter_mode == "package_text" and package:
            needle = package.lower()
            text_lines = [line for line in text_lines if needle in line.lower()]
        buffers = ["main"]
        if package and filter_mode == "package_text":
            # The app is not running, so it may have crashed on startup. Startup
            # crashes are recorded in the dedicated crash buffer, which is not
            # part of the main logcat buffer on modern Android.
            crash_args = ["logcat", "-d", "-b", "crash", "-t", str(lines)]
            if filter_spec:
                crash_args.append(filter_spec)
            crash_result = adb.run(crash_args, serial=device.serial, timeout=min(timeout, 15.0))
            if not crash_result.timed_out and crash_result.returncode == 0:
                buffers.append("crash")
                needle = package.lower()
                crash_lines = [line for line in crash_result.stdout.splitlines() if needle in line.lower()]
                if crash_lines:
                    seen = set()
                    merged: List[str] = []
                    for line in crash_lines + text_lines:
                        if line not in seen:
                            seen.add(line)
                            merged.append(line)
                    text_lines = merged
        return {
            "device": device.serial,
            "package": package,
            "pid": pid,
            "filter": filter_mode,
            "follow": False,
            "level": level_clean,
            "tag": tag_clean,
            "buffers": buffers,
            "line_count": len(text_lines),
            "lines": text_lines,
            "text": "\n".join(text_lines),
        }

    # Follow mode (human streaming; CLI rejects --follow with --json).
    proc = adb.popen_stream(build_args(True, False), serial=device.serial)
    dest = stream_out if stream_out is not None else sys.stdout
    interrupted = False
    try:
        for raw_line in proc.stdout:  # type: ignore[union-attr]
            line = raw_line.rstrip("\n")
            if filter_mode == "package_text" and package and package.lower() not in line.lower():
                continue
            dest.write(line + "\n")
            dest.flush()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return {
        "device": device.serial,
        "package": package,
        "pid": pid,
        "filter": filter_mode,
        "follow": True,
        "stopped": True,
        "interrupted": interrupted,
    }
