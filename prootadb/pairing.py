"""Android Wireless debugging pairing (official pairing-code workflow).

Pairing uses ADB's own pairing client.  PRootADB never bypasses pairing or
authorization, never stores pairing codes, and never logs them.  Pairing ports
and connection ports are handled separately: the pairing port is used once for
``adb pair`` and is not saved as the device's connection address.
"""

from __future__ import annotations

import getpass
import re
from typing import Any, Dict, Optional, Tuple

from . import logging as plog
from .errors import ProotADBError
from .netutil import format_host_port, parse_host_port, validate_host, validate_port

PAIRING_GUIDE = (
    "Enable Wireless debugging on the Android device:\n"
    "  1. Connect the phone and this computer to the same Wi-Fi network.\n"
    "  2. Settings -> Developer options -> Wireless debugging -> enable it.\n"
    "  3. Tap \"Pair device with pairing code\".\n"
    "  4. Enter the IP address, the PAIRING port, and the 6-digit code shown.\n"
    "     The pairing port is NOT the connection port shown on the main\n"
    "     Wireless debugging screen; you will use that connection port later."
)

_CODE_RE = re.compile(r"^\d{6}$")


def validate_pairing_code(code: Any) -> str:
    """Validate a 6-digit Android pairing code without echoing it in errors."""
    if isinstance(code, bool) or code is None:
        raise ProotADBError("INVALID_ARGUMENT", "A 6-digit pairing code is required.")
    text = str(code).strip()
    compact = re.sub(r"[\s-]+", "", text)
    if not _CODE_RE.match(compact):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "Pairing code must be exactly 6 digits.",
            hint="Use the 6-digit code shown in the \"Pair device with pairing code\" dialog.",
        )
    return compact


def classify_pair_result(result: Any, code: str) -> Tuple[bool, Dict[str, Any]]:
    """Interpret an ``adb pair`` result.

    Returns ``(success, info)``; ``info`` never contains the pairing code.
    """
    sanitized = plog.redact(result.combined, [code])
    lowered = sanitized.lower()
    if result.timed_out:
        return False, {"kind": "timeout", "output": sanitized[-600:]}
    if "successfully paired" in lowered or "paired successfully" in lowered:
        guid = None
        match = re.search(r"\[guid=([^\]]+)\]", sanitized)
        if match:
            guid = match.group(1).strip()
        message = next((line.strip() for line in sanitized.splitlines() if "paired" in line.lower()), "Successfully paired")
        return True, {"kind": "paired", "guid": guid, "message": message, "output": sanitized[-600:]}
    if "wrong password" in lowered or "wrong code" in lowered or "protocol fault" in lowered or "pairing session" in lowered:
        return False, {"kind": "wrong_code", "output": sanitized[-600:]}
    if "unable to start pairing client" in lowered:
        return False, {"kind": "client_failed", "output": sanitized[-600:]}
    if (
        "connection refused" in lowered
        or "no route to host" in lowered
        or "network is unreachable" in lowered
        or "host is unreachable" in lowered
        or "timed out" in lowered
        or "timeout" in lowered
        or "failed to connect" in lowered
        or "cannot connect" in lowered
        or "could not connect" in lowered
    ):
        return False, {"kind": "unreachable", "output": sanitized[-600:]}
    if "failed" in lowered or "error" in lowered or result.returncode not in (0, None):
        return False, {"kind": "failed", "output": sanitized[-600:]}
    return False, {"kind": "unknown", "output": sanitized[-600:]}


