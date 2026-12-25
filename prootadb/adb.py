"""ADB discovery and a safe subprocess wrapper.

Every ADB invocation uses an argument array (never a shell).  Output is
captured, timeouts are bounded, and pairing codes are treated as transient
secrets that are redacted from logs, errors, and recorded command lines.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import logging as plog
from .environment import TERMUX_PREFIX_DEFAULT
from .errors import ProotADBError
from .netutil import parse_host_port, validate_loopback_socket
from .toolchain import candidate_sdk_roots

_SERVER_FAILURE_MARKERS = (
    "cannot connect to daemon",
    "failed to start daemon",
    "failed to check server version",
    "could not install *smartsocket*",
    "server didn't ack",
    "daemon still not running",
    "protocol fault",
    "failed to read command",
)


@dataclass
class AdbInfo:
    path: str
    source: str = "unknown"
    runnable: bool = False
    version: Optional[str] = None
    version_line: Optional[str] = None
    installed_as: Optional[str] = None
    platform: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "source": self.source,
            "runnable": self.runnable,
            "version": self.version,
            "version_line": self.version_line,
            "installed_as": self.installed_as,
            "platform": self.platform,
            "error": self.error,
        }


@dataclass
class AdbDiscovery:
    selected: Optional[AdbInfo]
    candidates: List[AdbInfo] = field(default_factory=list)
    rejected: List[AdbInfo] = field(default_factory=list)


@dataclass
class CommandResult:
    args: List[str]
    returncode: Optional[int]
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration: float = 0.0
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.returncode == 0 and self.error is None

    @property
    def combined(self) -> str:
        parts = [part for part in (self.stdout, self.stderr) if part]
        return "\n".join(parts).strip()

    def tail(self, limit: int = 1200) -> str:
        text = self.combined
        return text if len(text) <= limit else "..." + text[-limit:]

    def to_dict(self, include_output: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "args": list(self.args),
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "duration_seconds": round(self.duration, 3),
        }
        if self.error:
            payload["error"] = self.error
        if include_output:
            payload["stdout"] = self.stdout
            payload["stderr"] = self.stderr
        return payload


def parse_adb_version(output: str) -> Dict[str, Optional[str]]:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    info: Dict[str, Optional[str]] = {
        "version_line": lines[0] if lines else None,
        "version": None,
        "installed_as": None,
        "platform": None,
    }
    for line in lines:
        if line.startswith("Version "):
            info["version"] = line[len("Version ") :].strip()
        elif line.startswith("Installed as "):
            info["installed_as"] = line[len("Installed as ") :].strip()
        elif line.startswith("Running on "):
            info["platform"] = line[len("Running on ") :].strip()
    if info["version"] is None and info["version_line"]:
        match = re.search(r"Android Debug Bridge version\s+(\S+)", info["version_line"])
        if match:
            info["version"] = match.group(1)
    return info


def probe_adb(path: str, source: str = "unknown", timeout: float = 6.0, env: Optional[Dict[str, str]] = None) -> AdbInfo:
    info = AdbInfo(path=path, source=source)
    run_env = dict(os.environ if env is None else env)
    run_env["LC_ALL"] = "C"
    if not os.path.exists(path):
        info.error = "not found"
        return info
    try:
        proc = subprocess.run(
            [path, "version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=run_env,
            check=False,
        )
    except FileNotFoundError:
        info.error = "cannot execute (missing dynamic loader or incompatible architecture)"
        return info
    except PermissionError:
        info.error = "not executable (permission denied)"
        return info
    except subprocess.TimeoutExpired:
        info.error = f"timed out after {timeout:g}s while probing version"
        return info
    except OSError as exc:
        info.error = f"could not execute: {exc}"
        return info
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    parsed = parse_adb_version(combined)
    if proc.returncode != 0 or not parsed["version_line"] or "Android Debug Bridge" not in (parsed["version_line"] or ""):
        detail = parsed["version_line"] or ""
        info.error = f"not a working ADB executable (exit code {proc.returncode})" + (f": {detail[:160]}" if detail else "")
        return info
    info.runnable = True
    info.version = parsed["version"]
    info.version_line = parsed["version_line"]
    info.installed_as = parsed["installed_as"]
    info.platform = parsed["platform"]
    return info


def candidate_adb_paths(
    env: Optional[Dict[str, str]] = None,
    config: Any = None,
    extra: Optional[str] = None,
    home: Optional[str] = None,
) -> List[Tuple[str, str, bool]]:
    """Return ordered (path, source, explicit) ADB candidates."""
    env = dict(os.environ if env is None else env)
    home_dir = Path(home) if home is not None else Path.home()
    path_env = env.get("PATH", os.defpath)
    raw: List[Tuple[str, str, bool]] = []

    if extra:
        if os.sep in extra or (os.altsep and os.altsep in extra):
            raw.append((extra, "cli", True))
        else:
            found = shutil.which(extra, path=path_env)
            if not found:
                raise ProotADBError(
                    "ADB_NOT_FOUND",
                    f"ADB executable not found on PATH: {extra}",
                    hint="Pass a full path to --adb or install ADB.",
                )
            raw.append((found, "cli", True))
    if env.get("PROOTADB_ADB"):
        raw.append((env["PROOTADB_ADB"], "env:PROOTADB_ADB", True))
    if config is not None:
        try:
            cfg_adb = config.get("adb_path")
        except Exception:
            cfg_adb = None
        if cfg_adb:
            raw.append((cfg_adb, "config", True))

    which = shutil.which("adb", path=path_env)
    if which:
        raw.append((which, "PATH", False))
    prefix_env = env.get("PREFIX", "")
    termux_prefix = prefix_env if prefix_env.rstrip("/").endswith("com.termux/files/usr") else TERMUX_PREFIX_DEFAULT
    raw.append((os.path.join(termux_prefix, "bin", "adb"), "termux-prefix", False))
    for sdk_path, _source in candidate_sdk_roots(env, config, None, str(home_dir)):
        raw.append((os.path.join(sdk_path, "platform-tools", "adb"), "sdk:platform-tools", False))
    raw.extend(
        [
            ("/usr/bin/adb", "system:/usr/bin/adb", False),
            ("/usr/local/bin/adb", "system:/usr/local/bin/adb", False),
            (str(home_dir / "Android" / "Sdk" / "platform-tools" / "adb"), "sdk:platform-tools", False),
        ]
    )

    seen: Dict[str, int] = {}
    ordered: List[Tuple[str, str, bool]] = []
    for path, source, explicit in raw:
        if not path:
            continue
        expanded = str(Path(path).expanduser())
        key = os.path.abspath(expanded)
        if key in seen:
            index = seen[key]
            old_path, old_source, old_explicit = ordered[index]
            if explicit and not old_explicit:
                ordered[index] = (old_path, source, True)
            continue
        seen[key] = len(ordered)
        ordered.append((expanded, source, explicit))
    return ordered


def discover_adb(
    env: Optional[Dict[str, str]] = None,
    config: Any = None,
    extra: Optional[str] = None,
    home: Optional[str] = None,
    required: bool = True,
    probe_all: bool = False,
    timeout: float = 6.0,
) -> AdbDiscovery:
    """Locate and probe ADB.  Explicit sources must be runnable."""
    paths = candidate_adb_paths(env=env, config=config, extra=extra, home=home)
    candidates: List[AdbInfo] = []
    selected: Optional[AdbInfo] = None
    explicit_failures: List[AdbInfo] = []
    for path, source, explicit in paths:
        info = probe_adb(path, source=source, timeout=timeout, env=env)
        candidates.append(info)
        if not info.runnable and explicit:
            explicit_failures.append(info)
        if info.runnable and selected is None:
            selected = info
            if not probe_all:
                break
    if explicit_failures and selected is None:
        bad = explicit_failures[0]
        raise ProotADBError(
            "ADB_NOT_FOUND",
            f"Configured ADB executable is not runnable: {bad.path}",
            details={"candidate": bad.to_dict(), "candidates": [c.to_dict() for c in candidates]},
            hint="Fix the configured ADB path, unset it, or pass --adb with a working binary.",
        )
    # If an explicit candidate failed but an auto candidate worked, the explicit
    # configuration is still broken; surface it rather than silently ignoring it.
    if explicit_failures and selected is not None:
        bad = explicit_failures[0]
        raise ProotADBError(
            "ADB_NOT_FOUND",
            f"Configured ADB executable is not runnable: {bad.path}",
            details={"candidate": bad.to_dict()},
            hint="Fix the configured ADB path, unset it, or pass --adb with a working binary.",
        )
    rejected = [c for c in candidates if not c.runnable]
    if selected is None and required:
        raise ProotADBError(
            "ADB_NOT_FOUND",
            "No working ADB executable was found.",
            details={"candidates": [c.to_dict() for c in candidates]},
            hint=(
                "Install ADB (Termux: pkg install android-tools; Ubuntu/Debian: apt install adb) "
                "or set PROOTADB_ADB / --adb to a working ADB binary."
            ),
        )
    return AdbDiscovery(selected=selected, candidates=candidates, rejected=rejected)


def parse_mdns_services(text: str) -> List[Dict[str, Any]]:
    """Parse ``adb mdns services`` output into structured service records."""
    services: List[Dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of") or line.startswith("adb:") or line.startswith("*"):
            continue
        tokens = line.split()
        if len(tokens) < 2:
            continue
        address = tokens[-1]
        if ":" not in address:
            continue
        try:
            host, port = parse_host_port(address)
        except ProotADBError:
            continue
        rest = tokens[:-1]
        service_type = "unknown"
        for token in rest:
            lowered = token.lower()
            if "_adb-tls-connect._tcp" in lowered:
                service_type = "connect"
            elif "_adb-tls-pairing._tcp" in lowered:
                service_type = "pairing"
        services.append(
            {
                "instance": rest[0] if rest else "",
                "service_type": service_type,
                "address": address,
                "host": host,
                "port": port,
            }
        )
    return services


class AdbClient:
    """Safe wrapper around one ADB executable."""

    def __init__(
        self,
        path: str,
        server_socket: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
        logger: Optional[Any] = None,
    ) -> None:
        self.path = path
        self.env: Dict[str, str] = dict(os.environ if env is None else env)
        self.timeout = float(timeout)
        self.logger = logger or plog.get_logger()
        self.server_socket: Optional[str] = None
        self.server_socket_external = False
        if server_socket:
            normalized = validate_loopback_socket(server_socket)
            self.env["ADB_SERVER_SOCKET"] = normalized
            self.server_socket = normalized
            self.server_socket_external = True
        elif self.env.get("ADB_SERVER_SOCKET"):
            normalized = validate_loopback_socket(self.env["ADB_SERVER_SOCKET"])
            self.env["ADB_SERVER_SOCKET"] = normalized
            self.server_socket = normalized
            self.server_socket_external = True
        self.env["LC_ALL"] = "C"

    # -- low level -------------------------------------------------------
    def _build_command(self, args: Sequence[str], serial: Optional[str] = None) -> List[str]:
        if not isinstance(args, (list, tuple)):
            raise TypeError("ADB arguments must be provided as a list")
        for item in args:
            if not isinstance(item, str):
                raise TypeError("ADB arguments must all be strings")
        cmd = [self.path]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(args)
        return cmd

    def run(
        self,
        args: Sequence[str],
        timeout: Optional[float] = None,
        serial: Optional[str] = None,
        secrets: Optional[Iterable[str]] = None,
        input_text: Optional[str] = None,
    ) -> CommandResult:
        cmd = self._build_command(args, serial=serial)
        secret_list = [s for s in (secrets or []) if s]
        redacted_args = [plog.redact(a, secret_list) for a in args]
        display = " ".join(redacted_args)
        self.logger.debug("adb run (serial=%s): %s", serial or "-", display)
        timeout_value = self.timeout if timeout is None else float(timeout)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_value,
                env=self.env,
                input=input_text,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            duration = time.monotonic() - started
            stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
            stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
            stdout = plog.redact(stdout, secret_list)
            stderr = plog.redact(stderr, secret_list)
            self.logger.warning("adb %s timed out after %gs", display, timeout_value)
            return CommandResult(
                args=redacted_args,
                returncode=None,
                stdout=stdout,
                stderr=stderr,
                timed_out=True,
                duration=duration,
                error=f"timed out after {timeout_value:g}s",
            )
        except FileNotFoundError as exc:
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"ADB executable could not be started: {self.path}",
                details={"path": self.path, "reason": str(exc)},
                hint="Run `prootadb doctor` to diagnose ADB discovery.",
            )
        except PermissionError as exc:
            raise ProotADBError(
                "PERMISSION_DENIED",
                f"ADB executable is not executable: {self.path}",
                details={"path": self.path, "reason": str(exc)},
            )
        except OSError as exc:
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"ADB executable could not be started: {self.path}",
                details={"path": self.path, "reason": str(exc)},
                hint="Run `prootadb doctor` to diagnose ADB discovery.",
            )
        duration = time.monotonic() - started
        stdout = plog.redact(proc.stdout or "", secret_list)
        stderr = plog.redact(proc.stderr or "", secret_list)
        self.logger.debug(
            "adb exit=%s duration=%.3fs stderr=%s",
            proc.returncode,
            duration,
            plog.redact((stderr or "").strip()[:400], secret_list),
        )
        return CommandResult(
            args=redacted_args,
            returncode=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            duration=duration,
        )

    def popen_stream(self, args: Sequence[str], serial: Optional[str] = None) -> subprocess.Popen:
        """Start a streaming ADB command (used for ``logcat --follow``)."""
        cmd = self._build_command(args, serial=serial)
        self.logger.debug("adb stream (serial=%s): %s", serial or "-", " ".join(args))
        try:
            return subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=self.env,
            )
        except FileNotFoundError as exc:
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"ADB executable could not be started: {self.path}",
                details={"path": self.path, "reason": str(exc)},
            )
        except OSError as exc:
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"ADB executable could not be started: {self.path}",
                details={"path": self.path, "reason": str(exc)},
            )

    # -- high level ------------------------------------------------------
    def version_info(self, timeout: Optional[float] = None) -> Dict[str, Optional[str]]:
        result = self.run(["version"], timeout=timeout or min(max(self.timeout, 5.0), 15.0))
        if result.timed_out or result.returncode != 0:
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"ADB executable failed to report its version: {self.path}",
                details={"adb_exit_code": result.returncode, "output": result.tail(400), "timed_out": result.timed_out},
                hint="Run `prootadb doctor` to diagnose ADB discovery.",
            )
        parsed = parse_adb_version(result.combined)
        if not parsed["version_line"] or "Android Debug Bridge" not in (parsed["version_line"] or ""):
            raise ProotADBError(
                "ADB_NOT_FOUND",
                f"Unexpected output from ADB executable: {self.path}",
                details={"output": result.tail(400)},
            )
        parsed["path"] = self.path
        return parsed

    def start_server(self, timeout: Optional[float] = None) -> CommandResult:
        result = self.run(["start-server"], timeout=timeout or min(max(self.timeout, 10.0), 25.0))
        combined = result.combined.lower()
        failed = (
            result.timed_out
            or result.returncode != 0
            or any(marker in combined for marker in _SERVER_FAILURE_MARKERS)
            or combined.startswith("error:")
            or "\nerror:" in combined
        )
        if failed:
            raise ProotADBError(
                "ADB_SERVER_FAILED",
                "Could not start the ADB server.",
                details={
                    "adb_exit_code": result.returncode,
                    "timed_out": result.timed_out,
                    "output": result.tail(600),
                    "server_socket": self.server_socket,
                },
                hint=(
                    "Check that no other process is blocking the ADB server port, then retry. "
                    "If a Termux-hosted server is expected, verify ADB_SERVER_SOCKET points to loopback."
                ),
            )
        return result

    def kill_server(self, timeout: Optional[float] = None) -> CommandResult:
        return self.run(["kill-server"], timeout=timeout or 15.0)

    def devices(self, timeout: Optional[float] = None) -> List[Any]:
        from .devices import parse_devices

        result = self.run(["devices", "-l"], timeout=timeout or self.timeout)
        combined = result.combined
        lowered = combined.lower()
        if result.timed_out:
            raise ProotADBError(
                "ADB_SERVER_FAILED",
                "ADB server did not respond in time.",
                details={"timed_out": True, "output": result.tail(400), "server_socket": self.server_socket},
                hint="Run `prootadb doctor` to inspect the ADB server, then retry.",
            )
        if result.returncode != 0 or any(marker in lowered for marker in _SERVER_FAILURE_MARKERS):
            raise ProotADBError(
                "ADB_SERVER_FAILED",
                "ADB server is not responding correctly.",
                details={
                    "adb_exit_code": result.returncode,
                    "output": result.tail(600),
                    "server_socket": self.server_socket,
                },
                hint="Run `prootadb doctor`; PRootADB will try to restart the server once automatically on the next attempt.",
            )
        return parse_devices(result.stdout)

    def mdns_check(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        result = self.run(["mdns", "check"], timeout=timeout or min(self.timeout, 8.0))
        text = result.combined.strip()
        lowered = text.lower()
        if result.timed_out:
            return {"supported": False, "message": "adb mdns check timed out"}
        if "not supported" in lowered:
            return {"supported": False, "message": text or "mDNS is not supported by this ADB build."}
        if result.returncode != 0:
            return {"supported": False, "message": text or f"adb mdns check exited with code {result.returncode}"}
        return {"supported": True, "message": text or "mDNS discovery is available."}

    def mdns_services(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        result = self.run(["mdns", "services"], timeout=timeout or min(max(self.timeout, 8.0), 15.0))
        text = result.combined.strip()
        lowered = text.lower()
        if result.timed_out:
            return {"supported": False, "services": [], "message": "adb mdns services timed out"}
        if "not supported" in lowered:
            return {"supported": False, "services": [], "message": text or "mDNS is not supported by this ADB build."}
        if result.returncode != 0:
            return {"supported": False, "services": [], "message": text or f"adb mdns services exited with code {result.returncode}"}
        return {"supported": True, "services": parse_mdns_services(result.stdout), "message": text}

    def pair(self, host_port: str, code: str, timeout: Optional[float] = None) -> CommandResult:
        return self.run(["pair", host_port, code], timeout=timeout or 35.0, secrets=[code])

    def connect(self, address: str, timeout: Optional[float] = None) -> CommandResult:
        return self.run(["connect", address], timeout=timeout or 15.0)

    def disconnect(self, address: Optional[str] = None, timeout: Optional[float] = None) -> CommandResult:
        args = ["disconnect"]
        if address:
            args.append(address)
        return self.run(args, timeout=timeout or 15.0)

    def reconnect(self, mode: Optional[str] = None, timeout: Optional[float] = None) -> CommandResult:
        args = ["reconnect"]
        if mode:
            args.append(mode)
        return self.run(args, timeout=timeout or 15.0)

    def install(
        self,
        apk_path: str,
        serial: str,
        replace: bool = True,
        allow_downgrade: bool = False,
        grant_permissions: bool = False,
        timeout: Optional[float] = None,
    ) -> CommandResult:
        args = ["install"]
        if replace:
            args.append("-r")
        if allow_downgrade:
            args.append("-d")
        if grant_permissions:
            args.append("-g")
        args.append(apk_path)
        return self.run(args, serial=serial, timeout=timeout or max(self.timeout, 180.0))

    def uninstall(
        self,
        package: str,
        serial: str,
        keep_data: bool = False,
        timeout: Optional[float] = None,
    ) -> CommandResult:
        args = ["uninstall"]
        if keep_data:
            args.append("-k")
        args.append(package)
        return self.run(args, serial=serial, timeout=timeout or 60.0)

    def shell(
        self,
        serial: str,
        args: Sequence[str],
        timeout: Optional[float] = None,
    ) -> CommandResult:
        return self.run(["shell"] + list(args), serial=serial, timeout=timeout or self.timeout)
