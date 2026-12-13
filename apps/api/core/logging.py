"""Single-line structured JSON logging with context propagation and secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_REDACTED = "[REDACTED]"

_request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
_tenant_id_var: ContextVar[str | None] = ContextVar("tenant_id", default=None)
_user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
_job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "raw_payload",
    "document_payload",
    "file_bytes",
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), rf"\1{_REDACTED}"),
    (re.compile(r"(?i)(://[^:\s/]+:)[^@\s/]+(@)"), rf"\1{_REDACTED}\2"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), _REDACTED),
    (re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"), _REDACTED),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|token|api_key|apikey|authorization)"
            r"(\s*[=:]\s*)([^\s,;]+)"
        ),
        rf"\1\2{_REDACTED}",
    ),
)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def set_log_context(
    *,
    request_id: str | None = None,
    tenant_id: str | None = None,
    user_id: str | None = None,
    job_id: str | None = None,
) -> None:
    """Bind correlation identifiers to the current async execution context."""
    if request_id is not None:
        _request_id_var.set(request_id)
    if tenant_id is not None:
        _tenant_id_var.set(tenant_id)
    if user_id is not None:
        _user_id_var.set(user_id)
    if job_id is not None:
        _job_id_var.set(job_id)


def clear_log_context() -> None:
    """Reset all correlation identifiers in the current async execution context."""
    _request_id_var.set(None)
    _tenant_id_var.set(None)
    _user_id_var.set(None)
    _job_id_var.set(None)


def get_log_context() -> dict[str, str | None]:
    """Return a snapshot of the active correlation identifiers."""
    return {
        "request_id": _request_id_var.get(),
        "tenant_id": _tenant_id_var.get(),
        "user_id": _user_id_var.get(),
        "job_id": _job_id_var.get(),
    }


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(token in lowered for token in _SENSITIVE_KEY_TOKENS)


def redact_string(value: str) -> str:
    """Scrub known credential/token patterns from free-form text."""
    sanitized = value
    for pattern, replacement in _SECRET_PATTERNS:
        sanitized = pattern.sub(replacement, sanitized)
    return sanitized


def sanitize_value(value: Any, *, key: str | None = None) -> Any:
    """Recursively redact sensitive keys and inline secret patterns."""
    if key is not None and _is_sensitive_key(key):
        return _REDACTED
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, dict):
        return {str(k): sanitize_value(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_value(item) for item in value]
    return value


class JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with required observability fields."""

    def __init__(self, *, service: str = "api") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        """Serialize a LogRecord into a single-line redacted JSON object."""
        ctx = get_log_context()
        raw_event = getattr(record, "event", None) or record.getMessage()

        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "request_id": getattr(record, "request_id", None) or ctx["request_id"],
            "tenant_id": getattr(record, "tenant_id", None) or ctx["tenant_id"],
            "user_id": getattr(record, "user_id", None) or ctx["user_id"],
            "job_id": getattr(record, "job_id", None) or ctx["job_id"],
            "event": sanitize_value(str(raw_event)),
        }

        if record.exc_info:
            exc_type = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
            exc_msg = redact_string(str(record.exc_info[1])) if record.exc_info[1] else ""
            payload["exception"] = {"type": exc_type, "message": exc_msg}

        for attr_name, attr_value in record.__dict__.items():
            if attr_name in _STANDARD_RECORD_ATTRS or attr_name in payload:
                continue
            if attr_name.startswith("_"):
                continue
            payload[attr_name] = sanitize_value(attr_value, key=attr_name)

        return json.dumps(payload, separators=(",", ":"), default=str)


def configure_logging(*, level: str = "INFO", service: str = "api") -> None:
    """Configure root logging to emit single-line JSON to stdout."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler(stream=sys.stdout)
    handler.setFormatter(JsonFormatter(service=service))

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    for noisy_logger in ("uvicorn.access",):
        logging.getLogger(noisy_logger).handlers.clear()
        logging.getLogger(noisy_logger).propagate = False


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped logger."""
    return logging.getLogger(name)
