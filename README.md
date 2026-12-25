# PRootADB

**Android wireless debugging bridge for Termux, PRoot, and OpenCode — built to debug Android APKs from a Linux terminal.**

Created by **[Roman-AI-Labs](https://github.com/Roman-AI-Labs)** · Version **1.0.0** · MIT License

---

## What is PRootADB?

PRootADB is a standalone Python 3 command-line tool that makes Android development inside **Termux → Ubuntu PRoot** (and on standard Linux) feel like Android development on a desktop. It wraps the official Android Debug Bridge (`adb`) in a safe, predictable workflow for:

- **Pairing and connecting** to Android Wireless debugging (official pairing-code flow only — never bypassed)
- **Installing, launching, stopping, restarting, inspecting, and uninstalling** Android APKs
- **Inspecting APKs** (package, version, SDK levels, label, launchable activity, signing certificate)
- **Building and deploying** Gradle Android projects (with explicit confirmation, because Gradle executes project code)
- **Collecting bounded, package-filtered logs** and surfacing startup crashes
- **Recovering from flaky wireless connections** with bounded retries and exponential backoff
- **Talking to OpenCode and other AI agents** through a stable `--json` interface and a managed `AGENTS.md` integration

### Built for OpenCode debugging Android APKs

PRootADB was built with **OpenCode** as a first-class user. When OpenCode works in an Android project on a phone running Termux/PRoot, it usually cannot rely on Android Studio, a desktop emulator, or USB debugging. PRootADB gives the agent one reliable tool-call surface:

```
prootadb doctor --json
prootadb devices --json
prootadb deploy --yes --json        # build + install + launch
prootadb logs --package PKG --lines 300 --json
```

The design choices that matter for agents:

1. **One JSON document on stdout, diagnostics on stderr.** No mixed output, no scraping human tables.
2. **Stable error codes, hints, and exit codes.** The agent knows whether to ask the user to accept an RSA prompt, re-pair, choose a device, fix the build, or read logs.
3. **Runtime verification instead of optimistic claims.** `install` verifies with `pm path`; `launch` verifies that the process (or resumed activity) is actually running; `logs --package` reads the crash buffer when the app is not running. An installed APK is never reported as "working".
4. **`prootadb agent init`** adds a managed, removable PRootADB section to an Android project's `AGENTS.md` while preserving every existing instruction. The section documents the exact commands, device rules, build/deploy/debug workflow, error handling, JSON contracts, and security restrictions OpenCode must follow.
5. **Secrets stay out of the loop.** Pairing codes are treated as transient secrets: never stored, never logged, redacted even if ADB echoes them back.
6. **Human-in-the-loop where it belongs.** Ambiguous devices, unauthorized devices, missing pairing, and Gradle build execution are never silently resolved.

See [`AGENTS.md`](AGENTS.md) for the full agent instructions and [`examples/opencode_integration.md`](examples/opencode_integration.md) for a walkthrough.

---

## Verification status (honest report)

PRootADB 1.0.0 was built and tested on a real Android device. Nothing below is claimed without a corresponding test or command run.

**Test environment used for real-device verification**

| Component | Observed value |
| --- | --- |
| Device | Samsung SM-S901W (Galaxy S22), Android 16 (SDK 36), One UI 8.0, arm64-v8a |
| Host environment | Ubuntu 24.04.5 LTS inside Termux via `proot-distro`, kernel `6.17.0-PRoot-Distro`, aarch64 |
| Python | 3.12.3 (`/usr/bin/python3`), standard library only (no pip/ensurepip present) |
| ADB | `/data/data/com.termux/files/usr/bin/adb` — Android Debug Bridge 1.0.41, Version 37.0.1-android-tools, runnable directly inside Ubuntu PRoot |
| SDK tools | `/root/android-sdk` — build-tools 36.0.0 & 35.0.0, platforms `android-36`, cmdline-tools 12.0, Java 17.0.21.1 |
| APK metadata | Termux `aapt2` wrapper `/opt/termux-aapt2/aapt2-wrapper.sh` (2.20-android-16.0.0_r4); SDK `aapt2`/`aapt` binaries cannot execute inside PRoot and are automatically skipped; `apksigner` 0.9 and `apkanalyzer` 12.0 work via Java |

**Verified on the real device (wireless debugging, same phone connecting to its own Wi-Fi address `192.168.1.77`)**

| Capability | Result |
| --- | --- |
| `prootadb doctor` / `doctor --json` | Passed — Architecture A detected, ADB found, server running, SDK/tools detected, status `ok` with an authorized device |
| Official pairing (`adb pair` with pairing code) | Passed — `Successfully paired to 192.168.1.77:45307 [guid=adb-R3CT30DW0YE-ICIX4y]`; code not stored in config or logs; pairing port not saved as connection address |
| `prootadb connect IP:PORT` | Passed — connected to `192.168.1.77:45677` (later port changed to `36495`; reconnected and saved address updated) |
| `prootadb connect` (saved device) | Passed — reconnected using saved preference |
| `prootadb devices --json` | Passed — SM_S901W, state `device`, transport `wifi` |
| `prootadb install` | Passed — installed `com.example.prootadb.demo`, verified via `pm path` |
| `prootadb launch` | Passed on a valid APK (runtime verified, pid observed). **Correctly failed** on a deliberately broken APK that printed `Status: ok` but crashed — proving runtime verification works |
| `prootadb logs --package` | Passed — PID-filtered dump of a running app; crash-buffer lines surfaced for a non-running/crashed app |
| `prootadb logs --follow` | Passed — streamed lines interactively and stopped cleanly on SIGINT with no leftover logcat process |
| `prootadb info`, `packages`, `stop`, `restart` | Passed |
| `prootadb disconnect` → `connect` | Passed |
| `prootadb reconnect` (saved device) | Passed |
| `prootadb uninstall` | Passed — verified removed with `pm path` |
| `prootadb inspect` (real APK, real aapt2 + apksigner) | Passed — package/version/SDKs/label/launch activity/signing certificate |
| `prootadb deploy --yes` | **Pipeline verified on device with a harness Gradle wrapper** that emits the test APK: build → inspect → install (verified) → launch (runtime verified). `--yes` confirmation gate verified (`CONFIRMATION_REQUIRED` without it) |
| `prootadb agent init/status/remove` | Passed in automated tests (existing `AGENTS.md` content preserved, removable, idempotent) |

**NOT verified on real hardware / real infrastructure (be honest about these)**

- **A real Gradle build.** No full Android/Gradle project with a Gradle distribution and Android Gradle Plugin was available offline in this environment. `deploy`'s build orchestration, environment setup, APK discovery, install, and launch were verified with a harness `gradlew`; the Gradle invocation itself was not exercised against a real Gradle distribution.
- **mDNS discovery and automatic port-change recovery.** The Termux ADB build reports `adb: mdns is not supported by this version of adb.` mDNS parsing and port-change fallback are covered by mocked unit tests only. On this device, the changed port had to be supplied explicitly.
- **Termux-hosted ADB server (Architecture B).** Loopback-only socket validation and client behavior are unit-tested; a live Termux-hosted server was not needed because the Termux ADB binary runs directly inside Ubuntu PRoot (Architecture A).
- **Multiple physical devices at once.** Selection rules, `MULTIPLE_DEVICES`, and `--device` are covered by mocked tests; only one physical device was available.
- **USB transport on a real device.** Not used in this environment (wireless only).
- **Desktop Linux (non-Android) with a real device.** Environment detection and tool discovery are unit-tested; no desktop Linux host with an attached device was available.
- **`pip install .` packaging.** `pyproject.toml` is provided, but the Ubuntu Python here has no `pip`/`ensurepip`; installation was verified with `scripts/install.sh` and `python3 -m prootadb`.
- **Windows / macOS.** Not supported (Termux/PRoot/Linux only).
- **Release-variant signing.** `deploy --variant release` task selection and unsigned-APK rejection are unit-tested; no signed release build was produced.
- **GitHub Actions CI.** The `.github/workflows/tests.yml` workflow passes on GitHub Actions for Python 3.10, 3.11, 3.12, and 3.13 (run `51836317752` on commit `47a17c5`). The first CI run exposed two real portability issues that were fixed: Python 3.9 could not be provisioned by `actions/setup-python` on the runner (supported floor is now Python 3.10+), and build-tools 37.0.0's `apksigner` prints signers as `V3.0 Signer: …` instead of `Signer #1 …` (the parser now supports both formats).

**Automated test results in this environment**

- Default suite: `python3 -m unittest discover -s tests -v` → **296 tests run: 293 passed, 3 skipped** (the 3 skipped are the opt-in real-device tests).
- Real-device suite: `PROOTADB_REAL_DEVICE=1 PROOTADB_REAL_APK=tests/fixtures/sample.apk python3 -m unittest tests.test_real_device -v` → **3 passed** on the Samsung SM-S901W. (After the final `apksigner` parser fix, the phone's Wireless debugging began rotating ports and dropping offline immediately after connect, so the suite was not re-run on hardware; the parser fix was verified on CI against build-tools 37.0.0.)
- Installer script sandbox tests (install, verify, upgrade, uninstall, purge, refusal to overwrite unrelated files): **8 passed**.
- GitHub Actions CI: **passing** for Python 3.10, 3.11, 3.12, 3.13 (run `51836317752`).

---

## Supported Android versions and environments

- **Wireless debugging pairing** (`prootadb pair`) requires **Android 11 (API 30) or newer**, where Android introduced Wireless debugging and pairing codes. PRootADB uses Android's official pairing flow and cannot pair older devices that lack it.
- **Connect / install / launch / logs / inspect** work with any Android device exposing wireless ADB, in practice **Android 8.0+**. `logcat --pid` is used when available and falls back to client-side package filtering on older logcat builds. `launch` uses `cmd package resolve-activity` (Android 7+) and `am start -W`.
- **Primary environment:** ARM64 Android phone with Termux and an Ubuntu/Debian PRoot guest. Tested on aarch64 Android 16 with Ubuntu 24.04 PRoot.
- **Secondary environment:** standard Linux (x86_64 or arm64) with Python 3.10+ and ADB. Unit-tested; not verified on a physical desktop Linux host in this release.
- **No root required.** No systemd required. USB debugging not required. Android SDK is optional for pairing/connect/install/launch/logs and required for `inspect` metadata and `deploy`.
- **Python 3.10+**, standard library only. No third-party Python packages.

---

## Architecture

```
Android phone
└── Termux
    ├── android-tools (adb)                    ← used by Architecture A
    └── proot-distro: Ubuntu 24.04
        ├── OpenCode
        ├── Python 3.12 + PRootADB
        ├── Android SDK (build-tools, platforms, cmdline-tools, Java 17)
        └── adb server (loopback tcp:5037)
                │  TLS wireless debugging
                ▼
        Android device's Wireless debugging port
```

PRootADB supports two connection architectures and selects what actually works:

- **Architecture A (selected and verified here):** a compatible ADB binary runs directly inside the guest. In this environment the Termux `adb` binary (which links against Android's linker, accessible through PRoot) runs inside Ubuntu and hosts the ADB server itself. The SDK's `platform-tools/adb` is a Linux ELF that fails with a missing loader inside PRoot; PRootADB probes candidates and skips non-runnable binaries automatically.
- **Architecture B (supported, unit-tested only):** the ADB server runs in Termux and the guest ADB client connects to it over loopback via `ADB_SERVER_SOCKET=tcp:127.0.0.1:5037`. Use `--server-socket` or `prootadb config set adb_server_socket tcp:127.0.0.1:5037`. **Only loopback sockets are accepted** (`127.0.0.0/8`, `::1`, `localhost`); anything else fails with `UNSAFE_SERVER_SOCKET`. PRootADB never starts ADB with `-a` or exposes the server publicly, and it will not auto-start a server for an external socket.

`prootadb doctor` reports the detected architecture in `architecture.mode` (`A`, `B`, or `unknown`).

---

## Installation

### Quick install (recommended)

```bash
git clone https://github.com/Roman-AI-Labs/PRootADB.git
cd PRootADB
./scripts/install.sh
```

The installer:

- Detects Termux, PRoot, Ubuntu/Debian, architecture, Python 3.10+, and compatible ADB installations.
- Requires **no third-party Python packages** and **no root privileges**.
- Installs the package into `~/.local/share/prootadb` (override with `PROOTADB_INSTALL_DIR`).
- Creates a `prootadb` launcher on `PATH`:
  - `~/.local/bin` if it is already on `PATH`;
  - otherwise `/usr/local/bin` if it is writable and on `PATH`;
  - otherwise `~/.local/bin` plus a guarded PATH block in `~/.profile` / `~/.bashrc` (clearly marked, removed by the uninstaller).
  - Override with `PROOTADB_BIN_DIR`.
- Refuses to overwrite a launcher or directory it does not own.
- Preserves existing configuration and unrelated files.
- Verifies `prootadb --version`, `prootadb --help`, and runs `prootadb doctor`.

After installation:

```bash
prootadb --version
prootadb --help
prootadb doctor
```

If ADB is missing, the installer still succeeds and warns you; `prootadb doctor` explains the exact fix:

- **Termux:** `pkg install android-tools` (provides `adb`; Python via `pkg install python`).
- **Ubuntu/Debian PRoot:** `sudo apt install adb` or install Android SDK platform-tools. Inside PRoot, a Termux-hosted ADB binary usually works best; set `PROOTADB_ADB` or `--adb` if it is not found automatically.
- **APK inspection / deploy:** install Android SDK build-tools, platforms, and cmdline-tools (Java needed for `apksigner`, `apkanalyzer`, and Gradle). Inside PRoot, SDK `aapt2`/`aapt` may be non-runnable Android/Linux binaries; PRootADB automatically uses a Termux `aapt2` wrapper (for example `/opt/termux-aapt2/aapt2-wrapper.sh`) or `apkanalyzer` (Java) instead. Override with `PROOTADB_AAPT2`.

### Run from source without installing

```bash
cd PRootADB
python3 -m prootadb --version
python3 -m prootadb doctor
```

### pip installation (standard packaging)

```bash
pip install .
prootadb --version
```

`pyproject.toml` defines the `prootadb` console script, package data, and zero runtime dependencies. This path was not exercised in the tested environment because its Ubuntu Python has no `pip`/`ensurepip`.

### Uninstallation

```bash
./scripts/uninstall.sh            # removes launcher, package, PATH block; keeps config and logs
./scripts/uninstall.sh --purge    # also removes configuration, saved device preferences, and logs
```

The uninstaller only removes files it owns (verified by markers/manifest), never touches `~/.android` keys or Android pairings, and leaves unrelated files intact.

---

## Quick start

```bash
# 1. Check the environment (ADB, server, devices, SDK tools)
prootadb doctor

# 2. Pair (first time). On the phone:
#    Settings -> Developer options -> Wireless debugging -> "Pair device with pairing code"
#    Keep the dialog open and note the IP, PAIRING port, and 6-digit code.
prootadb pair
#    Guided prompts:
#      Device IP address [192.168.1.77]: <Enter accepts the detected phone IP on-phone>
#      Pairing port: 45307
#      Pairing code (hidden): ••••••
#    After pairing it offers to connect immediately using the CONNECTION port
#    shown on the main Wireless debugging screen (not the pairing port).

# 3. Or connect explicitly using the connection port from the main screen
prootadb connect 192.168.1.77:45677
prootadb devices

# 4. Install and launch an APK (verified at each step)
prootadb install app-debug.apk
prootadb launch com.example.app

# 5. Collect logs for the app
prootadb logs --package com.example.app --lines 300

# 6. Or let PRootADB build, install, and launch a Gradle project
prootadb deploy --yes

# 7. Give OpenCode the project instructions
prootadb agent init
```

---

## Wireless debugging setup and pairing

### On the Android phone

1. Connect the phone and the computer (or the phone itself, when developing on-device) to the same Wi-Fi network.
2. Enable **Settings → Developer options → Wireless debugging**.
3. For the first connection to this ADB key: tap **Pair device with pairing code**. Keep this dialog open. It shows an **IP address & Port** (the *pairing port*) and a **6-digit pairing code**.
4. The **main Wireless debugging screen** shows a different **IP address & Port** — that is the *connection port*. Pairing port and connection port are **not** the same, and the connection port changes whenever Wireless debugging is toggled or the phone restarts.

### Pairing

```bash
prootadb pair                                   # guided, interactive
prootadb pair 192.168.1.77:45307                # prompts only for the code
prootadb pair --host 192.168.1.77 --port 45307 --code 123456 --json
prootadb pair --host 192.168.1.77 --port 45307 --code 123456 --connect-port 45677 --json
```

- Uses Android's official `adb pair` flow. Pairing and authorization are **never bypassed**.
- Pairing codes are validated (6 digits), passed to ADB as an argument array, registered as a transient secret, and redacted from logs, errors, and JSON output. They are **never written to configuration**.
- In interactive mode, a rejected code can be re-entered up to **3** times (bounded); other failures stop with a targeted hint. In `--json`/non-interactive mode there are no prompts or retries.
- The pairing port is **never saved as the connection address**. Only the host is recorded as paired; the connection address is recorded after a successful `connect`.
- After pairing, PRootADB tries to connect seamlessly:
  - with `--connect-port PORT`, it connects to `host:PORT` immediately;
  - otherwise, if ADB mDNS is supported, it looks for a `_adb-tls-connect._tcp` service on the same host and connects;
  - otherwise, in interactive mode, it prompts once for the connection port shown on the main Wireless debugging screen (Enter skips);
  - in `--json` mode it returns `next_step` with the exact `prootadb connect` command.
- If pairing succeeded but the automatic connection failed, `pair` reports `paired: true`, `connection.connected: false`, a warning, and the `next_step` — it never pretends the device is connected.

### Connecting

```bash
prootadb connect                                # saved devices + mDNS discovery
prootadb connect 192.168.1.77:45677             # explicit connection port
prootadb connect --host 192.168.1.77 --port 45677
prootadb connect --json
```

Behavior:

- Explicit addresses are validated strictly before ADB is called.
- Without an address, candidates are saved device addresses (most recently connected first) followed by mDNS `_adb-tls-connect._tcp` services. If none exist, PRootADB fails with `PAIRING_REQUIRED` and explains the pairing/connection-port workflow (including that mDNS is unavailable when the ADB build lacks it).
- Each candidate gets at most **N attempts** (default 3, configurable with `--attempts` 1–10 or `connect_attempts`), with exponential backoff `0.8s, 1.6s, 4s, ...` capped at `6s`. It never retries indefinitely.
- After `adb connect` reports success, PRootADB verifies the device state in `adb devices`:
  - `device` → success, saved;
  - `unauthorized` → `DEVICE_UNAUTHORIZED`, no retry; ask the user to accept the RSA prompt;
  - `offline` → stale record: `adb disconnect <addr>` (never deleting ADB keys), then bounded retry;
  - not listed → bounded retry, then `CONNECTION_FAILED`.
- `failed to authenticate` → `DEVICE_UNAUTHORIZED` immediately with instructions to toggle Wireless debugging and re-pair (no pointless retries).
- Server failures (`cannot connect to daemon`, etc.) trigger **one** bounded `adb start-server` recovery, unless an external loopback socket is configured.
- When an explicit or saved address fails, mDNS services for the same host are tried as additional candidates (port-change handling). When mDNS is unavailable, the failure hint explains that the port likely changed and how to find the new one.

### Changing ports, Wi-Fi drops, device restarts, stale records

- **Port changes:** if mDNS is available, `prootadb connect` / `reconnect` finds the new port for the same host. If mDNS is not supported (as with the Termux ADB build tested here), read the new port from the main Wireless debugging screen and run `prootadb connect IP:NEW_PORT`; the saved address is updated. This exact scenario happened during real-device testing: port `45677` began refusing connections, PRootADB exhausted 3 bounded attempts with a clear hint, and `connect 192.168.1.77:36495` restored the connection and updated the saved address.
- **Stale offline records:** cleared with `adb disconnect` and retried boundedly. ADB authorization keys are never erased.
- **ADB server failures:** one automatic `start-server` attempt, then `ADB_SERVER_FAILED`.
- **Wi-Fi drops / phone asleep / restart:** reported as bounded `CONNECTION_FAILED` with a hint to check Wi-Fi, the current port, and the phone's state.

### Other connection commands

```bash
prootadb disconnect                 # all wireless devices + saved addresses
prootadb disconnect 192.168.1.77:45677
prootadb reconnect                  # saved + mDNS candidates, bounded recovery
prootadb reconnect 192.168.1.77:45677
prootadb status                     # ADB server, mDNS, devices, saved preferences
prootadb devices                    # table; --json for structured output
```

`disconnect` keeps saved preferences (marking `last_state: "disconnected"`); `forget` is separate:

```bash
prootadb config forget 192.168.1.77
prootadb config forget --all
```

---

## Application management

All device commands accept `--device SERIAL` (or `-s SERIAL`) when more than one device is connected. If multiple authorized devices are present and no serial is chosen, PRootADB fails with `MULTIPLE_DEVICES` — it never silently picks one. A configured `default_device` is honored as an explicit preference.

### `prootadb install APK`

```bash
prootadb install "build/My App-debug.apk" --json
prootadb install app.apk --device 192.168.1.77:36495 --grant --downgrade
```

- Validates the path before touching ADB: exists, regular file, readable, `.apk` extension, non-empty, valid ZIP containing `AndroidManifest.xml`. Filenames with spaces are passed as a single argument.
- Uses `adb install -r` by default (`--no-reinstall` omits `-r`; `--downgrade` adds `-d`; `--grant` adds `-g`). Default timeout 180 s (`--timeout`).
- Parses Android package-manager failures (`Failure [INSTALL_FAILED_…]`) and reports the reason, detail, explanation, and an actionable hint. Examples: `INSTALL_FAILED_UPDATE_INCOMPATIBLE` (different signing key → uninstall first), `INSTALL_FAILED_VERSION_DOWNGRADE` (`--downgrade`), `INSTALL_FAILED_INSUFFICIENT_STORAGE`, `INSTALL_FAILED_USER_RESTRICTED`, `INSTALL_PARSE_FAILED_*`.
- Verifies installation with `pm path <package>` when the package name is known (from APK inspection). If inspection tools are unavailable, it warns and reports `verified: false`, `verification: "adb_output"` instead of claiming full verification.
- Preserves the ADB exit code in `adb_exit_code` / `error.details.adb_exit_code`.

### `prootadb uninstall PACKAGE`

```bash
prootadb uninstall com.example.app --json
prootadb uninstall com.example.app --keep-data
```

- Validates the package name strictly (no shell metacharacters or whitespace).
- Parses `Success` / `Failure [DELETE_FAILED_…]`; `not installed` maps to `PACKAGE_NOT_FOUND`.
- Verifies removal with `pm path`; if the package is still present it fails with `UNINSTALL_FAILED`.

### `prootadb launch PACKAGE`

```bash
prootadb launch com.example.app --json
prootadb launch com.example.app --activity .MainActivity
```

- Resolves the launcher activity with `cmd package resolve-activity --brief` unless `--activity` is given. Component syntax is validated (`PACKAGE/.Activity`, `PACKAGE/full.Class`, `.Activity`, or a simple class name).
- Runs `am start -W -n COMPONENT` and requires `Status: ok` with no error/exception output.
- **Runtime verification:** waits briefly, then checks `pidof PACKAGE`; if empty, checks `dumpsys activity activities` for a resumed activity containing the package. If neither is present, launch fails with `LAUNCH_FAILED`, `verified_runtime: false`, and a hint to run `prootadb logs --package PACKAGE`.
- This matters in practice: during development of this tool, a test APK printed `Status: ok` but crashed with `ClassNotFoundException` because its manifest activity class did not exist in the DEX. PRootADB refused to report success and the crash buffer exposed the exact error.

### `prootadb stop PACKAGE` / `prootadb restart PACKAGE`

- `stop` runs `am force-stop` and verifies the process is gone (`pidof`); otherwise `STOP_FAILED`.
- `restart` = verified stop + verified launch.

### `prootadb packages`

```bash
prootadb packages --json                  # third-party packages
prootadb packages --all --filter example  # all packages containing "example"
```

### `prootadb info PACKAGE`

```bash
prootadb info com.example.app --json
```

Parses `dumpsys package` into: `version_name`, `version_code`, `min_sdk`, `target_sdk`, `first_install_time`, `last_update_time`, `installer`, `code_path`, `data_dir`, `enabled` (`true`/`false`/`null` when the package is in Android's default enabled state), and `granted_permissions`.

### `prootadb logs`

```bash
prootadb logs --package com.example.app --lines 300 --json
prootadb logs --package com.example.app --level E --tag AndroidRuntime --json
prootadb logs --package com.example.app --follow          # interactive streaming
prootadb logs --clear --json                              # clear logcat buffers
```

- Bounded dump mode (`-d -t N`, default 200 lines) is safe for agents and JSON.
- With `--package`: if the app is running, logs are filtered by its PID (`logcat --pid=<pid>`), falling back to client-side package text filtering on older logcat builds. If the app is **not** running, matching lines from logcat's dedicated **crash buffer** are included first, then package-matching main-buffer lines — this is how startup crashes become visible.
- `--level` (`V D I W E F S`) and `--tag` build a logcat filter spec.
- `--clear` clears the buffers and exits.
- `--follow` streams to stdout until Ctrl-C/SIGINT, then terminates the ADB child cleanly. It is rejected with `--json` (`INVALID_ARGUMENT`) because streaming cannot produce one JSON document; use bounded `--lines N --json` instead.

---

## APK inspection

```bash
prootadb inspect app.apk
prootadb inspect app.apk --json
```

Reports: package name, version name, version code, minimum SDK, target SDK, application label, launchable activity, signing certificate information, and which tool produced the metadata.

- Metadata sources, in order: `aapt2 dump badging`, `aapt dump badging`, then `apkanalyzer` (Java) as a PRoot-friendly fallback. Signing information comes from `apksigner verify --print-certs --verbose` (DN, SHA-256/SHA-1/MD5 certificate digests, key algorithm/size, v1/v2/v3/v3.1/v3.2/v4 schemes, verification result). Both older `Signer #N …` and build-tools 37+ `V3.x Signer: …` output formats are parsed; Java warnings are kept in `signing.warnings` separate from `signing.errors`.
- On PRoot, Android-linked `aapt2`/`aapt` binaries from the SDK are probed, rejected with a clear reason if they cannot execute, and a working Termux `aapt2` wrapper or `apkanalyzer` is used instead.
- Nothing is fabricated: unavailable values are `null`; missing `apksigner` yields `signing.available: false` and `missing_dependencies: ["apksigner"]`; if no metadata tool at all is available the command fails with `MISSING_DEPENDENCY` listing what to install.

Example (real output for the test fixture):

```json
{
  "success": true,
  "operation": "inspect",
  "apk": {
    "package_name": "com.example.prootadb.demo",
    "version_name": "1.2.3",
    "version_code": 7,
    "min_sdk": 24,
    "target_sdk": 34,
    "application_label": "Hello PRoot",
    "launchable_activity": "com.example.prootadb.demo.MainActivity",
    "signing": {
      "available": true,
      "verified": true,
      "schemes": {"v1": false, "v2": true, "v3": true, "v3.1": false, "v4": false},
      "signers": [{"index": 1, "dn": "C=US, O=Android, CN=Android Debug", "sha256": "fdd7…5c44", "key_algorithm": "RSA", "key_size": 2048}]
    },
    "metadata_tool": "aapt2",
    "missing_dependencies": [],
    "warnings": []
  },
  "error": null
}
```

---

## Build and deploy

```bash
prootadb deploy --yes                       # debug variant, build + install + launch
prootadb deploy --yes --json
prootadb deploy --yes --variant release
prootadb deploy --yes --module app
prootadb deploy --yes --no-launch
prootadb deploy --yes --gradle-arg --stacktrace
```

Workflow:

1. Detects the Gradle Android project (`settings.gradle(.kts)` / `build.gradle(.kts)`, `gradlew`, `gradle/wrapper/gradle-wrapper.jar`).
2. Finds modules from `include` statements and selects the module applying `com.android.application`. Multiple app modules require `--module` (`AMBIGUOUS_MODULE`).
3. Selects a single authorized device (fail-fast before building).
4. **Requires explicit confirmation** because Gradle builds execute project code: `--yes` for non-interactive/JSON use, or an interactive `y/N` prompt. Without it: `CONFIRMATION_REQUIRED` and nothing is executed.
5. Runs `./gradlew :<module>:assemble<CapVariant> --console=plain [extra args]` with `ANDROID_HOME`/`ANDROID_SDK_ROOT` set to the detected SDK and `JAVA_HOME` derived from the detected Java, capturing output to a private log file (`~/.local/state/prootadb/logs/deploy-*.log`).
6. On failure/timeout: `BUILD_FAILED` with exit code, timed-out flag, output tail, and log path. Build output tails go to stderr (never JSON stdout).
7. Locates the freshly built APK under `<module>/build/outputs/apk/**`, matching the variant tokens (for example `freeDebug` → `free/debug/...`), excluding test and unsigned APKs. Stale APKs older than the build start are rejected; multiple matching APKs → `MULTIPLE_APKS`; none → `APK_NOT_FOUND`.
8. Inspects the APK, then installs it (verified with `pm path`), then launches it (runtime verified) unless `--no-launch`.
9. Reports stages independently: `stages.build`, `stages.install`, `stages.launch` (`ok` / `skipped`), with failure details from later stages preserving earlier stage results.

**Honesty note:** the build → install → launch pipeline was verified on the real device using a harness `gradlew` (a stub wrapper that emits the test APK); a real Gradle distribution/Android Gradle Plugin build was not available in the offline test environment. See “Verification status”.

---

## OpenCode integration

PRootADB ships two layers of OpenCode instructions:

1. **This repository's [`AGENTS.md`](AGENTS.md)** — complete reference for agents working on or with PRootADB: commands, installation, device rules, build/deploy/debug workflows, error handling, JSON contracts, security restrictions.
2. **`prootadb agent init`** — installs a managed PRootADB section into *your Android project's* `AGENTS.md`:

```bash
cd /path/to/android/project
prootadb agent init        # create AGENTS.md or append/refresh the managed section
prootadb agent status      # exists? integrated? up to date? other content present?
prootadb agent remove      # remove only the managed section
```

Safety properties:

- Existing `AGENTS.md` content is **always preserved**. The PRootADB section is delimited by `<!-- PROOTADB:BEGIN -->` and `<!-- PROOTADB:END -->`.
- Re-running `agent init` refreshes the section in place (idempotent) without touching surrounding instructions.
- `agent remove` deletes only the managed section; if the file becomes empty it is removed, otherwise the remaining instructions are kept.
- Symlinks and non-regular files are refused (`UNSAFE_PATH`); malformed/incomplete markers are reported (`AGENTS_MALFORMED`) rather than overwritten; atomic writes preserve file permissions.
- `--path DIR_OR_FILE` targets another project or a custom instruction file.

The agent workflow documented in the managed section:

1. Detect the Android project.
2. Run `prootadb doctor --json`.
3. Identify an authorized device (`prootadb devices --json` / `connect`).
4. Build the application (`prootadb deploy --yes --json` or `./gradlew`).
5. Install the application (included in deploy, or `prootadb install`).
6. Launch the application (included in deploy, or `prootadb launch` — runtime verified).
7. Collect relevant logs (`prootadb logs --package PKG --lines 300 --json`).
8. Identify application errors.
9. Modify project code when authorized.
10. Rebuild and retest. **Never claim an app works just because its APK installed — require runtime verification.**

See [`examples/opencode_integration.md`](examples/opencode_integration.md) and [`examples/android_workflow.md`](examples/android_workflow.md).

---

## CLI reference

```
prootadb [GLOBAL OPTIONS] COMMAND [ARGS]
```

Global options (accepted before or after the subcommand):

| Option | Description |
| --- | --- |
| `--version` | Print `PRootADB 1.0.0 — created by Roman-AI-Labs` |
| `--json` | Emit exactly one JSON document to stdout; progress to stderr |
| `-v`, `--verbose` | Increase stderr diagnostics (`-vv` = debug); also written to the private log file |
| `-q`, `--quiet` | Suppress progress messages on stderr |
| `--no-color` | Disable colored human output (also honors `NO_COLOR`) |
| `--config PATH` | Alternate configuration file (default `~/.config/prootadb/config.json`) |
| `--adb PATH` | Explicit ADB executable (must be runnable) |
| `--sdk-root PATH` | Explicit Android SDK root |
| `--server-socket SOCKET` | Loopback-only ADB server socket (`tcp:127.0.0.1:5037`, `tcp:localhost:5037`, `tcp:[::1]:5037`) |
| `-s`, `--device SERIAL` | Target device serial (required when multiple devices are authorized) |
| `--timeout SECONDS` | Operation timeout (defaults: connect 10, pair 35, install 180, deploy 1800, etc.) |
| `--log-file PATH` | Diagnostic log file (default `~/.local/state/prootadb/logs/prootadb.log`) |
| `--no-log` | Disable the diagnostic log file |

Environment variables: `PROOTADB_ADB`, `PROOTADB_SDK_ROOT`, `PROOTADB_CONFIG`, `PROOTADB_NO_LOG`, `PROOTADB_AAPT2`, `PROOTADB_AAPT`, `PROOTADB_APKANALYZER`, `PROOTADB_APKSIGNER`, `PROOTADB_PYTHON`, `PROOTADB_INSTALL_DIR`, `PROOTADB_BIN_DIR`, `ADB_SERVER_SOCKET` (loopback only), `NO_COLOR`.

| Command | Summary |
| --- | --- |
| `doctor` | Environment, architecture, ADB, server, mDNS, devices, SDK/tools, checks, recommendations |
| `pair [HOST:PAIRING_PORT]` | Official pairing-code pairing; `--host --port --code --connect-port --no-auto-connect` |
| `connect [HOST:PORT]` | Connect via explicit address, saved devices, or mDNS; `--host --port --attempts --no-mdns` |
| `disconnect [HOST:PORT]` | Disconnect one or all wireless devices (keeps saved preferences) |
| `reconnect [HOST:PORT]` | Reconnect saved/discovered devices with bounded recovery; `--attempts` |
| `status` | ADB server, version, mDNS, devices, saved preferences |
| `devices` | List connected devices and states |
| `install APK` | Validate, install, and verify an APK; `--grant --downgrade --no-reinstall` |
| `uninstall PACKAGE` | Uninstall and verify; `--keep-data` |
| `launch PACKAGE` | Launch with runtime verification; `--activity COMPONENT` |
| `stop PACKAGE` | Force-stop and verify |
| `restart PACKAGE` | Verified stop + launch; `--activity COMPONENT` |
| `packages` | List packages; `--all --third-party --filter TEXT` |
| `info PACKAGE` | Package details from `dumpsys package` |
| `logs` | Bounded/streamed logs; `--package --lines N --follow --level --tag --clear` |
| `inspect APK` | APK metadata + signing certificate |
| `deploy` | Gradle build + install + launch; `--project --module --variant --no-launch --yes --gradle-arg` |
| `agent init\|status\|remove` | Managed OpenCode section in `AGENTS.md`; `--path` |
| `config path\|show\|get\|set\|forget\|reset` | Configuration and saved device preferences |

`prootadb config` keys: `adb_path`, `adb_server_socket`, `sdk_root`, `default_device`, `connect_attempts` (1–10), `connect_timeout` (1–120 s). `config reset --yes` keeps a private `config.json.bak` backup; `config forget` only removes saved device preferences (never ADB keys).

---

## JSON API reference

Every command supports `--json`. The contract is stable across commands:

- **stdout:** exactly one JSON document, UTF-8, pretty-printed with 2-space indentation.
- **stderr:** progress, warnings, prompts, diagnostics, build tails. Never parse stderr as the result.
- **Success:** `{"success": true, "operation": "<command>", ...fields..., "error": null}`
- **Failure:** `{"success": false, "operation": "<command>", "error": {"code": "...", "message": "...", "details": {...}, "hint": "..."}}` (`details` and `hint` are omitted only when empty).
- Usage errors with `--json` also produce a JSON error envelope (`operation: "cli"`, `code: "INVALID_ARGUMENT"`) and exit code 2.
- `operation` is the command name; for nested commands it is `agent.init`, `agent.status`, `agent.remove`, `config.path`, `config.show`, `config.get`, `config.set`, `config.forget`, `config.reset`.

### Stable error codes and exit codes

| Error code | Exit | Meaning |
| --- | --- | --- |
| — (success) | 0 | Operation succeeded |
| `GENERAL_ERROR` | 1 | Unexpected internal error |
| `INVALID_ARGUMENT` | 2 | Bad flags, address, package name, component, variant, or path format |
| `ADB_NOT_FOUND` | 3 | No runnable ADB executable (or explicit ADB is broken) |
| `ADB_SERVER_FAILED` | 4 | ADB server unreachable after one bounded restart |
| `UNSUPPORTED_ENVIRONMENT` | 5 | Environment cannot support the operation |
| `DEVICE_NOT_FOUND` | 6 | No authorized device / requested serial absent |
| `DEVICE_UNAUTHORIZED` | 7 | Device unauthorized or ADB authentication failed; user must accept RSA prompt or re-pair |
| `DEVICE_OFFLINE` | 8 | Device present but offline/authorizing |
| `MULTIPLE_DEVICES` | 9 | More than one authorized device; pass `--device SERIAL` |
| `PAIRING_REQUIRED` | 10 | No saved/mDNS devices; user must pair/connect |
| `PAIRING_FAILED` | 11 | Pairing code rejected, pairing port unreachable, or session dropped |
| `CONNECTION_FAILED` | 12 | Bounded connection attempts exhausted |
| `APK_NOT_FOUND` | 13 | APK path missing (or no APK produced for variant) |
| `APK_INVALID` | 14 | Not a valid APK/ZIP with manifest, wrong extension, empty |
| `INSTALL_FAILED` | 15 | Package manager failure, timeout, missing `Success`, or verification failure |
| `UNINSTALL_FAILED` | 16 | Package manager refused removal or package still present |
| `PACKAGE_NOT_FOUND` | 17 | Package not installed |
| `LAUNCH_FAILED` | 18 | Activity failed to start, or started but process not running (startup crash) |
| `LOGS_FAILED` | 19 | logcat failed or timed out |
| `BUILD_FAILED` | 20 | Gradle failed/timed out, no fresh APK, only unsigned APK, invalid APK |
| `UNSUPPORTED_PROJECT` | 21 | Not a Gradle Android project, missing wrapper/module |
| `CONFIRMATION_REQUIRED` | 22 | Gradle execution or config reset needs `--yes` / interactive confirmation |
| `MISSING_DEPENDENCY` | 23 | Required tool missing (for example no aapt2/aapt/apkanalyzer) |
| `INSPECTION_FAILED` | 24 | Metadata tools present but could not parse the APK |
| `PERMISSION_DENIED` | 25 | File/executable permission problem |
| `UNSAFE_PATH` | 26 | Refused to write through symlink / non-regular file |
| `CONFIG_ERROR` | 27 | Corrupt or unsafe configuration |
| `TIMEOUT` | 28 | Generic timeout |
| `UNSAFE_SERVER_SOCKET` | 29 | Non-loopback `ADB_SERVER_SOCKET` rejected |
| `STOP_FAILED` | 30 | `am force-stop` failed or process still running |
| `AMBIGUOUS_MODULE` | 31 | Multiple app modules; pass `--module NAME` |
| `MULTIPLE_APKS` | 32 | Multiple APKs produced for the variant |
| `AGENTS_MALFORMED` | 33 | Incomplete PRootADB markers in `AGENTS.md` |
| `PACKAGE_LIST_FAILED` | 34 | `pm list packages` failed |
| `INFO_FAILED` | 35 | `dumpsys package` failed |
| `INTERRUPTED` | 130 | Interrupted (Ctrl-C) |

### Command payloads

| Command | Top-level fields (besides `success`, `operation`, `error`) |
| --- | --- |
| `doctor` | `status` (`ok`/`degraded`/`unusable`), `version`, `environment`, `architecture{mode,description,server_socket}`, `adb{found,path,source,version,version_line,candidates[],error?}`, `server{running,error,started_by_doctor,version,server_socket}`, `mdns{supported,message}`, `devices[]`, `saved_devices[]`, `sdk{sdk_root,android_jar,metadata_tool,inspect_available,tools{...}}`, `checks[{name,status,message}]`, `recommendations[]` |
| `pair` | `paired`, `host`, `pairing_port`, `pairing_address`, `guid`, `message`, `adb_exit_code`, `connection` (object or `null`), `next_step`, `warnings[]` |
| `connect` | `connected`, `address`, `host`, `port`, `state`, `attempts`, `duration_seconds`, `message`, `discovered_by` (`explicit`/`saved`/`mdns`), `warnings[]` |
| `disconnect` | `disconnected[]`, `not_connected[]`, `results[{address,disconnected,message}]`, `message` |
| `reconnect` | explicit: connect fields + `reconnected: true`; saved/mDNS: `reconnected[]`, `failed[]`, `message` |
| `status` | `adb{path,version,version_error,server_socket}`, `server{running,error}`, `mdns{supported,message,services[]}`, `devices[]`, `wireless_devices[]`, `saved_devices[]`, `connected` |
| `devices` | `devices[{serial,state,transport,model,product,device,usb,transport_id}]`, `count` |
| `install` | `apk`, `package_name`, `device`, `installed`, `verified`, `verification` (`pm_path`/`adb_output`), `replaced`, `adb_exit_code`, `message`, `warnings[]` |
| `uninstall` | `package`, `device`, `uninstalled`, `verified`, `keep_data`, `adb_exit_code`, `message` |
| `launch` | `package`, `device`, `component`, `launched`, `running`, `verified_runtime`, `pid`, `pids[]`, `resumed_activity_verified`, `message` |
| `stop` | `package`, `device`, `stopped`, `verified`, `message` |
| `restart` | `package`, `device`, `restarted`, `stop{...}`, `launch{...}`, `message` |
| `packages` | `device`, `packages[]`, `count`, `filter{third_party_only,substring}` |
| `info` | `package`, `device`, `version_name`, `version_code`, `min_sdk`, `target_sdk`, `first_install_time`, `last_update_time`, `installer`, `code_path`, `data_dir`, `enabled`, `granted_permissions[]` |
| `logs` | `device`, `package`, `pid`, `filter` (`pid`/`package_text`/`none`), `buffers[]`, `follow`, `level`, `tag`, `line_count`, `lines[]`, `text` (clear: `cleared`, `message`) |
| `inspect` | `apk{path,file_size,package_name,version_name,version_code,min_sdk,target_sdk,application_label,launchable_activity,signing{available,verified,schemes,signers[],errors[],warnings[],reason?,tool?},metadata_tool,missing_dependencies[],warnings[]}` |
| `deploy` | `project{dir,module,variant,task,wrapper,settings_file}`, `device`, `build{success,task,exit_code,timed_out,duration_seconds,apk,log_file,output_tail?}`, `apk{package_name,version_name,version_code,min_sdk,target_sdk,application_label,launchable_activity,signing_verified}`, `install{...}`, `launch{...}` or `null`, `stages{build,install,launch}`, `message` |
| `agent.*` | `path`, `created`, `updated`, `changed`, `preserved_existing`, `integrated`, `up_to_date`, `exists`, `has_other_content`, `malformed`, `removed`, `file_deleted`, `message` |
| `config.*` | `path`, `config`, `key`, `value`, `removed[]`, `remaining[]`, `backup`, `message` |

On failure of multi-stage commands (`deploy`), `error.details` carries completed stage data (`build`, `install`) so callers can tell exactly how far the operation got.

---

## Troubleshooting (successful and failed workflows)

| Symptom / error code | Cause | Fix |
| --- | --- | --- |
| `ADB_NOT_FOUND` | No runnable `adb`; SDK `adb` is an incompatible ELF inside PRoot | `pkg install android-tools` in Termux (its `adb` runs inside PRoot), `apt install adb`, or set `PROOTADB_ADB` / `--adb`. Check `prootadb doctor`. |
| `PAIRING_REQUIRED` | No saved/mDNS devices | Enable Wireless debugging, run `prootadb pair` (first time), then `prootadb connect IP:CONNECTION_PORT`. |
| `PAIRING_FAILED` with “code was rejected” | Wrong or stale 6-digit code, or dialog closed | Reopen “Pair device with pairing code” and enter the fresh code promptly. Interactive mode allows up to 3 attempts. |
| `PAIRING_FAILED` with “Could not reach the pairing port” | Pairing dialog closed, wrong port, or **connection port used instead of pairing port** | Keep the pairing dialog open; use the pairing dialog's port (not the main Wireless debugging port). |
| Pairing succeeds, connect fails / `CONNECTION_FAILED` (refused) | Connection port is different from pairing port; port changed after toggling Wireless debugging/restart; phone asleep; different network | Read the current IP & port on the **main** Wireless debugging screen and run `prootadb connect IP:PORT`. PRootADB already retried boundedly (3 attempts, exponential backoff) and its hint explains the port change. |
| `DEVICE_UNAUTHORIZED` | RSA prompt not accepted, or ADB key no longer trusted | Unlock the phone and tap Allow. If authentication failed, toggle Wireless debugging off/on and pair again. PRootADB never bypasses authorization. |
| `MULTIPLE_DEVICES` | Several authorized devices | Pass `--device SERIAL` (see `prootadb devices --json`). |
| `DEVICE_OFFLINE` / stale offline records | Old wireless transport record | PRootADB disconnects stale records and retries during `connect`; otherwise run `prootadb reconnect`. |
| `INSTALL_FAILED` `INSTALL_FAILED_UPDATE_INCOMPATIBLE` | Existing app signed with another key | `prootadb uninstall PACKAGE`, then install again. |
| `INSTALL_FAILED` `INSTALL_FAILED_VERSION_DOWNGRADE` | Older version over newer | `prootadb install app.apk --downgrade` or uninstall first. |
| `INSTALL_FAILED` timeout | Slow wireless link / large APK | Retry with `--timeout 300` (or more) and a stable connection. |
| `INSTALL_FAILED` “reported success but … not installed” | Package manager rolled back or removed the app | Retry; check `prootadb info PACKAGE`; inspect ADB output in `error.details`. |
| `LAUNCH_FAILED` with `Status: ok` but no running process | The app crashed on startup (real example: manifest activity missing from DEX) | Run `prootadb logs --package PACKAGE --lines 300 --json` — the crash buffer shows the exception. Fix code/APK, rebuild, reinstall, relaunch. |
| `LAUNCH_FAILED` “Could not resolve a launchable activity” | No MAIN/LAUNCHER activity or wrong package | Pass `--activity PACKAGE/.Activity`; verify the manifest. |
| `MISSING_DEPENDENCY` (inspect/deploy) | No `aapt2`, `aapt`, or `apkanalyzer` | Install SDK build-tools/cmdline-tools, or provide a working aapt2 (on PRoot a Termux aapt2 wrapper via `PROOTADB_AAPT2`), or install Java for `apkanalyzer`. `prootadb doctor` lists rejected candidates and reasons. |
| `apksigner` missing | No build-tools/apksigner or Java | Install Android SDK build-tools and Java; `inspect` still returns metadata with `signing.available: false`. |
| `UNSUPPORTED_PROJECT` / `AMBIGUOUS_MODULE` | Not a Gradle Android project, missing `gradlew`/wrapper JAR, no app module, multiple app modules | Run from the project root or pass `--project`, generate the Gradle wrapper, pass `--module NAME`. |
| `CONFIRMATION_REQUIRED` | `deploy` run non-interactively without `--yes`, or `config reset` without `--yes` | Review the project's Gradle scripts and re-run with `--yes` (or run interactively and confirm). |
| `BUILD_FAILED` | Gradle error, timeout, stale/unsigned/missing APK | Read `error.details.build.output_tail` and `log_file`; fix the project; do not retry blindly. |
| `MULTIPLE_APKS` | Variant produced several APKs (splits/flavors) | Install the desired APK explicitly with `prootadb install PATH`. |
| `UNSAFE_SERVER_SOCKET` | `ADB_SERVER_SOCKET`/`--server-socket` is not loopback | Use `tcp:127.0.0.1:5037`, `tcp:localhost:5037`, or `tcp:[::1]:5037`. Never expose ADB publicly. |
| `CONFIG_ERROR` | Corrupt config JSON or symlink config | Fix the file or `prootadb config reset --yes` (keeps `config.json.bak`). |
| `AGENTS_MALFORMED` | `AGENTS.md` has one PRootADB marker without the other | Repair/remove the marker lines manually, then rerun `prootadb agent init`. |
| `logs --follow --json` rejected | Streaming cannot be one JSON document | Use `prootadb logs --package PACKAGE --lines 300 --json`. |
| `prootadb: command not found` after install | Launcher directory not on `PATH` in the current shell | Restart the shell, or `export PATH="$HOME/.local/bin:$PATH"` (installer prints the exact path). |

---

## Security considerations

- **No bypassing Android security.** PRootADB uses Android's official pairing-code flow and device authorization. It never disables security features, never forges authorization, and never offers a “skip pairing” path.
- **Pairing codes are transient secrets.** They are validated, passed to `adb pair` as an argument, registered for redaction, and unregistered afterwards. They are never stored in configuration, never logged to console or file, and masked in ADB output/errors even if ADB echoes them.
- **No shell injection.** Every subprocess uses argument arrays (`shell=False`). Hosts, ports, pairing codes, package names, activity components, log tags, and Gradle arguments are validated before use. APK paths are passed as single arguments (spaces preserved).
- **ADB server exposure.** Only loopback `ADB_SERVER_SOCKET` values are accepted; non-loopback values fail with `UNSAFE_SERVER_SOCKET`. PRootADB never starts ADB with `-a` and never binds a public interface.
- **Gradle build trust.** `deploy` refuses to execute project Gradle scripts without `--yes` or an interactive confirmation.
- **Private configuration.** `~/.config/prootadb/` is `0700` and `config.json` is `0600`, written atomically via a temp file and `os.replace`; writes through symlinks are refused. The device table whitelists fields and strips anything else (including any accidentally present `pairing_code`).
- **Log files** are created `0600` under `~/.local/state/prootadb/logs/`.
- **Removing preferences never touches ADB keys.** `config forget`, `config reset`, and `uninstall` do not delete `~/.android/adbkey` or device-side pairings.
- **No elevated privileges.** Installation is user-writable; no `sudo` or root is required.
- **`AGENTS.md` safety.** Existing content is preserved; symlinks/non-regular files are refused; writes are atomic and preserve permissions.
- **Honest failure reporting.** Install and launch are verified independently; missing metadata is `null` with warnings rather than fabricated.

---

## Known limitations

- **Real Gradle build not verified in this release** (see Verification status); `deploy` pipeline was verified with a harness wrapper. Real-world AGP/Gradle behavior may surface project-specific quirks (daemon memory on-device, wrapper downloads, JDK version requirements). `ANDROID_HOME`, `ANDROID_SDK_ROOT`, and `JAVA_HOME` are injected, and build logs are captured for diagnosis.
- **mDNS discovery is unavailable on the tested ADB build** (`37.0.1-android-tools`). When the connection port changes, the new port must be supplied explicitly unless your ADB build supports mDNS.
- **Architecture B (Termux-hosted server)** is supported via loopback `ADB_SERVER_SOCKET` but was not exercised against a live Termux-hosted server in this environment.
- **Single APK installs only.** Split APK sets (`.apks`/`.xapk`) and `install-multiple` are not supported; `MULTIPLE_APKS` build outputs must be installed individually.
- **No USB-specific management.** USB devices are shown and usable through ADB when present, but wireless debugging is the focus and USB was not verified on hardware.
- **No interactive TUI.** Pairing prompts and `logs --follow` are line-oriented; everything else is automation-friendly.
- **`logs --follow` requires a human terminal.** It is intentionally rejected with `--json`.
- **Same-device testing.** Real-device validation connected the phone to its own Wireless debugging port (real TLS pairing and authorization); phone↔laptop wireless pairing was not separately tested.
- **Android < 11 cannot use wireless pairing codes** (Android platform limitation). Older devices can still use `prootadb connect` if wireless ADB is enabled by other means.
- **Python 3.10+ required**; Ubuntu 24.04's Python 3.12 is tested. Older Python versions are not supported.
- **Linux/Android only.** No Windows or macOS support.
- **Log redaction scope.** Registered secrets (pairing codes) are redacted from PRootADB logs and command echoes; ADB's own server log (`/tmp/adb.*.log`) is outside PRootADB's control, though modern ADB does not log pairing codes there.

---

## Development and testing

```bash
python3 -m unittest discover -s tests -v       # unit + script tests (standard library only)
python3 -m compileall -q prootadb
python3 -m prootadb --version
```

Opt-in real-device tests (require an already paired/authorized device; they install and uninstall the fixture APK):

```bash
PROOTADB_REAL_DEVICE=1 \
PROOTADB_REAL_APK=tests/fixtures/sample.apk \
PROOTADB_REAL_PACKAGE=com.example.prootadb.demo \
python3 -m unittest tests.test_real_device -v
```

Test modules:

| Module | Coverage |
| --- | --- |
| `test_cli.py` | Argument parsing, `--json` before/after subcommand, JSON envelopes, exit codes, stdout/stderr separation, interrupt handling |
| `test_environment.py` | Termux/PRoot/Android/Ubuntu detection, SDK discovery, tool probing with broken loaders, ADB discovery order, explicit ADB failures, subprocess argument boundaries, timeouts, redaction |
| `test_pairing.py` | Code/port/host validation, command construction, success/failure classification, interactive prompts and bounded retries, pairing port vs connection port, no code in config/logs/output |
| `test_connection.py` | Classification, success, unauthorized/auth failure (no retry), bounded retries + exponential backoff, stale offline handling, server recovery once, external socket behavior, saved/mDNS candidates, port-change recovery, disconnect/reconnect/status |
| `test_devices.py` | `adb devices -l` parsing, transport detection, selection rules, server retry |
| `test_config.py` | Defaults, round-trip, private permissions, corruption, validation, secret stripping, symlink refusal, device bookkeeping, reset/backup, CLI config commands |
| `test_install.py` | APK path validation (spaces, invalid ZIP, missing manifest), install flags, failure parsing, timeouts, `pm path` verification, ambiguous/unauthorized devices, uninstall, launch runtime verification, stop/restart, packages, info, logs (PID, crash buffer, fallback, follow) |
| `test_inspect.py` | aapt2/apksigner parsers (old and build-tools 37+ signer formats), real fixture with real tools, apkanalyzer fallback, missing tools, CLI JSON |
| `test_diagnostics.py` | Doctor structure, missing ADB, unauthorized/offline devices, server recovery, mDNS, Architecture A/B, non-loopback socket rejection, optional tool warnings, corrupt config, human renderer, CLI JSON |
| `test_agent.py` | AGENTS.md init/status/remove, preservation, idempotency, refresh, malformed markers, symlink refusal, path resolution, permissions, CLI JSON, required template/root instructions |
| `test_security.py` | No `shell=True`/`os.system`/`eval`, pairing code never in config/logs/output (success and echoed-error paths), loopback socket validation, injection string rejection, argument-array execution, symlink refusal, Gradle confirmation gate |
| `test_deploy.py` | Project/module detection, settings parsing, wrapper checks, APK discovery (variants, tests, unsigned, stale, multiple), confirmation, build timeout/failure, install/launch stage preservation, CLI JSON |
| `test_installer_script.py` | Sandboxed `install.sh`/`uninstall.sh`: clean install, launcher from any directory, `--version`/`--help`/`doctor --json`, config preservation, upgrade, purge, refusal to overwrite unrelated files |
| `test_real_device.py` | Opt-in real-device checks (skipped unless `PROOTADB_REAL_DEVICE=1`) |

Test fixture: `tests/fixtures/sample.apk` is a tiny real debug APK (`com.example.prootadb.demo`, version 1.2.3 / code 7, minSdk 24, targetSdk 34, label “Hello PRoot”, `MainActivity` logging `PRootADB-Demo: MainActivity created`), built for testing `inspect`, `install`, `launch`, `logs`, and `deploy`.

**Recorded results for this release (see `DEVELOPMENT_PROGRESS.md` for details):**

- `python3 -m unittest discover -s tests -v` → 296 tests, 293 passed, 3 skipped (real-device tests).
- Real-device run with `PROOTADB_REAL_DEVICE=1` → 3 passed on Samsung SM-S901W (Android 16) over Wireless debugging.
- GitHub Actions CI (`tests` workflow) → 4/4 jobs passed on Python 3.10–3.13.

---

## Project structure

```
prootadb/
├── pyproject.toml            # packaging metadata, console script, zero dependencies
├── README.md                 # this file
├── AGENTS.md                 # OpenCode / agent instructions for this repository
├── DEVELOPMENT_PROGRESS.md   # completed features, test results, limitations, remaining tasks
├── LICENSE                   # MIT (Roman-AI-Labs)
├── prootadb/
│   ├── __init__.py           # version, author, brand
│   ├── __main__.py           # python -m prootadb
│   ├── cli.py                # argparse CLI, dispatch, human/JSON rendering
│   ├── config.py             # private config, saved device preferences, validation
│   ├── environment.py        # Termux / PRoot / Android / distro detection
│   ├── netutil.py            # host/port/loopback socket validation, local IP detection
│   ├── errors.py             # stable error codes and exit codes
│   ├── output.py             # JSON envelopes and human output separation
│   ├── logging.py            # stderr/file logging with secret redaction
│   ├── adb.py                # ADB discovery, probing, safe subprocess wrapper
│   ├── devices.py            # device parsing and selection rules
│   ├── pairing.py            # official pairing-code workflow, classification, prompts
│   ├── connection.py         # connect/disconnect/reconnect/status, bounded recovery
│   ├── toolchain.py          # SDK/tool discovery with lazy executable probing
│   ├── apkfile.py            # APK path/zip validation
│   ├── inspector.py          # APK metadata + signing inspection
│   ├── installer.py          # install/uninstall with verification
│   ├── applications.py       # launch/stop/restart/packages/info/logs
│   ├── deploy.py             # Gradle build-and-deploy workflow
│   ├── agent.py              # managed AGENTS.md integration
│   ├── diagnostics.py        # doctor
│   └── templates/agents_section.md
├── scripts/
│   ├── install.sh
│   └── uninstall.sh
├── examples/
│   ├── android_workflow.md
│   └── opencode_integration.md
├── tests/                    # unittest suite + fixtures/sample.apk
└── .github/workflows/tests.yml
```

---

## License and credits

MIT License — see [`LICENSE`](LICENSE). Copyright (c) 2026 **Roman-AI-Labs**.

PRootADB is an independent open-source project. It relies on Android's official ADB and Wireless debugging mechanisms and does not bypass Android security. Android is a trademark of Google LLC.
