"""Device parsing and deterministic device selection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .errors import ProotADBError

_KNOWN_STATES = {
    "device",
    "offline",
    "unauthorized",
    "authorizing",
    "connecting",
    "recovery",
    "sideload",
    "bootloader",
    "host",
    "no",
}
_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*):(\S+)")


@dataclass
class Device:
    serial: str
    state: str
    transport: str = "unknown"
    model: Optional[str] = None
    product: Optional[str] = None
    device: Optional[str] = None
    usb: Optional[str] = None
    transport_id: Optional[str] = None
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "serial": self.serial,
            "state": self.state,
            "transport": self.transport,
            "model": self.model,
            "product": self.product,
            "device": self.device,
            "usb": self.usb,
            "transport_id": self.transport_id,
        }


def transport_for(serial: str, props: Optional[Dict[str, str]] = None) -> str:
    props = props or {}
    if serial.startswith("emulator-"):
        return "emulator"
    if props.get("usb"):
        return "usb"
    if ":" in serial or "_adb-tls-connect" in serial:
        return "wifi"
    return "unknown"


def parse_devices(output: str) -> List[Device]:
    """Parse ``adb devices -l`` output."""
    devices: List[Device] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lowered_line = line.lower()
        if (
            line.startswith("*")
            or lowered_line.startswith("list of devices")
            or lowered_line.startswith("adb:")
            or lowered_line.startswith("adb ")
            or lowered_line.startswith("error:")
            or "server version" in lowered_line
        ):
            continue
        if "\t" in raw_line:
            serial_part, rest = raw_line.split("\t", 1)
            serial = serial_part.strip()
            rest = rest.strip()
        else:
            parts = line.split(None, 1)
            if len(parts) < 2:
                continue
            serial, rest = parts[0], parts[1]
        if not serial:
            continue
        tokens = rest.split()
        if not tokens:
            continue
        state = tokens[0]
        idx = 1
        if state == "no" and len(tokens) > 1 and tokens[1].startswith("permissions"):
            state = "no permissions"
            idx = 2
        if state not in _KNOWN_STATES and state != "no permissions":
            # Unknown line shape (for example a stray daemon message).
            if not serial or " " in serial:
                continue
        props: Dict[str, str] = {}
        for token in tokens[idx:]:
            match = _KV_RE.fullmatch(token)
            if match:
                props[match.group(1)] = match.group(2)
        description = " ".join(tokens[idx:])
        device = Device(
            serial=serial,
            state=state,
            transport=transport_for(serial, props),
            model=props.get("model"),
            product=props.get("product"),
            device=props.get("device"),
            usb=props.get("usb"),
            transport_id=props.get("transport_id"),
            description=description,
        )
        devices.append(device)
    return devices


def safe_devices(adb: Any, timeout: Optional[float] = None, output: Any = None) -> List[Device]:
    """List devices, restarting the ADB server at most once if it fails."""
    from .errors import ProotADBError as _Err

    try:
        return adb.devices(timeout=timeout)
    except _Err as exc:
        if exc.code != "ADB_SERVER_FAILED":
            raise
        if output is not None:
            output.info("ADB server is not responding; attempting to start it once...")
        adb.start_server(timeout=timeout)
        return adb.devices(timeout=timeout)


def select_device(devices: List[Device], serial: Optional[str] = None) -> Device:
    """Select exactly one authorized device, or raise a structured error.

    * An explicit serial must match a connected device exactly.
    * Without a serial, a single authorized device is selected.
    * Multiple authorized devices are never resolved silently.
    """
    if serial:
        for device in devices:
            if device.serial == serial:
                if device.state == "unauthorized":
                    raise ProotADBError(
                        "DEVICE_UNAUTHORIZED",
                        f"Device {serial} is connected but not authorized.",
                        details={"device": device.to_dict()},
                        hint="Unlock the device and accept the RSA debugging authorization prompt, then retry.",
                    )
                if device.state != "device":
                    raise ProotADBError(
                        "DEVICE_OFFLINE",
                        f"Device {serial} is not ready (state: {device.state}).",
                        details={"device": device.to_dict()},
                        hint="Reconnect the device (prootadb reconnect) or check Wireless debugging, then retry.",
                    )
                return device
        raise ProotADBError(
            "DEVICE_NOT_FOUND",
            f"No connected device with serial: {serial}",
            details={"requested": serial, "devices": [d.to_dict() for d in devices]},
            hint="Run `prootadb devices` to list connected devices, or `prootadb connect` to connect a wireless device.",
        )

    authorized = [d for d in devices if d.state == "device"]
    if len(authorized) == 1:
        return authorized[0]
    if len(authorized) > 1:
        raise ProotADBError(
            "MULTIPLE_DEVICES",
            "Multiple authorized devices are connected; select one with --device <serial>.",
            details={"devices": [d.to_dict() for d in authorized]},
            hint="Re-run the command with --device <serial> (or set a default with `prootadb config set default_device <serial>`).",
        )
    unauthorized = [d for d in devices if d.state == "unauthorized"]
    if unauthorized:
        raise ProotADBError(
            "DEVICE_UNAUTHORIZED",
            "A device is connected but has not authorized this computer.",
            details={"devices": [d.to_dict() for d in unauthorized]},
            hint="Unlock the device and accept the RSA debugging authorization prompt, then retry.",
        )
    offline = [d for d in devices if d.state in ("offline", "authorizing", "connecting")]
    if offline:
        raise ProotADBError(
            "DEVICE_OFFLINE",
            "A device is present but not ready.",
            details={"devices": [d.to_dict() for d in offline]},
            hint="Run `prootadb reconnect` or toggle Wireless debugging, then retry.",
        )
    raise ProotADBError(
        "DEVICE_NOT_FOUND",
        "No authorized Android devices are connected.",
        details={"devices": [d.to_dict() for d in devices]},
        hint=(
            "Enable Wireless debugging on the phone, then run `prootadb pair` (first time) "
            "and `prootadb connect` (or `prootadb connect IP:PORT`)."
        ),
    )
