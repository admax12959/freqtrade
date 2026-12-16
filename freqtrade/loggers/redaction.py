"""Log redaction utilities preventing tokens and secrets from leaking to log outputs."""

from __future__ import annotations

import logging
import re


_REDACTED = "[REDACTED]"
_DEFAULT_FORMATTER = logging.Formatter()

_QUERY_SECRET_RE = re.compile(
    r"([?&](?:token|ws_token|access_token|refresh_token|api_key|apikey|secret|password)=)"
    r"(?:\[REDACTED\]|[^&\s\"'\]\)\}]+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(
    r"(\bBearer\s+)[A-Za-z0-9._\-+/=]{6,}",
    re.IGNORECASE,
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")


def redact_sensitive_text(text: str) -> str:
    """Redact tokens, Bearer credentials, and JWTs from a string without touching benign text."""
    if not text:
        return text
    lower = text.lower()
    if "=" not in text and "bearer " not in lower and "eyj" not in lower:
        return text
    redacted = _QUERY_SECRET_RE.sub(rf"\1{_REDACTED}", text)
    redacted = _BEARER_RE.sub(rf"\1{_REDACTED}", redacted)
    redacted = _JWT_RE.sub(_REDACTED, redacted)
    return redacted


class SensitiveDataFilter(logging.Filter):
    """Idempotent logging filter that scrubs secrets from formatted messages and tracebacks.

    Redacts the fully formatted message (only rewriting ``record.msg``/``record.args`` when a
    secret is actually matched) so ``%s``/``%(name)s`` placeholders in format templates are never
    corrupted into ``TypeError`` and split patterns such as ``("Bearer %s", secret)`` or exception
    objects are also scrubbed.

    Attach to handlers (not just loggers) so records propagated from child loggers such as
    ``uvicorn.error`` (e.g. ``WebSocket /api/v1/message/ws?token=...``) are also scrubbed.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            formatted = record.getMessage()
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
        else:
            redacted = redact_sensitive_text(formatted)
            if redacted != formatted:
                record.msg = redacted
                record.args = None

        if isinstance(record.exc_text, str):
            redacted_exc = redact_sensitive_text(record.exc_text)
            if redacted_exc != record.exc_text:
                record.exc_text = redacted_exc
        elif isinstance(record.exc_info, tuple) and record.exc_info[0] is not None:
            try:
                raw_exc = _DEFAULT_FORMATTER.formatException(record.exc_info)
            except Exception:
                raw_exc = ""
            if raw_exc:
                redacted_exc = redact_sensitive_text(raw_exc)
                if redacted_exc != raw_exc:
                    record.exc_text = redacted_exc

        return True
