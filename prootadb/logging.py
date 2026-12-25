"""Logging setup with secret redaction.

Diagnostic logs go to stderr (and optionally a private log file).  Pairing
codes are registered as transient secrets so they can never appear in log
records, even if ADB echoes them back in an error message.
"""

from __future__ import annotations

import logging as _logging
import os
import sys
from pathlib import Path
from typing import Iterable, Optional, Set, TextIO

LOGGER_NAME = "prootadb"
_SECRETS: Set[str] = set()

_FILE_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_CONSOLE_FORMAT = "prootadb: %(levelname)s: %(message)s"


def register_secret(value: str) -> None:
    """Register a transient secret (such as a pairing code) for redaction."""
    if value:
        _SECRETS.add(value)


def unregister_secret(value: str) -> None:
    """Forget a previously registered secret."""
    _SECRETS.discard(value)


def redact(text: str, extra_secrets: Optional[Iterable[str]] = None) -> str:
    """Replace every registered secret in *text* with ``******``."""
    if not text:
        return text
    result = text
    secrets = set(_SECRETS)
    if extra_secrets:
        secrets.update(s for s in extra_secrets if s)
    # Longest first so a secret that contains another is fully masked.
    for secret in sorted(secrets, key=len, reverse=True):
        if secret and secret in result:
            result = result.replace(secret, "******")
    return result


def _redact_obj(value: object) -> object:
    if isinstance(value, str):
        return redact(value)
    return value


class RedactingFormatter(_logging.Formatter):
    """Formatter that redacts registered secrets from the final message."""

    def format(self, record: _logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact(rendered)


class RedactingFilter(_logging.Filter):
    """Filter that redacts secrets from a record's message and arguments."""

    def filter(self, record: _logging.LogRecord) -> bool:
        record.msg = _redact_obj(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_obj(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _redact_obj(v) for k, v in record.args.items()}
        return True


def get_logger() -> _logging.Logger:
    return _logging.getLogger(LOGGER_NAME)


def _default_state_dir() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "prootadb"


def default_log_file() -> Path:
    return _default_state_dir() / "logs" / "prootadb.log"


def _make_file_handler(path: Path) -> Optional[_logging.Handler]:
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        # Create with private permissions before handing it to FileHandler.
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        handler = _logging.FileHandler(str(path), encoding="utf-8")
        handler.setLevel(_logging.DEBUG)
        handler.setFormatter(RedactingFormatter(_FILE_FORMAT))
        handler.addFilter(RedactingFilter())
        return handler
    except OSError:
        return None


def setup_logging(
    verbose: int = 0,
    quiet: bool = False,
    log_file: Optional[str] = None,
    no_log: bool = False,
    stderr: Optional[TextIO] = None,
) -> _logging.Logger:
    """Configure the ``prootadb`` logger.

    Console level: WARNING by default, INFO with ``-v``, DEBUG with ``-vv``,
    ERROR with ``-q``.  File logging is DEBUG and can be disabled with
    ``--no-log`` or ``PROOTADB_NO_LOG=1``.
    """
    logger = get_logger()
    logger.setLevel(_logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover - defensive
            pass

    if quiet:
        console_level = _logging.ERROR
    elif verbose >= 2:
        console_level = _logging.DEBUG
    elif verbose == 1:
        console_level = _logging.INFO
    else:
        console_level = _logging.WARNING

    console = _logging.StreamHandler(stderr if stderr is not None else sys.stderr)
    console.setLevel(console_level)
    console.setFormatter(RedactingFormatter(_CONSOLE_FORMAT))
    console.addFilter(RedactingFilter())
    logger.addHandler(console)

    env_disabled = os.environ.get("PROOTADB_NO_LOG", "").strip().lower() in ("1", "true", "yes")
    if not no_log and not env_disabled:
        path = Path(log_file).expanduser() if log_file else default_log_file()
        file_handler = _make_file_handler(path)
        if file_handler is not None:
            logger.addHandler(file_handler)

    return logger
