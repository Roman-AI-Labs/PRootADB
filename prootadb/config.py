"""Configuration management for PRootADB.

The configuration file is private to the user (directory 0700, file 0600) and
is written atomically.  Pairing codes are never accepted, stored, or logged;
the device table whitelists its fields so unknown data cannot sneak in.
"""

from __future__ import annotations

import copy
import json
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import ProotADBError
from .netutil import parse_host_port, validate_host, validate_loopback_socket

CONFIG_VERSION = 1

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": CONFIG_VERSION,
    "adb_path": None,
    "adb_server_socket": None,
    "sdk_root": None,
    "default_device": None,
    "connect_attempts": 3,
    "connect_timeout": 10,
    "devices": {},
}

EDITABLE_KEYS = (
    "adb_path",
    "adb_server_socket",
    "sdk_root",
    "default_device",
    "connect_attempts",
    "connect_timeout",
)

_DEVICE_FIELDS = ("host", "address", "paired", "paired_at", "last_connected", "last_state")


def default_config() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_CONFIG)


def config_path(env: Optional[Dict[str, str]] = None) -> Path:
    """Return the configuration file path, honoring PROOTADB_CONFIG and XDG."""
    env = os.environ if env is None else env
    override = env.get("PROOTADB_CONFIG")
    if override:
        return Path(override).expanduser()
    xdg = env.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "prootadb" / "config.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sanitize_device_entry(key: str, raw: Any) -> Optional[Dict[str, Any]]:
    """Keep only whitelisted, validated fields for a saved device."""
    if not isinstance(raw, dict):
        return None
    host = raw.get("host", key)
    try:
        host = validate_host(host)
    except ProotADBError:
        return None
    address = raw.get("address")
    if address is not None:
        try:
            h, p = parse_host_port(address)
            address = f"[{h}]:{p}" if ":" in h else f"{h}:{p}"
        except ProotADBError:
            address = None
    entry: Dict[str, Any] = {
        "host": host,
        "address": address,
        "paired": bool(raw.get("paired", False)),
        "paired_at": raw.get("paired_at") if isinstance(raw.get("paired_at"), str) else None,
        "last_connected": raw.get("last_connected") if isinstance(raw.get("last_connected"), str) else None,
        "last_state": raw.get("last_state") if isinstance(raw.get("last_state"), str) else None,
    }
    return entry


def _sanitize_devices(raw: Any) -> Dict[str, Dict[str, Any]]:
    devices: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return devices
    for key, value in raw.items():
        entry = _sanitize_device_entry(str(key), value)
        if entry is not None:
            devices[entry["host"]] = entry
    return devices


def parse_config_value(key: str, value: Any) -> Any:
    """Validate and normalize a value for an editable configuration key."""
    if key not in EDITABLE_KEYS:
        raise ProotADBError(
            "INVALID_ARGUMENT",
            f"Unknown configuration key: {key}",
            details={"editable_keys": list(EDITABLE_KEYS)},
        )
    if key == "connect_attempts":
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            raise ProotADBError("INVALID_ARGUMENT", "connect_attempts must be an integer between 1 and 10.")
        if not 1 <= number <= 10:
            raise ProotADBError("INVALID_ARGUMENT", "connect_attempts must be an integer between 1 and 10.")
        return number
    if key == "connect_timeout":
        try:
            number_f = float(str(value).strip())
        except (TypeError, ValueError):
            raise ProotADBError("INVALID_ARGUMENT", "connect_timeout must be a number between 1 and 120 seconds.")
        if not 1 <= number_f <= 120:
            raise ProotADBError("INVALID_ARGUMENT", "connect_timeout must be a number between 1 and 120 seconds.")
        return int(number_f) if number_f.is_integer() else number_f
    # Nullable string keys.
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.lower() in ("null", "none"):
        return None
    if key == "adb_server_socket":
        return validate_loopback_socket(text)
    if key == "default_device":
        if any(ch.isspace() for ch in text) or len(text) > 256:
            raise ProotADBError("INVALID_ARGUMENT", "default_device must be a device serial without whitespace.")
        return text
    if key in ("adb_path", "sdk_root"):
        if "\x00" in text:
            raise ProotADBError("INVALID_ARGUMENT", f"{key} contains invalid characters.")
        return text
    return text


