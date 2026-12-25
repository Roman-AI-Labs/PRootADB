"""APK metadata inspection using real Android SDK tools.

Metadata comes from ``aapt2``/``aapt dump badging`` or, as a Java-based
fallback inside PRoot, from ``apkanalyzer``.  Signing information comes from
``apksigner``.  Unavailable metadata is reported as ``null`` with a warning;
nothing is fabricated.
"""

from __future__ import annotations

import re
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from .apkfile import validate_apk_path
from .errors import ProotADBError
from .toolchain import METADATA_TOOLS, Toolchain


def _unescape_aapt(value: str) -> str:
    return value.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _to_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in ("null", "none"):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_aapt_badging(text: str) -> Dict[str, Any]:
    """Parse ``aapt``/``aapt2 dump badging`` output."""
    result: Dict[str, Any] = {
        "package_name": None,
        "version_name": None,
        "version_code": None,
        "min_sdk": None,
        "target_sdk": None,
        "application_label": None,
        "launchable_activity": None,
    }
    package_line = next((line for line in text.splitlines() if line.startswith("package:")), None)
    if package_line:
        attrs = dict(re.findall(r"(\w+)='([^']*)'", package_line))
        result["package_name"] = attrs.get("name") or None
        result["version_name"] = attrs.get("versionName") if attrs.get("versionName") is not None else None
        result["version_code"] = _to_int(attrs.get("versionCode"))
    for line in text.splitlines():
        if line.startswith(("minSdkVersion:", "sdkVersion:")) and result["min_sdk"] is None:
            match = re.match(r"^(?:minSdkVersion|sdkVersion):'(\d+)'", line)
            if match:
                result["min_sdk"] = _to_int(match.group(1))
        elif line.startswith("targetSdkVersion:") and result["target_sdk"] is None:
            match = re.match(r"^targetSdkVersion:'(\d+)'", line)
            if match:
                result["target_sdk"] = _to_int(match.group(1))
        elif line.startswith("application-label:") and result["application_label"] is None:
            match = re.match(r"^application-label:'((?:[^'\\]|\\.)*)'", line)
            if match:
                result["application_label"] = _unescape_aapt(match.group(1))
        elif line.startswith("application:") and result["application_label"] is None:
            match = re.search(r"label='((?:[^'\\]|\\.)*)'", line)
            if match and match.group(1):
                result["application_label"] = _unescape_aapt(match.group(1))
        elif line.startswith("launchable-activity:") and result["launchable_activity"] is None:
            match = re.search(r"name='([^']+)'", line)
            if match:
                result["launchable_activity"] = match.group(1)
    return result


def _apply_signer_field(entry: Dict[str, Any], rest: str) -> None:
    if rest.startswith("certificate DN:"):
        entry["dn"] = rest[len("certificate DN:") :].strip()
    elif rest.startswith("certificate SHA-256 digest:"):
        entry["sha256"] = rest[len("certificate SHA-256 digest:") :].strip().lower()
    elif rest.startswith("certificate SHA-1 digest:"):
        entry["sha1"] = rest[len("certificate SHA-1 digest:") :].strip().lower()
    elif rest.startswith("certificate MD5 digest:"):
        entry["md5"] = rest[len("certificate MD5 digest:") :].strip().lower()
    elif rest.startswith("key algorithm:"):
        entry["key_algorithm"] = rest[len("key algorithm:") :].strip()
    elif rest.startswith("key size (bits):"):
        entry["key_size"] = _to_int(rest[len("key size (bits):") :])
    elif rest.startswith("public key SHA-256 digest:"):
        entry["public_key_sha256"] = rest[len("public key SHA-256 digest:") :].strip().lower()


def parse_apksigner_output(text: str) -> Dict[str, Any]:
    """Parse ``apksigner verify --print-certs --verbose`` output.

    Supports both output formats:
      * older build-tools: ``Signer #1 certificate DN: ...``
      * newer build-tools (37+): ``V3.0 Signer: certificate DN: ...``
    """
    verified: Optional[bool] = None
    schemes: Dict[str, bool] = {}
    signers: Dict[int, Dict[str, Any]] = {}
    errors: List[str] = []
    warnings: List[str] = []
    current_new_index = 0
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "Verifies":
            verified = True
            continue
        if line.startswith("DOES NOT VERIFY"):
            verified = False
            rest = line[len("DOES NOT VERIFY") :].strip(" :")
            if rest:
                errors.append(rest)
            continue
        scheme_match = re.match(r"^Verified using (v[\d.]+) scheme .*?:\s*(true|false)$", line)
        if scheme_match:
            schemes[scheme_match.group(1)] = scheme_match.group(2) == "true"
            continue
        signer_match = re.match(r"^Signer #(\d+) (.*)$", line)
        if signer_match:
            index = int(signer_match.group(1))
            entry = signers.setdefault(index, {"index": index})
            _apply_signer_field(entry, signer_match.group(2))
            current_new_index = max(current_new_index, index)
            continue
        new_signer_match = re.match(r"^V[\d.]+ Signer(?:\s*#(\d+))?:\s*(.*)$", line)
        if new_signer_match:
            rest = new_signer_match.group(2)
            explicit_index = new_signer_match.group(1)
            if explicit_index:
                index = int(explicit_index)
            else:
                existing = signers.get(current_new_index, {})
                if current_new_index == 0 or (rest.startswith("certificate DN:") and existing.get("dn")):
                    current_new_index += 1
                index = current_new_index
            entry = signers.setdefault(index, {"index": index})
            _apply_signer_field(entry, rest)
            continue
        if line.startswith(("ERROR", "Error")):
            errors.append(line)
        elif line.startswith(("WARNING", "Warning")):
            warnings.append(line)
    ordered_signers = [signers[key] for key in sorted(signers)]
    return {"verified": verified, "schemes": schemes, "signers": ordered_signers, "errors": errors, "warnings": warnings}


