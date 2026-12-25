#!/usr/bin/env bash
# PRootADB installer — created by Roman-AI-Labs
#
# Installs PRootADB into a user-writable location, creates a `prootadb`
# launcher on PATH, and verifies the installation.  No root privileges and no
# third-party Python packages are required.  Existing configuration and
# unrelated files are never overwritten.
set -euo pipefail

BRAND="PRootADB"
PROOTADB_VERSION="1.0.0"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
SRC_PKG="$REPO_DIR/prootadb"
MARKER="# PRootADB launcher (created by Roman-AI-Labs)"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }

say "$BRAND $PROOTADB_VERSION installer — created by Roman-AI-Labs"
say ""

# ---------------------------------------------------------------------------
# 1. Environment detection
# ---------------------------------------------------------------------------
is_termux=0
if [ -n "${TERMUX_VERSION:-}" ]; then is_termux=1; fi
case "${PREFIX:-}" in *com.termux/files/usr*) is_termux=1 ;; esac
is_proot=0
if grep -qi proot /proc/version 2>/dev/null || [ -n "${PROOT_TMP_DIR:-}" ] || [ -n "${PROOT_L2S_DIR:-}" ] || [ "${container:-}" = "proot-distro" ]; then
  is_proot=1
fi
distro="unknown"
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release 2>/dev/null || true
  distro="${PRETTY_NAME:-${NAME:-unknown}}"
fi
arch="$(uname -m 2>/dev/null || echo unknown)"
say "Environment: $distro ($arch)"
say "  Termux guest: $([ "$is_termux" -eq 1 ] && echo yes || echo no) | PRoot: $([ "$is_proot" -eq 1 ] && echo yes || echo no)"

# ---------------------------------------------------------------------------
# 2. Python detection (stdlib only)
# ---------------------------------------------------------------------------
PYTHON_BIN="${PROOTADB_PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$candidate")"
      break
    fi
  done
fi
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
  fail "Python 3.10+ is required but was not found. Install it first: Termux: pkg install python | Ubuntu/Debian: sudo apt install python3"
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  fail "Python 3.10+ is required; found $("$PYTHON_BIN" --version 2>&1)"
fi
if ! "$PYTHON_BIN" -c 'import json, argparse, subprocess, zipfile, dataclasses, shlex, tempfile, getpass' 2>/dev/null; then
  fail "The Python standard library appears incomplete (json/argparse/zipfile missing). Reinstall Python."
fi
say "Python: $("$PYTHON_BIN" --version 2>&1) ($PYTHON_BIN)"
say "Python dependencies: none required (standard library only)"

# ---------------------------------------------------------------------------
# 3. Repository check
# ---------------------------------------------------------------------------
if [ ! -f "$SRC_PKG/__init__.py" ]; then
  fail "PRootADB package not found at $SRC_PKG. Run this script from the repository's scripts/ directory."
fi

# ---------------------------------------------------------------------------
# 4. ADB detection (informational; installation proceeds without ADB)
# ---------------------------------------------------------------------------
find_adb() {
  local candidate
  for candidate in \
    "${PROOTADB_ADB:-}" \
    "$(command -v adb 2>/dev/null || true)" \
    "${PREFIX:-/data/data/com.termux/files/usr}/bin/adb" \
    "${HOME}/android-sdk/platform-tools/adb" \
    "${ANDROID_SDK_ROOT:-}/platform-tools/adb" \
    "${ANDROID_HOME:-}/platform-tools/adb" \
    /usr/bin/adb /usr/local/bin/adb; do
    [ -n "$candidate" ] || continue
    [ -x "$candidate" ] || continue
    if "$candidate" version >/dev/null 2>&1; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}
ADB_FOUND="$(find_adb || true)"
if [ -n "$ADB_FOUND" ]; then
  say "ADB: $ADB_FOUND ($("$ADB_FOUND" version 2>/dev/null | head -n 1))"
else
  warn "No working ADB executable was found."
  if [ "$is_termux" -eq 1 ]; then
    warn "  Install it in Termux with: pkg install android-tools"
  else
    warn "  Ubuntu/Debian: sudo apt install adb (or install Android SDK platform-tools)"
  fi
  warn "  PRootADB will still install; run 'prootadb doctor' afterwards for guidance."
fi

# ---------------------------------------------------------------------------
# 5. Installation locations (user-writable; no root required)
# ---------------------------------------------------------------------------
INSTALL_DIR="${PROOTADB_INSTALL_DIR:-$HOME/.local/share/prootadb}"
BIN_DIR="${PROOTADB_BIN_DIR:-}"
if [ -z "$BIN_DIR" ]; then
  if printf ':%s:' "$PATH" | grep -Fq ":$HOME/.local/bin:"; then
    BIN_DIR="$HOME/.local/bin"
  elif printf ':%s:' "$PATH" | grep -Fq ":/usr/local/bin:" && [ -w /usr/local/bin ]; then
    BIN_DIR="/usr/local/bin"
  else
    BIN_DIR="$HOME/.local/bin"
  fi
fi
mkdir -p "$INSTALL_DIR" || fail "Could not create installation directory: $INSTALL_DIR"
mkdir -p "$BIN_DIR" || fail "Could not create bin directory: $BIN_DIR"
LAUNCHER="$BIN_DIR/prootadb"

# Refuse to overwrite files that PRootADB does not own.
if [ -e "$LAUNCHER" ] && ! grep -Fq "$MARKER" "$LAUNCHER" 2>/dev/null; then
  fail "Refusing to overwrite existing file not owned by PRootADB: $LAUNCHER (remove it or set PROOTADB_BIN_DIR)."
