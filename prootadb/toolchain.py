"""Android SDK and build-tool discovery.

Tools are probed lazily: a candidate only counts as available if it actually
executes in this environment.  This matters inside PRoot, where an Android
SDK may contain Android-linked binaries (aapt2) that cannot run under the
glibc guest while a Termux wrapper or Java-based tool (apkanalyzer,
apksigner) works fine.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .errors import ProotADBError
from .environment import TERMUX_PREFIX_DEFAULT

TOOL_NAMES = ("aapt2", "aapt", "apkanalyzer", "apksigner", "java")
METADATA_TOOLS = ("aapt2", "aapt", "apkanalyzer")
# Well-known Termux-side aapt2 wrappers that can execute inside PRoot guests.
TERMUX_AAPT2_WRAPPERS = ("/opt/termux-aapt2/aapt2-wrapper.sh",)


@dataclass
class ToolInfo:
    name: str
    path: Optional[str] = None
    version: Optional[str] = None
    source: Optional[str] = None
    runnable: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "available": self.runnable,
            "path": self.path,
            "version": self.version,
            "source": self.source,
            "error": self.error,
        }


def _version_key(version: str) -> Tuple[int, ...]:
    parts = []
    for token in re.split(r"[^0-9]+", version):
        if token.isdigit():
            parts.append(int(token))
    return tuple(parts) if parts else (0,)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _which(name: str, env: Dict[str, str]) -> Optional[str]:
    return shutil.which(name, path=env.get("PATH", os.defpath))


def candidate_sdk_roots(
    env: Optional[Dict[str, str]] = None,
    config: Any = None,
    extra: Optional[str] = None,
    home: Optional[str] = None,
) -> List[Tuple[str, str]]:
    """Return ordered (path, source) SDK root candidates."""
    env = dict(os.environ if env is None else env)
    home_dir = Path(home) if home is not None else Path.home()
    raw: List[Tuple[Optional[str], str]] = []
    if extra:
        raw.append((extra, "cli"))
    if env.get("PROOTADB_SDK_ROOT"):
        raw.append((env["PROOTADB_SDK_ROOT"], "env:PROOTADB_SDK_ROOT"))
    if config is not None:
        try:
            cfg_sdk = config.get("sdk_root")
        except Exception:
            cfg_sdk = None
        if cfg_sdk:
            raw.append((cfg_sdk, "config"))
    if env.get("ANDROID_SDK_ROOT"):
        raw.append((env["ANDROID_SDK_ROOT"], "env:ANDROID_SDK_ROOT"))
    if env.get("ANDROID_HOME"):
        raw.append((env["ANDROID_HOME"], "env:ANDROID_HOME"))
    raw.extend(
        [
            (str(home_dir / "android-sdk"), "home:~/android-sdk"),
            (str(home_dir / "Android" / "Sdk"), "home:~/Android/Sdk"),
            (str(home_dir / "Library" / "Android" / "sdk"), "home:~/Library/Android/sdk"),
            ("/opt/android-sdk", "system:/opt/android-sdk"),
            ("/usr/lib/android-sdk", "system:/usr/lib/android-sdk"),
        ]
    )
    seen = set()
    result: List[Tuple[str, str]] = []
    for path, source in raw:
        if not path:
            continue
        expanded = str(Path(path).expanduser())
        key = os.path.abspath(expanded)
        if key in seen:
            continue
        seen.add(key)
        result.append((expanded, source))
    return result


def _looks_like_sdk(path: str) -> bool:
    root = Path(path)
    if not root.is_dir():
        return False
    return any((root / sub).is_dir() for sub in ("platform-tools", "build-tools", "platforms", "cmdline-tools"))


def _probe_command(
    name: str,
    path: str,
    args: Sequence[str],
    source: str,
    env: Dict[str, str],
    timeout: float = 8.0,
) -> ToolInfo:
    info = ToolInfo(name=name, path=path, source=source)
    if not os.path.exists(path):
        info.error = "not found"
        return info
    try:
        proc = subprocess.run(
            [path] + list(args),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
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
    lines = [line.strip() for line in combined.splitlines() if line.strip()]
    if proc.returncode != 0:
        detail = lines[0][:160] if lines else ""
        info.error = f"exited with code {proc.returncode}" + (f": {detail}" if detail else "")
        return info
    if name in ("aapt2", "aapt"):
        if not lines:
            info.error = "produced no version output"
            return info
        info.version = lines[0][:160]
    elif name == "apksigner":
        info.version = lines[0][:80] if lines else None
    elif name == "java":
        match = re.search(r'version "([^"]+)"', combined)
        info.version = match.group(1) if match else (lines[0][:80] if lines else None)
    elif name == "apkanalyzer":
        # Version comes from cmdline-tools source.properties when available.
        tool_path = Path(path)
        for candidate in (
            tool_path.parent.parent / "source.properties",
            tool_path.parent.parent.parent / "source.properties",
        ):
            props = _read_text(candidate)
            match = re.search(r"^Pkg\.Revision\s*=\s*(.+)$", props, re.MULTILINE)
            if match:
                info.version = match.group(1).strip()
                break
        if not info.version:
            info.version = "available"
    info.runnable = True
    return info


class Toolchain:
    """Lazily discovered Android SDK tools."""

    def __init__(
        self,
        env: Optional[Dict[str, str]] = None,
        config: Any = None,
        extra_sdk_root: Optional[str] = None,
        home: Optional[str] = None,
        probe_timeout: float = 8.0,
    ) -> None:
        self.env: Dict[str, str] = dict(os.environ if env is None else env)
        self.home = Path(home) if home is not None else Path.home()
        self.probe_timeout = probe_timeout
        self.warnings: List[str] = []
        self.sdk_candidates = candidate_sdk_roots(self.env, config, extra_sdk_root, str(self.home))
        self.sdk_root: Optional[str] = None
        self.sdk_source: Optional[str] = None
        self.sdk_rejected: List[Dict[str, Any]] = []

        for path, source in self.sdk_candidates:
            if _looks_like_sdk(path):
                self.sdk_root = path
                self.sdk_source = source
                break
            if source in ("cli", "env:PROOTADB_SDK_ROOT", "config"):
                # Explicitly configured SDK root is invalid: report it.
                self.sdk_rejected.append({"path": path, "source": source, "reason": "not an Android SDK directory"})
        explicit_bad = [r for r in self.sdk_rejected if r["source"] in ("cli", "env:PROOTADB_SDK_ROOT")]
        if explicit_bad and self.sdk_root is None:
            raise ProotADBError(
                "INVALID_ARGUMENT",
                f"Android SDK root not found or not an SDK directory: {explicit_bad[0]['path']}",
                hint="Pass a directory containing platforms/, build-tools/, or cmdline-tools/.",
            )

        self._candidates: Dict[str, List[Tuple[str, str]]] = {}
        self._selected: Dict[str, Optional[ToolInfo]] = {}
        self._rejected: Dict[str, List[ToolInfo]] = {}

    # -- candidate construction -----------------------------------------
    def _add(self, name: str, path: Optional[str], source: str, seen: set) -> None:
        if not path:
            return
        key = os.path.abspath(os.path.expanduser(path))
        if key in seen:
            return
        seen.add(key)
        self._candidates.setdefault(name, []).append((path, source))

    def _build_candidates(self, name: str) -> List[Tuple[str, str]]:
        if name in self._candidates:
            return self._candidates[name]
        env = self.env
        seen: set = set()
        prefix_env = env.get("PREFIX", "")
        termux_prefix = prefix_env if prefix_env.rstrip("/").endswith("com.termux/files/usr") else TERMUX_PREFIX_DEFAULT
        termux_bin = os.path.join(termux_prefix, "bin")
        sdk = self.sdk_root

        def sdk_build_tools(tool: str) -> None:
            if not sdk:
                return
            bt_root = Path(sdk) / "build-tools"
            if not bt_root.is_dir():
                return
            versions = sorted([p.name for p in bt_root.iterdir() if p.is_dir()], key=_version_key, reverse=True)
            for version in versions:
                self._add(name, str(bt_root / version / tool), f"sdk:build-tools/{version}", seen)

        def sdk_cmdline_tools(tool: str) -> None:
            if not sdk:
                return
            ct_root = Path(sdk) / "cmdline-tools"
            if not ct_root.is_dir():
                return
            versions = sorted([p.name for p in ct_root.iterdir() if p.is_dir()], key=_version_key, reverse=True)
            # "latest" first if present.
            versions.sort(key=lambda v: (v == "latest", _version_key(v)), reverse=True)
            for version in versions:
                self._add(name, str(ct_root / version / "bin" / tool), f"sdk:cmdline-tools/{version}", seen)

        if name == "aapt2":
            self._add(name, env.get("PROOTADB_AAPT2"), "env:PROOTADB_AAPT2", seen)
            self._add(name, _which("aapt2", env), "PATH", seen)
            sdk_build_tools("aapt2")
            self._add(name, os.path.join(termux_bin, "aapt2"), "termux-prefix", seen)
            for wrapper in TERMUX_AAPT2_WRAPPERS:
                self._add(name, wrapper, "termux-aapt2-wrapper", seen)
            self._add(name, str(self.home / "termux-aapt2" / "aapt2-wrapper.sh"), "termux-aapt2-wrapper", seen)
        elif name == "aapt":
            self._add(name, env.get("PROOTADB_AAPT"), "env:PROOTADB_AAPT", seen)
            self._add(name, _which("aapt", env), "PATH", seen)
            sdk_build_tools("aapt")
            self._add(name, os.path.join(termux_bin, "aapt"), "termux-prefix", seen)
        elif name == "apkanalyzer":
            self._add(name, env.get("PROOTADB_APKANALYZER"), "env:PROOTADB_APKANALYZER", seen)
            self._add(name, _which("apkanalyzer", env), "PATH", seen)
            sdk_cmdline_tools("apkanalyzer")
        elif name == "apksigner":
            self._add(name, env.get("PROOTADB_APKSIGNER"), "env:PROOTADB_APKSIGNER", seen)
            self._add(name, _which("apksigner", env), "PATH", seen)
            sdk_build_tools("apksigner")
            self._add(name, os.path.join(termux_bin, "apksigner"), "termux-prefix", seen)
        elif name == "java":
            java_home = env.get("JAVA_HOME")
            if java_home:
                self._add(name, os.path.join(java_home, "bin", "java"), "env:JAVA_HOME", seen)
            self._add(name, _which("java", env), "PATH", seen)
            jvm_root = Path("/usr/lib/jvm")
            if jvm_root.is_dir():
                for jvm in sorted([p for p in jvm_root.iterdir() if p.is_dir()], key=lambda p: p.name):
                    self._add(name, str(jvm / "bin" / "java"), "system:/usr/lib/jvm", seen)
            self._add(name, os.path.join(termux_bin, "java"), "termux-prefix", seen)
        self._candidates.setdefault(name, [])
        return self._candidates[name]

    # -- probing ---------------------------------------------------------
    def get(self, name: str) -> Optional[ToolInfo]:
        """Return the first runnable candidate for *name* (or None)."""
        if name in self._selected:
            return self._selected[name]
        args: Sequence[str]
        if name in ("aapt2", "aapt"):
            args = ("version",)
        elif name == "apksigner":
            args = ("--version",)
        elif name == "apkanalyzer":
            args = ("--help",)
        elif name == "java":
            args = ("-version",)
        else:
            raise ValueError(f"Unknown tool: {name}")
        rejected: List[ToolInfo] = []
        selected: Optional[ToolInfo] = None
        for path, source in self._build_candidates(name):
            info = _probe_command(name, path, args, source, self.env, self.probe_timeout)
            if info.runnable:
                selected = info
                break
            rejected.append(info)
        self._selected[name] = selected
        self._rejected[name] = rejected
        return selected

    def available(self, name: str) -> bool:
        return self.get(name) is not None

    def rejected(self, name: str) -> List[ToolInfo]:
        self.get(name)
        return list(self._rejected.get(name, []))

    def any_metadata_tool(self) -> Optional[ToolInfo]:
        for name in METADATA_TOOLS:
            tool = self.get(name)
            if tool is not None:
                return tool
        return None

    def android_jar(self) -> Optional[str]:
        if not self.sdk_root:
            return None
        platforms = Path(self.sdk_root) / "platforms"
        if not platforms.is_dir():
            return None
        candidates = []
        for entry in platforms.iterdir():
            jar = entry / "android.jar"
            if entry.is_dir() and jar.is_file():
                candidates.append((_version_key(entry.name.replace("android-", "")), str(jar)))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][1]

    def java_home(self) -> Optional[str]:
        tool = self.get("java")
        if not tool or not tool.path:
            return None
        try:
            resolved = Path(tool.path).resolve()
        except OSError:
            return None
        if resolved.parent.name == "bin":
            return str(resolved.parent.parent)
        return None

    def to_dict(self, resolve_all: bool = True) -> Dict[str, Any]:
        tools: Dict[str, Any] = {}
        names = TOOL_NAMES if resolve_all else ("aapt2", "aapt", "apkanalyzer", "apksigner")
        for name in names:
            selected = self.get(name)
            tools[name] = {
                "available": selected is not None,
                "selected": selected.to_dict() if selected else None,
                "rejected": [item.to_dict() for item in self.rejected(name)],
            }
        metadata_tool = self.any_metadata_tool() if resolve_all else None
        return {
            "sdk_root": self.sdk_root,
            "sdk_source": self.sdk_source,
            "sdk_candidates": [{"path": p, "source": s} for p, s in self.sdk_candidates],
            "sdk_rejected": list(self.sdk_rejected),
            "android_jar": self.android_jar(),
            "java_home": self.java_home(),
            "metadata_tool": metadata_tool.name if metadata_tool else None,
            "inspect_available": metadata_tool is not None,
            "tools": tools,
            "warnings": list(self.warnings),
        }


def discover_toolchain(
    env: Optional[Dict[str, str]] = None,
    config: Any = None,
    extra_sdk_root: Optional[str] = None,
    home: Optional[str] = None,
    probe_timeout: float = 8.0,
) -> Toolchain:
    return Toolchain(env=env, config=config, extra_sdk_root=extra_sdk_root, home=home, probe_timeout=probe_timeout)
