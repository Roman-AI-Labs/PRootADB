"""APK file validation shared by inspect, install, and deploy."""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass

from .errors import ProotADBError


@dataclass
class ApkFile:
    path: str
    size: int

    def to_dict(self) -> dict:
        return {"path": self.path, "size_bytes": self.size}


def validate_apk_path(path_str: str) -> ApkFile:
    """Validate that *path_str* points to a readable, structurally valid APK.

    Raises a structured ProotADBError (APK_NOT_FOUND, APK_INVALID, or
    PERMISSION_DENIED).  Filenames containing spaces are handled normally.
    """
    if not isinstance(path_str, str) or not path_str.strip():
        raise ProotADBError("INVALID_ARGUMENT", "An APK path is required.")
    if "\x00" in path_str:
        raise ProotADBError("APK_INVALID", "APK path contains invalid characters.")
    expanded = os.path.abspath(os.path.expanduser(path_str))
    if not os.path.exists(expanded):
        raise ProotADBError(
            "APK_NOT_FOUND",
            f"APK file not found: {expanded}",
            details={"path": expanded},
            hint="Check the path; quote filenames that contain spaces.",
        )
    if os.path.isdir(expanded):
        raise ProotADBError(
            "APK_INVALID",
            f"APK path is a directory, not an APK file: {expanded}",
            details={"path": expanded},
        )
    if not os.path.isfile(expanded):
        raise ProotADBError(
            "APK_INVALID",
            f"APK path is not a regular file: {expanded}",
            details={"path": expanded},
        )
    if not expanded.lower().endswith(".apk"):
        raise ProotADBError(
            "APK_INVALID",
            f"APK path must end with .apk: {expanded}",
            details={"path": expanded},
        )
    if not os.access(expanded, os.R_OK):
        raise ProotADBError(
            "PERMISSION_DENIED",
            f"APK file is not readable: {expanded}",
            details={"path": expanded},
        )
    try:
        size = os.path.getsize(expanded)
    except OSError as exc:
        raise ProotADBError("APK_INVALID", f"Could not read APK file: {expanded}", details={"reason": str(exc)})
    if size <= 0:
        raise ProotADBError("APK_INVALID", f"APK file is empty: {expanded}", details={"path": expanded, "size_bytes": size})
    if not zipfile.is_zipfile(expanded):
        raise ProotADBError(
            "APK_INVALID",
            f"File is not a valid APK/ZIP archive: {expanded}",
            details={"path": expanded},
        )
    try:
        with zipfile.ZipFile(expanded) as archive:
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError) as exc:
        raise ProotADBError(
            "APK_INVALID",
            f"Could not read APK archive: {expanded}",
            details={"path": expanded, "reason": str(exc)},
        )
    if "AndroidManifest.xml" not in names:
        raise ProotADBError(
            "APK_INVALID",
            f"Archive is missing AndroidManifest.xml and is not a valid APK: {expanded}",
            details={"path": expanded},
        )
    return ApkFile(path=expanded, size=size)
