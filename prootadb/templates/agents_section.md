## Android development with PRootADB (managed section)

This project uses **PRootADB** (created by Roman-AI-Labs), an Android wireless debugging bridge built for OpenCode. Use PRootADB through your terminal tool to build, install, launch, inspect, test, and debug Android APKs from Termux/PRoot or standard Linux. Do not drive `adb` manually unless a task explicitly requires it.

### Available commands

| Task | Command |
| --- | --- |
| Environment check | `prootadb doctor --json` |
| Pair a phone (first time) | `prootadb pair --host IP --port PAIRING_PORT --code CODE --json` |
| Connect (saved/mDNS) | `prootadb connect --json` |
| Connect (explicit) | `prootadb connect IP:CONNECTION_PORT --json` |
| Disconnect / reconnect | `prootadb disconnect --json` / `prootadb reconnect --json` |
| List devices | `prootadb devices --json` |
| Build + install + launch | `prootadb deploy --yes --json` |
| Install an APK | `prootadb install app.apk --json` |
| Launch (runtime verified) | `prootadb launch com.example.app --json` |
| Stop / restart | `prootadb stop com.example.app --json` / `prootadb restart com.example.app --json` |
| Installed packages | `prootadb packages --json` |
| Package details | `prootadb info com.example.app --json` |
| Bounded logs | `prootadb logs --package com.example.app --lines 300 --json` |
| Inspect an APK | `prootadb inspect app.apk --json` |
| Status | `prootadb status --json` |
| OpenCode instructions | `prootadb agent init --json` / `prootadb agent status --json` / `prootadb agent remove --json` |

Always pass `--json` when you need to parse output. In `--json` mode stdout contains exactly one JSON document and all progress/diagnostics go to stderr. Parse stdout only; never treat stderr text as a result. This managed section itself is installed by `prootadb agent init` and can be refreshed or removed with `prootadb agent status` / `prootadb agent remove` without touching the rest of `AGENTS.md`.

### Environment check (always first)

Run `prootadb doctor --json` and inspect `status`, `adb.found`, `adb.path`, `devices`, `server.running`, `tools.inspect_available`, and `recommendations`. If `adb.found` is false or `status` is `unusable`, report the missing dependency and recommended fix instead of improvising. `mdns.supported: false` is normal on some ADB builds; use explicit `IP:PORT` from the phone's Wireless debugging screen.

### Device selection rules

- Never guess a device. If more than one authorized device exists, PRootADB fails with `MULTIPLE_DEVICES`; ask the user which serial to use and pass `--device SERIAL` (or set `prootadb config set default_device SERIAL` with user approval).
- `DEVICE_NOT_FOUND` / `PAIRING_REQUIRED`: stop and explain the official pairing flow. The user must enable Developer options -> Wireless debugging on the phone and share the IP, pairing port, and 6-digit code from "Pair device with pairing code".
- Pairing port and connection port are different. Never reuse the pairing port as the connection address. After pairing, use the IP and port on the main Wireless debugging screen (or `prootadb connect --json` when saved/mDNS discovery works).
- `DEVICE_UNAUTHORIZED`: ask the user to unlock the phone and accept the RSA debugging authorization prompt. Never try to bypass authorization.
- `CONNECTION_FAILED`: PRootADB already retried boundedly. Do not loop `reconnect` indefinitely. Ask the user to confirm Wireless debugging is on, the phone is awake, both devices share Wi-Fi, and the current IP:PORT (the port changes when Wireless debugging is toggled).

### Build and deployment workflow

1. `prootadb doctor --json`
2. `prootadb devices --json` (or `prootadb connect --json`)
3. `prootadb deploy --yes --json` builds the detected Android application module with its Gradle wrapper, installs the fresh APK, and launches it.
   - Use `--variant debug` (default) or `--variant release`; use `--module NAME` when multiple app modules exist.
   - `--no-launch` skips the launch stage.
   - Gradle builds execute project code. Only pass `--yes` when the user has authorized building this project; otherwise ask first. Without `--yes`, non-interactive runs fail with `CONFIRMATION_REQUIRED`.