def _run_tool(cmd: List[str], timeout: float = 60.0) -> Tuple[int, str, bool]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or ""), False
    except subprocess.TimeoutExpired:
        return 124, "", True
    except OSError as exc:
        return 127, str(exc), False


def _apkanalyzer_value(path: str, args: List[str], timeout: float) -> Optional[str]:
    rc, output, timed_out = _run_tool([path] + args, timeout=timeout)
    if timed_out or rc != 0:
        return None
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else None


def _parse_manifest_xml(xml_text: str, package_name: Optional[str]) -> Tuple[Optional[str], Optional[str], List[str]]:
    """Extract literal label and launcher activity from apkanalyzer XML output."""
    warnings: List[str] = []
    label: Optional[str] = None
    launchable: Optional[str] = None
    app_match = re.search(r"<application\b([^>]*)>", xml_text, re.DOTALL)
    if app_match:
        label_match = re.search(r'android:label="([^"]*)"', app_match.group(1))
        if label_match:
            raw_label = label_match.group(1)
            if raw_label.startswith("@"):
                warnings.append("Application label is a resource reference and could not be resolved with apkanalyzer.")
            elif raw_label:
                label = raw_label
    for activity_match in re.finditer(r"<(activity|activity-alias)\b([^>]*)>(.*?)</\1>", xml_text, re.DOTALL):
        attrs, body = activity_match.group(2), activity_match.group(3)
        if "android.intent.category.LAUNCHER" not in body:
            continue
        name_match = re.search(r'android:name="([^"]+)"', attrs)
        if not name_match:
            continue
        name = name_match.group(1)
        if name.startswith("."):
            launchable = (package_name or "") + name
        elif "." not in name and package_name:
            launchable = package_name + "." + name
        else:
            launchable = name
        break
    return label, launchable, warnings


def _inspect_with_apkanalyzer(tool_path: str, apk_path: str, timeout: float) -> Dict[str, Any]:
    warnings: List[str] = []
    metadata: Dict[str, Any] = {
        "package_name": None,
        "version_name": None,
        "version_code": None,
        "min_sdk": None,
        "target_sdk": None,
        "application_label": None,
        "launchable_activity": None,
    }
    summary = _apkanalyzer_value(tool_path, ["apk", "summary", apk_path], timeout)
    if summary:
        parts = summary.split()
        if parts:
            metadata["package_name"] = parts[0]
        if len(parts) > 1:
            metadata["version_code"] = _to_int(parts[1])
        if len(parts) > 2:
            name = summary.split("\t")[2].strip() if "\t" in summary else " ".join(parts[2:])
            metadata["version_name"] = name or None
    if not metadata["package_name"]:
        metadata["package_name"] = _apkanalyzer_value(tool_path, ["manifest", "application-id", apk_path], timeout)
    if metadata["version_name"] is None:
        metadata["version_name"] = _apkanalyzer_value(tool_path, ["manifest", "version-name", apk_path], timeout)
    if metadata["version_code"] is None:
        metadata["version_code"] = _to_int(_apkanalyzer_value(tool_path, ["manifest", "version-code", apk_path], timeout))
    metadata["min_sdk"] = _to_int(_apkanalyzer_value(tool_path, ["manifest", "min-sdk", apk_path], timeout))
    metadata["target_sdk"] = _to_int(_apkanalyzer_value(tool_path, ["manifest", "target-sdk", apk_path], timeout))
    rc, manifest_text, timed_out = _run_tool([tool_path, "manifest", "print", apk_path], timeout=timeout)
    if not timed_out and rc == 0 and "<manifest" in manifest_text:
        label, launchable, xml_warnings = _parse_manifest_xml(manifest_text, metadata["package_name"])
        metadata["application_label"] = label
        metadata["launchable_activity"] = launchable
        warnings.extend(xml_warnings)
    else:
        warnings.append("apkanalyzer could not print the AndroidManifest.xml.")
    metadata["warnings"] = warnings
    return metadata


