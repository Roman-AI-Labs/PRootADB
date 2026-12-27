## Android development with PRootADB (managed section)

You are working on an Android project with **OpenCode** inside Termux → Ubuntu PRoot (or Linux). There is no PC, no Android Studio, and no USB cable. Use **PRootADB** (created by Roman-AI-Labs) as the only interface to the device: build, install, launch, inspect, test, and debug Android APKs through it instead of driving `adb` manually.

This managed section is installed by `prootadb agent init`; refresh or remove it with `prootadb agent status` / `prootadb agent remove` without touching the rest of `AGENTS.md`.

### Core rules

1. Always prefer `prootadb ... --json`. Parse **stdout only**; diagnostics go to stderr.
2. Never guess devices, ports, or pairing codes.
3. Never claim an app "works" just because it installed. Require a runtime-verified launch and clean logs.
4. Gradle builds execute project code. Only pass `--yes` after the user has authorized a build.
5. Pairing codes are transient secrets. Never store, log, or echo them.

### Available commands

| Task | Command |
| --- | --- |
| Environment check | `prootadb doctor --json` |
| List devices | `prootadb devices --json` |
| Pair a phone (first time) | `prootadb pair --host IP --port PAIRING_PORT --code CODE --json` |
| Connect | `prootadb connect --json` or `prootadb connect IP:PORT --json` |
| Disconnect / reconnect | `prootadb disconnect --json` / `prootadb reconnect --json` |
| Build + install + launch | `prootadb deploy --yes --json` |
| Install APK | `prootadb install app.apk --json` |
| Launch (runtime verified) | `prootadb launch com.example.app --json` |
| Stop / restart | `prootadb stop com.example.app --json` / `prootadb restart com.example.app --json` |
| Installed packages / details | `prootadb packages --json` / `prootadb info com.example.app --json` |
| Bounded logs | `prootadb logs --package com.example.app --lines 300 --json` |
| Inspect APK | `prootadb inspect app.apk --json` |
| Status | `prootadb status --json` |
| OpenCode instructions | `prootadb agent init --json` / `prootadb agent status --json` / `prootadb agent remove --json` |

### Environment check (always first)

Run `prootadb doctor --json` and inspect `status` (`ok` / `degraded` / `unusable`), `adb.found`, `architecture.mode`, `devices[]`, `saved_devices[]`, `sdk.inspect_available`, and `recommendations[]`. If `status` is `unusable` or `adb.found` is false, stop and report the recommendation; do not improvise. `mdns.supported: false` is normal on some ADB builds; use the explicit `IP:PORT` from the phone's Wireless debugging screen.

### Device selection rules

- One authorized device → use it. Multiple devices → `MULTIPLE_DEVICES`; ask the user for the serial and pass `--device SERIAL`.
- `DEVICE_NOT_FOUND` / `PAIRING_REQUIRED`: ask the user to enable Wireless debugging and provide the IP + **pairing port** + 6-digit code (for `prootadb pair`), then the **connection port** shown on the main Wireless debugging screen (for `prootadb connect IP:PORT`). Never guess.
- **Pairing port ≠ connection port.** Never save or reuse the pairing port as the connection address.
- `DEVICE_UNAUTHORIZED`: ask the user to unlock the phone and accept the RSA debugging prompt. Never attempt to bypass authorization.
- `CONNECTION_FAILED`: PRootADB already performed bounded retries. Do not loop. Ask the user to check the current IP:PORT, Wi-Fi, and that the phone is awake.

### Build and deployment workflow

1. `prootadb doctor --json`
2. `prootadb devices --json` (or `prootadb connect --json` / `prootadb connect IP:PORT --json`)
3. `prootadb deploy --yes --json` — only after the user has authorized the build. It detects the Android application module, builds with the Gradle wrapper, installs the fresh APK, and launches it.
   - Use `--variant debug` (default) or `--variant release`; use `--module NAME` when multiple app modules exist; `--no-launch` skips launch.
   - Without `--yes`, non-interactive/JSON runs fail with `CONFIRMATION_REQUIRED`. Ask the user first.
4. Manual alternative: `./gradlew :app:assembleDebug`, then `prootadb install PATH/TO/app-debug.apk --json` and `prootadb launch PACKAGE --json`.
5. `stages.build`, `stages.install`, and `stages.launch` are independent. Success requires `launch.verified_runtime: true` (or equivalent); an installed APK is not a working app.

### Debugging workflow

1. `prootadb doctor --json`
2. Ensure an authorized device (`prootadb devices --json` / `connect`).
3. `prootadb deploy --yes --json` (or `install` + `launch`).
4. Collect logs: `prootadb logs --package PACKAGE --lines 300 --json` (add `--level E` or `--tag TAG`). When the app is not running, crash-buffer lines are included automatically.
5. Fix code (with user authorization).
6. Rebuild and retest. Only report success after `stages.launch` succeeded, `launch.verified_runtime: true`, and the target crash/exception is gone from the logs.
7. `prootadb logs --clear --json` clears logcat buffers before a fresh reproduction when needed.
8. Never use `--follow` together with `--json`; use bounded `--lines N`.

### Error handling

Parse `error.code`, `error.message`, `error.hint`, and `error.details`; branch on `error.code` (not message text) and use `error.hint` when talking to the user.

- `CONFIRMATION_REQUIRED` → ask the user before adding `--yes`.
- `LAUNCH_FAILED` → immediately run `prootadb logs --package PACKAGE --lines 300 --json`; `verified_runtime: false` means a startup crash even if `Status: ok` was printed.
- `BUILD_FAILED` → read `error.details.build.output_tail` and `log_file`, fix the code; do not blind-retry.
- `MULTIPLE_DEVICES` → ask the user for the serial, then pass `--device SERIAL`.
- `DEVICE_UNAUTHORIZED` / `PAIRING_REQUIRED` / `CONNECTION_FAILED` → human action required; explain the hint.
- `INSTALL_FAILED` → report `error.details.reason` and `explanation` (for example `INSTALL_FAILED_UPDATE_INCOMPATIBLE` → uninstall the old app first; `INSTALL_FAILED_VERSION_DOWNGRADE` → `--downgrade`).
- `MISSING_DEPENDENCY` → report `error.details.missing_dependencies` and the install step from `prootadb doctor --json`.
- Full error/exit-code table: see the PRootADB README.

### JSON output contract

Every command supports `--json` and returns one JSON document on stdout (progress/diagnostics go to stderr):

```json
{"success": true, "operation": "devices", "devices": [], "error": null}
```

On failure: `{"success": false, "operation": "...", "error": {"code": "...", "message": "...", "details": {...}, "hint": "..."}}`. `error` is always present and `null` on success. Usage errors with `--json` also print the JSON envelope and exit 2.

### Security restrictions

- Never bypass pairing, device authorization, or Android security features. Never ask the user to disable security controls or expose the ADB server publicly.
- Never store, log, commit, or echo pairing codes. Never copy `~/.android/adbkey` into a project or chat.
- Only install on devices the user owns or is authorized to debug. Require explicit target selection when multiple devices are connected.
- Do not run Gradle builds without user authorization (`--yes` only after confirmation).
- Keep `ADB_SERVER_SOCKET` loopback-only; PRootADB rejects non-loopback sockets.
- Treat APK paths, package names, hostnames, and all user input as untrusted; PRootADB passes them as argument arrays, never through a shell.
- When in doubt, run `prootadb doctor --json` again and surface the structured error + hint to the user.
