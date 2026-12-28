<h1 align="center">PRootADB</h1>

<p align="center">
  <strong>Pair, build, install, launch, and debug Android APKs from Termux, PRoot, or Linux — with a JSON interface for OpenCode and other AI agents.</strong>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="Runtime dependencies: none" src="https://img.shields.io/badge/runtime%20deps-stdlib%20only-brightgreen">
  <img alt="Platforms: Linux, Termux, PRoot" src="https://img.shields.io/badge/platform-Linux%20%7C%20Termux%20%7C%20PRoot-blueviolet">
  <img alt="Interface: CLI and JSON" src="https://img.shields.io/badge/interface-CLI%20%2B%20JSON-orange">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
</p>

<p align="center">
  Created by <a href="https://github.com/Roman-AI-Labs">Roman-AI-Labs</a> · Version 1.0.0 · MIT License
</p>

## What Is PRootADB?

PRootADB is a Python command-line tool for working with Android apps from a terminal inside **Termux** (a terminal app for Android) and **PRoot** (a rootless Linux userland that runs on Android), or from standard Linux. It wraps Android's official **ADB** (Android Debug Bridge, the tool used to debug devices and install apps) to pair with a phone over **wireless debugging** (Android 11+ pairing codes over Wi-Fi), inspect and install **APKs** (Android app packages), launch and stop apps, read logs, and run **Gradle** builds (the Android build system).

Every command also speaks a stable **JSON** interface (machine-readable output), and `prootadb agent init` adds managed instructions to an Android project's `AGENTS.md` file so **OpenCode** (an AI coding agent) and similar tools can use it safely. PRootADB uses Android's official pairing and authorization flow, never bypasses security, and verifies installs and launches instead of reporting optimistic success.

## Why PRootADB?

- **Debug from the phone itself.** No PC, USB cable, Android Studio, or desktop emulator is required.
- **Official pairing only.** Uses `adb pair` with the 6-digit code from Android's Wireless debugging screen. Pairing codes are never stored or logged.
- **Verified results.** `install` checks the package with `pm path` when the package name is known; `launch` checks that the process or resumed activity is actually running; `logs --package` includes the crash buffer when an app is not running.
- **Agent-ready output.** `--json` emits one JSON document on stdout with diagnostics on stderr, plus stable error codes and exit codes. `prootadb agent init` installs a removable `AGENTS.md` section without touching existing instructions.
- **Bounded recovery.** Connection attempts are capped (default 3 per candidate) with exponential backoff from 0.8 s up to 6 s; authorization failures are never retried.
- **Safe defaults.** Subprocesses use argument arrays (no shell), pairing codes are redacted, only loopback ADB server sockets are accepted, Gradle execution requires confirmation, and config/log files are private.

## How It Works

```text
Android phone on the same Wi-Fi
└── Termux
    ├── android-tools (adb)  ── Architecture A: ADB runs inside the PRoot guest
    └── PRoot guest (Ubuntu/Debian)
        ├── OpenCode + PRootADB
        ├── Android SDK + Java (optional, for inspect/deploy)
        └── ADB server on loopback (tcp:5037)
                │  TLS wireless debugging
                ▼
        Android Wireless debugging port
```

PRootADB probes for a runnable `adb` and skips binaries that cannot execute inside PRoot (for example an SDK `adb` built for a different loader). In **Architecture A**, the Termux `adb` binary runs directly inside the guest and hosts the ADB server. In **Architecture B**, the server runs in Termux and the guest client connects over loopback via `ADB_SERVER_SOCKET=tcp:127.0.0.1:5037`; non-loopback sockets are rejected with `UNSAFE_SERVER_SOCKET`. `prootadb doctor` reports the detected mode (`A`, `B`, or `unknown`).

## Quick Start

**Prerequisites**

