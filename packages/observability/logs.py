"""One log format for every ProcIntel process.

Call ``configure_logging("api")`` (or "scheduler", "worker", ...) once when
a process starts. From then on every log line goes to standard output as one
JSON object, or as one readable line with ``PROCINTEL_LOG_FORMAT=text``. Each
line carries the time in UTC, the level, the process, the logger and the
message. It also carries the request ID and the tenant of the work in
progress when there is one, plus any ``extra={...}`` fields.

Secrets that slip into a message, a field or a traceback are replaced with
``<hidden>`` before the line is written. That covers database passwords in
URLs, bearer tokens, ProcIntel and OpenAI-style API keys, and
``password=``/``api_key=``-style pairs.

Settings (environment):
    PROCINTEL_LOG_LEVEL   DEBUG, INFO (default), WARNING or ERROR
    PROCINTEL_LOG_FORMAT  json (default) or text
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, TextIO

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "procintel_request_id", default=None
)
tenant_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "procintel_tenant_id", default=None
)

# Libraries that log every HTTP call or SQL statement at INFO. The enrichment
# step makes thousands of calls a night, and some carry keys in query strings.
_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "asyncio",
    "sqlalchemy.engine",
    "urllib3",
    "botocore",
    "boto3",
    "s3transfer",
)

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # scheme://user:password@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s:/@\"']+:)[^\s@/]+@"), r"\1<hidden>@"),
    (re.compile(r"(?i)\b(bearer\s+)[a-z0-9._~+/=-]{8,}"), r"\1<hidden>"),
    # ProcIntel API keys: pk_<tenant uuid>_<secret>
    (re.compile(r"\bpk_[0-9a-fA-F-]{36}_[A-Za-z0-9_-]{8,}"), "pk_<hidden>"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "sk-<hidden>"),
    (
        re.compile(
            # (?<![a-z]) rather than \b, so SMTP_PASSWORD= and db_password: match.
            r"(?i)(?<![a-z])((?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|client[_-]?secret"
            r"|token|secret|password|passwd)[\"']?\s*[=:]\s*[\"']?)[^\s\"'&,;}\\]{4,}"
        ),
        r"\1<hidden>",
    ),
)

_STANDARD_ATTRIBUTES = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime", "taskName", "color_message"}  # uvicorn adds color_message


def redact(text: str) -> str:
    """Hide credentials in free text."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {str(key): _scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_scrub(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))


def _fields(record: logging.LogRecord) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    request_id = getattr(record, "request_id", None) or request_id_var.get()
    if request_id:
        fields["request_id"] = request_id
    tenant_id = getattr(record, "tenant_id", None) or tenant_id_var.get()
    if tenant_id:
        fields["tenant_id"] = str(tenant_id)
    for key, value in record.__dict__.items():
        if key in _STANDARD_ATTRIBUTES or key.startswith("_") or key in fields or value is None:
            continue
        fields[key] = _scrub(value)
    return fields


class JsonFormatter(logging.Formatter):
    """One JSON object per line; multi-line messages and tracebacks stay on it."""

    def __init__(self, service: str = "procintel") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        entry.update(_fields(record))
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        if record.stack_info:
            entry["stack"] = redact(self.formatStack(record.stack_info))
        return json.dumps(entry, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """A readable line for a terminal: time, level, process, logger, message, fields."""

    def __init__(self, service: str = "procintel") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        when = datetime.fromtimestamp(record.created, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        line = f"{when}Z {record.levelname:<7} {self.service} {record.name}: {redact(record.getMessage())}"
        fields = _fields(record)
        if fields:
            line += " [" + " ".join(f"{key}={value}" for key, value in fields.items()) + "]"
        if record.exc_info:
            line += "\n" + redact(self.formatException(record.exc_info))
        return line


class _ConsoleHandler(logging.StreamHandler):
    """Writes to the *current* sys.stdout, so test capture and redirects work."""

    def __init__(self, stream: TextIO | None = None) -> None:
        super().__init__(stream or sys.stdout)
        self._fixed_stream = stream is not None

    def emit(self, record: logging.LogRecord) -> None:
        if not self._fixed_stream:
            self.stream = sys.stdout
        super().emit(record)


def _level(value: str | int | None) -> int:
    if isinstance(value, int):
        return value
    name = (value or os.environ.get("PROCINTEL_LOG_LEVEL") or "INFO").strip().upper()
    resolved = logging.getLevelName(name)
    return resolved if isinstance(resolved, int) else logging.INFO


def configure_logging(
    service: str,
    *,
    level: str | int | None = None,
    fmt: str | None = None,
    stream: TextIO | None = None,
) -> logging.Handler:
    """Send every logger through one formatted handler. Safe to call twice."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_procintel", False):
            root.removeHandler(handler)
    handler = _ConsoleHandler(stream)
    handler._procintel = True  # type: ignore[attr-defined]
    chosen = (fmt or os.environ.get("PROCINTEL_LOG_FORMAT") or "json").strip().lower()
    handler.setFormatter(TextFormatter(service) if chosen == "text" else JsonFormatter(service))
    root.addHandler(handler)
    root.setLevel(_level(level))

    # Uvicorn installs its own text handlers before the app is imported.
    # Route its lines through ours instead. The API writes its own request
    # line (with the request ID), so uvicorn's access line is switched off.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.captureWarnings(True)
    return handler


class RepeatedFailure:
    """For polling loops that retry every few seconds: log the first failure
    with its traceback, then at most one line per ``interval_seconds`` while
    it keeps failing, and one line when the loop works again."""

    def __init__(
        self,
        logger: logging.Logger,
        label: str,
        *,
        interval_seconds: float = 600.0,
        clock: Any = None,
    ) -> None:
        import time

        self.logger = logger
        self.label = label
        self.interval_seconds = interval_seconds
        self._clock = clock or time.monotonic
        self.consecutive = 0
        self._last_logged: float | None = None

    def failed(self, exc: BaseException) -> bool:
        self.consecutive += 1
        now = self._clock()
        if self._last_logged is not None and now - self._last_logged < self.interval_seconds:
            return False
        self._last_logged = now
        suffix = f" ({self.consecutive} failures in a row)" if self.consecutive > 1 else ""
        self.logger.error(
            "%s: FAILED -> %s: %s%s",
            self.label,
            type(exc).__name__,
            exc,
            suffix,
            exc_info=(type(exc), exc, exc.__traceback__) if self.consecutive == 1 else None,
            extra={"event": "loop_failed", "loop": self.label, "consecutive_failures": self.consecutive},
        )
        return True

    def ok(self) -> None:
        if self.consecutive:
            self.logger.info(
                "%s: working again after %d failed attempt(s)",
                self.label,
                self.consecutive,
                extra={"event": "loop_recovered", "loop": self.label, "consecutive_failures": self.consecutive},
            )
        self.consecutive = 0
        self._last_logged = None
