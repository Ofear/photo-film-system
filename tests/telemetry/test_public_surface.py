"""The remaining exported names: constants, and the return types other sections will annotate.

These are exercised indirectly elsewhere, but a section importing `JobTrace` or `AlertRule` for a
type hint is entitled to know the name is real and its shape is stable.
"""

from __future__ import annotations

import pytest
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    TraceFlags,
    TraceState,
    set_span_in_context,
)

import pfs_telemetry
from pfs_telemetry.alerts import ALERTS, AlertEvent, AlertRule, AlertSeverity
from pfs_telemetry.attributes import StageAttrs
from pfs_telemetry.deidentify import DeidentResult, deidentify_prompt
from pfs_telemetry.otel import SCOPE_NAME, Telemetry
from pfs_telemetry.propagation import (
    MESSAGE_TRACE_FIELD,
    TRACEPARENT,
    TRACESTATE,
    JobTrace,
    extract,
    inject,
    start_job_trace,
)


def test_the_instrumentation_scope_is_one_name_for_the_platform() -> None:
    """The useful axis of separation is `service.name` plus the `stage` attribute, not the
    scope — so there is exactly one, and it is asserted so it cannot drift per module."""
    assert SCOPE_NAME == "pfs"


def test_spans_are_emitted_under_that_scope(telemetry: Telemetry) -> None:
    with telemetry.tracer().start_as_current_span("x"):
        pass
    assert telemetry.finished_spans()[0].instrumentation_scope.name == SCOPE_NAME


def test_tracestate_survives_the_queue_hop() -> None:
    """`tracestate` carries another vendor's sampling decision. Dropping it silently loses that,
    which is why the carrier declares both W3C keys rather than only `traceparent`."""
    upstream = NonRecordingSpan(
        SpanContext(
            trace_id=0x0AF7651916CD43DD8448EB211C80319C,
            span_id=0x00F067AA0BA902B7,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
            trace_state=TraceState([("vendor", "s:1")]),
        )
    )
    enveloped = inject({}, context=set_span_in_context(upstream))
    carrier = enveloped[MESSAGE_TRACE_FIELD]
    assert TRACEPARENT in carrier
    assert carrier[TRACESTATE] == "vendor=s:1"
    assert extract(enveloped) is not None


def test_job_trace_is_a_frozen_pair(telemetry: Telemetry) -> None:
    job = start_job_trace(StageAttrs(tenant_id="t", job_id="j", stage="api"))
    assert isinstance(job, JobTrace)
    with pytest.raises(AttributeError):
        job.trace_id = "0" * 32  # type: ignore[misc]


def test_deident_result_reports_what_it_did() -> None:
    result = deidentify_prompt("A plain shot of an empty hall.")
    assert isinstance(result, DeidentResult)
    assert result.is_clean
    assert result.replacements == 0
    assert result.person_slots == 0


def test_alert_rule_and_event_shapes_are_stable() -> None:
    rule = ALERTS[0]
    assert isinstance(rule, AlertRule)
    event = AlertEvent(
        rule_id=rule.id, severity=AlertSeverity.PAGE, message="m", value=1.0, threshold=0.5
    )
    assert event.model_dump()["rule_id"] == rule.id
    with pytest.raises(ValueError, match="frozen"):
        event.message = "changed"  # type: ignore[misc]


def test_the_package_exports_what_the_docstring_promises() -> None:
    """The module docstring is the quick-start eleven other sections will copy from."""
    for name in (
        "StageAttrs",
        "setup_telemetry",
        "stage_span",
        "TracedQueue",
        "consume_span",
        "GenerationOutcome",
        "LedgerWriter",
        "start_job_trace",
        "job_trace",
    ):
        assert name in pfs_telemetry.__all__
        assert hasattr(pfs_telemetry, name)