def inspect_apk(apk_path: str, toolchain: Optional[Toolchain] = None, timeout: float = 60.0) -> Dict[str, Any]:
    """Inspect an APK and return structured metadata and signing information."""
    apk = validate_apk_path(apk_path)
    if toolchain is None:
        from .toolchain import discover_toolchain

        toolchain = discover_toolchain()

    warnings: List[str] = []
    missing: List[str] = []
    metadata: Optional[Dict[str, Any]] = None
    metadata_tool: Optional[str] = None
    attempts: List[str] = []

    for name in ("aapt2", "aapt"):
        tool = toolchain.get(name)
        if tool is None:
            continue
        rc, output, timed_out = _run_tool([tool.path, "dump", "badging", apk.path], timeout=timeout)
        if timed_out:
            attempts.append(f"{name}: timed out after {timeout:g}s")
            continue
        if rc != 0:
            detail = next((line.strip() for line in output.splitlines() if line.strip()), "")
            attempts.append(f"{name}: exited with code {rc}" + (f": {detail[:200]}" if detail else ""))
            continue
        parsed = parse_aapt_badging(output)
        if parsed.get("package_name"):
            metadata = parsed
            metadata_tool = name
            break
        attempts.append(f"{name}: output did not contain a package name")

    if metadata is None:
        analyzer = toolchain.get("apkanalyzer")
        if analyzer is not None:
            try:
                metadata = _inspect_with_apkanalyzer(analyzer.path, apk.path, timeout)
                if metadata.get("package_name"):
                    metadata_tool = "apkanalyzer"
                    warnings.extend(metadata.pop("warnings", []))
                else:
                    attempts.append("apkanalyzer: could not read the package name")
                    metadata = None
            except Exception as exc:  # pragma: no cover - defensive
                attempts.append(f"apkanalyzer: {exc}")
                metadata = None

    if metadata is None:
        available_metadata = [name for name in METADATA_TOOLS if toolchain.get(name) is not None]
        if not available_metadata:
            missing = list(METADATA_TOOLS)
            raise ProotADBError(
                "MISSING_DEPENDENCY",
                "No APK metadata tool is available (need aapt2, aapt, or apkanalyzer).",
                details={"missing_dependencies": missing, "attempts": attempts},
                hint=(
                    "Install Android SDK build-tools or cmdline-tools, or in Termux/PRoot provide a working aapt2 "
                    "(for example a Termux aapt2 wrapper) and point PROOTADB_AAPT2 at it."
                ),
            )
        raise ProotADBError(
            "INSPECTION_FAILED",
            f"APK metadata tools were found but could not inspect {apk.path}.",
            details={"attempts": attempts, "warnings": warnings},
            hint="Verify the APK is valid and not encrypted or split-only.",
        )

    # Signing information via apksigner.
    signing: Dict[str, Any]
    signer_tool = toolchain.get("apksigner")
    if signer_tool is None:
        missing.append("apksigner")
        warnings.append("apksigner is not available; signing certificate information is unavailable.")
        signing = {
            "available": False,
            "verified": None,
            "schemes": {},
            "signers": [],
            "errors": [],
            "warnings": [],
            "reason": "apksigner not found or not runnable",
        }
    else:
        rc, output, timed_out = _run_tool(
            [signer_tool.path, "verify", "--print-certs", "--verbose", apk.path],
            timeout=timeout,
        )
        parsed_signing = parse_apksigner_output(output)
        if timed_out:
            signing = {
                "available": True,
                "verified": None,
                "schemes": {},
                "signers": [],
                "errors": [f"apksigner timed out after {timeout:g}s"],
                "warnings": [],
                "tool": signer_tool.path,
            }
            warnings.append(f"apksigner timed out after {timeout:g}s.")
        elif parsed_signing["verified"] is None:
            signing = {
                "available": True,
                "verified": None,
                "schemes": {},
                "signers": [],
                "errors": [line for line in output.splitlines() if line.strip()][:10],
                "warnings": [],
                "tool": signer_tool.path,
            }
            warnings.append("apksigner did not return a recognizable verification result.")
        else:
            signing = {
                "available": True,
                "verified": parsed_signing["verified"],
                "schemes": parsed_signing["schemes"],
                "signers": parsed_signing["signers"],
                "errors": parsed_signing["errors"],
                "warnings": parsed_signing["warnings"],
                "tool": signer_tool.path,
            }
            if not parsed_signing["verified"]:
                warnings.append("APK signature verification failed; the APK may not install.")

    return {
        "path": apk.path,
        "file_size": apk.size,
        "package_name": metadata.get("package_name"),
        "version_name": metadata.get("version_name"),
        "version_code": metadata.get("version_code"),
        "min_sdk": metadata.get("min_sdk"),
        "target_sdk": metadata.get("target_sdk"),
        "application_label": metadata.get("application_label"),
        "launchable_activity": metadata.get("launchable_activity"),
        "signing": signing,
        "metadata_tool": metadata_tool,
        "missing_dependencies": missing,
        "warnings": warnings,
    }
