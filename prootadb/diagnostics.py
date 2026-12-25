"""Environment diagnostics for ``prootadb doctor``."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from . import __version__
from .adb import AdbClient, discover_adb
from .config import Config, load_config_safe
from .environment import detect_environment, format_environment_summary
from .errors import ProotADBError
from .netutil import validate_loopback_socket
from .toolchain import TOOL_NAMES, Toolchain, discover_toolchain


def _add(checks: List[Dict[str, Any]], name: str, status: str, message: str) -> None:
    checks.append({"name": name, "status": status, "message": message})


def run_doctor(
    cli_adb: Optional[str] = None,
    cli_server_socket: Optional[str] = None,
    cli_sdk_root: Optional[str] = None,
    config_path: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    timeout: float = 8.0,
) -> Dict[str, Any]:
    """Collect a complete, honest picture of the environment and ADB setup."""
    env_map = dict(os.environ if env is None else env)
    checks: List[Dict[str, Any]] = []
    recommendations: List[str] = []

    def recommend(text: str) -> None:
        if text not in recommendations:
            recommendations.append(text)

    env_info = detect_environment(env=env_map)
    if env_info.python_version:
        _add(checks, "python", "ok", f"Python {env_info.python_version} at {env_info.python_executable}")
    _add(checks, "environment", "info", format_environment_summary(env_info))

    config, config_error = load_config_safe(path=config_path, env=env_map)
    if config_error is not None:
        _add(checks, "config", "fail", config_error.message)
        recommend(f"Fix the configuration file or run `prootadb config reset --yes` ({config_error.message}).")
    else:
        exists = config.path.exists()
        _add(
            checks,
            "config",
            "ok",
            f"Configuration file: {config.path}" if exists else f"No configuration file yet (will use {config.path})",
        )

    # ---- ADB server socket safety -------------------------------------
    raw_socket = cli_server_socket or config.get("adb_server_socket") or env_map.get("ADB_SERVER_SOCKET")
    normalized_socket: Optional[str] = None
    socket_error: Optional[str] = None
    if raw_socket:
        try:
            normalized_socket = validate_loopback_socket(raw_socket)
            _add(checks, "server_socket", "ok", f"ADB server socket (loopback only): {normalized_socket}")
        except ProotADBError as exc:
            socket_error = exc.message
            _add(checks, "server_socket", "fail", exc.message)
            recommend("Use a loopback-only ADB server socket such as tcp:127.0.0.1:5037, or unset ADB_SERVER_SOCKET.")
    else:
        _add(checks, "server_socket", "ok", "Using the default local ADB server (loopback, port 5037).")

    # ---- ADB discovery -------------------------------------------------
    adb_info: Dict[str, Any] = {"found": False, "path": None, "source": None, "version": None, "version_line": None, "candidates": []}
    discovery = None
    try:
        discovery = discover_adb(
            env=env_map,
            config=config if config_error is None else None,
            extra=cli_adb,
            required=False,
            probe_all=True,
            timeout=timeout,
        )
    except ProotADBError as exc:
        adb_info["error"] = exc.to_dict()
        _add(checks, "adb", "fail", exc.message)
        recommend("Fix the configured ADB path or install ADB, then re-run `prootadb doctor`.")
    if discovery is not None:
        adb_info["candidates"] = [c.to_dict() for c in discovery.candidates]
        if discovery.selected is not None:
            sel = discovery.selected
            adb_info.update(
                {
                    "found": True,
                    "path": sel.path,
                    "source": sel.source,
                    "version": sel.version,
                    "version_line": sel.version_line,
                    "installed_as": sel.installed_as,
                    "platform": sel.platform,
                }
            )
            _add(checks, "adb", "ok", f"ADB found: {sel.path} ({sel.source})")
            _add(checks, "adb_version", "ok", f"{sel.version_line}" + (f" — {sel.version}" if sel.version else ""))
        else:
            _add(checks, "adb", "fail", "No working ADB executable was found or could be executed.")
            recommend(
                "Install ADB: in Termux run `pkg install android-tools`; on Ubuntu/Debian run `sudo apt install adb`; "
                "or install Android SDK platform-tools and set PROOTADB_ADB."
            )
        for rejected in discovery.rejected:
            if rejected.error == "not found":
                continue
            if rejected.source.startswith("sdk:") and discovery.selected is not None:
                # Common inside PRoot: SDK adb is an incompatible Linux binary while a Termux ADB works.
                _add(
                    checks,
                    f"adb_candidate:{rejected.path}",
                    "info",
                    f"Alternative ADB not runnable here ({rejected.source}): {rejected.error}",
                )

    # ---- Server, devices, mDNS ----------------------------------------
    server: Dict[str, Any] = {"running": False, "error": None, "started_by_doctor": False, "version": None, "server_socket": normalized_socket}
    mdns: Dict[str, Any] = {"supported": False, "message": "ADB unavailable"}
    devices: List[Dict[str, Any]] = []
    saved_devices = config.saved_devices() if config_error is None else []
    architecture = {"mode": "unknown", "description": "ADB is not available in this environment.", "server_socket": normalized_socket}
    client: Optional[AdbClient] = None
    if adb_info["found"] and socket_error is None:
        try:
            client = AdbClient(adb_info["path"], server_socket=normalized_socket, env=env_map, timeout=max(timeout, 10.0))
        except ProotADBError as exc:
            _add(checks, "server_socket", "fail", exc.message)
            client = None
        if client is not None:
            try:
                server["version"] = client.version_info(timeout=timeout)
            except ProotADBError as exc:
                server["version"] = None
                _add(checks, "adb_version", "warn", exc.message)
            try:
                parsed = client.devices(timeout=min(max(timeout, 5.0), 15.0))
            except ProotADBError as exc:
                server["error"] = exc.message
                # Try a single bounded server start, never a loop.
                try:
                    client.start_server(timeout=min(max(timeout, 10.0), 20.0))
                    parsed = client.devices(timeout=min(max(timeout, 5.0), 15.0))
                    server["started_by_doctor"] = True
                    server["error"] = None
                except ProotADBError as exc2:
                    server["error"] = exc2.message
                    parsed = None
            if server["error"] is None:
                server["running"] = True
                devices = [d.to_dict() for d in (parsed or [])]
                _add(checks, "server", "ok", "ADB server is running" + (" (started by doctor)" if server["started_by_doctor"] else "") + ".")
            else:
                _add(checks, "server", "fail", f"ADB server is not responding: {server['error']}")
                recommend("Check the ADB server: verify no other process blocks port 5037, then retry `prootadb doctor`.")
            try:
                mdns_result = client.mdns_check(timeout=min(timeout, 8.0))
                mdns = {"supported": bool(mdns_result.get("supported")), "message": mdns_result.get("message", "")}
            except ProotADBError as exc:
                mdns = {"supported": False, "message": exc.message}
            if mdns["supported"]:
                _add(checks, "mdns", "ok", "ADB mDNS discovery is supported.")
            else:
                _add(
                    checks,
                    "mdns",
                    "info",
                    "ADB mDNS discovery is unavailable with this ADB build; specify the wireless IP:PORT explicitly.",
                )
            if client.server_socket_external:
                architecture = {
                    "mode": "B",
                    "description": "ADB client connects to an ADB server over a loopback socket (for example a Termux-hosted server).",
                    "server_socket": normalized_socket,
                }
            else:
                architecture = {
                    "mode": "A",
                    "description": "ADB client and server run directly inside the current environment using a directly executable ADB binary.",
                    "server_socket": None,
                }

    authorized = [d for d in devices if d.get("state") == "device"]
    unauthorized = [d for d in devices if d.get("state") == "unauthorized"]
    offline = [d for d in devices if d.get("state") in ("offline", "authorizing", "connecting")]
    if server["running"]:
        if authorized:
            _add(checks, "devices", "ok", f"{len(authorized)} authorized device(s) connected.")
        elif unauthorized:
            _add(checks, "devices", "warn", f"{len(unauthorized)} device(s) connected but unauthorized.")
        elif offline:
            _add(checks, "devices", "warn", f"{len(offline)} device(s) present but offline.")
        else:
            _add(checks, "devices", "info", "No Android devices are currently connected.")
        if unauthorized:
            recommend("Unlock the phone and accept the RSA debugging authorization prompt, then retry.")
        if offline:
            recommend("Run `prootadb reconnect` or toggle Wireless debugging on the phone.")
        if not authorized and not unauthorized:
            recommend(
                "Enable Developer options -> Wireless debugging on the phone, pair once with `prootadb pair`, "
                "then connect with `prootadb connect` (or `prootadb connect IP:CONNECTION_PORT`)."
            )
    if saved_devices and not any(
        entry.get("address") == d.get("serial") for entry in saved_devices for d in devices
    ):
        _add(checks, "saved_devices", "info", f"{len(saved_devices)} saved wireless device preference(s) not currently connected.")
        recommend("Run `prootadb reconnect` to reconnect saved wireless devices (bounded retries).")

    # ---- Android SDK and tools ----------------------------------------
    sdk_info: Dict[str, Any] = {
        "root": None,
        "source": None,
        "android_jar": None,
        "java_home": None,
        "metadata_tool": None,
        "inspect_available": False,
        "tools": {},
        "warnings": [],
        "error": None,
    }
    toolchain: Optional[Toolchain] = None
    try:
        toolchain = discover_toolchain(env=env_map, config=config if config_error is None else None, extra_sdk_root=cli_sdk_root, probe_timeout=timeout)
    except ProotADBError as exc:
        sdk_info["error"] = exc.message
        _add(checks, "sdk", "warn", exc.message)
        recommend("Pass a valid SDK root with --sdk-root / PROOTADB_SDK_ROOT / ANDROID_HOME.")
    if toolchain is not None:
        tools_dict = toolchain.to_dict(resolve_all=True)
        sdk_info.update(tools_dict)
        if toolchain.sdk_root:
            _add(checks, "sdk", "ok", f"Android SDK: {toolchain.sdk_root} ({toolchain.sdk_source})")
        else:
            _add(checks, "sdk", "warn", "Android SDK not found (optional for install/launch/logs; needed for inspect and deploy).")
            recommend(
                "For inspect/deploy, install Android SDK build-tools + platforms (or set ANDROID_HOME / PROOTADB_SDK_ROOT). "
                "On Termux/PRoot, a working aapt2 wrapper can be used via PROOTADB_AAPT2."
            )
        metadata_tool = toolchain.any_metadata_tool()
        if metadata_tool is not None:
            _add(checks, "apk_metadata", "ok", f"APK metadata tool: {metadata_tool.name} ({metadata_tool.path})")
            if metadata_tool.name == "aapt2" and metadata_tool.source == "termux-aapt2-wrapper":
                _add(
                    checks,
                    "apk_metadata_note",
                    "info",
                    "Using the Termux aapt2 wrapper because the SDK aapt2 binary cannot execute directly inside PRoot.",
                )
        else:
            _add(checks, "apk_metadata", "warn", "No APK metadata tool (aapt2, aapt, or apkanalyzer) is available; inspect/deploy will fail.")
            recommend(
                "Install Android SDK build-tools/cmdline-tools or provide a working aapt2 (PROOTADB_AAPT2) so `prootadb inspect` and `prootadb deploy` can read APK metadata."
            )
        apksigner = toolchain.get("apksigner")
        if apksigner is not None:
            _add(checks, "apksigner", "ok", f"apksigner: {apksigner.path} (version {apksigner.version})")
        else:
            _add(checks, "apksigner", "warn", "apksigner is not available; signing certificate information will be unavailable.")
            recommend("Install Android SDK build-tools (apksigner) and Java to inspect APK signing certificates.")
        java = toolchain.get("java")
        if java is not None:
            _add(checks, "java", "ok", f"Java: {java.version} ({java.path})")
        else:
            _add(checks, "java", "warn", "Java is not available; apksigner, apkanalyzer, and Gradle builds may fail.")
            recommend("Install Java (Ubuntu/Debian: apt install openjdk-17-jre-headless; Termux: pkg install openjdk-17).")

    _add(
        checks,
        "deploy",
        "info",
        "Deploy requires a Gradle project with ./gradlew, an Android SDK, Java, and an APK metadata tool; Gradle builds require --yes confirmation.",
    )

    if not adb_info["found"] or client is None:
        overall = "unusable"
    elif not server["running"] or any(c["status"] == "fail" for c in checks):
        overall = "degraded"
    else:
        overall = "ok"

    return {
        "status": overall,
        "version": __version__,
        "environment": env_info.to_dict(),
        "architecture": architecture,
        "adb": adb_info,
        "server": server,
        "mdns": mdns,
        "devices": devices,
        "saved_devices": saved_devices,
        "sdk": sdk_info,
        "checks": checks,
        "recommendations": recommendations,
    }


def render_doctor_human(result: Dict[str, Any], out: Any) -> None:
    """Print a readable doctor report."""
    status = result.get("status", "unknown")
    mark = out.ok_mark() if status == "ok" else (out.warn_mark() if status == "degraded" else out.fail_mark())
    out.line(f"{out.bold('PRootADB doctor')}  status: {mark} {status.upper()}")
    env = result.get("environment", {})
    distro = env.get("distro", {})
    termux = env.get("termux", {})
    proot = env.get("proot", {})
    android = env.get("android_host", {})
    out.line()
    out.line(out.bold("Environment"))
    out.field("OS", f"{distro.get('name') or env.get('os')} ({env.get('architecture')})", 2)
    out.field("Kernel", env.get("kernel", ""), 2)
    out.field("PRoot", "yes" + (f" (indicators: {', '.join(proot.get('indicators', []))})" if proot.get("detected") else ""), 2)
    out.field("Termux", ("guest" if termux.get("detected") else "host accessible" if termux.get("prefix_available") else "not detected"), 2)
    out.field(
        "Android host",
        "yes" + (f" (Android {android['version']}, SDK {android['sdk']})" if android.get("version") else ""),
        2,
    )
    out.field("Python", f"{env.get('python', {}).get('version')} ({env.get('python', {}).get('executable')})", 2)
    arch = result.get("architecture", {})
    out.line()
    out.line(out.bold("Architecture"))
    out.field("Mode", f"{arch.get('mode')} — {arch.get('description')}", 2)
    if arch.get("server_socket"):
        out.field("Server socket", arch["server_socket"], 2)

    adb = result.get("adb", {})
    out.line()
    out.line(out.bold("ADB"))
    if adb.get("found"):
        out.field("Executable", f"{adb.get('path')} ({adb.get('source')})", 2)
        out.field("Version", f"{adb.get('version_line')}" + (f" — {adb.get('version')}" if adb.get("version") else ""), 2)
    else:
        out.field("Executable", "not found or not runnable", 2)
    for candidate in adb.get("candidates", []):
        if not candidate.get("runnable") and candidate.get("error") != "not found":
            out.field("Rejected", f"{candidate.get('path')} — {candidate.get('error')}", 2)
    server = result.get("server", {})
    out.field("Server", "running" + (" (started by doctor)" if server.get("started_by_doctor") else "") if server.get("running") else f"not running ({server.get('error')})", 2)
    mdns = result.get("mdns", {})
    out.field("mDNS", "supported" if mdns.get("supported") else f"unsupported — {mdns.get('message')}", 2)

    out.line()
    out.line(out.bold("Devices"))
    devices = result.get("devices", [])
    if not devices:
        out.line("  No devices connected.")
    for device in devices:
        label = f" ({device['model']})" if device.get("model") else ""
        out.line(f"  {device['serial']}  state={device['state']}  transport={device['transport']}{label}")
    saved = result.get("saved_devices", [])
    if saved:
        out.line("  Saved wireless preferences:")
        for entry in saved:
            out.line(f"    {entry.get('host')}  address={entry.get('address')}  last_state={entry.get('last_state')}")

    sdk = result.get("sdk", {})
    out.line()
    out.line(out.bold("SDK and tools"))
    out.field("SDK root", sdk.get("sdk_root") or "not found", 2)
    out.field("android.jar", sdk.get("android_jar") or "not found", 2)
    tools = sdk.get("tools", {})
    for name in TOOL_NAMES:
        entry = tools.get(name, {})
        selected = entry.get("selected")
        if selected:
            out.field(name, f"{selected.get('path')} ({selected.get('version') or 'version unknown'}; {selected.get('source')})", 2)
        else:
            rejected = entry.get("rejected", [])
            reason = rejected[0].get("error") if rejected else "not found"
            out.field(name, f"unavailable — {reason}", 2)

    out.line()
    out.line(out.bold("Checks"))
    for check in result.get("checks", []):
        st = check.get("status")
        mark = out.ok_mark() if st == "ok" else out.warn_mark() if st == "warn" else out.fail_mark() if st == "fail" else out.info_mark()
        out.line(f"  {mark} {check.get('name')}: {check.get('message')}")

    recs = result.get("recommendations", [])
    if recs:
        out.line()
        out.line(out.bold("Recommendations"))
        for rec in recs:
            out.line(f"  - {rec}")
