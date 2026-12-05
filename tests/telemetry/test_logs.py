"""Structured logging, correlation, and the prompt-redaction stop."""

from __future__ import annotations

import json
import logging

from pfs_telemetry.attributes import StageAttrs
from pfs_telemetry.deidentify import Identifiers
from pfs_telemetry.logs import (
    REDACTION_NOTE,
    JsonFormatter,
    PromptRedactionFilter,
    bind,
    configure_logging,
    current_log_context,
    log_context,
    log_external_error,
)
from pfs_telemetry.otel import Telemetry
from pfs_telemetry.spans import stage_span


def make_record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord("pfs", logging.INFO, __file__, 1, "a message", None, None)
    record.__dict__.update(extra)
    return record


def format_record(record: logging.LogRecord) -> dict[str, object]:
    PromptRedactionFilter().filter(record)
    return json.loads(JsonFormatter().format(record))


def test_log_lines_are_json_with_the_basics() -> None:
    payload = format_record(make_record())
    assert payload["level"] == "INFO"
    assert payload["logger"] == "pfs"
    assert payload["message"] == "a message"
    assert payload["ts"]


def test_bind_adds_correlation_fields() -> None:
    with log_context():
        bind(tenant_id="t", job_id="j")
        assert current_log_context() == {"tenant_id": "t", "job_id": "j"}
        payload = format_record(make_record())
    assert payload["tenant_id"] == "t"
    assert payload["job_id"] == "j"


def test_log_context_restores_the_previous_binding() -> None:
    with log_context(tenant_id="outer"):
        with log_context(tenant_id="inner", job_id="j"):
            assert current_log_context() == {"tenant_id": "inner", "job_id": "j"}
        assert current_log_context() == {"tenant_id": "outer"}
    assert current_log_context() == {}


def test_the_trace_id_is_resolved_from_the_active_span(telemetry: Telemetry) -> None:
    """`docs/07 §2`: every line carries tenant_id, job_id and trace_id. Resolved at format time,
    so a span opened after `bind()` still correlates."""
    with log_context(tenant_id="t", job_id="j"):
        with stage_span(StageAttrs(tenant_id="t", job_id="j", stage="qc")) as span:
            payload = format_record(make_record())
        expected = format(span.get_span_context().trace_id, "032x")
    assert payload["trace_id"] == expected
    assert len(str(payload["span_id"])) == 16


def test_no_trace_fields_without_a_span() -> None:
    payload = format_record(make_record())
    assert "trace_id" not in payload


def test_prompt_fields_are_redacted_and_the_redaction_is_visible() -> None:
    """Dropping silently would hide the mistake; the point is that it shows up in the log."""
    payload = format_record(
        make_record(compiled_prompt="the man in grey t-shirt raises the glass", clip_id="c")
    )
    assert payload["compiled_prompt"] == REDACTION_NOTE
    assert payload["redacted_fields"] == ["compiled_prompt"]
    assert payload["clip_id"] == "c"


def test_every_content_bearing_field_name_is_caught() -> None:
    payload = format_record(
        make_record(
            prompt_text="x",
            photo_key="y",
            person_descriptor="z",
            face_boxes="w",
        )
    )
    assert set(payload["redacted_fields"]) == {  # type: ignore[arg-type]
        "prompt_text",
        "photo_key",
        "person_descriptor",
        "face_boxes",
    }


def test_no_redaction_note_when_nothing_was_redacted() -> None:
    payload = format_record(make_record(clip_id="c"))
    assert "redacted_fields" not in payload


def test_extra_fields_survive_into_the_payload() -> None:
    payload = format_record(make_record(clip_id="c", attempt=2, cost_usd=0.65))
    assert payload["clip_id"] == "c"
    assert payload["attempt"] == 2
    assert payload["cost_usd"] == 0.65


def test_exceptions_are_serialised() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = make_record()
        record.exc_info = sys.exc_info()
    payload = format_record(record)
    assert "ValueError: boom" in str(payload["exception"])


def test_non_serialisable_values_do_not_break_a_line() -> None:
    payload = format_record(make_record(output_ref=object()))
    assert isinstance(payload["output_ref"], str)


def test_configure_logging_is_idempotent() -> None:
    logger = logging.getLogger("pfs.test.idempotent")
    logger.handlers.clear()
    configure_logging(logger=logger)
    configure_logging(logger=logger)
    assert len(logger.handlers) == 1
    assert isinstance(logger.handlers[0].formatter, JsonFormatter)


def test_configure_logging_attaches_the_redaction_filter() -> None:
    logger = logging.getLogger("pfs.test.filter")
    logger.handlers.clear()
    configure_logging(logger=logger)
    assert any(isinstance(f, PromptRedactionFilter) for f in logger.handlers[0].filters)


def test_the_external_error_body_is_logged_in_full(caplog) -> None:
    """The reference project's real diagnoses came from exact strings. Truncating the body costs
    a whole debugging cycle, so there is no `max_length` to reach for."""
    body = (
        '{"base_resp":{"status_code":1008,"status_msg":"insufficient_balance_error"},'
        '"detail":"reference mode cannot be mixed with first_frame/middle_frame/last_frame; '
        'choose one"}'
    )
    logger = logging.getLogger("pfs.test.external")
    with caplog.at_level(logging.ERROR, logger=logger.name):
        log_external_error(
            logger,
            provider_id="minimax",
            operation="submit",
            status_code=402,
            body=body,
            external_task_id="task-9",
        )
    record = caplog.records[-1]
    assert record.external_error_body == body
    assert "1008" in record.external_error_body
    assert "choose one" in record.external_error_body
    assert record.status_code == 402
    assert record.external_task_id == "task-9"


def test_an_error_body_echoing_the_prompt_can_be_scrubbed(caplog) -> None:
    """A provider can echo the submitted prompt back inside its error body, which is where
    'log the body verbatim' and 'never log prompts' collide in one string."""
    logger = logging.getLogger("pfs.test.external.scrub")
    body = 'invalid_request: prompt="Yossi in his grey t-shirt raises the glass" (code 2013)'
    with caplog.at_level(logging.ERROR, logger=logger.name):
        log_external_error(
            logger,
            provider_id="minimax",
            operation="submit",
            status_code=400,
            body=body,
            identifiers=Identifiers(names=("Yossi",), descriptors=("grey t-shirt",)),
        )
    logged = caplog.records[-1].external_error_body
    assert "Yossi" not in logged
    assert "code 2013" in logged  # the provider's own diagnostic text survives
