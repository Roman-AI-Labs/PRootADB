"""Command-line interface for PRootADB (created by Roman-AI-Labs)."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .adb import AdbClient, discover_adb
from .agent import agents_init, agents_remove, agents_status
from .applications import collect_logs, launch_app, list_packages, package_info, restart_app, stop_app
from .config import EDITABLE_KEYS, Config, config_path, default_config
from .connection import ConnectionManager
from .deploy import run_deploy
from .devices import safe_devices
from .diagnostics import render_doctor_human, run_doctor
from .environment import detect_environment
from .errors import ProotADBError
from .inspector import inspect_apk
from .installer import install_apk, uninstall_package
from .logging import get_logger, setup_logging
from .netutil import detect_local_ipv4, format_host_port, validate_port
from .output import Output
from .pairing import pair_device, resolve_pair_inputs, validate_pairing_code
from .toolchain import discover_toolchain

VERSION_STRING = f"PRootADB {__version__} — created by Roman-AI-Labs"

DESCRIPTION = (
    "PRootADB — Android wireless debugging toolkit for Termux, PRoot, and OpenCode.\n"
    "Created by Roman-AI-Labs. Pair, connect, build, install, launch, inspect, and debug\n"
    "Android APKs from a Linux terminal inside Termux/PRoot or on standard Linux."
)

EPILOG = """\
common workflows:
  prootadb doctor
  prootadb pair
  prootadb connect
  prootadb devices
  prootadb install app.apk
  prootadb launch com.example.app
  prootadb logs --package com.example.app
  prootadb deploy --yes

Add --json to any command for one stable JSON document on stdout
(progress and diagnostics always go to stderr).
"""


class ProotADBArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that emits JSON for usage errors when --json was given."""

    json_hint = False

    def error(self, message: str) -> None:  # type: ignore[override]
        if self.json_hint:
            payload = {
                "success": False,
                "operation": "cli",
                "error": {"code": "INVALID_ARGUMENT", "message": message},
            }
            sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            self.exit(2)
        super().error(message)


def add_common(parser: argparse.ArgumentParser, root: bool = False) -> None:
    """Add options accepted both before and after the subcommand."""

    def default(value: Any) -> Any:
        return value if root else argparse.SUPPRESS

    parser.add_argument("--json", action="store_true", default=default(False), help="emit one machine-readable JSON document to stdout")
    parser.add_argument("-v", "--verbose", action="count", default=default(0), help="increase diagnostic verbosity on stderr (-vv for debug)")
    parser.add_argument("-q", "--quiet", action="store_true", default=default(False), help="suppress progress messages on stderr")
    parser.add_argument("--no-color", action="store_true", default=default(False), help="disable colored human output")
    parser.add_argument("--config", metavar="PATH", default=default(None), help="use an alternate configuration file")
    parser.add_argument("--adb", metavar="PATH", default=default(None), help="use a specific ADB executable")
    parser.add_argument("--sdk-root", metavar="PATH", default=default(None), help="use a specific Android SDK root")
    parser.add_argument("--server-socket", metavar="SOCKET", default=default(None), help="loopback ADB server socket (tcp:127.0.0.1:5037)")
    parser.add_argument("-s", "--device", metavar="SERIAL", default=default(None), help="target device serial (required when multiple devices are connected)")
    parser.add_argument("--timeout", type=float, metavar="SECONDS", default=default(None), help="operation timeout in seconds")
    parser.add_argument("--log-file", metavar="PATH", default=default(None), help="write diagnostic logs to PATH")
    parser.add_argument("--no-log", action="store_true", default=default(False), help="disable the diagnostic log file")


