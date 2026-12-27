# OpenCode integration

PRootADB is built so **OpenCode** can build, install, launch, and debug Android APKs from a terminal inside Termux/PRoot without manual ADB wrangling — and without overstating success.

This guide covers how OpenCode discovers PRootADB, how to add the instructions to an Android project safely, and how an agent session looks in practice.

---

## 1. Install PRootADB so OpenCode can run it

```bash
./scripts/install.sh
prootadb --version     # PRootADB 1.0.0 — created by Roman-AI-Labs
prootadb doctor --json
```

OpenCode's bash/terminal tool inherits `PATH`, so once `prootadb` is installed on `PATH` the agent can run it like any other CLI. If OpenCode runs in a different shell environment, use the absolute launcher path printed by the installer or `python3 -m prootadb` from the repository.

---

## 2. Add instructions to an Android project (`prootadb agent init`)

From the Android project root:

```bash
prootadb agent init
```

What it does:

- **No `AGENTS.md` yet:** creates one containing only the managed PRootADB section.
- **Existing `AGENTS.md`:** appends the managed section at the end. Every existing byte of your instructions is preserved.
- **Already integrated:** refreshes the managed section in place (idempotent); surrounding content is untouched.
- **Custom path:** `prootadb agent init --path path/to/dir` or `--path path/to/OTHER.md`.

The section is delimited:

```markdown
<!-- PROOTADB:BEGIN -->
## Android development with PRootADB (managed section)
... commands, device rules, workflows, error handling, JSON contract, security ...
<!-- PROOTADB:END -->
```

Check or remove it later:

```bash
prootadb agent status --json
prootadb agent remove
```

- `remove` deletes **only** the managed block (and the now-empty file if nothing else was in it).
- Symlinks and non-regular files are refused (`UNSAFE_PATH`); damaged/partial markers are reported (`AGENTS_MALFORMED`) rather than overwritten.
- Writes are atomic and preserve the file's permissions.

### Example: preserving an existing AGENTS.md

Before:

```markdown
# My Android App — agent instructions

- Use Kotlin style conventions from `docs/style.md`.
- Never edit generated code in `build/`.
```

After `prootadb agent init`:

```markdown
# My Android App — agent instructions

- Use Kotlin style conventions from `docs/style.md`.
- Never edit generated code in `build/`.

<!-- PROOTADB:BEGIN -->
## Android development with PRootADB (managed section)
...
<!-- PROOTADB:END -->
```

After `prootadb agent remove`, the file returns to its original content.

---

## 3. What the managed section tells OpenCode

The managed section (source: [`prootadb/templates/agents_section.md`](../prootadb/templates/agents_section.md)) covers:

- **Available commands** — `doctor`, `pair`, `connect`, `disconnect`, `reconnect`, `devices`, `deploy`, `install`, `launch`, `stop`, `restart`, `packages`, `info`, `logs`, `inspect`, `status`, `agent` — all with `--json`.
- **Environment check** — always start with `prootadb doctor --json`; understand `status`, `adb.found`, `architecture.mode`, `devices`, `saved_devices`, `sdk.inspect_available`, `recommendations`.
- **Device selection rules** — never guess; `MULTIPLE_DEVICES` means ask the user for a serial; pairing port ≠ connection port; `DEVICE_UNAUTHORIZED` means ask the user to accept the RSA prompt; `CONNECTION_FAILED` means stop retrying and ask the user to check Wireless debugging and the current port.
- **Build and deployment workflow** — `prootadb deploy --yes --json`; `--yes` only when the user authorized building the project; stages (`build`, `install`, `launch`) are independent.
- **Debugging workflow** — install → launch (runtime verified) → bounded logs → diagnose → edit → rebuild → retest; never claim an app works because it installed.
- **Error handling** — error codes, exit codes, `error.hint`, and code-specific actions.
- **JSON output contract** — one JSON document on stdout, diagnostics on stderr, `error` is `null` on success.
- **Security restrictions** — never bypass pairing/authorization, never store or log pairing codes, never expose ADB publicly, never run Gradle without authorization.

The repository-level [`AGENTS.md`](../AGENTS.md) contains the full reference version for agents working on PRootADB itself or needing complete tables.