fi
if [ ! -f "$INSTALL_DIR/install.json" ] && [ -d "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]; then
  fail "Refusing to overwrite non-PRootADB files in $INSTALL_DIR (set PROOTADB_INSTALL_DIR to another directory)."
fi
say "Install directory: $INSTALL_DIR"
say "Launcher:          $LAUNCHER"

# ---------------------------------------------------------------------------
# 6. Copy package files (staged, then swapped in)
# ---------------------------------------------------------------------------
STAGE="$(mktemp -d "$INSTALL_DIR/.stage.XXXXXX")"
cleanup() { rm -rf "$STAGE" 2>/dev/null || true; }
trap cleanup EXIT
mkdir -p "$STAGE/prootadb"
cp -R "$SRC_PKG/." "$STAGE/prootadb/"
find "$STAGE" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$STAGE" -type f -name '*.pyc' -delete 2>/dev/null || true
if [ -d "$INSTALL_DIR/prootadb" ]; then
  rm -rf "$INSTALL_DIR/prootadb.old"
  mv "$INSTALL_DIR/prootadb" "$INSTALL_DIR/prootadb.old"
fi
mv "$STAGE/prootadb" "$INSTALL_DIR/prootadb"
rm -rf "$INSTALL_DIR/prootadb.old"

# ---------------------------------------------------------------------------
# 7. Create launcher and manifest (written via Python for safe quoting)
# ---------------------------------------------------------------------------
PROFILE_FILES=""
PROFILE_CREATED=""
if ! printf ':%s:' "$PATH" | grep -Fq ":$BIN_DIR:"; then
  for rc in "$HOME/.profile" "$HOME/.bashrc"; do
    if [ -f "$rc" ] && grep -Fq "# >>> prootadb PATH >>>" "$rc"; then
      PROFILE_FILES="$PROFILE_FILES $rc"
      continue
    fi
    if [ -f "$rc" ] || [ "$rc" = "$HOME/.profile" ]; then
      if [ ! -f "$rc" ]; then
        PROFILE_CREATED="$PROFILE_CREATED $rc"
      fi
      {
        printf '\n# >>> prootadb PATH >>>\n'
        printf 'case ":$PATH:" in *":%s:"*) ;; *) export PATH="%s:$PATH" ;; esac\n' "$BIN_DIR" "$BIN_DIR"
        printf '# <<< prootadb PATH <<<\n'
      } >> "$rc"
      PROFILE_FILES="$PROFILE_FILES $rc"
    fi
  done
  warn "$BIN_DIR is not in your current PATH; added it to:$PROFILE_FILES"
  warn "Restart your shell or run: export PATH=\"$BIN_DIR:\$PATH\""
fi

"$PYTHON_BIN" - "$LAUNCHER" "$INSTALL_DIR" "$PYTHON_BIN" "$MARKER" <<'PY'
import os
import shlex
import sys
import tempfile

launcher, install_dir, python_bin, marker = sys.argv[1:5]
content = (
    "#!/bin/sh\n"
    f"{marker}\n"
    "# Managed by PRootADB scripts/install.sh; remove with scripts/uninstall.sh.\n"
    f"PROOTADB_HOME={shlex.quote(install_dir)}\n"
    'PYTHONPATH="$PROOTADB_HOME${PYTHONPATH:+:$PYTHONPATH}" '
    f"exec {shlex.quote(python_bin)} -m prootadb \"$@\"\n"
)
directory = os.path.dirname(os.path.abspath(launcher))
fd, tmp = tempfile.mkstemp(dir=directory, prefix=".prootadb.", suffix=".tmp")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
    os.chmod(tmp, 0o755)
    os.replace(tmp, launcher)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY

"$PYTHON_BIN" - "$INSTALL_DIR/install.json" "$PROOTADB_VERSION" "$INSTALL_DIR" "$BIN_DIR" "$LAUNCHER" "$PYTHON_BIN" "$PROFILE_FILES" "$PROFILE_CREATED" <<'PY'
import datetime
import json
import os
import sys

path, version, install_dir, bin_dir, launcher, python_bin, profiles, created = sys.argv[1:9]
manifest = {
    "name": "PRootADB",
    "version": version,
    "author": "Roman-AI-Labs",
    "install_dir": install_dir,
    "bin_dir": bin_dir,
    "launcher": launcher,
    "python": python_bin,
    "profile_files": [p for p in profiles.split() if p],
    "profile_files_created": [p for p in created.split() if p],
    "installed_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, indent=2)
    handle.write("\n")
os.chmod(path, 0o644)
PY

# ---------------------------------------------------------------------------
# 8. Verify the installation
# ---------------------------------------------------------------------------
say ""
say "Verifying installation..."
"$LAUNCHER" --version || fail "Installed launcher failed to report its version."
"$LAUNCHER" --help >/dev/null || fail "Installed launcher failed to print help."
say ""
say "Running 'prootadb doctor' (read-only diagnostics)..."
if "$LAUNCHER" doctor --no-color >/dev/null 2>&1; then
  say "Doctor completed successfully. Run 'prootadb doctor' to see the full report."
else
  warn "Doctor reported an issue; run 'prootadb doctor' for details and recommended fixes."
fi

if command -v prootadb >/dev/null 2>&1; then
  say ""
  say "$BRAND $PROOTADB_VERSION installed successfully. 'prootadb' is on PATH."
else
  say ""
  say "$BRAND $PROOTADB_VERSION installed successfully."
  say "Add $BIN_DIR to PATH (or restart your shell), then run: prootadb --version"
fi
say ""
say "Next steps:"
say "  prootadb doctor"
say "  prootadb pair"
say "  prootadb connect"
say "  prootadb agent init        # add OpenCode instructions to your Android project"
say ""
say "Uninstall with: $SCRIPT_DIR/uninstall.sh"
