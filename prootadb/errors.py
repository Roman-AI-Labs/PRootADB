"""Structured error types, stable error codes, and process exit codes."""

from __future__ import annotations

from typing import Any, Dict, Optional

# Stable process exit codes.  Never renumber existing entries; add new ones.
EXIT_CODES: Dict[str, int] = {
    "OK": 0,
    "GENERAL_ERROR": 1,
    "INVALID_ARGUMENT": 2,
    "ADB_NOT_FOUND": 3,
    "ADB_SERVER_FAILED": 4,
    "UNSUPPORTED_ENVIRONMENT": 5,
    "DEVICE_NOT_FOUND": 6,
    "DEVICE_UNAUTHORIZED": 7,
    "DEVICE_OFFLINE": 8,
    "MULTIPLE_DEVICES": 9,
    "PAIRING_REQUIRED": 10,
    "PAIRING_FAILED": 11,
    "CONNECTION_FAILED": 12,
    "APK_NOT_FOUND": 13,
    "APK_INVALID": 14,
    "INSTALL_FAILED": 15,
    "UNINSTALL_FAILED": 16,
    "PACKAGE_NOT_FOUND": 17,
    "LAUNCH_FAILED": 18,
    "LOGS_FAILED": 19,
    "BUILD_FAILED": 20,
    "UNSUPPORTED_PROJECT": 21,
    "CONFIRMATION_REQUIRED": 22,
    "MISSING_DEPENDENCY": 23,
    "INSPECTION_FAILED": 24,
    "PERMISSION_DENIED": 25,
    "UNSAFE_PATH": 26,
    "CONFIG_ERROR": 27,
    "TIMEOUT": 28,
    "UNSAFE_SERVER_SOCKET": 29,
    "STOP_FAILED": 30,
    "AMBIGUOUS_MODULE": 31,
    "MULTIPLE_APKS": 32,
    "AGENTS_MALFORMED": 33,
    "PACKAGE_LIST_FAILED": 34,
    "INFO_FAILED": 35,
    "INTERRUPTED": 130,
}


def exit_code_for(code: str) -> int:
    """Return the stable process exit code for an error code."""
    return EXIT_CODES.get(code, EXIT_CODES["GENERAL_ERROR"])


class ProotADBError(Exception):
    """An expected, structured PRootADB failure.

    ``code`` is a stable machine-readable identifier, ``message`` is a concise
    human explanation, ``details`` holds structured context, and ``hint``
    optionally tells the user (or agent) what to do next.
    """

    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        hint: Optional[str] = None,
        exit_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: Dict[str, Any] = dict(details or {})
        self.hint = hint
        self.exit_code = exit_code if exit_code is not None else exit_code_for(code)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        if self.hint:
            payload["hint"] = self.hint
        return payload

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.message}"
