"""Human and machine-readable output handling.

Rules that keep JSON output parseable:
  * In ``--json`` mode, stdout receives exactly one JSON document.
  * Progress, warnings, prompts, and diagnostics always go to stderr.
  * Human-readable results are printed to stdout only when ``--json`` is off.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Dict, Optional, TextIO

from .errors import ProotADBError

_COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "cyan": "\033[36m",
}


class Output:
    """Centralized output helper for one CLI invocation."""

    def __init__(
        self,
        json_mode: bool = False,
        operation: str = "",
        stdout: Optional[TextIO] = None,
        stderr: Optional[TextIO] = None,
        color: Optional[bool] = None,
        quiet: bool = False,
    ) -> None:
        self.json_mode = bool(json_mode)
        self.operation = operation
        self.out: TextIO = stdout if stdout is not None else sys.stdout
        self.err: TextIO = stderr if stderr is not None else sys.stderr
        self.quiet = bool(quiet)
        if color is None:
            if self.json_mode or os.environ.get("NO_COLOR"):
                color = False
            else:
                try:
                    color = bool(self.out.isatty())
                except Exception:
                    color = False
        self.color = bool(color)

    # -- styling ---------------------------------------------------------
    def style(self, text: str, style: str) -> str:
        if not self.color:
            return text
        code = _COLORS.get(style)
        if not code:
            return text
        return f"{code}{text}{_COLORS['reset']}"

    def bold(self, text: str) -> str:
        return self.style(text, "bold")

    def ok_mark(self) -> str:
        return self.style("[ok]", "green")

    def warn_mark(self) -> str:
        return self.style("[warn]", "yellow")

    def fail_mark(self) -> str:
        return self.style("[fail]", "red")

    def info_mark(self) -> str:
        return self.style("[info]", "cyan")

    # -- streams ---------------------------------------------------------
    def info(self, message: str) -> None:
        """Progress/diagnostic message; always stderr, suppressed by --quiet."""
        if not self.quiet:
            print(message, file=self.err)

    def debug(self, message: str) -> None:
        print(message, file=self.err)

    def warn(self, message: str) -> None:
        prefix = "" if self.json_mode else "warning: "
        print(f"{prefix}{message}", file=self.err)

    def error(self, message: str) -> None:
        print(f"error: {message}", file=self.err)

    def line(self, message: str = "") -> None:
        """Write a human result line to stdout (never in JSON mode)."""
        if not self.json_mode:
            print(message, file=self.out)

    def field(self, label: str, value: Any, indent: int = 0) -> None:
        """Write ``label: value`` to stdout in human mode."""
        if self.json_mode:
            return
        pad = " " * indent
        print(f"{pad}{label}: {value}", file=self.out)

    # -- result envelopes ------------------------------------------------
    def write_json(self, payload: Dict[str, Any]) -> None:
        self.out.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        self.out.flush()

    def emit_success(
        self,
        data: Optional[Dict[str, Any]] = None,
        human: Optional[Callable[["Output"], None]] = None,
        operation: Optional[str] = None,
    ) -> int:
        op = operation or self.operation
        if self.json_mode:
            payload: Dict[str, Any] = {"success": True, "operation": op}
            if data:
                payload.update(data)
            payload["error"] = None
            self.write_json(payload)
        elif human is not None:
            human(self)
        return 0

    def emit_failure(
        self,
        err: ProotADBError,
        operation: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> int:
        op = operation or self.operation
        if self.json_mode:
            payload: Dict[str, Any] = {"success": False, "operation": op}
            if extra:
                payload.update(extra)
            payload["error"] = err.to_dict()
            self.write_json(payload)
        else:
            self.error(err.message)
            if err.hint:
                print(f"hint: {err.hint}", file=self.err)
        return err.exit_code
