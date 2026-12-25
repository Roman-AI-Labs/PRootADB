"""APK installation and uninstallation with verification.

Installation is only reported as successful after ADB reports ``Success`` and,
when the package name is known, ``pm path`` confirms the package is installed.
Ambiguous device selection and invalid APK paths are rejected before ADB is
invoked for installation.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from .apkfile import validate_apk_path
from .devices import safe_devices, select_device
from .errors import ProotADBError
from .inspector import inspect_apk

PACKAGE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
_SUCCESS_RE = re.compile(r"(?m)^\s*Success\s*$")
_FAILURE_RE = re.compile(r"Failure \[([^\]]+)\]")

_INSTALL_EXPLANATIONS: Dict[str, str] = {
    "INSTALL_FAILED_ALREADY_EXISTS": "The package already exists on the device.",
    "INSTALL_FAILED_INVALID_APK": "Android rejected the APK as invalid or corrupted.",
    "INSTALL_FAILED_INVALID_URI": "The APK path could not be read by the device.",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "The device does not have enough free storage.",
    "INSTALL_FAILED_DUPLICATE_PACKAGE": "A package with the same name is already installed.",
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "The installed app is signed with a different signing key.",
    "INSTALL_FAILED_SHARED_USER_INCOMPATIBLE": "The app shares a user ID with an incompatible installed package.",
    "INSTALL_FAILED_MISSING_SHARED_LIBRARY": "The app requires a shared library that is not available on the device.",
    "INSTALL_FAILED_REPLACE_COULDNT_DELETE": "The existing app could not be removed for replacement.",
    "INSTALL_FAILED_DEXOPT": "The device could not optimize the app's dex code.",
    "INSTALL_FAILED_OLDER_SDK": "The device's Android version is older than the app's minimum SDK.",
    "INSTALL_FAILED_NEWER_SDK": "The app requires a newer Android version than the device runs.",
    "INSTALL_FAILED_CONFLICTING_PROVIDER": "The app declares a content provider authority already used by another app.",
    "INSTALL_FAILED_TEST_ONLY": "The APK is marked test-only and was rejected by the package manager.",
    "INSTALL_FAILED_CPU_ABI_INCOMPATIBLE": "The APK contains native libraries for an unsupported CPU architecture.",
    "INSTALL_FAILED_MISSING_FEATURE": "The app requires a hardware or software feature the device lacks.",
    "INSTALL_FAILED_CONTAINER_ERROR": "The device could not create the app's storage container.",
    "INSTALL_FAILED_INVALID_INSTALL_LOCATION": "The requested install location is not allowed.",
    "INSTALL_FAILED_MEDIA_UNAVAILABLE": "The install location (for example external storage) is unavailable.",
    "INSTALL_FAILED_VERIFICATION_TIMEOUT": "Package verification timed out on the device.",
    "INSTALL_FAILED_VERIFICATION_FAILURE": "Package verification failed on the device.",
    "INSTALL_FAILED_PACKAGE_CHANGED": "The package changed during installation.",
    "INSTALL_FAILED_UID_CHANGED": "The app's assigned user ID changed; uninstall the old version first.",
    "INSTALL_FAILED_VERSION_DOWNGRADE": "The APK version is lower than the installed version (use --downgrade to allow it).",
    "INSTALL_FAILED_PERMISSION_MODEL_DOWNGRADE": "The APK targets an older permission model than the installed app.",
    "INSTALL_FAILED_SESSION_INVALID": "The install session became invalid; retry the installation.",
    "INSTALL_FAILED_USER_RESTRICTED": "The device blocks installs from this source (for example 'Install via USB' is disabled or a device policy restricts it).",
    "INSTALL_FAILED_ABORTED": "Installation was aborted on the device.",
    "INSTALL_CANCELED_BY_USER": "Installation was cancelled by the user on the device.",
    "INSTALL_FAILED_DEVICE_POLICY_MANAGER": "A device policy manager blocks this installation.",
    "INSTALL_FAILED_BLOCKED": "The installation was blocked by the device.",
}

_INSTALL_HINTS: Dict[str, str] = {
    "INSTALL_FAILED_UPDATE_INCOMPATIBLE": "Uninstall the existing app first (`prootadb uninstall <package>`) or sign the APK with the same key.",
    "INSTALL_FAILED_VERSION_DOWNGRADE": "Pass --downgrade to allow installing an older version, or uninstall the newer version first.",
    "INSTALL_FAILED_INSUFFICIENT_STORAGE": "Free up storage on the device and retry.",
    "INSTALL_FAILED_OLDER_SDK": "Use a device/emulator running a newer Android version or lower minSdk in the project.",
    "INSTALL_FAILED_USER_RESTRICTED": "Allow installs from this source on the device (for example enable 'Install via USB' or check device policy), then retry.",
    "INSTALL_FAILED_INVALID_APK": "Rebuild the APK; if it is a split APK set, install the base APK or use the full universal APK.",
}


def validate_package_name(package: str) -> str:
    """Validate an Android package name (strict, no shell metacharacters)."""
    if not isinstance(package, str):
        raise ProotADBError("INVALID_ARGUMENT", "Package name must be a string.")
    if any(ch.isspace() or ord(ch) < 32 for ch in package):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "Invalid Android package name. Expected a name like com.example.app.",
            details={"package": package[:80]},
        )
    text = package
    if not text or len(text) > 255 or not PACKAGE_NAME_RE.match(text):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "Invalid Android package name. Expected a name like com.example.app.",
            details={"package": package[:80]},
        )
    return text


def parse_install_failure(output: str) -> Optional[Dict[str, str]]:
    """Extract an Android package-manager install failure, if present."""
    match = _FAILURE_RE.search(output)
    reason = None
    detail = ""
    raw = ""
    if match:
        content = match.group(1).strip()
        raw = match.group(0)
        head, sep, tail = content.partition(":")
        reason = head.strip().split()[0] if head.strip() else None
        detail = tail.strip() if sep else ""
    if not reason:
        code_match = re.search(r"(INSTALL_(?:FAILED|PARSE_FAILED)_[A-Z0-9_]+|INSTALL_CANCELED_BY_USER)", output)
        if code_match:
            reason = code_match.group(1)
            raw = code_match.group(0)
    if not reason:
        return None
    explanation = _INSTALL_EXPLANATIONS.get(reason)
    if explanation is None and reason.startswith("INSTALL_PARSE_FAILED"):
        explanation = "Android could not parse the APK (malformed manifest, resources, or native libraries)."
    if explanation is None:
        explanation = "Android's package manager rejected the installation."
    return {"reason": reason, "detail": detail, "explanation": explanation, "raw": raw}


def _tail(text: str, limit: int = 1200) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def install_apk(
    adb: Any,
    config: Any,
    output: Any,
    apk_path: str,
    serial: Optional[str] = None,
    replace: bool = True,
    allow_downgrade: bool = False,
    grant_permissions: bool = False,
    timeout: float = 180.0,
    toolchain: Any = None,
    inspection: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Install an APK on a single authorized device and verify installation."""
    apk = validate_apk_path(apk_path)
    effective_serial = serial or (config.get("default_device") if config is not None else None)
    devices = safe_devices(adb, output=output)
    device = select_device(devices, effective_serial)

    warnings: List[str] = []
    if inspection is None:
        try:
            inspection = inspect_apk(apk.path, toolchain=toolchain)
        except ProotADBError as exc:
            inspection = None
            warnings.append(f"Could not inspect APK for package verification: {exc.message}")
    package_name = inspection.get("package_name") if inspection else None
    if not package_name:
        warnings.append("Package name is unknown; installation verification relies on ADB output only.")

    if output is not None:
        output.info(f"Installing {os.path.basename(apk.path)} on {device.serial}...")

    result = adb.install(
        apk.path,
        serial=device.serial,
        replace=replace,
        allow_downgrade=allow_downgrade,
        grant_permissions=grant_permissions,
        timeout=timeout,
    )
    combined = result.combined
    if result.timed_out:
        raise ProotADBError(
            "INSTALL_FAILED",
            f"Installation timed out after {timeout:g}s.",
            details={
                "apk": apk.path,
                "device": device.serial,
                "package_name": package_name,
                "timed_out": True,
                "adb_exit_code": None,
                "output": _tail(combined),
            },
            hint="Check the wireless connection and retry; large APKs can take longer, so increase --timeout if needed.",
        )

    failure = parse_install_failure(combined)
    success_marker = bool(_SUCCESS_RE.search(combined))
    if failure is not None or not success_marker:
        if failure is not None:
            reason = failure["reason"]
            message = f"Installation failed: {reason}"
            hint = _INSTALL_HINTS.get(reason)
            if hint is None:
                hint = failure["explanation"]
            details: Dict[str, Any] = {
                "apk": apk.path,
                "device": device.serial,
                "package_name": package_name,
                "reason": reason,
                "detail": failure["detail"],
                "explanation": failure["explanation"],
                "adb_exit_code": result.returncode,
                "output": _tail(combined),
            }
        else:
            message = "adb did not report a successful installation."
            hint = "Inspect the ADB output for details and retry; run `prootadb doctor` if the connection seems unstable."
            details = {
                "apk": apk.path,
                "device": device.serial,
                "package_name": package_name,
                "adb_exit_code": result.returncode,
                "output": _tail(combined),
            }
        raise ProotADBError("INSTALL_FAILED", message, details=details, hint=hint)

    verified = False
    verification = "adb_output"
    if package_name:
        check = adb.shell(device.serial, ["pm", "path", package_name], timeout=min(max(timeout, 15.0), 30.0))
        if check.timed_out or check.returncode != 0 or "package:" not in check.stdout:
            raise ProotADBError(
                "INSTALL_FAILED",
                f"Installation reported success but {package_name} is not installed on the device.",
                details={
                    "apk": apk.path,
                    "device": device.serial,
                    "package_name": package_name,
                    "adb_exit_code": result.returncode,
                    "pm_path_exit_code": check.returncode,
                    "pm_path_output": _tail(check.combined),
                },
                hint="The installation may have been rolled back or removed. Retry and check `prootadb info <package>`.",
            )
        verified = True
        verification = "pm_path"

    return {
        "apk": apk.path,
        "package_name": package_name,
        "device": device.serial,
        "installed": True,
        "success": True,
        "verified": verified,
        "verification": verification,
        "replaced": replace,
        "adb_exit_code": result.returncode,
        "message": "Success",
        "warnings": warnings,
    }