class Config:
    """In-memory configuration backed by a private JSON file."""

    def __init__(self, data: Optional[Dict[str, Any]] = None, path: Optional[Path] = None) -> None:
        self.path: Path = Path(path) if path is not None else config_path()
        self.data: Dict[str, Any] = default_config()
        if data:
            self.data.update(data)
        self.data["devices"] = _sanitize_devices(self.data.get("devices"))

    # -- loading / saving ------------------------------------------------
    @classmethod
    def load(cls, path: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> "Config":
        cfg_path = Path(path).expanduser() if path else config_path(env)
        if not cfg_path.exists():
            return cls(default_config(), cfg_path)
        if cfg_path.is_dir():
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Configuration path is a directory: {cfg_path}",
                hint="Set PROOTADB_CONFIG or --config to a file path.",
            )
        try:
            raw_text = cfg_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Could not read configuration file: {cfg_path}",
                details={"reason": str(exc)},
            )
        try:
            raw = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Configuration file is not valid JSON: {cfg_path}",
                details={"line": exc.lineno, "column": exc.colno},
                hint=f"Fix the file or run `prootadb config reset --yes` to restore defaults (a backup is kept).",
            )
        if not isinstance(raw, dict):
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Configuration file must contain a JSON object: {cfg_path}",
                hint="Run `prootadb config reset --yes` to restore defaults.",
            )
        data = default_config()
        for key in EDITABLE_KEYS + ("version",):
            if key in raw:
                try:
                    data[key] = parse_config_value(key, raw[key]) if key in EDITABLE_KEYS else raw[key]
                except ProotADBError:
                    # Fall back to the default for an invalid individual value.
                    data[key] = copy.deepcopy(DEFAULT_CONFIG[key])
        data["devices"] = _sanitize_devices(raw.get("devices"))
        cfg = cls(data, cfg_path)
        cfg._check_permissions()
        return cfg

    def _check_permissions(self) -> None:
        try:
            mode = stat.S_IMODE(self.path.stat().st_mode)
        except OSError:
            return
        if mode & 0o077:
            from .logging import get_logger

            get_logger().warning(
                "Configuration file %s is accessible by other users (mode %o); it will be tightened to 0600 on save.",
                self.path,
                mode,
            )

    def _serialize(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "version": CONFIG_VERSION,
            "adb_path": self.data.get("adb_path"),
            "adb_server_socket": self.data.get("adb_server_socket"),
            "sdk_root": self.data.get("sdk_root"),
            "default_device": self.data.get("default_device"),
            "connect_attempts": self.data.get("connect_attempts", 3),
            "connect_timeout": self.data.get("connect_timeout", 10),
            "devices": _sanitize_devices(self.data.get("devices")),
        }
        return payload

    def save(self) -> None:
        """Atomically write the configuration with private permissions."""
        parent = self.path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        except OSError as exc:
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Could not create configuration directory: {parent}",
                details={"reason": str(exc)},
            )
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            st = None
        except OSError as exc:
            raise ProotADBError("CONFIG_ERROR", f"Could not inspect configuration path: {self.path}", details={"reason": str(exc)})
        if st is not None and stat.S_ISLNK(st.st_mode):
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Refusing to write configuration through a symlink: {self.path}",
                hint="Remove the symlink or choose another --config path.",
            )
        if st is not None and not stat.S_ISREG(st.st_mode):
            raise ProotADBError("CONFIG_ERROR", f"Configuration path is not a regular file: {self.path}")
        payload = json.dumps(self._serialize(), indent=2, ensure_ascii=False) + "\n"
        tmp_name = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".config.", suffix=".tmp", dir=str(parent))
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
            tmp_name = None
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            raise ProotADBError(
                "CONFIG_ERROR",
                f"Could not write configuration file: {self.path}",
                details={"reason": str(exc)},
            )
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    # -- generic accessors -----------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> Any:
        normalized = parse_config_value(key, value)
        self.data[key] = normalized
        return normalized

    def forget_device(self, query: Optional[str] = None, all_devices: bool = False) -> List[Dict[str, Any]]:
        """Remove saved device preferences (never touches ADB keys)."""
        devices: Dict[str, Dict[str, Any]] = self.data.get("devices", {})
        removed: List[Dict[str, Any]] = []
        if all_devices:
            removed = list(devices.values())
            self.data["devices"] = {}
            return removed
        if not query:
            raise ProotADBError("INVALID_ARGUMENT", "Specify a device host/address to forget, or pass --all.")
        text = query.strip()
        match_keys = []
        for host, entry in devices.items():
            if host == text or entry.get("address") == text or entry.get("host") == text:
                match_keys.append(host)
        if not match_keys:
            # Try matching the host portion of an address like host:port.
            try:
                parsed_host, _ = parse_host_port(text, default_port=1)
                if parsed_host in devices:
                    match_keys.append(parsed_host)
            except ProotADBError:
                pass
        for host in match_keys:
            removed.append(devices.pop(host))
        return removed

    def reset(self, keep_devices: bool = False) -> None:
        devices = copy.deepcopy(self.data.get("devices", {})) if keep_devices else {}
        self.data = default_config()
        self.data["devices"] = devices

    # -- device bookkeeping ----------------------------------------------
    def record_connected(self, address: str) -> Dict[str, Any]:
        host, port = parse_host_port(address)
        now = _now_iso()
        devices = self.data.setdefault("devices", {})
        existing = devices.get(host, {})
        entry = {
            "host": host,
            "address": f"[{host}]:{port}" if ":" in host else f"{host}:{port}",
            "paired": True,
            "paired_at": existing.get("paired_at"),
            "last_connected": now,
            "last_state": "device",
        }
        devices[host] = entry
        return entry

    def record_paired(self, host: str) -> Dict[str, Any]:
        host = validate_host(host)
        now = _now_iso()
        devices = self.data.setdefault("devices", {})
        existing = devices.get(host, {})
        entry = {
            "host": host,
            # The pairing port is deliberately NOT saved as the connection
            # address; it is a different port from the wireless debugging port.
            "address": existing.get("address"),
            "paired": True,
            "paired_at": now,
            "last_connected": existing.get("last_connected"),
            "last_state": existing.get("last_state"),
        }
        devices[host] = entry
        return entry

    def mark_state(self, address: str, state: str) -> None:
        try:
            host, _ = parse_host_port(address)
        except ProotADBError:
            return
        devices = self.data.get("devices", {})
        if host in devices:
            devices[host]["last_state"] = state

    def saved_devices(self) -> List[Dict[str, Any]]:
        devices = list(self.data.get("devices", {}).values())
        devices.sort(key=lambda d: d.get("last_connected") or "", reverse=True)
        return devices

    def saved_addresses(self) -> List[str]:
        result = []
        for entry in self.saved_devices():
            if entry.get("address"):
                result.append(entry["address"])
        return result

    def to_public_dict(self) -> Dict[str, Any]:
        return self._serialize()


def load_config_safe(
    path: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[Config, Optional[ProotADBError]]:
    """Load configuration without raising; returns (config, error)."""
    try:
        return Config.load(path=path, env=env), None
    except ProotADBError as exc:
        return Config(default_config(), Path(path).expanduser() if path else config_path(env)), exc