4. Or build manually with `./gradlew :app:assembleDebug`, then `prootadb install PATH --json`.
5. Build success, install success, and launch success are separate stages (`stages.build`, `stages.install`, `stages.launch`). Never claim one from another.

### Debugging workflow

1. Install and launch: `prootadb deploy --yes --json` or `prootadb install app.apk --json` then `prootadb launch PACKAGE --json`.
2. `launch` verifies runtime state: the activity must report `Status: ok` and the app process (or resumed activity) must be present. If launch returns `LAUNCH_FAILED` with `verified_runtime: false`, treat it as a startup crash.
3. Collect bounded logs: `prootadb logs --package PACKAGE --lines 300 --json` (add `--level E` for errors, or `--tag TAG`). `--follow` is interactive-only and rejected with `--json`; use bounded `--lines` in agent workflows.
4. Read `lines` / `text`, identify the exception or root cause, modify project code when authorized, then rebuild and retest from step 1.
5. `prootadb logs --clear --json` clears logcat buffers before a fresh reproduction when needed.
6. Never claim an application is working merely because its APK installed. Require a successful `launch` (runtime verified) and confirm logs are free of the target crash.

### Error handling

Parse `error.code`, `error.message`, `error.hint`, and `error.details`. Exit codes are stable (0 success, 2 usage, 3 `ADB_NOT_FOUND`, 6 `DEVICE_NOT_FOUND`, 7 `DEVICE_UNAUTHORIZED`, 9 `MULTIPLE_DEVICES`, 10 `PAIRING_REQUIRED`, 11 `PAIRING_FAILED`, 12 `CONNECTION_FAILED`, 13 `APK_NOT_FOUND`, 14 `APK_INVALID`, 15 `INSTALL_FAILED`, 18 `LAUNCH_FAILED`, 20 `BUILD_FAILED`, 21 `UNSUPPORTED_PROJECT`, 22 `CONFIRMATION_REQUIRED`, 23 `MISSING_DEPENDENCY`; see README for the full table).

- `PAIRING_REQUIRED` / `PAIRING_FAILED`: explain the pairing steps; ask the user for a fresh code if the old one was rejected. Never store pairing codes.
- `INSTALL_FAILED`: report `error.details.reason` and `explanation` (for example `INSTALL_FAILED_UPDATE_INCOMPATIBLE` means uninstall the old app first; `INSTALL_FAILED_VERSION_DOWNGRADE` may use `--downgrade`).
- `LAUNCH_FAILED`: run `prootadb logs --package PACKAGE --lines 300 --json` before changing code.
- `BUILD_FAILED`: inspect `error.details.build.output_tail` and `log_file`; fix the project; do not retry blindly.
- `MISSING_DEPENDENCY`: report which tool is missing (`error.details.missing_dependencies`) and the recommended install step from `prootadb doctor --json`.

### JSON output contract

Every command returns an envelope:

```json
{"success": true, "operation": "devices", "devices": [], "error": null}
```

On failure: `{"success": false, "operation": "...", "error": {"code": "CONNECTION_FAILED", "message": "...", "details": {...}, "hint": "..."}}`. `error` is always present and `null` on success. Do not mix human output into JSON stdout.

### Security restrictions

- Never bypass pairing, device authorization, or Android security features. Never ask the user to disable security controls or expose the ADB server publicly.
- Never store, log, commit, or echo pairing codes. Never copy `~/.android/adbkey` into a project or chat.
- Only install on devices the user owns or is authorized to debug. Require explicit target selection when multiple devices are connected.
- Do not run Gradle builds without user authorization (`--yes` or interactive confirmation).
- Keep `ADB_SERVER_SOCKET` loopback-only; PRootADB rejects non-loopback sockets.
- Treat APK paths and all user input as untrusted; PRootADB passes them as argument arrays, never through a shell.