def build_parser(json_hint: bool = False) -> ProotADBArgumentParser:
    ProotADBArgumentParser.json_hint = json_hint
    parser = ProotADBArgumentParser(
        prog="prootadb",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=VERSION_STRING)
    add_common(parser, root=True)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def leaf(name: str, help_text: str, **kwargs: Any) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text, **kwargs)
        add_common(p, root=False)
        return p

    leaf("doctor", "inspect the environment, ADB, SDK tools, and connected devices")

    p_pair = leaf("pair", "pair with a device using Android's official pairing-code workflow")
    p_pair.add_argument("address", nargs="?", metavar="HOST:PAIRING_PORT", help="device IP and PAIRING port (not the connection port)")
    p_pair.add_argument("--host", metavar="IP", help="device IP address")
    p_pair.add_argument("--port", type=int, metavar="PAIRING_PORT", help="pairing port shown in the pairing dialog")
    p_pair.add_argument("--code", metavar="CODE", help="6-digit pairing code (never stored or logged)")
    p_pair.add_argument("--connect-port", type=int, metavar="PORT", help="after pairing, immediately connect using this connection port")
    p_pair.add_argument("--no-auto-connect", action="store_true", help="do not try to connect automatically after pairing")

    p_connect = leaf("connect", "connect to a wireless device (explicit address, saved devices, or mDNS)")
    p_connect.add_argument("address", nargs="?", metavar="HOST:PORT", help="wireless debugging IP and connection port")
    p_connect.add_argument("--host", metavar="IP", help="device IP address")
    p_connect.add_argument("--port", type=int, metavar="PORT", help="wireless debugging connection port")
    p_connect.add_argument("--attempts", type=int, metavar="N", help="connection attempts per candidate (1-10, bounded)")
    p_connect.add_argument("--no-mdns", action="store_true", help="disable ADB mDNS discovery for this command")

    p_disconnect = leaf("disconnect", "disconnect wireless devices (all, or a specific HOST:PORT)")
    p_disconnect.add_argument("address", nargs="?", metavar="HOST:PORT", help="wireless device address to disconnect")

    p_reconnect = leaf("reconnect", "reconnect saved or discovered wireless devices with bounded recovery")
    p_reconnect.add_argument("address", nargs="?", metavar="HOST:PORT", help="specific wireless device address to reconnect")
    p_reconnect.add_argument("--attempts", type=int, metavar="N", help="connection attempts per candidate (1-10, bounded)")

    leaf("status", "show ADB server, mDNS, connected devices, and saved preferences")
    leaf("devices", "list connected devices (authorized, unauthorized, and offline)")

    p_install = leaf("install", "install an APK on a connected device and verify the installation")
    p_install.add_argument("apk", metavar="APK", help="path to the APK file")
    p_install.add_argument("--grant", action="store_true", help="grant all runtime permissions (adb install -g)")
    p_install.add_argument("--downgrade", action="store_true", help="allow version downgrade (adb install -d)")
    p_install.add_argument("--no-reinstall", action="store_true", help="do not pass -r (fail if the package already exists)")

    p_uninstall = leaf("uninstall", "uninstall a package from a connected device")
    p_uninstall.add_argument("package", metavar="PACKAGE", help="Android package name (for example com.example.app)")
    p_uninstall.add_argument("--keep-data", action="store_true", help="keep app data and cache directories (adb uninstall -k)")

    p_launch = leaf("launch", "launch an app and verify at runtime that its process is running")
    p_launch.add_argument("package", metavar="PACKAGE", help="Android package name")
    p_launch.add_argument("--activity", metavar="COMPONENT", help="explicit activity, for example .MainActivity or PACKAGE/.MainActivity")

    p_stop = leaf("stop", "force-stop an app and verify that its process exited")
    p_stop.add_argument("package", metavar="PACKAGE", help="Android package name")

    p_restart = leaf("restart", "stop and relaunch an app with runtime verification")
    p_restart.add_argument("package", metavar="PACKAGE", help="Android package name")
    p_restart.add_argument("--activity", metavar="COMPONENT", help="explicit activity, for example .MainActivity")

    p_packages = leaf("packages", "list installed packages (third-party by default)")
    p_packages.add_argument("--all", action="store_true", help="include system packages")
    p_packages.add_argument("--third-party", action="store_true", help="list only third-party packages (default)")
    p_packages.add_argument("--filter", metavar="TEXT", help="only show packages containing TEXT (case-insensitive)")

    p_info = leaf("info", "show package details (version, SDKs, install times, permissions)")
    p_info.add_argument("package", metavar="PACKAGE", help="Android package name")

    p_logs = leaf("logs", "show device logs, optionally filtered to one package's process")
    p_logs.add_argument("--package", metavar="PACKAGE", help="filter logs to this package (by PID when running)")
    p_logs.add_argument("--lines", type=int, default=200, metavar="N", help="number of recent lines to dump (default: 200)")
    p_logs.add_argument("-f", "--follow", action="store_true", help="stream logs until interrupted (not available with --json)")
    p_logs.add_argument("--level", metavar="LEVEL", help="minimum log level: V, D, I, W, E, F, or S")
    p_logs.add_argument("--tag", metavar="TAG", help="filter by log tag")
    p_logs.add_argument("--clear", action="store_true", help="clear the logcat buffers and exit")

    p_inspect = leaf("inspect", "inspect an APK: package, version, SDKs, label, and signing certificate")
    p_inspect.add_argument("apk", metavar="APK", help="path to the APK file")

    p_deploy = leaf("deploy", "build a Gradle Android project, install the fresh APK, and launch it")
    p_deploy.add_argument("--project", default=".", metavar="DIR", help="Android project root (default: current directory)")
    p_deploy.add_argument("--module", metavar="NAME", help="Gradle application module (for example app)")
    p_deploy.add_argument("--variant", default="debug", metavar="VARIANT", help="build variant (default: debug)")
    p_deploy.add_argument("--no-launch", action="store_true", help="install only; skip the launch stage")
    p_deploy.add_argument("-y", "--yes", action="store_true", help="confirm that Gradle may execute this project's build scripts")
    p_deploy.add_argument("--gradle-arg", action="append", default=[], metavar="ARG", help="extra argument passed to the Gradle wrapper (repeatable)")

    p_agent = sub.add_parser("agent", help="manage the PRootADB section in a project's AGENTS.md for OpenCode")
    add_common(p_agent, root=False)
    agent_sub = p_agent.add_subparsers(dest="agent_command", metavar="ACTION", required=True)
    for action_name, help_text in (
        ("init", "create AGENTS.md or add/refresh the managed PRootADB section (existing content is preserved)"),
        ("status", "report whether AGENTS.md contains the managed PRootADB section and whether it is current"),
        ("remove", "remove only the managed PRootADB section from AGENTS.md"),
    ):
        p_action = agent_sub.add_parser(action_name, help=help_text, description=help_text)
        add_common(p_action, root=False)
        p_action.add_argument("--path", metavar="PATH", help="project directory or AGENTS.md path (default: current directory)")

    p_config = sub.add_parser("config", help="view and manage PRootADB configuration and saved device preferences")
    add_common(p_config, root=False)
    config_sub = p_config.add_subparsers(dest="config_command", metavar="ACTION", required=True)
    p_cfg_path = config_sub.add_parser("path", help="print the configuration file path")
    add_common(p_cfg_path, root=False)
    p_cfg_show = config_sub.add_parser("show", help="show the configuration as JSON")
    add_common(p_cfg_show, root=False)
    p_cfg_get = config_sub.add_parser("get", help="get one configuration value")
    add_common(p_cfg_get, root=False)
    p_cfg_get.add_argument("key", metavar="KEY", help="configuration key")
    p_cfg_set = config_sub.add_parser("set", help="set one configuration value")
    add_common(p_cfg_set, root=False)
    p_cfg_set.add_argument("key", metavar="KEY", help="configuration key")
    p_cfg_set.add_argument("value", metavar="VALUE", help="new value (use 'null' to clear nullable keys)")
    p_cfg_forget = config_sub.add_parser("forget", help="forget saved device preferences (ADB keys are never touched)")
    add_common(p_cfg_forget, root=False)
    p_cfg_forget.add_argument("target", nargs="?", metavar="HOST_OR_ADDRESS", help="saved device host or address to forget")
    p_cfg_forget.add_argument("--all", action="store_true", help="forget all saved device preferences")
    p_cfg_reset = config_sub.add_parser("reset", help="reset configuration to defaults (a backup is kept)")
    add_common(p_cfg_reset, root=False)
    p_cfg_reset.add_argument("--yes", action="store_true", help="confirm the reset without prompting")
    p_cfg_reset.add_argument("--keep-devices", action="store_true", help="keep saved device preferences")

    return parser


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _load_config(args: argparse.Namespace) -> Config:
    return Config.load(path=args.config)


