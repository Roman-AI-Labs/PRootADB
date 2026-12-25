# AGENTS.md — PRootADB (created by Roman-AI-Labs)

This repository contains **PRootADB**, an Android wireless debugging bridge built for **OpenCode** and other AI coding agents working inside Termux/PRoot (Ubuntu) or standard Linux. It lets an agent build, install, launch, inspect, test, and debug Android APKs from a Linux terminal without manually driving `adb`.

If you are an OpenCode agent working in an **Android application project** (not this repository), run `prootadb agent init` in that project to add the managed PRootADB section to its `AGENTS.md`. That command preserves all existing instructions and inserts a clearly marked, removable section (`<!-- PROOTADB:BEGIN -->` … `<!-- PROOTADB:END -->`). Use `prootadb agent status` to check it and `prootadb agent remove` to remove only that section.

---

## Available commands

Run commands through your terminal tool. Prefer `--json` whenever you need to parse the result.

| Task | Command |
| --- | --- |
| Version / help | `prootadb --version` · `prootadb --help` |
| Environment diagnostics | `prootadb doctor --json` |
| Pair a phone (official pairing code) | `prootadb pair --host IP --port PAIRING_PORT --code CODE --json` |
| Guided interactive pairing | `prootadb pair` |
| Connect (saved devices / mDNS) | `prootadb connect --json` |
| Connect (explicit address) | `prootadb connect IP:CONNECTION_PORT --json` |
| Disconnect | `prootadb disconnect --json` · `prootadb disconnect IP:PORT --json` |
| Reconnect with bounded recovery | `prootadb reconnect --json` |
| ADB/server status | `prootadb status --json` |
| List devices | `prootadb devices --json` |
| Build + install + launch | `prootadb deploy --yes --json` |
| Install an APK | `prootadb install app.apk --json` |
| Uninstall a package | `prootadb uninstall com.example.app --json` |
| Launch (runtime verified) | `prootadb launch com.example.app --json` |
| Stop / restart | `prootadb stop com.example.app --json` · `prootadb restart com.example.app --json` |
| Installed packages | `prootadb packages --json` |
| Package details | `prootadb info com.example.app --json` |
| Bounded logs | `prootadb logs --package com.example.app --lines 300 --json` |
| Stream logs (interactive only) | `prootadb logs --package com.example.app --follow` |
| Inspect an APK | `prootadb inspect app.apk --json` |
| Add OpenCode instructions to a project | `prootadb agent init --json` · `prootadb agent status --json` · `prootadb agent remove --json` |
| Configuration / saved devices | `prootadb config show --json` · `prootadb config forget HOST --json` · `prootadb config reset --yes --json` |

Global options accepted before or after the subcommand: `--json`, `-v/--verbose`, `-q/--quiet`, `--no-color`, `--config PATH`, `--adb PATH`, `--sdk-root PATH`, `--server-socket SOCKET`, `-s/--device SERIAL`, `--timeout SECONDS`, `--log-file PATH`, `--no-log`.

---

## Installation

From a clone of this repository:

```bash
./scripts/install.sh
```

The installer:

- detects Termux, PRoot, Ubuntu/Debian, Python (3.10+), and compatible ADB installations;
- requires **no third-party Python packages** and no root privileges;
- installs the package under `~/.local/share/prootadb` (or `PROOTADB_INSTALL_DIR`) and a launcher on `PATH` (`~/.local/bin`, or `/usr/local/bin` when it is writable and on `PATH`);
- never overwrites unrelated files or existing configuration;
- verifies `prootadb --version`, `prootadb --help`, and `prootadb doctor`.

If ADB is missing: in Termux run `pkg install android-tools`; on Ubuntu/Debian run `sudo apt install adb` or install Android SDK platform-tools. Run `prootadb doctor` for exact recommendations.

Uninstall with `./scripts/uninstall.sh` (preserves configuration and logs) or `./scripts/uninstall.sh --purge` (also removes configuration, saved device preferences, and logs). ADB keys and Android pairings are never touched.

For development inside this repository: `python3 -m unittest discover -s tests -v` runs the automated suite (standard library only). `python3 -m prootadb ...` runs the CLI without installing.

