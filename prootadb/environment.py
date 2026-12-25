"""Environment discovery for Termux, PRoot, Ubuntu/Debian, and Android hosts.

Detection never assumes capabilities; it records what it actually observed so
that ``prootadb doctor`` can explain the environment to humans and agents.
"""

from __future__ import annotations

import os
import platform
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

TERMUX_PREFIX_DEFAULT = "/data/data/com.termux/files/usr"


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def _parse_os_release(text: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key.strip()] = value
    return result


def _parse_build_prop(text: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


@dataclass
class EnvironmentInfo:
    os_name: str = "Linux"
    kernel: str = ""
    architecture: str = ""
    distro_id: str = ""
    distro_name: str = ""
    distro_version: str = ""
    distro_like: str = ""
    python_version: str = ""
    python_executable: str = ""
    hostname: str = ""
    home: str = ""
    cwd: str = ""
    is_root: bool = False
    # Termux
    is_termux: bool = False
    termux_prefix: str = TERMUX_PREFIX_DEFAULT
    termux_prefix_available: bool = False
    termux_version: Optional[str] = None
    # PRoot
    is_proot: bool = False
    is_proot_distro: bool = False
    proot_indicators: List[str] = field(default_factory=list)
    # Android host
    is_android_host: bool = False
    android_version: Optional[str] = None
    android_sdk: Optional[int] = None
    android_indicators: List[str] = field(default_factory=list)
    # Filesystem / PATH
    home_writable: bool = False
    tmp_writable: bool = False
    termux_prefix_readable: bool = False
    path_entries: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "os": self.os_name,
            "kernel": self.kernel,
            "architecture": self.architecture,
            "distro": {
                "id": self.distro_id or None,
                "name": self.distro_name or None,
                "version": self.distro_version or None,
                "like": self.distro_like or None,
            },
            "python": {
                "version": self.python_version,
                "executable": self.python_executable,
            },
            "user": {
                "home": self.home,
                "cwd": self.cwd,
                "euid_is_root": self.is_root,
            },
            "termux": {
                "detected": self.is_termux,
                "prefix": self.termux_prefix,
                "prefix_available": self.termux_prefix_available,
                "version": self.termux_version,
            },
            "proot": {
                "detected": self.is_proot,
                "proot_distro": self.is_proot_distro,
                "indicators": list(self.proot_indicators),
            },
            "android_host": {
                "detected": self.is_android_host,
                "version": self.android_version,
                "sdk": self.android_sdk,
                "indicators": list(self.android_indicators),
            },
            "filesystem": {
                "home_writable": self.home_writable,
                "tmp_writable": self.tmp_writable,
                "termux_prefix_readable": self.termux_prefix_readable,
            },
            "path": list(self.path_entries),
        }