- **Python 3.10+** (standard library only; no pip packages required).
- **Android 11+** for pairing-code wireless debugging; Android and the host must reach each other on the same Wi-Fi network (same-device testing uses the phone's own Wi-Fi address).
- **ADB:** install `android-tools` in Termux (`pkg install android-tools`) or `adb` in Ubuntu/Debian (`sudo apt install adb`). No root, systemd, or USB debugging is required.
- **Optional for `inspect` and `deploy`:** Android SDK build-tools, platforms, cmdline-tools, and Java. Inside PRoot, a Termux `aapt2` wrapper or Java-based `apkanalyzer`/`apksigner` works when SDK binaries cannot execute.

```bash
# In Termux (provides the ADB binary)
pkg install android-tools

# Inside the Ubuntu/Debian PRoot guest, or on Linux
git clone https://github.com/Roman-AI-Labs/PRootADB.git
cd PRootADB
./scripts/install.sh
prootadb --version
prootadb doctor
```

The installer copies the package to `~/.local/share/prootadb` (override with `PROOTADB_INSTALL_DIR`), creates a `prootadb` launcher on `PATH`, preserves existing configuration, and refuses to overwrite unrelated files. If ADB is missing it still installs and warns you; `prootadb doctor` prints the exact fix. You can also run from source with `python3 -m prootadb --version`.

```bash
./scripts/uninstall.sh          # keeps config and logs
./scripts/uninstall.sh --purge  # also removes config, saved devices, and logs
```

## Pair, Install, Launch, and Read Logs

On the phone, connect to Wi-Fi and enable **Settings → Developer options → Wireless debugging**. For first-time pairing, tap **Pair device with pairing code** and keep the dialog open. It shows an **IP address and pairing port** plus a **6-digit code**. The main Wireless debugging screen shows a **different connection port**; pairing port and connection port are not the same.

```bash
# 1. Pair (guided: IP, pairing port, hidden 6-digit code, optional connection port)
prootadb pair

# 2. Connect explicitly if pairing did not connect automatically
prootadb connect 192.168.1.77:45677
prootadb devices

# 3. Install, launch, and read logs
prootadb install app-debug.apk
prootadb launch com.example.app
prootadb logs --package com.example.app --lines 300

# Or build + install + launch a Gradle project (--yes confirms build execution)
prootadb deploy --yes
```

Non-interactive pairing for scripts or agents:

```bash
prootadb pair --host 192.168.1.77 --port 45307 --code 123456 \
  --connect-port 45677 --json
```

> **Port note:** The pairing port is only for `adb pair` and is never saved as the connection address. The connection port changes when Wireless debugging is toggled or the phone restarts. If your ADB build lacks mDNS, read the new port from the main Wireless debugging screen and run `prootadb connect IP:NEW_PORT`.

## Common Workflows

**Build and deploy a Gradle project**

```bash
cd /path/to/android/project
prootadb deploy --yes
prootadb logs --package com.example.app --lines 300 --json
```

`deploy` finds the Gradle wrapper and application module, runs `./gradlew :module:assemble<CapVariant>`, locates a fresh signed APK, inspects it, installs it (verified), and launches it (runtime-verified). Use `--module app` when several app modules exist, `--variant release` for a release variant, `--no-launch` to stop after install, or `--gradle-arg=--stacktrace` (repeatable) to pass extra arguments. Build logs are saved under `~/.local/state/prootadb/logs/`.

**Inspect an APK before installing**

```bash
prootadb inspect app/build/outputs/apk/debug/app-debug.apk
prootadb inspect app-debug.apk --json
```

Reports package name, version, SDK levels, label, launchable activity, and signing certificate information. Metadata comes from `aapt2`, `aapt`, or `apkanalyzer` (Java fallback); signing comes from `apksigner`.

**Recover after a port change or reconnect**

```bash
prootadb connect 192.168.1.77:36495   # new port from the phone screen
prootadb reconnect                    # saved devices + mDNS candidates
prootadb status
```

**Install options and saved devices**

```bash
prootadb install app.apk --grant       # adb install -g
prootadb install older.apk --downgrade # adb install -d
prootadb uninstall com.example.app --keep-data
prootadb config forget 192.168.1.77   # or --all; never touches ADB keys
prootadb config reset --yes           # keeps config.json.bak
```

## OpenCode Integration

PRootADB ships an [`AGENTS.md`](AGENTS.md) reference for agents working on the repository, and `prootadb agent` manages a PRootADB section inside *your* Android project:

```bash
cd /path/to/android/project
prootadb agent init      # create AGENTS.md or add/refresh the managed section
prootadb agent status    # check integration and whether it is current
prootadb agent remove    # remove only the managed section
```

The section is delimited by `<!-- PROOTADB:BEGIN -->` and `<!-- PROOTADB:END -->`. Existing `AGENTS.md` content is always preserved; re-running `init` refreshes the section in place; `remove` deletes only that block (and deletes the file only if it becomes empty). Symlinks and non-regular files are refused, malformed markers report `AGENTS_MALFORMED`, and writes are atomic. Use `--path DIR_OR_FILE` to target another project or instruction file. The managed instructions tell agents to run `prootadb doctor --json`, choose an authorized device explicitly, use `--yes` only when authorized, verify runtime state after launch, and collect bounded logs before claiming an app works. See [`examples/opencode_integration.md`](examples/opencode_integration.md) and [`examples/android_workflow.md`](examples/android_workflow.md).

## Command Reference

Global options are accepted before or after the subcommand:

| Option | Description |
| --- | --- |
| `--version` | Print `PRootADB 1.0.0 — created by Roman-AI-Labs` |
| `--json` | Emit one JSON document on stdout; progress and diagnostics on stderr |
| `-v`, `--verbose` | Increase stderr diagnostics (`-vv` for debug); also written to the log file |
| `-q`, `--quiet` | Suppress progress messages on stderr |
| `--no-color` | Disable colored output (also honors `NO_COLOR`) |
| `--config PATH` | Alternate config file (default `~/.config/prootadb/config.json`) |
| `--adb PATH` | Explicit ADB executable (must be runnable) |
| `--sdk-root PATH` | Explicit Android SDK root |
| `--server-socket SOCKET` | Loopback-only ADB server socket (`tcp:127.0.0.1:5037`, `tcp:localhost:5037`, `tcp:[::1]:5037`) |
| `-s`, `--device SERIAL` | Target device serial (required when multiple devices are authorized) |
| `--timeout SECONDS` | Operation timeout (defaults: connect 10, pair 35, install 180, deploy 1800, etc.) |
| `--log-file PATH` | Diagnostic log path (default `~/.local/state/prootadb/logs/prootadb.log`) |
| `--no-log` | Disable the diagnostic log file |

| Command | What it does |
| --- | --- |
| `doctor` | Report environment, architecture, ADB, server, mDNS, devices, SDK/tools, checks, recommendations |
| `pair [HOST:PAIRING_PORT]` | Official pairing-code pairing; `--host --port --code --connect-port --no-auto-connect` |
| `connect [HOST:PORT]` | Connect via explicit address, saved devices, or mDNS; `--host --port --attempts --no-mdns` |
| `disconnect [HOST:PORT]` | Disconnect one or all wireless devices (keeps saved preferences) |
| `reconnect [HOST:PORT]` | Reconnect saved/discovered devices with bounded recovery; `--attempts` |
| `status` | Show ADB server, version, mDNS, devices, saved preferences |
| `devices` | List connected devices and states |
| `install APK` | Validate, install, and verify an APK; `--grant --downgrade --no-reinstall` |
| `uninstall PACKAGE` | Uninstall and verify; `--keep-data` |
| `launch PACKAGE` | Launch with runtime verification; `--activity COMPONENT` |
| `stop PACKAGE` | Force-stop and verify the process exited |
| `restart PACKAGE` | Verified stop + launch; `--activity COMPONENT` |
| `packages` | List packages (third-party by default); `--all --third-party --filter TEXT` |
| `info PACKAGE` | Package details from `dumpsys package` |
| `logs` | Bounded or streamed logs; `--package --lines N --follow --level --tag --clear` |
| `inspect APK` | APK metadata and signing certificate |
| `deploy` | Gradle build + install + launch; `--project --module --variant --no-launch --yes --gradle-arg` |
| `agent init\|status\|remove` | Managed OpenCode section in `AGENTS.md`; `--path` |
| `config path\|show\|get\|set\|forget\|reset` | Configuration and saved device preferences |

**Configuration:** `~/.config/prootadb/config.json` (directory `0700`, file `0600`). Editable keys: `adb_path`, `adb_server_socket`, `sdk_root`, `default_device`, `connect_attempts` (1–10, default 3), `connect_timeout` (1–120 s, default 10). `config reset --yes` keeps a `config.json.bak` backup.

**Environment variables:** `PROOTADB_ADB`, `PROOTADB_SDK_ROOT`, `PROOTADB_CONFIG`, `PROOTADB_NO_LOG`, `PROOTADB_AAPT2`, `PROOTADB_AAPT`, `PROOTADB_APKANALYZER`, `PROOTADB_APKSIGNER`, `PROOTADB_PYTHON`, `PROOTADB_INSTALL_DIR`, `PROOTADB_BIN_DIR`, `ADB_SERVER_SOCKET` (loopback only), `NO_COLOR`.

<details>
<summary><strong>JSON contract, error codes, and exit codes</strong></summary>

Every command supports `--json`. stdout contains exactly one pretty-printed JSON document; progress, prompts, and diagnostics go to stderr. Success is `{"success": true, "operation": "<command>", ..., "error": null}`. Failure is `{"success": false, "operation": "<command>", "error": {"code": "...", "message": "...", "details": {...}, "hint": "..."}}` (`details` and `hint` are omitted when empty). Usage errors with `--json` return `operation: "cli"`, code `INVALID_ARGUMENT`, and exit code 2. Nested operations use names such as `agent.init`, `agent.status`, `config.show`, and `config.reset`. Command-specific payload fields are documented by `--help` and in `AGENTS.md`.

| Error code | Exit | Meaning |
| --- | --- | --- |
| `INVALID_ARGUMENT` | 2 | Bad flags, address, package name, component, variant, or path |
| `ADB_NOT_FOUND` | 3 | No runnable ADB executable |
| `ADB_SERVER_FAILED` | 4 | ADB server unreachable after one bounded restart |
| `DEVICE_NOT_FOUND` | 6 | No authorized device or requested serial absent |
| `DEVICE_UNAUTHORIZED` | 7 | Device unauthorized; accept the RSA prompt or re-pair |
| `DEVICE_OFFLINE` | 8 | Device present but offline or authorizing |
| `MULTIPLE_DEVICES` | 9 | More than one authorized device; pass `--device SERIAL` |
| `PAIRING_REQUIRED` | 10 | No saved/mDNS devices; pair or connect first |
| `PAIRING_FAILED` | 11 | Pairing code rejected, port unreachable, or session dropped |
| `CONNECTION_FAILED` | 12 | Bounded connection attempts exhausted |
| `APK_NOT_FOUND` | 13 | APK path missing or no APK produced for the variant |
| `APK_INVALID` | 14 | Not a valid APK/ZIP with manifest, wrong extension, or empty |
| `INSTALL_FAILED` | 15 | Package manager failure, timeout, or verification failure |
| `UNINSTALL_FAILED` | 16 | Package manager refused removal or package still present |
| `PACKAGE_NOT_FOUND` | 17 | Package not installed |
| `LAUNCH_FAILED` | 18 | Activity failed to start, or started but process not running |
| `LOGS_FAILED` | 19 | `logcat` failed or timed out |
| `BUILD_FAILED` | 20 | Gradle failed/timed out, no fresh APK, or unsigned APK |
| `UNSUPPORTED_PROJECT` | 21 | Not a Gradle Android project or missing wrapper/module |
| `CONFIRMATION_REQUIRED` | 22 | Gradle execution or config reset needs `--yes` |
| `MISSING_DEPENDENCY` | 23 | Required tool missing (for example no aapt2/aapt/apkanalyzer) |
| `INSPECTION_FAILED` | 24 | Metadata tools present but could not parse the APK |
| `UNSAFE_PATH` | 26 | Refused to write through symlink or non-regular file |
| `CONFIG_ERROR` | 27 | Corrupt or unsafe configuration |
| `UNSAFE_SERVER_SOCKET` | 29 | Non-loopback `ADB_SERVER_SOCKET` rejected |
| `STOP_FAILED` | 30 | `am force-stop` failed or process still running |
| `AMBIGUOUS_MODULE` | 31 | Multiple app modules; pass `--module NAME` |
| `MULTIPLE_APKS` | 32 | Multiple APKs produced for the variant |
| `AGENTS_MALFORMED` | 33 | Incomplete PRootADB markers in `AGENTS.md` |
| `INTERRUPTED` | 130 | Interrupted (Ctrl-C) |

Other exit codes: 1 `GENERAL_ERROR`, 5 `UNSUPPORTED_ENVIRONMENT`, 25 `PERMISSION_DENIED`, 28 `TIMEOUT`, 34 `PACKAGE_LIST_FAILED`, 35 `INFO_FAILED` (see `prootadb/errors.py`).

</details>

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `ADB_NOT_FOUND` | No runnable `adb` (an SDK `adb` may be an incompatible ELF inside PRoot). Run `pkg install android-tools` in Termux, `sudo apt install adb`, or set `PROOTADB_ADB` / `--adb`. |
| `PAIRING_FAILED` with code rejected | Wrong or stale 6-digit code, or dialog closed. Reopen **Pair device with pairing code** and enter the fresh code promptly. Interactive mode retries up to 3 times. |
| Pairing succeeds, connect fails | You likely used the pairing port or the connection port changed. Read the current port from the **main** Wireless debugging screen and run `prootadb connect IP:PORT`. |
| `DEVICE_UNAUTHORIZED` | Accept the RSA authorization prompt on the unlocked phone; if authentication failed, toggle Wireless debugging off/on and pair again. |
| `MULTIPLE_DEVICES` | Several authorized devices are connected. Pick one with `--device SERIAL` from `prootadb devices --json`. |
| `INSTALL_FAILED` `UPDATE_INCOMPATIBLE` | The existing app is signed with another key. Run `prootadb uninstall PACKAGE`, then install again. |
| `INSTALL_FAILED` `VERSION_DOWNGRADE` | Install an older version with `prootadb install app.apk --downgrade`, or uninstall first. |
| `LAUNCH_FAILED` after `Status: ok` | The app crashed on startup. Run `prootadb logs --package PACKAGE --lines 300 --json`; the crash buffer shows the exception. |
| `MISSING_DEPENDENCY` | Install Android SDK build-tools/cmdline-tools, Java for `apkanalyzer`/`apksigner`, or provide a working `aapt2` via `PROOTADB_AAPT2`. `prootadb doctor` lists rejected candidates. |
| `prootadb: command not found` | The launcher directory is not on `PATH` in this shell. Restart the shell or add the path printed by the installer (usually `~/.local/bin`). |

## Limitations and Verification Notes

**Verified on hardware:** PRootADB 1.0.0 was tested on a Samsung SM-S901W (Galaxy S22, Android 16) with Ubuntu 24.04.5 PRoot inside Termux, Python 3.12.3, and Termux ADB 37.0.1-android-tools. Wireless pairing, connect, devices, install, launch, logs, inspect, stop/restart, uninstall, and the `deploy` stages were exercised. CI runs the unit suite on Python 3.10–3.13.

**Not verified in that environment:** a real Gradle/Android Gradle Plugin build (`deploy` was verified with a harness `gradlew` that emits the fixture APK); mDNS discovery and automatic port-change recovery (the tested ADB build lacks mDNS; covered by mocked tests only); a live Termux-hosted ADB server for Architecture B; multiple physical devices; USB transport on hardware; desktop Linux with a real device; `pip install .` packaging; signed release builds; and phone-to-laptop pairing (real-device tests connected the phone to its own Wi-Fi address).

- **Single APK installs only.** Split APK sets (`.apks`/`.xapk`) and `install-multiple` are not supported; install split outputs individually.
- **Wireless focus.** USB devices are listed and usable through ADB when present, but USB was not verified on hardware. No interactive TUI; `logs --follow` is line-oriented and rejected with `--json`.
- **Platform support:** Linux and Android/Termux/PRoot only. No Windows or macOS. Python 3.10+ is required.
- **Android pairing requires Android 11+.** Older devices can still use `connect` if wireless ADB is enabled by other means.
- **Log redaction scope:** registered pairing codes are redacted from PRootADB output and logs; ADB's own server log is outside PRootADB's control.

## Security Notes

- Uses Android's official pairing-code flow and device authorization; there is no "skip pairing" path.
- Pairing codes are treated as transient secrets: validated, passed to ADB as an argument, redacted from logs/errors/JSON, and never written to config.
- Subprocesses use argument arrays (`shell=False`); hosts, ports, package names, components, log tags, and Gradle arguments are validated. APK paths are passed as single arguments.
- Only loopback `ADB_SERVER_SOCKET` values are accepted. PRootADB never starts ADB with `-a` or binds a public interface.
- `deploy` refuses to execute project Gradle scripts without `--yes` or interactive confirmation.
- Config is `0600` inside a `0700` directory and written atomically; symlink writes are refused. Logs are `0600` under `~/.local/state/prootadb/logs/`.
- `config forget`, `config reset`, and `uninstall` never delete `~/.android/adbkey` or device-side pairings. No root or `sudo` is required.

## Testing

```bash
# Unit and script tests (standard library only)
python3 -m unittest discover -s tests -v
python3 -m compileall -q prootadb
python3 -m prootadb --version

# Opt-in real-device tests: requires an already paired/authorized device;
# these install and uninstall the fixture APK.
PROOTADB_REAL_DEVICE=1 \
PROOTADB_REAL_APK=tests/fixtures/sample.apk \
PROOTADB_REAL_PACKAGE=com.example.prootadb.demo \
python3 -m unittest tests.test_real_device -v
```

The default suite covers CLI/JSON contracts, environment and tool discovery, pairing, connection recovery, config safety, install/launch/log verification, APK inspection, deploy orchestration, `AGENTS.md` management, and security checks. The fixture APK (`tests/fixtures/sample.apk`) is a small debug app (`com.example.prootadb.demo`) for inspect, install, launch, logs, and deploy tests. See [`DEVELOPMENT_PROGRESS.md`](DEVELOPMENT_PROGRESS.md) for recorded test results.

## License and Credits

MIT License — see [`LICENSE`](LICENSE). Copyright (c) 2026 **Roman-AI-Labs**.

PRootADB is an independent open-source project. It relies on Android's official ADB and Wireless debugging mechanisms and does not bypass Android security. Android is a trademark of Google LLC.