---

## Environment check (always first)

Run `prootadb doctor --json` before other commands and inspect:

- `status`: `ok`, `degraded`, or `unusable`
- `architecture.mode`: `A` (ADB client and server run directly inside the environment) or `B` (ADB client talks to a loopback Termux-hosted server)
- `adb.found`, `adb.path`, `adb.version`
- `server.running`
- `mdns.supported`
- `devices[]` and `saved_devices[]`
- `sdk.inspect_available`, `sdk.metadata_tool`, `sdk.tools.*`
- `recommendations[]`

If `adb.found` is false or `status` is `unusable`, report the missing dependency and the recommended fix instead of improvising. `mdns.supported: false` is normal on some ADB builds (including the Termux `android-tools` build tested here); use the explicit `IP:PORT` shown on the phone's Wireless debugging screen.

---

## Device selection rules

- **Never guess a device.** When more than one authorized device is connected, PRootADB fails with `MULTIPLE_DEVICES` and lists the serials. Ask the user which serial to use and pass `--device SERIAL` (or set `prootadb config set default_device SERIAL` only with user approval).
- A single authorized device is selected automatically. Unauthorized or offline devices are never treated as usable.
- `DEVICE_NOT_FOUND` / `PAIRING_REQUIRED`: stop and explain the official pairing flow. The user must enable **Settings → Developer options → Wireless debugging** on the phone, tap **Pair device with pairing code**, and provide the IP address, **pairing port**, and **6-digit pairing code**.
- **Pairing port ≠ connection port.** The pairing port is used once for `prootadb pair` and is never saved as the connection address. After pairing, use the IP and port shown on the **main Wireless debugging screen** (the connection port) for `prootadb connect IP:PORT`. When saved devices or mDNS discovery are available, `prootadb connect --json` with no arguments can find them.
- `DEVICE_UNAUTHORIZED`: ask the user to unlock the phone and accept the RSA debugging authorization prompt, then retry. Never attempt to bypass authorization.
- `CONNECTION_FAILED`: PRootADB has already performed bounded retries with exponential backoff (and cleared stale offline records with `adb disconnect`). Do not loop `reconnect` indefinitely. Ask the user to confirm Wireless debugging is enabled, the phone is awake, both devices share Wi-Fi, and the current IP:PORT (the port changes when Wireless debugging is toggled or the phone restarts).
- Pairing codes are transient secrets: never store, log, commit, or echo them. PRootADB redacts them from logs, errors, and JSON output.

---

## Build and deployment workflow

1. `prootadb doctor --json` — confirm ADB, device, SDK, and inspection tools.
2. `prootadb devices --json` (or `prootadb connect --json`) — confirm exactly one authorized device.
3. `prootadb deploy --yes --json` — detects the Gradle Android application module, runs its Gradle wrapper, locates the fresh APK, verifies it, installs it, and launches it.
   - Options: `--project DIR`, `--module NAME` (required when multiple app modules exist), `--variant debug|release` (default `debug`), `--no-launch`, `--gradle-arg ARG` (repeatable), `--device SERIAL`.
   - **Gradle builds execute project code** (the wrapper, build scripts, and plugins). Only pass `--yes` when the user has authorized building this project; otherwise ask first. Non-interactive/JSON runs without `--yes` fail with `CONFIRMATION_REQUIRED`; interactive runs prompt.
4. Alternative manual flow: `./gradlew :app:assembleDebug`, then `prootadb install PATH/TO/app-debug.apk --json`.
5. `stages.build`, `stages.install`, and `stages.launch` are independent. A successful build does not imply installation succeeded, and installation does not imply the app launched or works.

`deploy --no-launch --json` installs and verifies the APK without launching; `stages.launch` is `"skipped"` and no runtime claim is made.

---

## Debugging workflow

