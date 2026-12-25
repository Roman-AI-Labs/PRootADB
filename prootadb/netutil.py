"""Validation helpers for hosts, ports, addresses, and ADB server sockets.

Everything here is pure and strict: untrusted values are validated before
they are ever handed to ADB or written to configuration.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Optional, Tuple

from .errors import ProotADBError

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)


def validate_host(host: str) -> str:
    """Validate an IPv4 address, IPv6 address, or DNS hostname."""
    if not isinstance(host, str):
        raise ProotADBError("INVALID_ARGUMENT", "Host must be a string.")
    candidate = host.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if not candidate:
        raise ProotADBError("INVALID_ARGUMENT", "Host must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in candidate):
        raise ProotADBError("INVALID_ARGUMENT", "Host must not contain whitespace or control characters.")
    try:
        ipaddress.ip_address(candidate)
        return candidate
    except ValueError:
        pass
    if _HOSTNAME_RE.match(candidate):
        return candidate
    raise ProotADBError(
        "INVALID_ARGUMENT",
        "Invalid host address. Expected an IPv4 address, IPv6 address, or hostname.",
        details={"host": host[:80]},
    )


def validate_port(port: object) -> int:
    """Validate a TCP port (1-65535)."""
    if isinstance(port, bool):
        raise ProotADBError("INVALID_ARGUMENT", "Port must be an integer between 1 and 65535.")
    if isinstance(port, int):
        value = port
    elif isinstance(port, str) and port.strip().isdigit():
        value = int(port.strip())
    else:
        raise ProotADBError("INVALID_ARGUMENT", "Port must be an integer between 1 and 65535.")
    if not 1 <= value <= 65535:
        raise ProotADBError("INVALID_ARGUMENT", "Port must be an integer between 1 and 65535.")
    return value


def is_ipv6(host: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address)
    except ValueError:
        return False


def format_host_port(host: str, port: int) -> str:
    host = validate_host(host)
    port = validate_port(port)
    if is_ipv6(host):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def parse_host_port(address: str, default_port: Optional[int] = None) -> Tuple[str, int]:
    """Parse ``host:port``, ``[ipv6]:port``, or ``host`` (with default port)."""
    if not isinstance(address, str):
        raise ProotADBError("INVALID_ARGUMENT", "Address must be a string.")
    text = address.strip()
    if not text:
        raise ProotADBError("INVALID_ARGUMENT", "Address must not be empty.")
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ProotADBError("INVALID_ARGUMENT", "Address must not contain whitespace or control characters.")
    host: str
    port_text: Optional[str]
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            raise ProotADBError("INVALID_ARGUMENT", "Invalid IPv6 address: missing closing bracket.")
        host = text[1:end]
        rest = text[end + 1 :]
        if rest.startswith(":") and rest[1:]:
            port_text = rest[1:]
        elif rest == "":
            port_text = None
        else:
            raise ProotADBError("INVALID_ARGUMENT", "Invalid address format. Expected [IPv6]:PORT.")
    else:
        colon_count = text.count(":")
        if colon_count == 0:
            host, port_text = text, None
        elif colon_count == 1:
            host, port_text = text.split(":", 1)
            if port_text == "":
                raise ProotADBError("INVALID_ARGUMENT", "Address is missing a port after ':'.")
        else:
            # Bare IPv6 literal without brackets/port.
            host, port_text = text, None
    host = validate_host(host)
    if port_text is None:
        if default_port is None:
            raise ProotADBError(
                "INVALID_ARGUMENT",
                "Address must include a port, for example 192.168.1.50:37001.",
            )
        port = validate_port(default_port)
    else:
        if not port_text.isdigit():
            raise ProotADBError("INVALID_ARGUMENT", "Port must be an integer between 1 and 65535.")
        port = validate_port(port_text)
    return host, port


def validate_loopback_socket(socket: str) -> str:
    """Validate an ``ADB_SERVER_SOCKET`` value, allowing loopback TCP only.

    ADB server sockets must never be exposed to public networks.  Accepted
    forms: ``tcp:127.0.0.1:PORT``, ``tcp:localhost:PORT``, ``tcp:[::1]:PORT``
    (and any other loopback address).  Everything else is rejected.
    """
    if not isinstance(socket, str):
        raise ProotADBError("INVALID_ARGUMENT", "ADB server socket must be a string.")
    text = socket.strip()
    if not text.startswith("tcp:"):
        raise ProotADBError(
            "UNSAFE_SERVER_SOCKET",
            "Only loopback TCP ADB server sockets are supported (tcp:127.0.0.1:PORT or tcp:localhost:PORT).",
            details={"socket": text[:120]},
        )
    rest = text[4:]
    host: str
    port_text: str
    if rest.startswith("["):
        end = rest.find("]")
        if end == -1 or not rest[end + 1 :].startswith(":"):
            raise ProotADBError("UNSAFE_SERVER_SOCKET", "Malformed ADB server socket.", details={"socket": text[:120]})
        host = rest[1:end]
        port_text = rest[end + 2 :]
    else:
        if rest.count(":") != 1:
            raise ProotADBError("UNSAFE_SERVER_SOCKET", "Malformed ADB server socket.", details={"socket": text[:120]})
        host, port_text = rest.split(":", 1)
    port = validate_port(port_text)
    host = host.strip()
    if host.lower() == "localhost":
        return f"tcp:localhost:{port}"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ProotADBError(
            "UNSAFE_SERVER_SOCKET",
            "ADB server socket must use a loopback address (127.0.0.1, ::1, or localhost).",
            details={"socket": text[:120]},
        )
    if not ip.is_loopback:
        raise ProotADBError(
            "UNSAFE_SERVER_SOCKET",
            "Refusing to use a non-loopback ADB server socket; ADB servers must not be exposed to public networks.",
            details={"socket": text[:120]},
        )
    if isinstance(ip, ipaddress.IPv6Address):
        return f"tcp:[{ip.compressed}]:{port}"
    return f"tcp:{ip.compressed}:{port}"


def detect_local_ipv4() -> Optional[str]:
    """Best-effort detection of this device's LAN IPv4 address.

    Uses a UDP socket ``connect`` (which sends no packets) so it works
    offline and without root.  Returns None when no LAN address is available.
    """
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        sock.connect(("192.0.2.1", 9))
        address = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return None
    return str(ip)