def uninstall_package(
    adb: Any,
    config: Any,
    output: Any,
    package: str,
    serial: Optional[str] = None,
    keep_data: bool = False,
    timeout: float = 60.0,
) -> Dict[str, Any]:
    """Uninstall a package from a single authorized device and verify removal."""
    package = validate_package_name(package)
    effective_serial = serial or (config.get("default_device") if config is not None else None)
    devices = safe_devices(adb, output=output)
    device = select_device(devices, effective_serial)
    if output is not None:
        output.info(f"Uninstalling {package} from {device.serial}...")
    result = adb.uninstall(package, serial=device.serial, keep_data=keep_data, timeout=timeout)
    combined = result.combined
    lowered = combined.lower()
    if result.timed_out:
        raise ProotADBError(
            "UNINSTALL_FAILED",
            f"Uninstall timed out after {timeout:g}s.",
            details={"package": package, "device": device.serial, "timed_out": True, "output": _tail(combined)},
            hint="Check the wireless connection and retry.",
        )
    if "not installed" in lowered or "unknown package" in lowered or "does not exist" in lowered:
        raise ProotADBError(
            "PACKAGE_NOT_FOUND",
            f"Package {package} is not installed on {device.serial}.",
            details={"package": package, "device": device.serial, "output": _tail(combined), "adb_exit_code": result.returncode},
            hint="Run `prootadb packages` to list installed packages.",
        )
    success_marker = bool(_SUCCESS_RE.search(combined))
    failure_match = _FAILURE_RE.search(combined)
    if failure_match or not success_marker:
        reason = failure_match.group(1).split(":")[0].strip() if failure_match else None
        explanation = "Android's package manager could not uninstall the package."
        if reason and reason.startswith("DELETE_FAILED"):
            explanation = f"Android reported {reason}."
        raise ProotADBError(
            "UNINSTALL_FAILED",
            f"Uninstall failed: {reason}" if reason else "adb did not report a successful uninstall.",
            details={
                "package": package,
                "device": device.serial,
                "reason": reason,
                "explanation": explanation,
                "adb_exit_code": result.returncode,
                "output": _tail(combined),
            },
            hint="Check device admin/ownership policies or try again after unlocking the device.",
        )
    check = adb.shell(device.serial, ["pm", "path", package], timeout=min(max(timeout, 10.0), 30.0))
    if not check.timed_out and check.returncode == 0 and "package:" in check.stdout:
        raise ProotADBError(
            "UNINSTALL_FAILED",
            f"adb reported success but {package} is still installed on {device.serial}.",
            details={"package": package, "device": device.serial, "pm_path_output": _tail(check.combined)},
            hint="The app may be a device-owner or system app that cannot be removed by this user.",
        )
    return {
        "package": package,
        "device": device.serial,
        "uninstalled": True,
        "success": True,
        "verified": True,
        "keep_data": keep_data,
        "adb_exit_code": result.returncode,
        "message": "Success",
    }