1. **Check environment:** `prootadb doctor --json`.
2. **Identify an authorized device:** `prootadb devices --json` (connect first if needed: `prootadb connect --json` or `prootadb connect IP:CONNECTION_PORT --json`).
3. **Build the application:** `prootadb deploy --yes --json` (or `./gradlew` + `prootadb install`).
4. **Install the application:** included in `deploy`, or `prootadb install app.apk --json` (verified with `pm path` when the package name is known).
5. **Launch the application:** included in `deploy`, or `prootadb launch com.example.app --json`. `launch` verifies runtime state: `am start -W` must report `Status: ok` and the app process (via `pidof`) or a resumed activity containing the package must be present. `LAUNCH_FAILED` with `verified_runtime: false` means a startup crash even if `Status: ok` was printed.
6. **Collect relevant logs:** `prootadb logs --package com.example.app --lines 300 --json` (add `--level E`, `--tag TAG`, or `--clear` to clear buffers first). When the app is not running, the package-filtered dump also includes matching lines from logcat's `crash` buffer. `--follow` is interactive-only and rejected with `--json`; use bounded `--lines` in agent workflows.
7. **Identify application errors:** read `lines` / `text`, `error.details` from the failing command, and `prootadb info PACKAGE --json` for package state. For a startup crash, the `LAUNCH_FAILED` hint points to the logs command.
8. **Modify project code** when authorized by the user.
9. **Rebuild and retest:** return to step 3 (`prootadb deploy --yes --json`), relaunch, and collect fresh logs.
10. **Never claim an application is working merely because its APK installed.** Require a successful runtime-verified `launch` and confirm the collected logs are free of the target crash/exception.

Additional commands: `prootadb stop PACKAGE --json` (force-stop, verified with `pidof`), `prootadb restart PACKAGE --json` (stop + verified launch), `prootadb uninstall PACKAGE --json` (verified with `pm path`), `prootadb packages --json` (third-party; `--all` includes system; `--filter TEXT`), `prootadb inspect app.apk --json` (package, version, SDKs, label, launchable activity, signing certificate via `aapt2`/`aapt`/`apkanalyzer` + `apksigner`).

---

## Error handling

Every failure returns a structured error. Parse `error.code`, `error.message`, `error.hint`, and `error.details`; use the hint before improvising.

