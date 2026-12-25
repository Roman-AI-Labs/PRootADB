#!/usr/bin/env bash
# PRootADB uninstaller — created by Roman-AI-Labs
#
# Removes the installed package, launcher, and any PATH profile block that the
# installer added.  User configuration and logs are preserved unless --purge
# is passed.  Only files owned by PRootADB are removed.
set -euo pipefail

BRAND="PRootADB"
MARKER="# PRootADB launcher (created by Roman-AI-Labs)"
PURGE=0
for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    -h|--help)
      printf 'Usage: %s [--purge]\n\nRemoves PRootADB. --purge also removes configuration, saved device preferences, and logs.\n' "$0"
      exit 0
      ;;
    *) printf 'error: unknown option: %s\n' "$arg" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }

INSTALL_DIR="${PROOTADB_INSTALL_DIR:-$HOME/.local/share/prootadb}"
MANIFEST_LAUNCHER=""
MANIFEST_BIN_DIR=""
MANIFEST_PROFILES=""
MANIFEST_VERSION=""
MANIFEST_PROFILES_CREATED=""

if [ -f "$INSTALL_DIR/install.json" ] && command -v python3 >/dev/null 2>&1; then
  eval "$(python3 - "$INSTALL_DIR/install.json" <<'PY'
import json
import shlex
import sys

try:
    with open(sys.argv[1], "r", encoding="utf-8") as handle:
        data = json.load(handle)
except Exception:
    data = {}
print("MANIFEST_LAUNCHER=" + shlex.quote(str(data.get("launcher", ""))))
print("MANIFEST_BIN_DIR=" + shlex.quote(str(data.get("bin_dir", ""))))
print("MANIFEST_PROFILES=" + shlex.quote(" ".join(str(p) for p in data.get("profile_files", []))))
print("MANIFEST_PROFILES_CREATED=" + shlex.quote(" ".join(str(p) for p in data.get("profile_files_created", []))))
print("MANIFEST_VERSION=" + shlex.quote(str(data.get("version", ""))))
PY
)"
fi

say "$BRAND uninstaller — created by Roman-AI-Labs"
if [ -n "$MANIFEST_VERSION" ]; then
  say "Installed version: $MANIFEST_VERSION"
fi

# ---------------------------------------------------------------------------
# Locate the launcher without ever deleting a file PRootADB does not own.
# ---------------------------------------------------------------------------
LAUNCHER="${PROOTADB_LAUNCHER:-${MANIFEST_LAUNCHER:-}}"
if [ -z "$LAUNCHER" ]; then
  if [ -n "${PROOTADB_BIN_DIR:-}" ]; then
    # Explicit bin directory: only look there (keeps sandboxed installs isolated).
    candidate="$PROOTADB_BIN_DIR/prootadb"
    if [ -f "$candidate" ] && grep -Fq "$MARKER" "$candidate" 2>/dev/null; then
      LAUNCHER="$candidate"
    fi
  elif [ -z "${PROOTADB_INSTALL_DIR:-}" ]; then
    # Default locations only when no custom install directory was requested.
    for candidate in "$HOME/.local/bin/prootadb" "/usr/local/bin/prootadb"; do
      if [ -f "$candidate" ] && grep -Fq "$MARKER" "$candidate" 2>/dev/null; then
        LAUNCHER="$candidate"
        break
      fi
    done
  fi
fi

removed_any=0
if [ -n "$LAUNCHER" ] && [ -e "$LAUNCHER" ]; then
  if grep -Fq "$MARKER" "$LAUNCHER" 2>/dev/null; then
    rm -f "$LAUNCHER"
    say "Removed launcher: $LAUNCHER"
    removed_any=1
  else
    warn "Refusing to remove $LAUNCHER because it is not a PRootADB launcher."
  fi
elif [ -n "$LAUNCHER" ]; then
  say "Launcher already absent: $LAUNCHER"
fi

# ---------------------------------------------------------------------------
# Remove the installed package directory if it belongs to PRootADB.
# ---------------------------------------------------------------------------
if [ -d "$INSTALL_DIR" ]; then
  owned=0
  if [ -f "$INSTALL_DIR/install.json" ]; then
    owned=1
  elif [ -f "$INSTALL_DIR/prootadb/__init__.py" ] && grep -Fq "Roman-AI-Labs" "$INSTALL_DIR/prootadb/__init__.py" 2>/dev/null; then
    owned=1
  fi
  if [ "$owned" -eq 1 ]; then
    rm -rf "$INSTALL_DIR"
    say "Removed installation directory: $INSTALL_DIR"
    removed_any=1
  else
    warn "Refusing to remove $INSTALL_DIR because it does not look like a PRootADB installation."
  fi
else
  say "Installation directory already absent: $INSTALL_DIR"
fi

# ---------------------------------------------------------------------------
# Remove PATH blocks added by the installer, preserving all other content.
# ---------------------------------------------------------------------------
PROFILE_CANDIDATES="$MANIFEST_PROFILES $HOME/.profile $HOME/.bashrc"
if command -v python3 >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  PROOTADB_CREATED_PROFILES="$MANIFEST_PROFILES_CREATED" python3 - $PROFILE_CANDIDATES <<'PY'
import os
import sys

seen = set()
for path in sys.argv[1:]:
    if not path or path in seen or not os.path.isfile(path):
        continue
    seen.add(path)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        continue
    if not any("# >>> prootadb PATH >>>" in line for line in lines):
        continue
    output = []
    inside = False
    for line in lines:
        if "# >>> prootadb PATH >>>" in line:
            inside = True
            # Drop one preceding blank line that the installer added.
            if output and output[-1].strip() == "":
                output.pop()
            continue
        if "# <<< prootadb PATH <<<" in line:
            inside = False
            continue
        if not inside:
            output.append(line)
    created = set(os.environ.get("PROOTADB_CREATED_PROFILES", "").split())
    try:
        if path in created and not "".join(output).strip():
            os.unlink(path)
            print(f"Removed PRootADB PATH block and empty profile created by the installer: {path}")
        else:
            with open(path, "w", encoding="utf-8") as handle:
                handle.writelines(output)
            print(f"Removed PRootADB PATH block from: {path}")
    except OSError as exc:
        print(f"warning: could not update {path}: {exc}", file=sys.stderr)
PY
fi

# ---------------------------------------------------------------------------
# Optional purge of configuration, saved preferences, and logs.
# ---------------------------------------------------------------------------
if [ "$PURGE" -eq 1 ]; then
  CONFIG_PATH="${PROOTADB_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/prootadb/config.json}"
  CONFIG_DIR="$(dirname "$CONFIG_PATH")"
  if [ -d "$CONFIG_DIR" ]; then
    rm -rf "$CONFIG_DIR"
    say "Purged configuration and saved device preferences: $CONFIG_DIR"
    removed_any=1
  fi
  STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/prootadb"
  if [ -d "$STATE_DIR" ]; then
    rm -rf "$STATE_DIR"
    say "Purged diagnostic logs: $STATE_DIR"
    removed_any=1
  fi
else
  CONFIG_PATH="${PROOTADB_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/prootadb/config.json}"
  if [ -f "$CONFIG_PATH" ]; then
    say "Preserved configuration and saved device preferences: $(dirname "$CONFIG_PATH") (use --purge to remove)"
  fi
fi

say ""
if [ "$removed_any" -eq 1 ]; then
  say "$BRAND was uninstalled."
else
  say "Nothing was uninstalled (PRootADB does not appear to be installed)."
fi
say "ADB keys and Android device pairings were not touched."