def _make_adb(args: argparse.Namespace, config: Optional[Config], timeout: Optional[float] = None) -> AdbClient:
    discovery = discover_adb(config=config, extra=args.adb, required=True)
    selected = discovery.selected
    if selected is None:  # pragma: no cover - discover_adb raises when required
        raise ProotADBError("ADB_NOT_FOUND", "No working ADB executable was found.")
    socket = args.server_socket or (config.get("adb_server_socket") if config is not None else None)
    return AdbClient(selected.path, server_socket=socket, timeout=float(timeout or args.timeout or 30.0))


def _make_manager(
    args: argparse.Namespace,
    config: Config,
    out: Output,
    adb: AdbClient,
) -> ConnectionManager:
    attempts = getattr(args, "attempts", None)
    mdns_enabled = not bool(getattr(args, "no_mdns", False))
    return ConnectionManager(
        adb,
        config=config,
        output=out,
        timeout=float(args.timeout) if args.timeout is not None else None,
        attempts=attempts,
        mdns_enabled=mdns_enabled,
    )


def _print_json_line(out: Output, value: Any) -> None:
    out.line(json.dumps(value, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------
def cmd_doctor(args: argparse.Namespace, out: Output) -> int:
    result = run_doctor(
        cli_adb=args.adb,
        cli_server_socket=args.server_socket,
        cli_sdk_root=args.sdk_root,
        config_path=args.config,
        timeout=float(args.timeout or 8.0),
    )
    return out.emit_success(result, human=lambda o: render_doctor_human(result, o))


def _android_host_detected() -> bool:
    try:
        return detect_environment().is_android_host
    except Exception:
        return False


def _auto_connect_after_pair(
    args: argparse.Namespace,
    config: Config,
    out: Output,
    adb: AdbClient,
    host: str,
    can_prompt: bool,
) -> Optional[Dict[str, Any]]:
    manager = ConnectionManager(
        adb,
        config=config,
        output=out,
        timeout=float(args.timeout or 15.0),
        attempts=2,
    )
    target: Optional[str] = None
    if args.connect_port is not None:
        target = format_host_port(host, validate_port(args.connect_port))
    else:
        mdns = manager._mdns()
        if mdns.get("supported"):
            for service in mdns.get("services", []):
                if service.get("service_type") == "connect" and service.get("host") == host:
                    target = service["address"]
                    break
        elif can_prompt:
            try:
                answer = input(
                    "Pairing succeeded. Enter the connection port shown on the main Wireless debugging screen "
                    "to connect now (leave empty to skip): "
                )
            except EOFError:
                answer = ""
            answer = answer.strip()
            if answer:
                target = format_host_port(host, validate_port(answer))
    if not target:
        return None
    try:
        connection = manager.connect(address=target)
        return connection.to_dict()
    except ProotADBError as exc:
        out.warn(f"Paired successfully, but connecting to {target} failed: {exc.message}")
        return {"connected": False, "address": target, "error": exc.to_dict()}


def cmd_pair(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    can_prompt = (not out.json_mode) and sys.stdin.isatty()
    suggested = None
    if can_prompt and not args.address and not args.host and _android_host_detected():
        suggested = detect_local_ipv4()
    if can_prompt:
        host, port, code = resolve_pair_inputs(
            args.address, args.host, args.port, args.code,
            json_mode=False, output=out, suggested_host=suggested,
        )
    else:
        host, port, code = resolve_pair_inputs(
            args.address, args.host, args.port, args.code,
            json_mode=True, output=out,
        )

    result: Optional[Dict[str, Any]] = None
    current_code = code
    max_attempts = 3 if can_prompt else 1
    for attempt in range(1, max_attempts + 1):
        try:
            result = pair_device(adb, host, port, current_code, timeout=float(args.timeout or 35.0), output=out)
            break
        except ProotADBError as exc:
            if (
                can_prompt
                and exc.code == "PAIRING_FAILED"
                and exc.details.get("kind") == "wrong_code"
                and attempt < max_attempts
            ):
                out.warn(f"Pairing code was rejected ({attempt}/{max_attempts} attempts). Enter the code shown in the pairing dialog again.")
                try:
                    current_code = getpass.getpass("Pairing code (hidden): ")
                except (EOFError, KeyboardInterrupt):
                    raise exc
                validate_pairing_code(current_code)
                continue
            raise
    if result is None:  # pragma: no cover - defensive
        raise ProotADBError("PAIRING_FAILED", "Pairing did not complete.")

    warnings: List[str] = []
    try:
        config.record_paired(host)
        config.save()
    except ProotADBError as exc:
        warnings.append(f"Paired, but the device preference could not be saved: {exc.message}")

    payload: Dict[str, Any] = {
        "paired": True,
        "host": result["host"],
        "pairing_port": result["pairing_port"],
        "pairing_address": result["pairing_address"],
        "guid": result["guid"],
        "message": result["message"],
        "adb_exit_code": result["adb_exit_code"],
        "connection": None,
        "next_step": None,
        "warnings": warnings,
    }
    if not args.no_auto_connect:
        payload["connection"] = _auto_connect_after_pair(args, config, out, adb, host, can_prompt)
    connection = payload["connection"]
    if connection is None:
        payload["next_step"] = (
            f"prootadb connect {host}:CONNECTION_PORT  — use the IP address & port shown on the main Wireless debugging "
            f"screen (the pairing port {result['pairing_port']} is not the connection port)."
        )
    elif not connection.get("connected"):
        attempted = connection.get("address") or f"{host}:CONNECTION_PORT"
        payload["next_step"] = (
            f"Pairing worked, but connecting to {attempted} failed. Check the connection port on the Wireless debugging screen "
            f"and run `prootadb connect {host}:CONNECTION_PORT`."
        )

    def human(o: Output) -> None:
        o.line(o.bold(f"Paired successfully with {result['host']}") + f" (pairing port {result['pairing_port']})")
        if result.get("guid"):
            o.field("Pairing GUID", result["guid"], 2)
        if connection is not None and connection.get("connected"):
            o.line(o.bold(f"Connected to {connection['address']}") + f" — state: {connection.get('state')}")
        elif connection is not None:
            o.warn("Paired, but the automatic connection attempt failed. See the error above.")
        if payload["next_step"]:
            o.line()
            o.line("Next step:")
            o.line(f"  {payload['next_step']}")
        if warnings:
            for warning in warnings:
                o.warn(warning)

    return out.emit_success(payload, human=human)


def cmd_connect(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    manager = _make_manager(args, config, out, adb)
    result = manager.connect(address=args.address, host=args.host, port=args.port)
    payload = result.to_dict()

    def human(o: Output) -> None:
        o.line(o.bold(f"Connected to {result.address}") + f" — state: {result.state} ({result.attempts} attempt(s))")
        if result.discovered_by == "mdns":
            o.field("Discovered via", "mDNS (the wireless debugging port may have changed)", 2)
        elif result.discovered_by == "saved":
            o.field("Discovered via", "saved device preferences", 2)
        o.line("Next: prootadb devices  |  prootadb install app.apk  |  prootadb deploy --yes")

    return out.emit_success(payload, human=human)


def cmd_disconnect(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    manager = _make_manager(args, config, out, adb)
    payload = manager.disconnect(args.address)

    def human(o: Output) -> None:
        o.line(payload.get("message", "Disconnected."))
        for item in payload.get("results", []):
            status = "disconnected" if item.get("disconnected") else "not connected"
            o.line(f"  {item.get('address')}: {status}")

    return out.emit_success(payload, human=human)


def cmd_reconnect(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    manager = _make_manager(args, config, out, adb)
    payload = manager.reconnect(args.address)

    def human(o: Output) -> None:
        if payload.get("reconnected") is True:
            o.line(o.bold(f"Reconnected to {payload.get('address')}") + f" — state: {payload.get('state')}")
            return
        o.line(payload.get("message", "Reconnect finished."))
        for item in payload.get("reconnected", []):
            o.line(f"  reconnected: {item.get('address')} (via {item.get('discovered_by')})")
        for item in payload.get("failed", []):
            o.warn(f"  failed: {item.get('address')}: {item.get('error', {}).get('message')}")

    return out.emit_success(payload, human=human)


def cmd_status(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    manager = _make_manager(args, config, out, adb)
    payload = manager.status()

    def human(o: Output) -> None:
        o.line(o.bold("PRootADB status"))
        server = payload["server"]
        o.field("ADB server", "running" if server["running"] else f"not running ({server.get('error')})", 2)
        adb_info = payload["adb"]
        version = adb_info.get("version") or {}
        o.field("ADB", f"{adb_info.get('path')} — {version.get('version') or 'version unknown'}", 2)
        if adb_info.get("server_socket"):
            o.field("Server socket", adb_info["server_socket"], 2)
        mdns = payload["mdns"]
        o.field("mDNS", "supported" if mdns["supported"] else f"unsupported ({mdns.get('message')})", 2)
        o.line()
        devices = payload["devices"]
        if not devices:
            o.line("Devices: none connected")
        else:
            o.line(f"Devices ({len(devices)}):")
            for device in devices:
                o.line(f"  {device['serial']}  state={device['state']}  transport={device['transport']}")
        saved = payload.get("saved_devices", [])
        if saved:
            o.line(f"Saved wireless preferences ({len(saved)}):")
            for entry in saved:
                o.line(f"  {entry.get('host')}  address={entry.get('address')}  last_state={entry.get('last_state')}")

    return out.emit_success(payload, human=human)


def cmd_devices(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    devices = safe_devices(adb, output=out)
    payload = {"devices": [d.to_dict() for d in devices], "count": len(devices)}

    def human(o: Output) -> None:
        if not devices:
            o.line("No devices connected.")
            o.line("Enable Wireless debugging on the phone, then run `prootadb pair` (first time) and `prootadb connect`.")
            return
        o.line(f"{'SERIAL':<28} {'STATE':<14} {'TRANSPORT':<10} MODEL")
        for d in devices:
            o.line(f"{d.serial:<28} {d.state:<14} {d.transport:<10} {d.model or ''}".rstrip())

    return out.emit_success(payload, human=human)


def cmd_install(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    toolchain = discover_toolchain(config=config, extra_sdk_root=args.sdk_root)
    payload = install_apk(
        adb,
        config,
        out,
        args.apk,
        serial=args.device,
        replace=not args.no_reinstall,
        allow_downgrade=args.downgrade,
        grant_permissions=args.grant,
        timeout=float(args.timeout or 180.0),
        toolchain=toolchain,
    )

    def human(o: Output) -> None:
        o.line(o.bold(f"Installed {payload.get('package_name') or payload['apk']}") + f" on {payload['device']}")
        o.field("APK", payload["apk"], 2)
        o.field("Package", payload.get("package_name") or "unknown", 2)
        o.field("Verified", "yes (pm path)" if payload.get("verification") == "pm_path" else "adb output only", 2)
        for warning in payload.get("warnings", []):
            o.warn(warning)
        o.line("Next: prootadb launch " + (payload.get("package_name") or "PACKAGE"))

    return out.emit_success(payload, human=human)


def cmd_uninstall(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = uninstall_package(
        adb, config, out, args.package,
        serial=args.device, keep_data=args.keep_data, timeout=float(args.timeout or 60.0),
    )

    def human(o: Output) -> None:
        o.line(o.bold(f"Uninstalled {payload['package']}") + f" from {payload['device']}" + (" (data kept)" if payload.get("keep_data") else ""))

    return out.emit_success(payload, human=human)


def cmd_launch(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = launch_app(
        adb, config, out, args.package,
        serial=args.device, activity=args.activity, timeout=float(args.timeout or 30.0),
    )

    def human(o: Output) -> None:
        o.line(o.bold(f"Launched {payload['package']}") + f" on {payload['device']}")
        o.field("Component", payload["component"], 2)
        o.field("Runtime verified", "yes" + (f" (pid {payload['pid']})" if payload.get("pid") else " (resumed activity)"), 2)
        o.line("Next: prootadb logs --package " + payload["package"] + " --lines 300")

    return out.emit_success(payload, human=human)


def cmd_stop(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = stop_app(adb, config, out, args.package, serial=args.device, timeout=float(args.timeout or 20.0))

    def human(o: Output) -> None:
        o.line(o.bold(f"Stopped {payload['package']}") + f" on {payload['device']} (verified: process not running)")

    return out.emit_success(payload, human=human)


def cmd_restart(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = restart_app(
        adb, config, out, args.package,
        serial=args.device, activity=args.activity, timeout=float(args.timeout or 30.0),
    )

    def human(o: Output) -> None:
        launch = payload["launch"]
        o.line(o.bold(f"Restarted {payload['package']}") + f" on {payload['device']}")
        o.field("Component", launch["component"], 2)
        o.field("Runtime verified", "yes" + (f" (pid {launch['pid']})" if launch.get("pid") else " (resumed activity)"), 2)

    return out.emit_success(payload, human=human)


def cmd_packages(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = list_packages(
        adb, config, out,
        serial=args.device,
        all_packages=args.all,
        third_party_only=not args.all,
        filter_text=args.filter,
        timeout=float(args.timeout or 30.0),
    )

    def human(o: Output) -> None:
        for name in payload["packages"]:
            o.line(name)
        o.info(f"{payload['count']} package(s) on {payload['device']}")

    return out.emit_success(payload, human=human)


def cmd_info(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    payload = package_info(adb, config, out, args.package, serial=args.device, timeout=float(args.timeout or 30.0))

    def human(o: Output) -> None:
        o.line(o.bold(payload["package"]) + f" on {payload['device']}")
        o.field("Version", f"{payload.get('version_name') or 'unknown'} (code {payload.get('version_code')})", 2)
        o.field("SDK", f"min {payload.get('min_sdk')} / target {payload.get('target_sdk')}", 2)
        o.field("Installed", payload.get("first_install_time") or "unknown", 2)
        o.field("Updated", payload.get("last_update_time") or "unknown", 2)
        o.field("Installer", payload.get("installer") or "unknown", 2)
        o.field("Code path", payload.get("code_path") or "unknown", 2)
        enabled = payload.get("enabled")
        o.field("Enabled", "unknown" if enabled is None else ("yes" if enabled else "no"), 2)
        perms = payload.get("granted_permissions") or []
        o.field("Granted permissions", ", ".join(perms) if perms else "none reported", 2)

    return out.emit_success(payload, human=human)


def cmd_logs(args: argparse.Namespace, out: Output) -> int:
    if args.follow and out.json_mode:
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "--follow streams continuously and cannot be combined with --json.",
            hint="Use `prootadb logs --package PACKAGE --lines 300 --json` for a bounded snapshot.",
        )
    config = _load_config(args)
    adb = _make_adb(args, config)
    if args.clear:
        payload = collect_logs(
            adb, config, out, package=args.package, serial=args.device,
            lines=args.lines, follow=False, level=args.level, tag=args.tag, clear=True,
            timeout=float(args.timeout or 30.0),
        )
        return out.emit_success(payload, human=lambda o: o.line(payload["message"]))

    if args.follow:
        collect_logs(
            adb, config, out, package=args.package, serial=args.device,
            lines=args.lines, follow=True, level=args.level, tag=args.tag, clear=False,
            timeout=float(args.timeout or 30.0), stream_out=out.out,
        )
        out.info("Log streaming stopped.")
        return 0

    payload = collect_logs(
        adb, config, out, package=args.package, serial=args.device,
        lines=args.lines, follow=False, level=args.level, tag=args.tag, clear=False,
        timeout=float(args.timeout or 30.0),
    )

    def human(o: Output) -> None:
        if payload["text"]:
            o.line(payload["text"])
        o.info(
            f"{payload['line_count']} log line(s) from {payload['device']}"
            + (f" (package {payload['package']}, filter={payload['filter']})" if payload.get("package") else "")
        )

    return out.emit_success(payload, human=human)


def cmd_inspect(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    toolchain = discover_toolchain(config=config, extra_sdk_root=args.sdk_root)
    result = inspect_apk(args.apk, toolchain=toolchain)
    payload = {"apk": result}

    def human(o: Output) -> None:
        apk = result
        o.line(o.bold(apk.get("application_label") or apk.get("package_name") or "APK"))
        o.field("Path", apk["path"], 2)
        o.field("Package", apk.get("package_name") or "unknown", 2)
        version = apk.get("version_name")
        code = apk.get("version_code")
        o.field("Version", f"{version if version is not None else 'unknown'} (code {code if code is not None else 'unknown'})", 2)
        o.field("SDK", f"min {apk.get('min_sdk') if apk.get('min_sdk') is not None else 'unknown'} / target {apk.get('target_sdk') if apk.get('target_sdk') is not None else 'unknown'}", 2)
        o.field("Label", apk.get("application_label") if apk.get("application_label") is not None else "unknown", 2)
        o.field("Launchable activity", apk.get("launchable_activity") or "none reported", 2)
        o.field("Metadata tool", apk.get("metadata_tool") or "unknown", 2)
        signing = apk.get("signing", {})
        if signing.get("available"):
            o.field("Signature verified", "yes" if signing.get("verified") else "NO" if signing.get("verified") is False else "unknown", 2)
            for signer in signing.get("signers", []):
                o.line(f"    Signer #{signer.get('index')}: {signer.get('dn')}")
                if signer.get("sha256"):
                    o.line(f"      SHA-256: {signer['sha256']}")
            schemes = signing.get("schemes") or {}
            if schemes:
                o.line("    Schemes: " + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in sorted(schemes.items())))
        else:
            o.field("Signing", signing.get("reason") or "unavailable", 2)
        for missing in apk.get("missing_dependencies", []):
            o.warn(f"Missing dependency: {missing}")
        for warning in apk.get("warnings", []):
            o.warn(warning)

    return out.emit_success(payload, human=human)


def cmd_deploy(args: argparse.Namespace, out: Output) -> int:
    config = _load_config(args)
    adb = _make_adb(args, config)
    toolchain = discover_toolchain(config=config, extra_sdk_root=args.sdk_root)
    payload = run_deploy(
        adb,
        config,
        out,
        project_dir=args.project,
        module=args.module,
        variant=args.variant,
        launch=not args.no_launch,
        assume_yes=args.yes,
        gradle_args=list(args.gradle_arg or []),
        serial=args.device,
        timeout=float(args.timeout or 1800.0),
        toolchain=toolchain,
    )

    def human(o: Output) -> None:
        stages = payload.get("stages", {})
        o.line(o.bold(f"Deployed {payload['apk'].get('package_name')}") + f" to {payload['device']}")
        o.field("Project", payload["project"]["dir"], 2)
        o.field("Module / variant", f"{payload['project']['module']} / {payload['project']['variant']}", 2)
        o.field("APK", payload["build"]["apk"], 2)
        o.field("Stages", f"build={stages.get('build')}  install={stages.get('install')}  launch={stages.get('launch')}", 2)
        launch = payload.get("launch")
        if launch:
            o.field("Launch", f"{launch['component']} (runtime verified, pid {launch.get('pid') or 'via resumed activity'})", 2)
        elif stages.get("launch") == "skipped":
            o.field("Launch", "skipped (--no-launch); the app was installed and verified but not launched", 2)
        if payload["build"].get("log_file"):
            o.field("Build log", payload["build"]["log_file"], 2)

    return out.emit_success(payload, human=human)


def cmd_agent(args: argparse.Namespace, out: Output) -> int:
    action = args.agent_command
    if action == "init":
        payload = agents_init(args.path)
        return out.emit_success(payload, human=lambda o: o.line(
            (f"Created {payload['path']} with the PRootADB OpenCode section." if payload.get("created")
             else f"Updated {payload['path']} (existing content preserved)." if payload.get("changed")
             else f"{payload['path']} already contains the current PRootADB section.")
        ))
    if action == "status":
        payload = agents_status(args.path)
        def human(o: Output) -> None:
            if not payload.get("exists"):
                o.line(f"No AGENTS.md found at {payload['path']}.")
            elif payload.get("malformed"):
                o.line(f"{payload['path']} has an incomplete PRootADB block; run `prootadb agent init` to repair it.")
            elif not payload.get("integrated"):
                o.line(f"{payload['path']} exists but does not contain the PRootADB section.")
            else:
                state = "up to date" if payload.get("up_to_date") else "out of date (run `prootadb agent init` to refresh)"
                o.line(f"{payload['path']} contains the PRootADB section ({state}); other content: {'yes' if payload.get('has_other_content') else 'no'}.")
        return out.emit_success(payload, human=human)
    if action == "remove":
        payload = agents_remove(args.path)
        return out.emit_success(payload, human=lambda o: o.line(payload.get("message", "Done.")))
    raise ProotADBError("INVALID_ARGUMENT", f"Unknown agent action: {action}")


def _config_reset(args: argparse.Namespace, out: Output) -> int:
    path = Path(args.config).expanduser() if args.config else config_path()
    if not args.yes:
        can_prompt = (not out.json_mode) and sys.stdin.isatty()
        if not can_prompt:
            raise ProotADBError(
                "CONFIRMATION_REQUIRED",
                "Refusing to reset configuration without --yes.",
                hint="Run `prootadb config reset --yes` (a backup of the existing file is kept).",
            )
        answer = input(f"Reset configuration at {path} to defaults? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            raise ProotADBError("CONFIRMATION_REQUIRED", "Configuration reset cancelled.")
    backup = None
    if path.exists() and path.is_file() and not path.is_symlink():
        backup_path = path.with_name(path.name + ".bak")
        try:
            shutil.copyfile(path, backup_path)
            os.chmod(backup_path, 0o600)
            backup = str(backup_path)
        except OSError as exc:
            raise ProotADBError("CONFIG_ERROR", f"Could not back up configuration file before reset: {exc}")
    cfg = Config(default_config(), path)
    cfg.save()
    payload = {"path": str(path), "backup": backup, "config": cfg.to_public_dict()}
    return out.emit_success(payload, human=lambda o: (
        o.line(f"Configuration reset: {path}"),
        o.line(f"Backup kept at: {backup}") if backup else None,
    ))


def cmd_config(args: argparse.Namespace, out: Output) -> int:
    action = args.config_command
    if action == "reset":
        return _config_reset(args, out)
    if action == "path":
        path = Path(args.config).expanduser() if args.config else config_path()
        payload = {"path": str(path)}
        return out.emit_success(payload, human=lambda o: o.line(str(path)))
    config = _load_config(args)
    if action == "show":
        payload = {"path": str(config.path), "config": config.to_public_dict()}
        return out.emit_success(payload, human=lambda o: _print_json_line(o, payload["config"]))
    if action == "get":
        key = args.key
        if key not in EDITABLE_KEYS and key != "devices":
            raise ProotADBError("INVALID_ARGUMENT", f"Unknown configuration key: {key}", details={"editable_keys": list(EDITABLE_KEYS) + ["devices"]})
        value = config.get(key)
        payload = {"key": key, "value": value}
        return out.emit_success(payload, human=lambda o: _print_json_line(o, value) if isinstance(value, (dict, list)) else o.line(str(value)))
    if action == "set":
        value = config.set(args.key, args.value)
        config.save()
        payload = {"key": args.key, "value": value, "path": str(config.path)}
        return out.emit_success(payload, human=lambda o: o.line(f"Set {args.key} = {json.dumps(value) if value is not None else 'null'}"))
    if action == "forget":
        removed = config.forget_device(args.target, all_devices=args.all)
        if removed:
            config.save()
        payload = {
            "removed": removed,
            "remaining": config.saved_devices(),
            "path": str(config.path),
            "message": f"Removed {len(removed)} saved device preference(s)." if removed else "No matching saved device preferences were found.",
        }
        return out.emit_success(payload, human=lambda o: o.line(payload["message"]))
    raise ProotADBError("INVALID_ARGUMENT", f"Unknown config action: {action}")


def dispatch(args: argparse.Namespace, out: Output) -> int:
    handlers = {
        "doctor": cmd_doctor,
        "pair": cmd_pair,
        "connect": cmd_connect,
        "disconnect": cmd_disconnect,
        "reconnect": cmd_reconnect,
        "status": cmd_status,
        "devices": cmd_devices,
        "install": cmd_install,
        "uninstall": cmd_uninstall,
        "launch": cmd_launch,
        "stop": cmd_stop,
        "restart": cmd_restart,
        "packages": cmd_packages,
        "info": cmd_info,
        "logs": cmd_logs,
        "inspect": cmd_inspect,
        "deploy": cmd_deploy,
        "agent": cmd_agent,
        "config": cmd_config,
    }
    handler = handlers.get(args.command)
    if handler is None:
        raise ProotADBError("INVALID_ARGUMENT", f"Unknown command: {args.command}")
    return handler(args, out)


def main(argv: Optional[List[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser(json_hint="--json" in raw_argv)
    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        # Keep main() return-based (console_scripts and tests both work);
        # argparse has already printed help/version/usage output.
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    operation = args.command
    if args.command in ("agent", "config"):
        sub_action = getattr(args, f"{args.command}_command", None)
        if sub_action:
            operation = f"{args.command}.{sub_action}"
    out = Output(
        json_mode=bool(getattr(args, "json", False)),
        operation=operation,
        color=False if getattr(args, "no_color", False) else None,
        quiet=bool(getattr(args, "quiet", False)),
    )
    try:
        setup_logging(
            verbose=int(getattr(args, "verbose", 0) or 0),
            quiet=bool(getattr(args, "quiet", False)),
            log_file=getattr(args, "log_file", None),
            no_log=bool(getattr(args, "no_log", False)),
        )
        return dispatch(args, out)
    except ProotADBError as exc:
        return out.emit_failure(exc)
    except KeyboardInterrupt:
        if out.json_mode:
            return out.emit_failure(ProotADBError("INTERRUPTED", "Interrupted by user.", exit_code=130))
        out.warn("Interrupted.")
        return 130
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except Exception:
            pass
        return 0
    except Exception as exc:  # pragma: no cover - defensive
        get_logger().exception("Unexpected error")
        err = ProotADBError("GENERAL_ERROR", f"Unexpected error: {type(exc).__name__}: {exc}")
        return out.emit_failure(err)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