| Error code | Exit code | Typical cause / agent action |
| --- | --- | --- |
| `INVALID_ARGUMENT` | 2 | Bad flag, address, package name, variant, or path format. Fix the invocation; do not retry unchanged. |
| `ADB_NOT_FOUND` | 3 | No runnable ADB. Report `prootadb doctor --json` recommendations (install `android-tools` / platform-tools or set `PROOTADB_ADB`). |
| `ADB_SERVER_FAILED` | 4 | ADB server unreachable after one bounded restart attempt. Ask the user to check the server/port. |
| `UNSUPPORTED_ENVIRONMENT` | 5 | Environment cannot support the requested operation. |
| `DEVICE_NOT_FOUND` | 6 | No authorized device. Ask the user to enable Wireless debugging and pair/connect. |
| `DEVICE_UNAUTHORIZED` | 7 | Unlock the phone and accept the RSA prompt. If authentication failed, toggle Wireless debugging and re-pair. Never bypass. |
| `DEVICE_OFFLINE` | 8 | Stale/offline device. Try `prootadb reconnect --json` once; if it persists, ask the user to toggle Wireless debugging. |
| `MULTIPLE_DEVICES` | 9 | Ask the user which serial to use, then pass `--device SERIAL`. |
| `PAIRING_REQUIRED` | 10 | No saved/mDNS devices. Ask the user for the pairing dialog values (first time) or the current connection IP:PORT. |
| `PAIRING_FAILED` | 11 | Wrong/expired code, unreachable pairing port, or dropped session. Ask for a fresh code from a newly opened pairing dialog; use the pairing port, not the connection port. |
| `CONNECTION_FAILED` | 12 | Bounded retries exhausted. Read `error.details.candidates` and the hint (port changed, Wi-Fi, phone asleep, pairing port reused). Do not loop indefinitely. |
| `APK_NOT_FOUND` | 13 | Check the APK path or build output. |
| `APK_INVALID` | 14 | File is not a readable APK/ZIP with `AndroidManifest.xml`, or lacks the `.apk` extension. Rebuild. |
| `INSTALL_FAILED` | 15 | Report `error.details.reason` and `explanation` (for example `INSTALL_FAILED_UPDATE_INCOMPATIBLE` → uninstall old app first; `INSTALL_FAILED_VERSION_DOWNGRADE` → `--downgrade`; `INSTALL_FAILED_INSUFFICIENT_STORAGE` → free storage). |
| `UNINSTALL_FAILED` | 16 | Package manager refused removal (device admin/owner/system app). |
| `PACKAGE_NOT_FOUND` | 17 | App not installed; install it first. |
| `LAUNCH_FAILED` | 18 | Activity failed to start or crashed on startup. Run `prootadb logs --package PACKAGE --lines 300 --json`. |
| `LOGS_FAILED` | 19 | logcat failed or timed out; check device connection and retry. |
| `BUILD_FAILED` | 20 | Gradle failed, timed out, or produced no/unsigned/stale APK. Inspect `error.details.build.output_tail` and `log_file`; fix the project; do not retry blindly. |
| `UNSUPPORTED_PROJECT` | 21 | Not a Gradle Android project with `gradlew` and a `com.android.application` module. |
| `CONFIRMATION_REQUIRED` | 22 | Gradle execution (or config reset) needs `--yes` or interactive confirmation. Ask the user before passing `--yes`. |
| `MISSING_DEPENDENCY` | 23 | A tool is missing (for example `aapt2`/`apkanalyzer`/`apksigner`). Report `error.details.missing_dependencies` and doctor recommendations. |
| `INSPECTION_FAILED` | 24 | Metadata tools exist but could not parse the APK. Verify the APK. |
| `PERMISSION_DENIED` | 25 | Filesystem/executable permission problem. |
| `UNSAFE_PATH` | 26 | Symlink or non-regular file where PRootADB refuses to write (for example `AGENTS.md`). |
| `CONFIG_ERROR` | 27 | Corrupt or unsafe configuration file. Fix it or `prootadb config reset --yes` (keeps a `.bak`). |
| `TIMEOUT` | 28 | Operation timed out; increase `--timeout` if appropriate. |
| `UNSAFE_SERVER_SOCKET` | 29 | Non-loopback `ADB_SERVER_SOCKET` rejected. Use `tcp:127.0.0.1:5037` or `tcp:localhost:5037` only. |
| `STOP_FAILED` | 30 | `am force-stop` failed or process still running. |
| `AMBIGUOUS_MODULE` | 31 | Multiple app modules; pass `--module NAME`. |
| `MULTIPLE_APKS` | 32 | Build produced multiple APKs for the variant; install the desired one explicitly. |
| `AGENTS_MALFORMED` | 33 | Incomplete PRootADB markers in `AGENTS.md`; repair or remove the marker lines manually. |
| `PACKAGE_LIST_FAILED` | 34 | `pm list packages` failed. |
| `INFO_FAILED` | 35 | `dumpsys package` failed. |
| `INTERRUPTED` | 130 | User interrupted the command. |
| `GENERAL_ERROR` | 1 | Unexpected failure; check stderr/log for details. |

Never fabricate success. Never downgrade an error to a warning in your report. If a command fails, report the error code and the actionable hint to the user.

---

## JSON output contract

Every command supports `--json`. In JSON mode:

- **stdout contains exactly one JSON document** (parseable with `json.loads`).
- Progress messages, warnings, prompts, and diagnostics go to **stderr** only.
- On success: `{"success": true, "operation": "<command>", ...command fields..., "error": null}`.
- On failure: `{"success": false, "operation": "<command>", "error": {"code": "...", "message": "...", "details": {...}, "hint": "..."}}`. `error` is always present and `null` on success.
- Exit codes are stable (see table above); `success` and the exit code agree.
- Usage errors (bad flags) with `--json` also print a JSON error envelope to stdout and exit 2.

Example (`devices`):

```json
{
  "success": true,
  "operation": "devices",
  "devices": [
    {"serial": "192.168.1.77:45677", "state": "device", "transport": "wifi", "model": "SM_S901W", "product": "r0qcsx", "device": "r0q", "usb": null, "transport_id": "5"}
  ],
  "count": 1,
  "error": null
}
```