def detect_environment(
    env: Optional[Dict[str, str]] = None,
    proc_version: Optional[str] = None,
    os_release_text: Optional[str] = None,
    build_prop_text: Optional[str] = None,
    exists: Optional[Callable[[str], bool]] = None,
    machine: Optional[str] = None,
    home: Optional[str] = None,
) -> EnvironmentInfo:
    """Detect the runtime environment.

    Optional parameters allow deterministic unit tests without touching the
    real host (pass empty strings to simulate missing files).
    """
    env = dict(os.environ if env is None else env)
    exists_fn = exists if exists is not None else os.path.exists
    if proc_version is None:
        proc_version = _read_text("/proc/version")
    if os_release_text is None:
        os_release_text = _read_text("/etc/os-release")
    if build_prop_text is None:
        build_prop_text = _read_text("/system/build.prop")
    osr = _parse_os_release(os_release_text)
    props = _parse_build_prop(build_prop_text)
    home_dir = home if home is not None else str(Path.home())

    info = EnvironmentInfo()
    info.os_name = platform.system() or "Linux"
    info.kernel = proc_version.strip().splitlines()[0] if proc_version.strip() else (platform.release() or "")
    info.architecture = machine if machine is not None else platform.machine()
    info.distro_id = osr.get("ID", "")
    info.distro_name = osr.get("PRETTY_NAME") or osr.get("NAME", "")
    info.distro_version = osr.get("VERSION_ID", "")
    info.distro_like = osr.get("ID_LIKE", "")
    info.python_version = platform.python_version()
    info.python_executable = sys.executable or ""
    try:
        info.hostname = platform.node()
    except Exception:  # pragma: no cover - defensive
        info.hostname = ""
    info.home = home_dir
    try:
        info.cwd = os.getcwd()
    except OSError:
        info.cwd = ""
    info.is_root = hasattr(os, "geteuid") and os.geteuid() == 0

    # ---- Termux --------------------------------------------------------
    prefix_env = env.get("PREFIX", "")
    prefix = TERMUX_PREFIX_DEFAULT
    if prefix_env and prefix_env.rstrip("/").endswith("com.termux/files/usr"):
        prefix = prefix_env.rstrip("/")
    info.termux_prefix = prefix
    info.termux_version = env.get("TERMUX_VERSION") or None
    info.is_termux = bool(env.get("TERMUX_VERSION")) or prefix_env.rstrip("/").endswith("com.termux/files/usr")
    info.termux_prefix_available = bool(exists_fn(prefix))
    info.termux_prefix_readable = info.termux_prefix_available and os.access(prefix, os.R_OK)

    # ---- PRoot ---------------------------------------------------------
    indicators: List[str] = []
    proc_lower = proc_version.lower()
    if "proot" in proc_lower:
        indicators.append("kernel_version")
    for var in ("PROOT_TMP_DIR", "PROOT_L2S_DIR", "PROOT_LOADER", "PROOT_NO_SECCOMP"):
        if env.get(var):
            indicators.append(f"env:{var}")
    if env.get("container"):
        indicators.append(f"env:container={env['container']}")
    info.proot_indicators = indicators
    info.is_proot = bool(indicators)
    info.is_proot_distro = (
        env.get("container") == "proot-distro"
        or bool(env.get("PROOT_L2S_DIR"))
        or "proot-distro" in proc_lower
    )

    # ---- Android host --------------------------------------------------
    android_indicators: List[str] = []
    if props:
        android_indicators.append("build.prop")
    if build_prop_text and not props and exists_fn("/system/build.prop"):
        android_indicators.append("build.prop")
    android_root = env.get("ANDROID_ROOT", "")
    if android_root and exists_fn(android_root):
        android_indicators.append(f"env:ANDROID_ROOT={android_root}")
    if exists_fn("/system/bin") and "system_bin" not in android_indicators:
        android_indicators.append("system_bin")
    if info.termux_prefix_available:
        android_indicators.append("termux_prefix")
    info.android_indicators = android_indicators
    info.is_android_host = bool(android_indicators)
    if props.get("ro.build.version.release"):
        info.android_version = props.get("ro.build.version.release")
    if props.get("ro.build.version.sdk", "").isdigit():
        info.android_sdk = int(props["ro.build.version.sdk"])

    # ---- Filesystem ----------------------------------------------------
    info.home_writable = os.access(home_dir, os.W_OK)
    info.tmp_writable = os.access("/tmp", os.W_OK)
    info.path_entries = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    return info


def format_environment_summary(info: EnvironmentInfo) -> str:
    """One-line description for humans."""
    distro = info.distro_name or info.os_name
    parts = [f"{distro} ({info.architecture})"]
    if info.is_proot:
        parts.append("PRoot" + (" / proot-distro" if info.is_proot_distro else ""))
    if info.is_termux:
        parts.append("Termux")
    elif info.termux_prefix_available:
        parts.append("Termux host accessible")
    if info.is_android_host:
        parts.append("Android host")
    return " | ".join(parts)
