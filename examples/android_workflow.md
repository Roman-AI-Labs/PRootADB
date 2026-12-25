# Android workflow with PRootADB

This walkthrough shows both successful and failed workflows, using the commands and outputs from real testing on a Samsung SM-S901W (Android 16) running Termux + Ubuntu 24.04 PRoot.

---

## 0. Check the environment

```bash
prootadb doctor
```

What to look for:

- `Architecture`: `Mode A` — ADB client and server run directly inside the environment using a directly executable ADB binary.
- `ADB`: `Executable: /data/data/com.termux/files/usr/bin/adb`, `Version: Android Debug Bridge version 1.0.41 — 37.0.1-android-tools`.
- `Server: running`, `mDNS: unsupported` (normal for this ADB build).
- `SDK root: /root/android-sdk`, `aapt2: /opt/termux-aapt2/aapt2-wrapper.sh`, `apksigner`, `apkanalyzer`, `java` available.
- `Rejected`: SDK `platform-tools/adb` cannot execute inside PRoot — automatically skipped.

For agents:

```bash
prootadb doctor --json
```

---

## 1. Pair with Android Wireless debugging (first time)

On the phone: **Settings → Developer options → Wireless debugging → Pair device with pairing code**. Keep the dialog open. It shows an **IP address & Port** (pairing port) and a **6-digit pairing code**.

Guided pairing:

```bash
prootadb pair
```

```
Enable Wireless debugging on the Android device:
  1. Connect the phone and this computer to the same Wi-Fi network.
  2. Settings -> Developer options -> Wireless debugging -> enable it.
  3. Tap "Pair device with pairing code".
  4. Enter the IP address, the PAIRING port, and the 6-digit code shown.
     The pairing port is NOT the connection port shown on the main
     Wireless debugging screen; you will use that connection port later.

Device IP address [192.168.1.77]:        ← Enter accepts the detected phone IP on-phone
Pairing port: 45307
Pairing code (hidden):                   ← 6 digits, never echoed or stored
Pairing with 192.168.1.77:45307 (using the pairing port)...
Paired successfully with 192.168.1.77 (pairing port 45307)
  Pairing GUID: adb-R3CT30DW0YE-ICIX4y

Pairing succeeded. Enter the connection port shown on the main Wireless debugging screen to connect now (leave empty to skip): 45677
Connecting to 192.168.1.77:45677 (attempt 1/3)...
Connected to 192.168.1.77:45677 — state: device
```

Non-interactive / agent pairing:

```bash
prootadb pair --host 192.168.1.77 --port 45307 --code 123456 --connect-port 45677 --json
```

```json
{
  "success": true,
  "operation": "pair",
  "paired": true,
  "host": "192.168.1.77",
  "pairing_port": 45307,
  "pairing_address": "192.168.1.77:45307",
  "guid": "adb-R3CT30DW0YE-ICIX4y",
  "connection": {"connected": true, "address": "192.168.1.77:45677", "state": "device", "attempts": 1},
  "next_step": null,
  "warnings": [],
  "error": null
}
```

If mDNS is supported by the ADB build, PRootADB finds the connection port automatically after pairing. If not, it asks for it (interactive) or returns `next_step` (JSON). The pairing port is **never** saved as the connection address.

### Failed pairing: wrong code

```
Pairing code was rejected (1/3 attempts). Enter the code shown in the pairing dialog again.
```

or in JSON mode (no retries, exit code 11):

```json
{
  "success": false,
  "operation": "pair",
  "error": {
    "code": "PAIRING_FAILED",
    "message": "Pairing failed: the pairing code was rejected or the pairing session was dropped.",
    "details": {"kind": "wrong_code", "host": "192.168.1.77", "pairing_port": 45307},
    "hint": "Open \"Pair device with pairing code\" again and enter the fresh 6-digit code promptly. Each dialog shows a new code."
  }
}
```

The code never appears in output, logs, or configuration.

---

## 2. Connect, inspect status, and list devices

```bash
prootadb connect 192.168.1.77:45677
prootadb status
prootadb devices
```

```
SERIAL                 STATE          TRANSPORT  MODEL
192.168.1.77:45677     device         wifi       SM_S901W
```

Later connections can omit the address when the saved device or mDNS is available:

```bash
prootadb connect --json
```

