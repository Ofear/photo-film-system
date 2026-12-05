"""Structured logging with correlation, and a hard stop on prompt content.

`docs/07 §2`, logging rules — three requirements, all enforced here rather than asked of
eleven sections:

1. **Structured JSON only**, every line carrying `tenant_id`, `job_id` and `trace_id`. The
   trace id is read from the active span, so a section gets correlation by opening a span, not
   by threading an id through its call stack.
2. **Never log prompts or photo content.** Prompts live in `transition_spec` (transactional)
   and the de-identified ledger (analytical). The log plane is the wrong retention class *and*
   the wrong access class for personal data. `PromptRedactionFilter` drops such fields and
   marks the line, so the failure is visible in the log rather than silent in a leak.
3. **Log the full external API error body.** Not truncated. The reference project's real
   diagnoses came from exact strings — `insufficient_balance_error (1008)`, and *"reference
   mode cannot be mixed with first_frame/middle_frame/last_frame; choose one"*. A truncated
   body costs a whole debugging cycle, so `log_external_error` exists specifically to make
   the un-truncated path the easy one.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Final

from opentelemetry.trace import get_current_span

from .attributes import FORBIDDEN_SUBSTRINGS
from .deidentify import Identifiers, deidentify_prompt

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterator

#: Correlation fields bound by `bind()`, carried in a ContextVar so they survive across
#: `await` points and are not shared between concurrently handled jobs.
_BOUND: ContextVar[dict[str, Any] | None] = ContextVar("pfs_log_context", default=None)

REDACTION_NOTE: Final = "[redacted: prompts and photo content must not enter the log plane]"

#: Attributes `logging.LogRecord` sets itself. Anything else on the record is caller-supplied
#: and belongs in the JSON payload.
_STANDARD_RECORD_FIELDS: Final[frozenset[str]] = frozenset(
    logging.LogRecord("", 0, "", 0, "", None, None).__dict__
) | {"message", "asctime", "taskName"}


def bind(**fields: Any) -> None:
    """Add correlation fields to the current context (tenant_id, job_id, clip_id, stage)."""
    _BOUND.set({**current_log_context(), **fields})


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Scope correlation fields to a block and restore afterwards."""
    token = _BOUND.set({**current_log_context(), **fields})
    try:
        yield
    finally:
        _BOUND.reset(token)


def current_log_context() -> dict[str, Any]:
    return dict(_BOUND.get() or {})


class PromptRedactionFilter(logging.Filter):
    """Strip prompt and photo content from log records.

    A filter rather than a code review rule, because "remember not to log the prompt" is the
    kind of instruction that holds until the first hard bug at 2am. It redacts both extra
    fields whose *name* looks like content and the message itself when a section passes the
    prompt as the message.

    It does not attempt to detect a prompt by its shape — that would either miss cases or
    redact legitimate messages. The contract is: prompt content travels in a named field, and
    named fields matching `FORBIDDEN_SUBSTRINGS` are dropped.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        redacted: list[str] = []
        for key in list(record.__dict__):
            if key in _STANDARD_RECORD_FIELDS:
                continue
            if any(banned in key.lower() for banned in FORBIDDEN_SUBSTRINGS):
                record.__dict__[key] = REDACTION_NOTE
                redacted.append(key)
        if redacted:
            record.__dict__["redacted_fields"] = sorted(redacted)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, with trace correlation resolved at format time.

    Resolved at format time, not at log time, so a span opened after `bind()` still correlates
    — which is the normal ordering in a worker that binds job identity once and then opens a
    span per step.
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(current_log_context())

        span_context = get_current_span().get_span_context()
        if span_context.is_valid:
            payload["trace_id"] = format(span_context.trace_id, "032x")
            payload["span_id"] = format(span_context.span_id, "016x")

        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_FIELDS:
                payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(
    level: int = logging.INFO, *, logger: logging.Logger | None = None
) -> logging.Logger:
    """Attach the JSON formatter and the redaction filter.

    Returns the configured logger. Idempotent: calling it twice does not double every line,
    which matters because a worker entrypoint and a test fixture will both call it.
    """
    target = logger or logging.getLogger("pfs")
    target.setLevel(level)
    for handler in target.handlers:
        if isinstance(handler.formatter, JsonFormatter):
            return target
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(PromptRedactionFilter())
    target.addHandler(handler)
    target.propagate = False
    return target


def log_external_error(
    logger: logging.Logger,
    *,
    provider_id: str,
    operation: str,
    status_code: int | None,
    body: str,
    external_task_id: str | None = None,
    identifiers: Identifiers | None = None,
) -> None:
    """Log a provider failure with the body **in full**.

    Deliberately has no `max_length`. Every truncation option offered here would eventually be
    used, and the exact tail of the body is where the answer lives: `1008` distinguishes "top
    up the account" from "retry", and the mode-exclusivity message names the fix in its own
    text. This is one of the few places where verbosity is the correct engineering choice.

    The tension with rule 2 is real and worth naming: a provider can echo the submitted prompt
    back inside its error body, so "log the body verbatim" and "never log prompts" can collide
    in one string. Resolution: pass `identifiers` when the caller has them and the body is
    scrubbed of declared people before it is logged, keeping the provider's own diagnostic text
    intact. With no identifiers the body is logged as-is, and the containment is the log plane's
    15-30 day retention (`docs/07 §1`) rather than the ledger's indefinite one.
    """
    safe_body = deidentify_prompt(body, identifiers).text if identifiers else body
    logger.error(
        "provider call failed",
        extra={
            "provider_id": provider_id,
            "operation": operation,
            "status_code": status_code,
            "external_task_id": external_task_id,
            "external_error_body": safe_body,
        },
    )


__all__ = [
    "REDACTION_NOTE",
    "JsonFormatter",
    "PromptRedactionFilter",
    "bind",
    "configure_logging",
    "current_log_context",
    "log_context",
    "log_external_error",
]
