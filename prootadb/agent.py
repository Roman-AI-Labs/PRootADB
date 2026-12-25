"""Safe OpenCode / AGENTS.md integration.

``prootadb agent init`` inserts (or refreshes) a clearly marked, removable
PRootADB section in a project's AGENTS.md.  Existing instructions are always
preserved.  ``agent remove`` deletes only the managed section.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .errors import ProotADBError

BEGIN_MARKER = "<!-- PROOTADB:BEGIN -->"
END_MARKER = "<!-- PROOTADB:END -->"
TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "agents_section.md"


def load_template() -> str:
    try:
        return TEMPLATE_PATH.read_text(encoding="utf-8").strip("\n")
    except OSError as exc:
        raise ProotADBError(
            "MISSING_DEPENDENCY",
            "PRootADB's AGENTS.md template is missing from the installation.",
            details={"template": str(TEMPLATE_PATH), "reason": str(exc)},
            hint="Reinstall PRootADB with scripts/install.sh or pip install.",
        )


def render_block(template: Optional[str] = None) -> str:
    body = template if template is not None else load_template()
    return f"{BEGIN_MARKER}\n{body.rstrip()}\n{END_MARKER}\n"


def resolve_agents_path(path: Optional[str] = None) -> Path:
    """Resolve a directory or file argument to the target AGENTS.md path."""
    if path is None:
        return Path.cwd() / "AGENTS.md"
    target = Path(path).expanduser()
    if target.exists():
        if target.is_dir():
            return target / "AGENTS.md"
        return target
    if target.suffix.lower() == ".md":
        return target
    return target / "AGENTS.md"


def _check_parent(target: Path) -> None:
    parent = target.parent
    if not parent.exists() or not parent.is_dir():
        raise ProotADBError(
            "INVALID_ARGUMENT",
            f"Target directory does not exist: {parent}",
            details={"path": str(target)},
            hint="Create the directory first or pass --path to an existing directory or AGENTS.md file.",
        )


def _check_regular_or_missing(target: Path) -> Optional[os.stat_result]:
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProotADBError("UNSAFE_PATH", f"Could not inspect {target}: {exc}")
    if stat.S_ISLNK(st.st_mode):
        raise ProotADBError(
            "UNSAFE_PATH",
            f"Refusing to modify symlink: {target}",
            details={"path": str(target)},
            hint="Point --path at the real AGENTS.md file, or replace the symlink with a regular file.",
        )
    if not stat.S_ISREG(st.st_mode):
        raise ProotADBError(
            "UNSAFE_PATH",
            f"Refusing to modify non-regular file: {target}",
            details={"path": str(target)},
        )
    return st


def _read_agents(target: Path) -> str:
    try:
        return target.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProotADBError(
            "UNSAFE_PATH",
            f"{target} is not valid UTF-8 text; refusing to modify it.",
            details={"path": str(target), "reason": str(exc)},
        )
    except OSError as exc:
        raise ProotADBError("UNSAFE_PATH", f"Could not read {target}: {exc}", details={"path": str(target)})


def _atomic_write(target: Path, text: str, mode: int) -> None:
    _check_regular_or_missing(target)
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".agents.", suffix=".tmp", dir=str(target.parent))
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        raise ProotADBError(
            "PERMISSION_DENIED",
            f"Could not write {target}: {exc}",
            details={"path": str(target), "reason": str(exc)},
        )
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def find_block(text: str) -> Optional[Tuple[int, int]]:
    """Return (start, end) character offsets of the managed block, or None.

    Raises AGENTS_MALFORMED if only one marker is present or markers are out of
    order, so a damaged file is never silently rewritten.
    """
    begin = text.find(BEGIN_MARKER)
    end_marker_pos = text.find(END_MARKER)
    if begin == -1 and end_marker_pos == -1:
        return None
    if begin == -1 or end_marker_pos == -1 or end_marker_pos < begin:
        raise ProotADBError(
            "AGENTS_MALFORMED",
            "AGENTS.md contains an incomplete or out-of-order PRootADB managed block.",
            hint=(
                f"Repair the file so the section between {BEGIN_MARKER} and {END_MARKER} is complete, "
                "or remove those marker lines manually, then retry."
            ),
        )
    end = end_marker_pos + len(END_MARKER)
    if end < len(text) and text[end] == "\n":
        end += 1
    return begin, end


def agents_init(path: Optional[str] = None, template: Optional[str] = None) -> Dict[str, Any]:
    """Create or update the managed PRootADB section in AGENTS.md."""
    target = resolve_agents_path(path)
    _check_parent(target)
    st = _check_regular_or_missing(target)
    block = render_block(template)
    if st is None:
        _atomic_write(target, block, 0o644)
        return {
            "path": str(target),
            "created": True,
            "updated": False,
            "changed": True,
            "preserved_existing": False,
            "integrated": True,
            "up_to_date": True,
        }
    mode = stat.S_IMODE(st.st_mode)
    existing = _read_agents(target)
    span = find_block(existing)
    if span is not None:
        start, end = span
        new_text = existing[:start] + block + existing[end:]
        created = False
        updated = True
    else:
        if existing.strip():
            prefix = existing
            if not prefix.endswith("\n"):
                prefix += "\n"
            new_text = prefix + "\n" + block
        else:
            new_text = block
        created = False
        updated = False
    changed = new_text != existing
    if changed:
        _atomic_write(target, new_text, mode)
    return {
        "path": str(target),
        "created": created,
        "updated": bool(updated and changed),
        "changed": changed,
        "preserved_existing": True,
        "integrated": True,
        "up_to_date": True,
    }


def agents_status(path: Optional[str] = None, template: Optional[str] = None) -> Dict[str, Any]:
    target = resolve_agents_path(path)
    result: Dict[str, Any] = {
        "path": str(target),
        "exists": False,
        "integrated": False,
        "up_to_date": False,
        "has_other_content": False,
        "malformed": False,
    }
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return result
    except OSError:
        return result
    result["exists"] = True
    if not stat.S_ISREG(st.st_mode):
        result["error"] = "target is not a regular file"
        return result
    text = _read_agents(target)
    try:
        span = find_block(text)
    except ProotADBError:
        result["malformed"] = True
        return result
    if span is None:
        result["has_other_content"] = bool(text.strip())
        return result
    start, end = span
    result["integrated"] = True
    result["up_to_date"] = text[start:end] == render_block(template)
    result["has_other_content"] = bool((text[:start] + text[end:]).strip())
    return result


def agents_remove(path: Optional[str] = None) -> Dict[str, Any]:
    """Remove only the managed PRootADB section from AGENTS.md."""
    target = resolve_agents_path(path)
    st = _check_regular_or_missing(target)
    if st is None:
        return {
            "path": str(target),
            "removed": False,
            "changed": False,
            "file_deleted": False,
            "has_other_content": False,
            "message": "No AGENTS.md found; nothing to remove.",
        }
    mode = stat.S_IMODE(st.st_mode)
    text = _read_agents(target)
    span = find_block(text)
    if span is None:
        return {
            "path": str(target),
            "removed": False,
            "changed": False,
            "file_deleted": False,
            "has_other_content": bool(text.strip()),
            "message": "PRootADB section not found; file left unchanged.",
        }
    start, end = span
    before = text[:start].rstrip("\n")
    after = text[end:].lstrip("\n")
    if before.strip() and after.strip():
        new_text = before + "\n\n" + after
    elif before.strip():
        new_text = before + "\n"
    elif after.strip():
        new_text = after
    else:
        new_text = ""
    if not new_text.strip():
        try:
            os.unlink(target)
        except OSError as exc:
            raise ProotADBError("PERMISSION_DENIED", f"Could not remove {target}: {exc}", details={"path": str(target)})
        return {
            "path": str(target),
            "removed": True,
            "changed": True,
            "file_deleted": True,
            "has_other_content": False,
            "message": "Removed the PRootADB section and deleted the now-empty AGENTS.md.",
        }
    if not new_text.endswith("\n"):
        new_text += "\n"
    changed = new_text != text
    if changed:
        _atomic_write(target, new_text, mode)
    return {
        "path": str(target),
        "removed": True,
        "changed": changed,
        "file_deleted": False,
        "has_other_content": bool(new_text.strip()),
        "message": "Removed the PRootADB section; existing instructions were preserved.",
    }