```json
{
  "success": true,
  "operation": "connect",
  "connected": true,
  "address": "192.168.1.77:45677",
  "host": "192.168.1.77",
  "port": 45677,
  "state": "device",
  "attempts": 1,
  "discovered_by": "saved",
  "error": null
}
```

### Failed connection: the wireless debugging port changed

Wireless debugging ports change when the feature is toggled or the phone restarts. On the real device, port `45677` began refusing connections. PRootADB performed exactly three bounded attempts with exponential backoff, then reported:

```json
{
  "success": false,
  "operation": "connect",
  "error": {
    "code": "CONNECTION_FAILED",
    "message": "Could not connect to 192.168.1.77:45677 after 3 attempt(s): failed to connect to '192.168.1.77:45677': Connection refused",
    "details": {
      "attempts": 3,
      "candidates": [{"address": "192.168.1.77:45677", "attempts": 3, "kind": "refused"}],
      "mdns": {"supported": false, "message": "adb: mdns is not supported by this version of adb."}
    },
    "hint": "Check that Wireless debugging is enabled, that you are using the connection port (not the pairing port), and that both devices are on the same Wi-Fi network. If Wireless debugging was toggled or the phone restarted, the connection port has changed. Open Settings -> Developer options -> Wireless debugging to read the current IP address & port, then run `prootadb connect IP:PORT`."
  }
}
```

Read the new port from the phone (`36495` in this session) and connect again; the saved address updates automatically:

```bash
prootadb connect 192.168.1.77:36495 --json
```

When ADB supports mDNS, `prootadb connect` and `prootadb reconnect` try mDNS-discovered services on the same host as additional candidates automatically.

---

## 3. Inspect an APK

```bash
prootadb inspect app/build/outputs/apk/debug/app-debug.apk
```

```
Hello PRoot
  Path: /root/opencode/prootadb/tests/fixtures/sample.apk
  Package: com.example.prootadb.demo
  Version: 1.2.3 (code 7)
  SDK: min 24 / target 34
  Label: Hello PRoot
  Launchable activity: com.example.prootadb.demo.MainActivity
  Metadata tool: aapt2
  Signature verified: yes
    Signer #1: C=US, O=Android, CN=Android Debug
      SHA-256: fdd7faa2ebb6281885d783144800d48fdd250fef3d641aea2eb8bc8a7df25c44
    Schemes: v1=no, v2=yes, v3=yes, v3.1=no, v4=no
```

---

## 4. Install and launch (with runtime verification)

```bash
prootadb install app-debug.apk
prootadb launch com.example.prootadb.demo
```

Successful launch:

```json
{
  "success": true,
  "operation": "launch",
  "package": "com.example.prootadb.demo",
  "device": "192.168.1.77:36495",
  "component": "com.example.prootadb.demo/.MainActivity",
  "launched": true,
  "running": true,
  "verified_runtime": true,
  "pid": 5219,
  "pids": [5219],
  "resumed_activity_verified": false,
  "error": null
}
```

### Failed launch: `Status: ok` but the app crashed

An earlier build of the test APK had a manifest activity `com.example.prootadb.demo.MainActivity` whose Java class was actually in another package. `am start -W` still printed `Status: ok`, but the app crashed immediately. PRootADB refused to report success:

```json
{
  "success": false,
  "operation": "launch",
  "error": {
    "code": "LAUNCH_FAILED",
    "message": "com.example.prootadb.demo reported a successful start but its process is not running (it may have crashed on startup).",
    "details": {
      "component": "com.example.prootadb.demo/.MainActivity",
      "verified_runtime": false,
      "am_output": "Starting: Intent { cmp=com.example.prootadb.demo/.MainActivity }\nStatus: ok\nLaunchState: UNKNOWN (0)\nComplete"
    },
    "hint": "Run `prootadb logs --package com.example.prootadb.demo` to inspect the startup crash."
  }
}
```

The logs command then surfaced the crash buffer:

```bash
prootadb logs --package com.example.prootadb.demo --lines 50 --json
```

```
12-25 11:51:26.016 2491 2491 E AndroidRuntime: Process: com.example.prootadb.demo, PID: 2491
12-25 11:51:26.016 2491 2491 E AndroidRuntime: java.lang.RuntimeException: Unable to instantiate activity ComponentInfo{com.example.prootadb.demo/com.example.prootadb.demo.MainActivity}
12-25 11:51:26.016 2491 2491 E AndroidRuntime: Caused by: java.lang.ClassNotFoundException: Didn't find class "com.example.prootadb.demo.MainActivity"
```