Example (`deploy` success — abbreviated):

```json
{
  "success": true,
  "operation": "deploy",
  "project": {"dir": "/path/to/project", "module": ":app", "variant": "debug", "task": ":app:assembleDebug"},
  "device": "192.168.1.77:45677",
  "build": {"success": true, "task": ":app:assembleDebug", "exit_code": 0, "duration_seconds": 12.3, "apk": "/path/to/app/build/outputs/apk/debug/app-debug.apk", "log_file": "/home/user/.local/state/prootadb/logs/deploy-....log"},
  "apk": {"package_name": "com.example.app", "version_name": "1.0", "version_code": 1, "min_sdk": 24, "target_sdk": 34, "application_label": "Example", "launchable_activity": "com.example.app.MainActivity", "signing_verified": true},
  "install": {"package_name": "com.example.app", "device": "192.168.1.77:45677", "installed": true, "verified": true, "verification": "pm_path", "message": "Success"},
  "launch": {"package": "com.example.app", "device": "192.168.1.77:45677", "component": "com.example.app/.MainActivity", "launched": true, "running": true, "verified_runtime": true, "pid": 12345, "message": "Launched com.example.app/.MainActivity"},
  "stages": {"build": "ok", "install": "ok", "launch": "ok"},
  "error": null
}
```

Other key shapes (all documented in README.md):

- `doctor`: `status`, `environment`, `architecture`, `adb`, `server`, `mdns`, `devices`, `saved_devices`, `sdk`, `checks[]`, `recommendations[]`
- `pair`: `paired`, `host`, `pairing_port`, `pairing_address`, `guid`, `connection` (object or null), `next_step`, `warnings[]`
- `connect`: `connected`, `address`, `host`, `port`, `state`, `attempts`, `discovered_by`, `warnings[]`
- `install`: `apk`, `package_name`, `device`, `installed`, `verified`, `verification`, `warnings[]`
- `launch` / `restart`: `package`, `device`, `component`, `launched`, `running`, `verified_runtime`, `pid`, `pids`, `resumed_activity_verified`
- `logs`: `device`, `package`, `pid`, `filter`, `buffers`, `line_count`, `lines[]`, `text`
- `inspect`: `apk` object with `package_name`, `version_name`, `version_code`, `min_sdk`, `target_sdk`, `application_label`, `launchable_activity`, `signing`, `metadata_tool`, `missing_dependencies[]`, `warnings[]`

---

## Security restrictions

- **Never bypass pairing, device authorization, or Android security features.** Never ask the user to disable security controls, enable insecure ADB, or expose the ADB server publicly.
- **Never store, log, commit, or echo pairing codes.** PRootADB treats them as transient secrets and redacts them; you must too. Never copy `~/.android/adbkey` or other credentials into a project or chat.
- **Only install on devices the user owns or is authorized to debug.** Require explicit target selection when multiple devices are connected; never silently pick one.
- **Do not run Gradle builds without user authorization.** `deploy` requires `--yes` (or an interactive confirmation) because Gradle executes project code. Only pass `--yes` when the user has authorized building this project.
- **Keep `ADB_SERVER_SOCKET` loopback-only.** PRootADB rejects non-loopback sockets; only use `tcp:127.0.0.1:PORT`, `tcp:localhost:PORT`, or `tcp:[::1]:PORT`.
- **Treat APK paths, package names, hostnames, and all user input as untrusted.** PRootADB validates them and passes argument arrays to ADB without a shell; do not wrap PRootADB commands in `eval` or string-interpolated shells.
- **Do not modify unrelated projects or files.** Use `prootadb agent init/remove` for `AGENTS.md` changes and `prootadb config forget`/`reset` for preferences; never delete ADB keys or user configuration to "fix" a connection.

---

## Quick agent playbook

```
1. prootadb doctor --json
2. prootadb devices --json            # if none: ask user to pair / connect
3. prootadb deploy --yes --json       # or install + launch manually
4. prootadb logs --package PKG --lines 300 --json
5. analyze error → edit code (with authorization) → rebuild (step 3) → retest
6. report only what was runtime-verified; include error codes for anything that failed
```