---

## 4. Example OpenCode session

**User prompt:**

> Build the debug APK, install it on my phone, launch it, and check why it crashes on startup.

**What OpenCode does (through its terminal tool):**

1. **Check the environment**

   ```bash
   prootadb doctor --json
   ```

   Agent reads `status`, `adb.found`, `devices`, `sdk.inspect_available`. If `status` is `unusable`, it stops and reports the recommended fix instead of guessing.

2. **Identify the device**

   ```bash
   prootadb devices --json
   ```

   - If no device: agent asks the user to enable Wireless debugging and provide pairing/connection details; never fabricates a connection.
   - If `MULTIPLE_DEVICES`: agent asks which serial to use and passes `--device SERIAL`.

3. **Build, install, launch**

   ```bash
   prootadb deploy --yes --json
   ```

   The agent only passes `--yes` because the user asked to build the project. It checks `stages`:

   ```json
   {"build": "ok", "install": "ok", "launch": "failed"}
   ```

   On `LAUNCH_FAILED` the error details include `verified_runtime: false` and a hint to read logs.

4. **Collect logs**

   ```bash
   prootadb logs --package com.example.app --lines 300 --json
   ```

   Because the app is not running, PRootADB includes matching lines from the crash buffer. The agent finds:

   ```
   FATAL EXCEPTION: main
   Process: com.example.app, PID: 12345
   java.lang.RuntimeException: Unable to instantiate activity ...
   Caused by: java.lang.ClassNotFoundException: Didn't find class "com.example.app.MainActivity"
   ```

5. **Fix and retest**

   The agent edits the project code (with the user's authorization), then runs:

   ```bash
   prootadb deploy --yes --json
   prootadb logs --package com.example.app --lines 200 --json
   ```

   Only after `stages` shows `build: ok`, `install: ok`, `launch: ok`, `launch.verified_runtime: true`, and the crash is gone from the logs does the agent report success — and it states exactly what was verified (runtime launch, PID, log check).

6. **If the build fails**

   `BUILD_FAILED` includes `error.details.build.output_tail` and `log_file`. The agent reads the compiler error, fixes the code, and rebuilds; it does not retry blindly.

7. **If pairing or connection is required**

   - `PAIRING_REQUIRED` / `PAIRING_FAILED`: agent explains the steps (Settings → Developer options → Wireless debugging → Pair device with pairing code) and asks for the pairing port and 6-digit code, or asks the user to run `prootadb pair` themselves. Codes are never written to files, logs, or the conversation summary.
   - `DEVICE_UNAUTHORIZED`: agent asks the user to unlock the phone and accept the RSA prompt.
   - `CONNECTION_FAILED`: agent reports the hint (connection port vs pairing port, current port on the Wireless debugging screen, Wi-Fi/awake state) and waits for user action instead of looping.

---

## 5. JSON parsing tips for agents

- Always invoke commands with `--json`; parse **stdout only** with a JSON parser. stderr contains progress and is safe to show as logs.
- Check both `success` and the process exit code; they agree.
- Branch on `error.code`, not on message text. Use `error.hint` verbatim when asking the user for help.
- For `logs`, read `lines` (list) or `text` (joined string); `filter` tells you whether it was PID-filtered or text-filtered; `buffers` tells you whether the crash buffer was consulted.
- For `deploy`, inspect `stages` and the `build`/`install`/`launch` objects. On failure, `error.details` preserves completed stages.
- Never ask for `--follow` with `--json`; use `--lines N`.

---

## 6. Without `prootadb agent init`

If you prefer not to modify `AGENTS.md`, you can still use PRootADB from OpenCode by referencing this repository's [`AGENTS.md`](../AGENTS.md) directly, or by adding your own short instruction:

```markdown
For Android builds and device debugging in this project, use `prootadb` (installed on PATH).
Always run `prootadb doctor --json` first, use `--json` for machine-readable output,
never guess between multiple devices, and verify runtime behavior with
`prootadb deploy --yes --json` and `prootadb logs --package <pkg> --lines 300 --json`.
See `AGENTS.md` in the PRootADB repository for full instructions.
```