Fix the code, rebuild, reinstall, relaunch — then the same command returned `verified_runtime: true` and a real PID.

---

## 5. Logs, info, packages, stop/restart

```bash
# Bounded logs for a running app (PID filter)
prootadb logs --package com.example.prootadb.demo --lines 20 --json

# Error-level logs only, or a specific tag
prootadb logs --package com.example.prootadb.demo --level E --lines 100 --json
prootadb logs --tag AndroidRuntime --lines 100 --json

# Interactive streaming (Ctrl-C stops cleanly)
prootadb logs --package com.example.prootadb.demo --follow

# Package details and installed packages
prootadb info com.example.prootadb.demo --json
prootadb packages --filter prootadb --json

# Lifecycle
prootadb stop com.example.prootadb.demo --json
prootadb restart com.example.prootadb.demo --json
```

`logs --follow --json` is rejected with `INVALID_ARGUMENT`: use bounded `--lines N --json` in agent workflows.

---

## 6. Build and deploy a Gradle project

```bash
cd /path/to/android/project

# Without confirmation in a non-interactive shell: refused, nothing runs
prootadb deploy --json
# → exit 22, error.code = CONFIRMATION_REQUIRED

# With explicit confirmation
prootadb deploy --yes --json
```

```json
{
  "success": true,
  "operation": "deploy",
  "project": {"dir": "/path/to/project", "module": ":app", "variant": "debug", "task": ":app:assembleDebug"},
  "device": "192.168.1.77:36495",
  "build": {
    "success": true,
    "task": ":app:assembleDebug",
    "exit_code": 0,
    "timed_out": false,
    "duration_seconds": 12.4,
    "apk": "/path/to/project/app/build/outputs/apk/debug/app-debug.apk",
    "log_file": "/home/user/.local/state/prootadb/logs/deploy-20261225-120000.log"
  },
  "apk": {
    "package_name": "com.example.app",
    "version_name": "1.0",
    "version_code": 1,
    "min_sdk": 24,
    "target_sdk": 34,
    "application_label": "Example",
    "launchable_activity": "com.example.app.MainActivity",
    "signing_verified": true
  },
  "install": {"package_name": "com.example.app", "installed": true, "verified": true, "verification": "pm_path", "message": "Success"},
  "launch": {"package": "com.example.app", "component": "com.example.app/.MainActivity", "launched": true, "running": true, "verified_runtime": true, "pid": 12345},
  "stages": {"build": "ok", "install": "ok", "launch": "ok"},
  "error": null
}
```

- Use `--no-launch` to stop after a verified install (`stages.launch` becomes `"skipped"`).
- Use `--module NAME` when the project has several `com.android.application` modules.
- Use `--variant release` for release builds (signed APKs only; unsigned-only output fails with `BUILD_FAILED`).
- **Gradle builds execute project code.** Only pass `--yes` when you trust the project / the user authorized the build.

If the build fails:

```json
{
  "success": false,
  "operation": "deploy",
  "error": {
    "code": "BUILD_FAILED",
    "message": "Gradle build failed (exit code 1).",
    "details": {
      "build": {
        "success": false,
        "task": ":app:assembleDebug",
        "exit_code": 1,
        "output_tail": "...error: cannot find symbol...",
        "log_file": "/home/user/.local/state/prootadb/logs/deploy-20261225-120100.log"
      }
    },
    "hint": "Inspect the build output above and the full build log, fix the project, then retry."
  }
}
```

If install fails after a successful build, `error.details.build` still shows `success: true`; if launch fails after install, `error.details.build` and `error.details.install` are both preserved.

---

## 7. Add OpenCode instructions to the project

```bash
prootadb agent init
prootadb agent status
```

`AGENTS.md` now contains a managed, removable section with commands, device rules, build/deploy/debug workflows, error handling, JSON contracts, and security restrictions. Existing instructions are untouched. Later:

```bash
prootadb agent remove    # removes only the managed section
```

---

## 8. Uninstall the app

```bash
prootadb uninstall com.example.prootadb.demo --json
```

Verified with `pm path`; the device is left clean.

---

## 9. Disconnect or reconnect

```bash
prootadb disconnect --json       # all wireless devices; saved preferences are kept
prootadb connect --json          # reconnect from saved preferences
prootadb reconnect --json        # disconnect + bounded reconnect for saved/mDNS candidates
```
