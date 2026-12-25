"""Wireless ADB connection manager with bounded automatic recovery.

Recovery is deliberately finite: every candidate gets at most N attempts with
exponential backoff, authorization failures are never retried, stale offline
records are cleared with ``adb disconnect`` (never by deleting ADB keys), and
pairing is never bypassed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .adb import _SERVER_FAILURE_MARKERS
from .devices import Device, select_device
from .errors import ProotADBError
from .netutil import format_host_port, parse_host_port, validate_host, validate_port

_PORT_CHANGE_HINT = (
    "If Wireless debugging was toggled or the phone restarted, the connection port has changed. "
    "Open Settings -> Developer options -> Wireless debugging to read the current IP address & port, "
    "then run `prootadb connect IP:PORT`."
)


@dataclass
class ConnectCandidate:
    address: str
    host: str
    port: int
    source: str  # explicit | saved | mdns


@dataclass
class ConnectionResult:
    address: str
    host: str
    port: int
    state: str
    attempts: int
    duration_seconds: float
    message: str
    discovered_by: str = "explicit"
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "connected": True,
            "address": self.address,
            "host": self.host,
            "port": self.port,
            "state": self.state,
            "attempts": self.attempts,
            "duration_seconds": round(self.duration_seconds, 3),
            "message": self.message,
            "discovered_by": self.discovered_by,
            "warnings": list(self.warnings),
        }


def classify_connect_result(result: Any) -> Tuple[str, str]:
    """Classify ``adb connect`` output into a recovery-relevant kind."""
    text = result.combined.strip()
    lower = text.lower()
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if result.timed_out:
        return "timeout", f"timed out after {result.duration:.1f}s"
    if any(marker in lower for marker in _SERVER_FAILURE_MARKERS):
        return "server_error", first or "ADB server failure"
    if "failed to authenticate" in lower or "authentication failed" in lower:
        return "auth_failed", first or "authentication failed"
    if "connected to" in lower and not any(
        bad in lower for bad in ("failed to connect", "cannot connect", "unable to connect", "failed to authenticate")
    ):
        return "connected", first or "connected"
    if "connection refused" in lower or "refused" in lower:
        return "refused", first or "connection refused"
    if "no route to host" in lower or "network is unreachable" in lower or "host is unreachable" in lower:
        return "unreachable", first or "host unreachable"
    if "failed to connect" in lower or "cannot connect" in lower or "unable to connect" in lower:
        return "failed", first or "failed to connect"
    if "error:" in lower or (result.returncode not in (0, None)):
        return "failed", first or f"adb connect exited with code {result.returncode}"
    return "failed", first or "unexpected adb connect output"


class ConnectionManager:
    """Connect, disconnect, reconnect, and inspect wireless ADB devices."""

    def __init__(
        self,
        adb: Any,
        config: Any = None,
        output: Any = None,
        timeout: Optional[float] = None,
        attempts: Optional[int] = None,
        sleep_fn: Any = time.sleep,
        poll_interval: float = 0.4,
        poll_attempts: int = 3,
        backoff_base: float = 0.8,
        backoff_max: float = 6.0,
        mdns_enabled: bool = True,
        logger: Any = None,
    ) -> None:
        self.adb = adb
        self.config = config
        self.output = output
        cfg_attempts = 3
        cfg_timeout = 10.0
        if config is not None:
            try:
                cfg_attempts = int(config.get("connect_attempts", 3))
                cfg_timeout = float(config.get("connect_timeout", 10))
            except Exception:
                pass
        self.attempts = max(1, min(10, int(attempts if attempts is not None else cfg_attempts)))
        self.timeout = float(timeout if timeout is not None else cfg_timeout)
        self.sleep_fn = sleep_fn
        self.poll_interval = poll_interval
        self.poll_attempts = max(1, poll_attempts)
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.mdns_enabled = mdns_enabled
        self.logger = logger

    # -- small helpers ---------------------------------------------------
    def _info(self, message: str) -> None:
        if self.output is not None:
            self.output.info(message)

    def _warn(self, message: str) -> None:
        if self.output is not None:
            self.output.warn(message)
        elif self.logger is not None:
            self.logger.warning(message)

    def _debug(self, message: str) -> None:
        if self.logger is not None:
            self.logger.debug(message)

    def _save_config(self) -> None:
        if self.config is None:
            return
        try:
            self.config.save()
        except ProotADBError as exc:
            self._warn(f"Could not save device preference: {exc.message}")

    def _record_connected(self, address: str) -> None:
        if self.config is None:
            return
        try:
            self.config.record_connected(address)
            self._save_config()
        except ProotADBError as exc:
            self._warn(f"Connected, but could not record device preference: {exc.message}")

    def _record_state(self, address: str, state: str) -> None:
        if self.config is None:
            return
        try:
            self.config.mark_state(address, state)
            self._save_config()
        except ProotADBError as exc:
            self._warn(f"Could not update device preference: {exc.message}")

    def _ensure_server_ready(self) -> None:
        """Verify the ADB server responds, restarting it at most once."""
        try:
            self.adb.devices(timeout=min(self.timeout, 15.0))
            return
        except ProotADBError as exc:
            if exc.code != "ADB_SERVER_FAILED":
                raise
            if getattr(self.adb, "server_socket_external", False):
                raise ProotADBError(
                    "ADB_SERVER_FAILED",
                    "The ADB server at the configured loopback socket is not responding.",
                    details={"server_socket": getattr(self.adb, "server_socket", None), "output": exc.details.get("output")},
                    hint="Start the ADB server in Termux (adb start-server) or check the configured server socket.",
                )
            self._info("ADB server is not responding; starting it...")
            self.adb.start_server(timeout=min(max(self.timeout, 10.0), 20.0))
            self.adb.devices(timeout=min(self.timeout, 15.0))

    def _mdns(self) -> Dict[str, Any]:
        if not self.mdns_enabled:
            return {"supported": False, "services": [], "message": "mDNS discovery disabled"}
        try:
            return self.adb.mdns_services(timeout=min(max(self.timeout, 8.0), 12.0))
        except ProotADBError as exc:
            return {"supported": False, "services": [], "message": exc.message}

    # -- candidate construction -----------------------------------------
    def _build_candidates(self, explicit_address: Optional[str] = None) -> Tuple[List[ConnectCandidate], Dict[str, Any]]:
        candidates: List[ConnectCandidate] = []
        seen = set()

        def add(address: str, source: str) -> None:
            if address in seen:
                return
            host, port = parse_host_port(address)
            seen.add(address)
            candidates.append(ConnectCandidate(address=address, host=host, port=port, source=source))

        if explicit_address:
            host, port = parse_host_port(explicit_address)
            normalized = format_host_port(host, port)
            add(normalized, "explicit")
            mdns = self._mdns()
            for service in mdns.get("services", []):
                if service.get("service_type") == "connect" and service.get("host") == host:
                    add(service["address"], "mdns")
            return candidates, {"supported": mdns.get("supported", False), "message": mdns.get("message", "")}

        saved: List[str] = []
        if self.config is not None:
            try:
                saved = self.config.saved_addresses()
            except Exception:
                saved = []
        for address in saved:
            try:
                add(address, "saved")
            except ProotADBError:
                continue
        mdns = self._mdns()
        for service in mdns.get("services", []):
            if service.get("service_type") == "connect":
                try:
                    add(service["address"], "mdns")
                except ProotADBError:
                    continue
        if not candidates:
            supported = bool(mdns.get("supported"))
            if supported:
                raise ProotADBError(
                    "PAIRING_REQUIRED",
                    "No saved wireless devices were found and ADB mDNS discovery found no devices.",
                    hint=(
                        "Enable Wireless debugging, run `prootadb pair` if this device has not been paired, "
                        "then run `prootadb connect IP:PORT` using the connection port from the Wireless debugging screen."
                    ),
                    details={"mdns": {"supported": supported, "message": mdns.get("message", "")}},
                )
            raise ProotADBError(
                "PAIRING_REQUIRED",
                "No saved wireless devices were found, and ADB mDNS discovery is unavailable with this ADB build.",
                hint=(
                    "Enable Wireless debugging on the phone. Pair once with `prootadb pair --host IP --port PAIRING_PORT --code CODE` "
                    "(if not already paired), then connect with `prootadb connect IP:CONNECTION_PORT` using the IP address & port "
                    "shown on the main Wireless debugging screen. The pairing port and connection port are different."
                ),
                details={"mdns": {"supported": False, "message": mdns.get("message", "")}},
            )
        return candidates, {"supported": bool(mdns.get("supported")), "message": mdns.get("message", "")}

    # -- verification ----------------------------------------------------
    def _wait_for_device(self, address: str) -> Optional[Device]:
        for index in range(self.poll_attempts):
            devices = self.adb.devices(timeout=min(self.timeout, 15.0))
            match = next((d for d in devices if d.serial == address), None)
            if match is not None and match.state in ("device", "unauthorized", "offline"):
                return match
            if index < self.poll_attempts - 1:
                self.sleep_fn(self.poll_interval)
        return None

    def _failure_hint(self, kind: Optional[str]) -> str:
        if kind == "unreachable":
            return "The device is unreachable on the network. Confirm both devices are on the same Wi-Fi network and the phone is awake."
        if kind == "timeout":
            return "The connection timed out. Confirm the phone is awake and on the same Wi-Fi network, then retry."
        if kind == "offline":
            return "The device record is offline and was cleared. Toggle Wireless debugging and retry. " + _PORT_CHANGE_HINT
        return (
            "Check that Wireless debugging is enabled, that you are using the connection port (not the pairing port), "
            "and that both devices are on the same Wi-Fi network. " + _PORT_CHANGE_HINT
        )

    # -- connect ---------------------------------------------------------
    def connect(
        self,
        address: Optional[str] = None,
        host: Optional[str] = None,
        port: Any = None,
    ) -> ConnectionResult:
        if address and (host or port is not None):
            raise ProotADBError(
                "INVALID_ARGUMENT",
                "Use either a positional HOST:PORT address or --host/--port, not both.",
            )
        explicit: Optional[str] = None
        if host or port is not None:
            if not host or port is None:
                raise ProotADBError("INVALID_ARGUMENT", "Both --host and --port are required together.")
            explicit = format_host_port(validate_host(host), validate_port(port))
        elif address:
            h, p = parse_host_port(address)
            explicit = format_host_port(h, p)

        candidates, mdns_info = self._build_candidates(explicit)
        started = time.monotonic()
        failures: List[Dict[str, Any]] = []
        total_attempts = 0
        server_recovered = False
        server_checked = False
        warnings: List[str] = []

        for candidate in candidates:
            candidate_attempts = 0
            last_kind: Optional[str] = None
            last_error: Optional[str] = None
            while candidate_attempts < self.attempts:
                candidate_attempts += 1
                total_attempts += 1
                if not server_checked:
                    server_checked = True
                    self._ensure_server_ready()
                self._info(f"Connecting to {candidate.address} (attempt {candidate_attempts}/{self.attempts})...")
                result = self.adb.connect(candidate.address, timeout=self.timeout)
                kind, message = classify_connect_result(result)

                if kind == "server_error":
                    if server_recovered or getattr(self.adb, "server_socket_external", False):
                        raise ProotADBError(
                            "ADB_SERVER_FAILED",
                            "ADB server failed while connecting.",
                            details={"address": candidate.address, "output": result.tail(500)},
                            hint="Run `prootadb doctor` to inspect the ADB server.",
                        )
                    server_recovered = True
                    self._warn("ADB server failed during connect; restarting it once...")
                    self.adb.start_server(timeout=min(max(self.timeout, 10.0), 20.0))
                    last_kind, last_error = kind, message
                    # Recovery consumed this attempt; continue without sleeping.
                    continue

                if kind == "connected":
                    device = self._wait_for_device(candidate.address)
                    if device is not None and device.state == "device":
                        self._record_connected(candidate.address)
                        duration = time.monotonic() - started
                        return ConnectionResult(
                            address=candidate.address,
                            host=candidate.host,
                            port=candidate.port,
                            state="device",
                            attempts=total_attempts,
                            duration_seconds=duration,
                            message=message or f"connected to {candidate.address}",
                            discovered_by=candidate.source,
                            warnings=warnings,
                        )
                    if device is not None and device.state == "unauthorized":
                        raise ProotADBError(
                            "DEVICE_UNAUTHORIZED",
                            f"Device {candidate.address} is connected but not authorized.",
                            details={"address": candidate.address, "state": device.state},
                            hint="Unlock the device and accept the wireless debugging authorization prompt, then retry.",
                        )
                    if device is not None and device.state == "offline":
                        self._warn(f"Stale offline record for {candidate.address}; disconnecting it and retrying.")
                        self.adb.disconnect(candidate.address, timeout=min(self.timeout, 10.0))
                        self._record_state(candidate.address, "offline")
                        last_kind, last_error = "offline", "device is offline (stale record cleared)"
                    else:
                        last_kind, last_error = "not_listed", "adb reported a connection but the device is not listed"
                elif kind == "auth_failed":
                    raise ProotADBError(
                        "DEVICE_UNAUTHORIZED",
                        f"ADB authentication failed for {candidate.address}.",
                        details={
                            "address": candidate.address,
                            "adb_output": result.tail(500),
                            "adb_exit_code": result.returncode,
                        },
                        hint=(
                            "The device no longer trusts this ADB key. On the phone, toggle Wireless debugging off and on "
                            "(or forget this computer in the Wireless debugging settings) and pair again with `prootadb pair`."
                        ),
                    )
                else:
                    last_kind, last_error = kind, message

                if candidate_attempts < self.attempts:
                    delay = min(self.backoff_base * (2 ** (candidate_attempts - 1)), self.backoff_max)
                    self._debug(f"Connect attempt failed ({last_error}); retrying in {delay:.1f}s")
                    self.sleep_fn(delay)

            failures.append(
                {
                    "address": candidate.address,
                    "host": candidate.host,
                    "port": candidate.port,
                    "source": candidate.source,
                    "attempts": candidate_attempts,
                    "last_error": last_error,
                    "kind": last_kind,
                }
            )

        duration = time.monotonic() - started
        if len(failures) == 1 and failures[0].get("kind") == "server_error":
            raise ProotADBError(
                "ADB_SERVER_FAILED",
                "ADB server failed while connecting.",
                details={"candidates": failures, "attempts": total_attempts},
                hint="Run `prootadb doctor` to inspect the ADB server.",
            )
        last_kind = failures[-1].get("kind") if failures else None
        if len(failures) == 1:
            message = f"Could not connect to {failures[0]['address']} after {failures[0]['attempts']} attempt(s): {failures[0]['last_error']}"
        else:
            message = f"Could not connect to any candidate ({len(failures)} tried, {total_attempts} attempt(s) total)."
        raise ProotADBError(
            "CONNECTION_FAILED",
            message,
            details={
                "candidates": failures,
                "attempts": total_attempts,
                "duration_seconds": round(duration, 3),
                "mdns": mdns_info,
            },
            hint=self._failure_hint(last_kind),
        )

    # -- disconnect ------------------------------------------------------
    def disconnect(self, address: Optional[str] = None) -> Dict[str, Any]:
        explicit: Optional[str] = None
        if address:
            h, p = parse_host_port(address)
            explicit = format_host_port(h, p)

        targets: List[str] = []
        if explicit:
            targets = [explicit]
        else:
            try:
                self._ensure_server_ready()
                devices = self.adb.devices(timeout=min(self.timeout, 15.0))
            except ProotADBError:
                devices = []
            for device in devices:
                if device.transport == "wifi" and device.serial not in targets:
                    targets.append(device.serial)
            if self.config is not None:
                for saved in self.config.saved_addresses():
                    if saved not in targets:
                        targets.append(saved)

        if not targets:
            # Clear any unknown stale wireless records as well.
            result = self.adb.disconnect(None, timeout=self.timeout)
            if result.timed_out:
                raise ProotADBError(
                    "CONNECTION_FAILED",
                    "adb disconnect timed out.",
                    details={"timed_out": True},
                    hint="Run `prootadb doctor` to inspect the ADB server.",
                )
            return {
                "disconnected": [],
                "not_connected": [],
                "results": [],
                "message": "No wireless devices were connected.",
            }

        results: List[Dict[str, Any]] = []
        disconnected: List[str] = []
        not_connected: List[str] = []
        for target in targets:
            result = self.adb.disconnect(target, timeout=self.timeout)
            if result.timed_out:
                raise ProotADBError(
                    "CONNECTION_FAILED",
                    f"adb disconnect timed out for {target}.",
                    details={"address": target, "timed_out": True},
                    hint="Run `prootadb doctor` to inspect the ADB server.",
                )
            text = result.combined.strip()
            lower = text.lower()
            message = next((line.strip() for line in text.splitlines() if line.strip()), "")
            if "no such device" in lower:
                not_connected.append(target)
                ok = False
            elif "disconnected" in lower or result.returncode == 0:
                disconnected.append(target)
                ok = True
            else:
                not_connected.append(target)
                ok = False
            results.append({"address": target, "disconnected": ok, "message": message})
            if self.config is not None:
                self._record_state(target, "disconnected")
        message = (
            f"Disconnected {len(disconnected)} device(s)."
            if disconnected
            else "No matching wireless devices were connected."
        )
        return {
            "disconnected": disconnected,
            "not_connected": not_connected,
            "results": results,
            "message": message,
        }

    # -- reconnect -------------------------------------------------------
    def reconnect(
        self,
        address: Optional[str] = None,
        host: Optional[str] = None,
        port: Any = None,
    ) -> Dict[str, Any]:
        explicit: Optional[str] = None
        if address and (host or port is not None):
            raise ProotADBError("INVALID_ARGUMENT", "Use either a positional HOST:PORT address or --host/--port, not both.")
        if host or port is not None:
            if not host or port is None:
                raise ProotADBError("INVALID_ARGUMENT", "Both --host and --port are required together.")
            explicit = format_host_port(validate_host(host), validate_port(port))
        elif address:
            h, p = parse_host_port(address)
            explicit = format_host_port(h, p)

        if explicit:
            self.adb.disconnect(explicit, timeout=min(self.timeout, 10.0))
            result = self.connect(address=explicit)
            payload = result.to_dict()
            payload["reconnected"] = True
            return payload

        candidates, _mdns_info = self._build_candidates(None)
        reconnected: List[Dict[str, Any]] = []
        failed: List[Dict[str, Any]] = []
        for candidate in candidates:
            self._info(f"Reconnecting {candidate.address}...")
            try:
                self.adb.disconnect(candidate.address, timeout=min(self.timeout, 10.0))
            except ProotADBError as exc:
                if exc.code not in ("CONNECTION_FAILED",):
                    raise
            try:
                result = self.connect(address=candidate.address)
                reconnected.append(result.to_dict())
            except ProotADBError as exc:
                self._warn(f"Could not reconnect {candidate.address}: {exc.message}")
                failed.append({"address": candidate.address, "error": exc.to_dict()})
        if not reconnected:
            raise ProotADBError(
                "CONNECTION_FAILED",
                "Could not reconnect to any saved or discovered wireless device.",
                details={"failed": failed},
                hint=_PORT_CHANGE_HINT + " Then run `prootadb reconnect` or `prootadb connect IP:PORT`.",
            )
        return {
            "reconnected": reconnected,
            "failed": failed,
            "message": f"Reconnected {len(reconnected)} device(s).",
        }

    # -- status ----------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        version_info: Optional[Dict[str, Any]] = None
        version_error: Optional[str] = None
        try:
            version_info = self.adb.version_info()
        except ProotADBError as exc:
            version_error = exc.message

        server_error: Optional[str] = None
        devices: List[Device] = []
        try:
            devices = self.adb.devices(timeout=min(self.timeout, 15.0))
        except ProotADBError as exc:
            server_error = exc.message
        mdns = self._mdns()
        services = [s for s in mdns.get("services", []) if s.get("service_type") == "connect"]
        saved = self.config.saved_devices() if self.config is not None else []
        return {
            "adb": {
                "path": self.adb.path,
                "version": version_info,
                "version_error": version_error,
                "server_socket": getattr(self.adb, "server_socket", None),
            },
            "server": {
                "running": server_error is None,
                "error": server_error,
            },
            "mdns": {
                "supported": bool(mdns.get("supported")),
                "message": mdns.get("message", ""),
                "services": services,
            },
            "devices": [d.to_dict() for d in devices],
            "wireless_devices": [d.to_dict() for d in devices if d.transport == "wifi"],
            "saved_devices": saved,
            "connected": len(devices) > 0,
        }