def pair_device(
    adb: Any,
    host: str,
    port: Any,
    code: Any,
    timeout: float = 35.0,
    output: Any = None,
) -> Dict[str, Any]:
    """Pair with an Android device using its official pairing-code workflow."""
    host = validate_host(host)
    port_num = validate_port(port)
    clean_code = validate_pairing_code(code)
    address = format_host_port(host, port_num)
    if output is not None:
        output.info(f"Pairing with {address} (using the pairing port)...")
    plog.register_secret(clean_code)
    try:
        result = adb.pair(address, clean_code, timeout=timeout)
    finally:
        plog.unregister_secret(clean_code)

    success, info = classify_pair_result(result, clean_code)
    if success:
        return {
            "paired": True,
            "host": host,
            "pairing_port": port_num,
            "pairing_address": address,
            "guid": info.get("guid"),
            "message": info.get("message") or "Successfully paired",
            "adb_exit_code": result.returncode,
        }

    kind = info.get("kind")
    details: Dict[str, Any] = {
        "host": host,
        "pairing_port": port_num,
        "pairing_address": address,
        "kind": kind,
        "adb_exit_code": result.returncode,
        "timed_out": result.timed_out,
        "output": info.get("output", ""),
    }
    if kind == "timeout":
        raise ProotADBError(
            "PAIRING_FAILED",
            f"Pairing with {address} timed out after {timeout:g}s.",
            details=details,
            hint="Keep the pairing dialog open, confirm the phone and this computer are on the same network, and retry.",
        )
    if kind == "wrong_code":
        raise ProotADBError(
            "PAIRING_FAILED",
            "Pairing failed: the pairing code was rejected or the pairing session was dropped.",
            details=details,
            hint="Open \"Pair device with pairing code\" again and enter the fresh 6-digit code promptly. Each dialog shows a new code.",
        )
    if kind == "unreachable":
        raise ProotADBError(
            "PAIRING_FAILED",
            f"Could not reach the pairing port on {address}.",
            details=details,
            hint=(
                "Make sure the pairing dialog is still open, use the pairing port (not the wireless debugging connection port), "
                "and check that both devices are on the same network."
            ),
        )
    if kind == "client_failed":
        raise ProotADBError(
            "PAIRING_FAILED",
            "ADB could not start its pairing client.",
            details=details,
            hint="Check the ADB installation with `prootadb doctor`, ensure the pairing port is correct, and retry.",
        )
    raise ProotADBError(
        "PAIRING_FAILED",
        f"Pairing with {address} failed.",
        details=details,
        hint="Verify the IP address, pairing port, and 6-digit code, then retry while the pairing dialog is open.",
    )


def resolve_pair_inputs(
    address: Optional[str] = None,
    host: Optional[str] = None,
    port: Any = None,
    code: Optional[str] = None,
    json_mode: bool = False,
    output: Any = None,
    input_fn: Any = None,
    getpass_fn: Any = None,
    suggested_host: Optional[str] = None,
) -> Tuple[str, int, str]:
    """Resolve pairing inputs from flags or interactive prompts."""
    ask = input_fn if input_fn is not None else input
    ask_secret = getpass_fn if getpass_fn is not None else getpass.getpass

    if address and (host or port is not None):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "Use either a positional HOST:PORT address or --host/--port, not both.",
        )
    resolved_host: Optional[str] = host
    resolved_port: Any = port
    if address:
        resolved_host, resolved_port = parse_host_port(address)

    missing_host = not resolved_host
    missing_port = resolved_port is None
    missing_code = not code

    if json_mode and (missing_host or missing_port or missing_code):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "prootadb pair requires the device address, pairing port, and pairing code when running non-interactively or with --json.",
            hint="Use `prootadb pair --host IP --port PAIRING_PORT --code CODE --json` (or pass IP:PAIRING_PORT as the positional argument).",
        )

    if output is not None and (missing_host or missing_port or missing_code):
        output.info(PAIRING_GUIDE)

    if missing_host:
        if suggested_host:
            answer = ask(f"Device IP address [{suggested_host}]: ")
            resolved_host = str(answer).strip() or suggested_host
        else:
            resolved_host = ask("Device IP address: ")
    if missing_port:
        resolved_port = ask("Pairing port: ")
    if missing_code:
        code = ask_secret("Pairing code (hidden): ")

    final_host = validate_host(str(resolved_host or ""))
    final_port = validate_port(resolved_port)
    final_code = validate_pairing_code(code)
    return final_host, final_port, final_code
