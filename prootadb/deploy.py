"""Gradle build-and-deploy workflow.

Gradle builds execute code from the project (the wrapper, build scripts, and
plugins), so ``deploy`` always requires explicit confirmation: ``--yes`` in
non-interactive/JSON usage, or an interactive yes/no prompt.  Build success,
installation success, and launch success are tracked as separate stages and
never inferred from one another.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .applications import launch_app
from .apkfile import validate_apk_path
from .devices import safe_devices, select_device
from .errors import ProotADBError
from .inspector import inspect_apk
from .installer import install_apk
from .logging import default_log_file
from .toolchain import Toolchain

_INCLUDE_RE = re.compile(r"include\s*\(?\s*([^\n)]*)")
_QUOTED_RE = re.compile(r"['\"](:?[A-Za-z0-9_.\-:]+)['\"]")
_VARIANT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse_settings_modules(text: str) -> List[str]:
    """Extract module names from ``include`` statements in settings.gradle(.kts)."""
    modules: List[str] = []
    cleaned = re.sub(r"//[^\n]*", "", text)
    for match in re.finditer(r"\binclude\b", cleaned):
        rest = cleaned[match.end() :]
        stripped = rest.lstrip()
        if stripped.startswith("("):
            start = rest.find("(") + 1
            end = rest.find(")", start)
            chunk = rest[start:end] if end != -1 else rest[start:]
        else:
            chunk = rest.split("\n", 1)[0]
        for item in _QUOTED_RE.findall(chunk):
            name = item.lstrip(":")
            if name and name not in modules:
                modules.append(name)
    return modules


def _build_file(directory: Path) -> Optional[Path]:
    for name in ("build.gradle.kts", "build.gradle"):
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def _is_android_application(text: str) -> bool:
    return bool(re.search(r"com\.android\.application", text))


def _tail(text: str, limit_lines: int = 40) -> str:
    lines = (text or "").splitlines()
    if len(lines) > limit_lines:
        lines = ["..."] + lines[-limit_lines:]
    return "\n".join(lines)


def detect_project(project_dir: str, module: Optional[str] = None) -> Dict[str, Any]:
    """Detect a Gradle-based Android application project."""
    root = Path(os.path.abspath(os.path.expanduser(project_dir)))
    if not root.exists() or not root.is_dir():
        raise ProotADBError(
            "UNSUPPORTED_PROJECT",
            f"Project directory does not exist: {root}",
            details={"project_dir": str(root)},
            hint="Pass --project PATH to the root of your Android project.",
        )
    settings_file = None
    for name in ("settings.gradle.kts", "settings.gradle"):
        candidate = root / name
        if candidate.is_file():
            settings_file = candidate
            break
    root_build = _build_file(root)
    if settings_file is None and root_build is None:
        raise ProotADBError(
            "UNSUPPORTED_PROJECT",
            "No Gradle Android project detected (settings.gradle or build.gradle not found).",
            details={"project_dir": str(root)},
            hint="Run deploy from an Android project root or pass --project PATH. Only Gradle-based Android projects are supported.",
        )

    wrapper = root / "gradlew"
    if not wrapper.is_file():
        raise ProotADBError(
            "UNSUPPORTED_PROJECT",
            "Gradle wrapper (gradlew) not found in the project.",
            details={"project_dir": str(root), "wrapper": str(wrapper)},
            hint="Generate a wrapper with `gradle wrapper` (or open the project in Android Studio), then retry.",
        )
    if not os.access(str(wrapper), os.X_OK):
        raise ProotADBError(
            "UNSUPPORTED_PROJECT",
            "Gradle wrapper (gradlew) is not executable.",
            details={"project_dir": str(root), "wrapper": str(wrapper)},
            hint="Run `chmod +x gradlew` in the project directory, then retry.",
        )
    wrapper_jar = root / "gradle" / "wrapper" / "gradle-wrapper.jar"
    if not wrapper_jar.is_file():
        raise ProotADBError(
            "UNSUPPORTED_PROJECT",
            "Gradle wrapper JAR not found (gradle/wrapper/gradle-wrapper.jar).",
            details={"project_dir": str(root), "wrapper_jar": str(wrapper_jar)},
            hint="Regenerate the wrapper with `gradle wrapper` or Android Studio, then retry.",
        )

    modules: List[str] = []
    if settings_file is not None:
        modules = parse_settings_modules(_read(settings_file))
    if not modules:
        for child in sorted(root.iterdir()):
            if child.is_dir() and not child.name.startswith(".") and child.name != "buildSrc" and _build_file(child) is not None:
                modules.append(child.name)

    def module_dir(name: str) -> Path:
        return root if name == "" else root / name.replace(":", "/")

    module_dirs: Dict[str, Path] = {}
    app_modules: List[str] = []
    for name in modules:
        directory = module_dir(name)
        build_file = _build_file(directory)
        if build_file is None:
            continue
        module_dirs[name] = directory
        if _is_android_application(_read(build_file)):
            app_modules.append(name)
    if root_build is not None and _is_android_application(_read(root_build)) and "" not in module_dirs:
        module_dirs[""] = root
        app_modules.append("")

    if module is not None:
        selected = module.strip().lstrip(":")
        directory = module_dir(selected)
        build_file = _build_file(directory)
        if build_file is None:
            raise ProotADBError(
                "UNSUPPORTED_PROJECT",
                f"Gradle module not found: {module}",
                details={"project_dir": str(root), "module": module, "modules_found": modules},
                hint="Pass --module with one of the project's Gradle modules.",
            )
        if not _is_android_application(_read(build_file)):
            raise ProotADBError(
                "UNSUPPORTED_PROJECT",
                f"Module :{selected} is not an Android application module (com.android.application not found).",
                details={"project_dir": str(root), "module": selected},
                hint="Choose the app module (for example --module app).",
            )
        selected_module = selected
    else:
        if not app_modules:
            raise ProotADBError(
                "UNSUPPORTED_PROJECT",
                "No Android application module (com.android.application) was found in this Gradle project.",
                details={"project_dir": str(root), "modules_found": modules},
                hint="Only Android application modules can be deployed. Ensure a module applies com.android.application.",
            )
        if len(app_modules) > 1:
            raise ProotADBError(
                "AMBIGUOUS_MODULE",
                "Multiple Android application modules found; select one with --module.",
                details={"project_dir": str(root), "app_modules": [f":{m}" for m in app_modules]},
                hint="Re-run with --module <name>, for example `prootadb deploy --module app --yes`.",
            )
        selected_module = app_modules[0]

    selected_dir = module_dir(selected_module)
    return {
        "project_dir": str(root),
        "module": selected_module,
        "module_label": f":{selected_module}" if selected_module else ":",
        "module_dir": str(selected_dir),
        "app_modules": [f":{m}" for m in app_modules],
        "modules_found": [f":{m}" for m in modules],
        "settings_file": str(settings_file) if settings_file else None,
        "wrapper": str(wrapper),
        "wrapper_jar": str(wrapper_jar),
    }


def _variant_tokens(variant: str) -> List[str]:
    tokens = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", variant)
    return [token.lower() for token in tokens if token]


def find_built_apk(
    module_dir: str,
    variant: str,
    built_after: Optional[float] = None,
) -> Path:
    """Locate and validate the APK produced by the build."""
    apk_root = Path(module_dir) / "build" / "outputs" / "apk"
    if not apk_root.is_dir():
        raise ProotADBError(
            "APK_NOT_FOUND",
            "Build output directory build/outputs/apk was not created.",
            details={"apk_root": str(apk_root), "variant": variant},
            hint="Check that the module applies com.android.application and the build task ran successfully.",
        )
    all_apks = sorted(apk_root.rglob("*.apk"))
    non_test: List[Path] = []
    for candidate in all_apks:
        rel_lower = str(candidate.relative_to(apk_root)).lower()
        name_lower = candidate.name.lower()
        if "androidtest" in rel_lower or name_lower.endswith("-test.apk"):
            continue
        non_test.append(candidate)
    unsigned = [p for p in non_test if "unsigned" in p.name.lower()]
    signed = [p for p in non_test if p not in unsigned]
    pool = signed if signed else unsigned

    tokens = _variant_tokens(variant)
    matched = [p for p in pool if all(tok in str(p.relative_to(apk_root)).lower() for tok in tokens)]
    if not matched:
        raise ProotADBError(
            "APK_NOT_FOUND",
            f"No APK matching variant '{variant}' was found under build/outputs/apk.",
            details={"apk_root": str(apk_root), "variant": variant, "apks_found": [str(p) for p in all_apks]},
            hint="Confirm the variant name (for example debug or release) and that the build produced an APK.",
        )
    if built_after is not None:
        fresh = []
        for candidate in matched:
            try:
                if candidate.stat().st_mtime >= built_after - 2.0:
                    fresh.append(candidate)
            except OSError:
                continue
        if not fresh:
            raise ProotADBError(
                "BUILD_FAILED",
                "The build finished but no freshly built APK was found (only stale APK files exist).",
                details={"apk_root": str(apk_root), "variant": variant, "candidates": [str(p) for p in matched]},
                hint="Clean the build (./gradlew clean) and retry the deploy.",
            )
        matched = fresh
    if len(matched) > 1:
        raise ProotADBError(
            "MULTIPLE_APKS",
            f"Multiple APKs were produced for variant '{variant}'; refusing to guess which one to install.",
            details={"variant": variant, "apks": [str(p) for p in matched]},
            hint="Install the desired APK explicitly with `prootadb install PATH`, or configure a single universal APK.",
        )
    selected = matched[0]
    if selected in unsigned:
        raise ProotADBError(
            "BUILD_FAILED",
            "Only an unsigned APK was produced, which Android will not install.",
            details={"variant": variant, "apk": str(selected)},
            hint="Configure signing for the release variant, or deploy the debug variant.",
        )
    try:
        validate_apk_path(str(selected))
    except ProotADBError as exc:
        exc.details.setdefault("build_apk", str(selected))
        raise
    return selected


def confirm_build(
    output: Any,
    assume_yes: bool = False,
    confirm_fn: Optional[Callable[[], bool]] = None,
    stdin_isatty: Optional[bool] = None,
) -> bool:
    """Require explicit confirmation before executing project Gradle scripts."""
    if assume_yes:
        return True
    if confirm_fn is not None:
        if not confirm_fn():
            raise ProotADBError(
                "CONFIRMATION_REQUIRED",
                "Build cancelled: confirmation was declined.",
                hint="Re-run deploy and confirm to execute the project's Gradle build.",
            )
        return True
    is_tty = sys.stdin.isatty() if stdin_isatty is None else stdin_isatty
    if is_tty and not output.json_mode:
        try:
            answer = input("Gradle builds execute code from this project (wrapper and build scripts). Continue? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() in ("y", "yes"):
            return True
        raise ProotADBError(
            "CONFIRMATION_REQUIRED",
            "Build cancelled: confirmation was declined.",
            hint="Re-run deploy and confirm to execute the project's Gradle build.",
        )
    raise ProotADBError(
        "CONFIRMATION_REQUIRED",
        "Refusing to execute Gradle build scripts without explicit confirmation.",
        details={"project_dir": None},
        hint="Re-run with --yes after reviewing the project's Gradle wrapper and build scripts (or run interactively to confirm).",
    )


def _write_build_log(text: str) -> Optional[str]:
    try:
        path = default_log_file().parent / f"deploy-{time.strftime('%Y%m%d-%H%M%S')}.log"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        return str(path)
    except OSError:
        return None


def run_deploy(
    adb: Any,
    config: Any,
    output: Any,
    project_dir: str = ".",
    module: Optional[str] = None,
    variant: str = "debug",
    launch: bool = True,
    assume_yes: bool = False,
    gradle_args: Optional[List[str]] = None,
    serial: Optional[str] = None,
    timeout: float = 1800.0,
    toolchain: Optional[Toolchain] = None,
    confirm_fn: Optional[Callable[[], bool]] = None,
    stdin_isatty: Optional[bool] = None,
    sleep_fn: Any = time.sleep,
) -> Dict[str, Any]:
    """Build a Gradle Android project, install the APK, and optionally launch it."""
    if not isinstance(variant, str) or not _VARIANT_RE.match(variant.strip()):
        raise ProotADBError(
            "INVALID_ARGUMENT",
            "Invalid build variant. Use letters and digits, for example debug or release.",
            details={"variant": str(variant)[:40]},
        )
    variant = variant.strip()
    project = detect_project(project_dir, module)
    effective_serial = serial or (config.get("default_device") if config is not None else None)
    devices = safe_devices(adb, output=output)
    device = select_device(devices, effective_serial)
    confirm_build(output, assume_yes=assume_yes, confirm_fn=confirm_fn, stdin_isatty=stdin_isatty)

    if toolchain is None:
        from .toolchain import discover_toolchain

        toolchain = discover_toolchain(config=config)

    task_suffix = f"assemble{variant[0].upper()}{variant[1:]}"
    task = f":{project['module']}:{task_suffix}" if project["module"] else task_suffix
    build_env = dict(os.environ)
    if toolchain.sdk_root:
        build_env["ANDROID_HOME"] = toolchain.sdk_root
        build_env["ANDROID_SDK_ROOT"] = toolchain.sdk_root
    java_home = toolchain.java_home()
    if java_home:
        build_env["JAVA_HOME"] = java_home
        java_bin = os.path.join(java_home, "bin")
        build_env["PATH"] = java_bin + os.pathsep + build_env.get("PATH", "")

    cmd = [project["wrapper"], task, "--console=plain"] + list(gradle_args or [])
    if output is not None:
        output.info(
            f"Building {task} in {project['project_dir']} "
            f"(module {project['module_label']}, variant {variant})..."
        )
    started_at = time.time()
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=project["project_dir"],
            env=build_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        exit_code: Optional[int] = proc.returncode
        build_output = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        stderr = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        build_output = stdout + ("\n" + stderr if stderr else "")
    except FileNotFoundError as exc:
        raise ProotADBError(
            "BUILD_FAILED",
            "Gradle wrapper could not be executed.",
            details={"wrapper": project["wrapper"], "reason": str(exc)},
            hint="Check that the wrapper exists and is executable, and that bash is available.",
        )
    except OSError as exc:
        raise ProotADBError(
            "BUILD_FAILED",
            "Gradle wrapper could not be executed.",
            details={"wrapper": project["wrapper"], "reason": str(exc)},
            hint="Check the wrapper permissions and environment.",
        )
    duration = time.monotonic() - started
    log_file = _write_build_log(build_output)
    build_info: Dict[str, Any] = {
        "success": False,
        "task": task,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_seconds": round(duration, 3),
        "log_file": log_file,
    }
    if timed_out or exit_code != 0:
        tail = _tail(build_output)
        if output is not None and tail:
            output.info("Gradle build output (tail):\n" + tail)
        message = (
            f"Gradle build timed out after {timeout:g}s."
            if timed_out
            else f"Gradle build failed (exit code {exit_code})."
        )
        build_info["output_tail"] = tail
        raise ProotADBError(
            "BUILD_FAILED",
            message,
            details={"build": build_info},
            hint="Inspect the build output above and the full build log, fix the project, then retry.",
        )

    apk_path = find_built_apk(project["module_dir"], variant, built_after=started_at)
    build_info["success"] = True
    build_info["apk"] = str(apk_path)
    if output is not None:
        output.info(f"Build succeeded: {apk_path}")

    try:
        inspection = inspect_apk(str(apk_path), toolchain=toolchain)
    except ProotADBError as exc:
        exc.details.setdefault("build", build_info)
        raise
    package_name = inspection.get("package_name")
    if not package_name:
        raise ProotADBError(
            "INSPECTION_FAILED",
            "The built APK could not be inspected for its package name.",
            details={"build": build_info, "inspection": inspection},
            hint="Check the APK with `prootadb inspect` and ensure metadata tools are available (`prootadb doctor`).",
        )

    try:
        install_result = install_apk(
            adb,
            config,
            output,
            str(apk_path),
            serial=device.serial,
            toolchain=toolchain,
            inspection=inspection,
            timeout=max(180.0, min(timeout, 600.0)),
        )
    except ProotADBError as exc:
        exc.details.setdefault("build", build_info)
        raise

    launch_result: Optional[Dict[str, Any]] = None
    if launch:
        try:
            launch_result = launch_app(adb, config, output, package_name, serial=device.serial, sleep_fn=sleep_fn)
        except ProotADBError as exc:
            exc.details.setdefault("build", build_info)
            exc.details.setdefault("install", install_result)
            raise

    stages = {
        "build": "ok",
        "install": "ok",
        "launch": "ok" if launch_result is not None else "skipped",
    }
    return {
        "project": {
            "dir": project["project_dir"],
            "module": project["module_label"],
            "variant": variant,
            "task": task,
            "wrapper": project["wrapper"],
            "settings_file": project["settings_file"],
        },
        "device": device.serial,
        "build": build_info,
        "apk": {
            "package_name": inspection.get("package_name"),
            "version_name": inspection.get("version_name"),
            "version_code": inspection.get("version_code"),
            "min_sdk": inspection.get("min_sdk"),
            "target_sdk": inspection.get("target_sdk"),
            "application_label": inspection.get("application_label"),
            "launchable_activity": inspection.get("launchable_activity"),
            "signing_verified": inspection.get("signing", {}).get("verified"),
        },
        "install": install_result,
        "launch": launch_result,
        "stages": stages,
        "message": f"Deployed {package_name} to {device.serial}",
    }
