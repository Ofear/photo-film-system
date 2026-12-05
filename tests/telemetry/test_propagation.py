"""Queue-propagated context, tested at the seams where traces actually break."""

from __future__ import annotations

import pytest

from pfs_contracts.fakes import FakeQueue
from pfs_telemetry.attributes import StageAttrs
from pfs_telemetry.metrics import M
from pfs_telemetry.otel import Telemetry
from pfs_telemetry.propagation import (
    MESSAGE_TRACE_FIELD,
    TRACEPARENT,
    TraceContextMissing,
    TracedQueue,
    consume_span,
    context_ids,
    current_carrier,
    extract,
    global_propagator_is_w3c,
    inject,
    job_trace,
    producer_span,
    start_job_trace,
    strip_trace,
)
from pfs_telemetry.spans import stage_span

from .conftest import collect


def attrs(stage: str = "submit", **overrides: object) -> StageAttrs:
    base: dict[str, object] = {"tenant_id": "t", "job_id": "j", "stage": stage}
    return StageAttrs(**{**base, **overrides})  # type: ignore[arg-type]


def test_inject_returns_a_copy_and_leaves_the_payload_alone(telemetry: Telemetry) -> None:
    """The payload is often the basis of an idempotency hash; mutating it would bust the cache
    on every retry, since the traceparent differs per attempt."""
    payload = {"clip_id": "c"}
    with stage_span(attrs()):
        enveloped = inject(payload)
    assert payload == {"clip_id": "c"}
    assert enveloped["clip_id"] == "c"
    assert TRACEPARENT in enveloped[MESSAGE_TRACE_FIELD]


def test_inject_outside_a_span_adds_no_envelope(telemetry: Telemetry) -> None:
    assert inject({"clip_id": "c"}) == {"clip_id": "c"}


def test_extract_round_trips_the_context(telemetry: Telemetry) -> None:
    with stage_span(attrs()):
        enveloped = inject({"clip_id": "c"})
    assert extract(enveloped) is not None


def test_extract_returns_none_for_an_unenveloped_payload() -> None:
    assert extract({"clip_id": "c"}) is None
    assert extract({MESSAGE_TRACE_FIELD: {"tracestate": "x"}}) is None
    assert extract({MESSAGE_TRACE_FIELD: "not-a-dict"}) is None


def test_strip_trace_removes_only_the_reserved_key() -> None:
    assert strip_trace({"a": 1, MESSAGE_TRACE_FIELD: {"traceparent": "x"}}) == {"a": 1}


def test_strip_trace_makes_the_payload_stable_across_attempts(telemetry: Telemetry) -> None:
    """Two enqueues of the same work differ only in traceparent. After stripping, an
    idempotency hash over the payload has to match."""
    with stage_span(attrs()):
        first = inject({"clip_id": "c", "attempt": 1})
    with stage_span(attrs()):
        second = inject({"clip_id": "c", "attempt": 1})
    assert first != second
    assert strip_trace(first) == strip_trace(second)


def test_context_ids_reads_the_carrier_without_otel(telemetry: Telemetry) -> None:
    with stage_span(attrs()) as span:
        enveloped = inject({})
        expected_trace = format(span.get_span_context().trace_id, "032x")
    trace_id, span_id = context_ids(enveloped)  # type: ignore[misc]
    assert trace_id == expected_trace
    assert len(span_id) == 16


def test_context_ids_returns_none_when_there_is_nothing_to_read() -> None:
    assert context_ids({}) is None
    assert context_ids({MESSAGE_TRACE_FIELD: {"traceparent": "malformed"}}) is None


def test_current_carrier_matches_the_active_span(telemetry: Telemetry) -> None:
    with stage_span(attrs()) as span:
        carrier = current_carrier()
    assert format(span.get_span_context().trace_id, "032x") in carrier[TRACEPARENT]


# -- TracedQueue --------------------------------------------------------------- #


def test_traced_queue_injects_on_enqueue_and_reports_depth(telemetry: Telemetry) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    _, envelope = inner.dequeue("generate")  # type: ignore[misc]
    assert TRACEPARENT in envelope[MESSAGE_TRACE_FIELD]
    assert collect(telemetry)[M.QUEUE_DEPTH][0][0] == 1


def test_traced_queue_delegates_the_rest_of_the_protocol(telemetry: Telemetry) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner, record_depth=False)
    message_id = queue.enqueue("generate", {"clip_id": "c"})
    assert queue.depth("generate") == 1
    dequeued = queue.dequeue("generate")
    assert dequeued is not None and dequeued[0] == message_id
    assert queue.ack(message_id) is None
    assert queue.dequeue("generate") is None


def test_traced_queue_returns_the_envelope_intact(telemetry: Telemetry) -> None:
    """Stripping in `dequeue` would throw the context away one line before it is needed."""
    inner = FakeQueue()
    queue = TracedQueue(inner)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    _, envelope = queue.dequeue("generate")  # type: ignore[misc]
    assert MESSAGE_TRACE_FIELD in envelope


# -- the hop ------------------------------------------------------------------- #


def test_consume_span_continues_the_producers_trace(telemetry: Telemetry) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner)
    with producer_span(attrs(stage="scheduler"), "generate") as produced:
        queue.enqueue("generate", {"clip_id": "c"})
        produced_context = produced.get_span_context()

    message_id, envelope = queue.dequeue("generate")  # type: ignore[misc]
    with consume_span(attrs(), envelope, topic="generate", message_id=message_id, strict=True) as (
        span,
        payload,
    ):
        assert span.get_span_context().trace_id == produced_context.trace_id
        assert payload == {"clip_id": "c"}


def test_consume_span_records_the_transport_attributes(telemetry: Telemetry) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    message_id, envelope = queue.dequeue("generate")  # type: ignore[misc]
    with consume_span(attrs(), envelope, topic="generate", message_id=message_id):
        pass
    span = next(s for s in telemetry.finished_spans() if s.name == "submit receive")
    assert span.attributes["queue.topic"] == "generate"
    assert span.attributes["queue.message_id"] == message_id


def test_strict_consume_fails_loudly_on_a_missing_carrier(telemetry: Telemetry) -> None:
    with (
        pytest.raises(TraceContextMissing, match="carries no"),
        consume_span(attrs(), {"clip_id": "c"}, topic="generate", strict=True),
    ):
        pass


def test_lenient_consume_counts_the_fragmentation_instead_of_failing(
    telemetry: Telemetry,
) -> None:
    """A dropped traceparent must not stop a job — but it must be counted, because the symptom
    otherwise is 'tracing works' plus twenty short healthy traces per job."""
    with consume_span(attrs(), {"clip_id": "c"}, topic="generate") as (span, payload):
        assert payload == {"clip_id": "c"}
        assert span.get_span_context().trace_id != 0
    assert collect(telemetry)[M.TRACE_CONTEXT_MISSING][0][0] == 1


def test_producer_span_carries_topic_and_message_id(telemetry: Telemetry) -> None:
    with producer_span(attrs(stage="scheduler"), "generate", message_id="m1"):
        pass
    span = telemetry.finished_spans()[0]
    assert span.attributes["queue.topic"] == "generate"
    assert span.attributes["queue.message_id"] == "m1"


# -- the job root -------------------------------------------------------------- #


def test_start_job_trace_returns_a_storable_carrier(telemetry: Telemetry) -> None:
    job = start_job_trace(attrs(stage="api"))
    assert len(job.trace_id) == 32
    assert job.trace_id in job.carrier[TRACEPARENT]


def test_job_trace_reattaches_across_independent_dispatches(telemetry: Telemetry) -> None:
    """The property `docs/07 §2` actually asks for: stages dispatched hours apart, in different
    processes, still form one trace. Nothing here shares an in-memory parent span."""
    job = start_job_trace(attrs(stage="api"))

    with job_trace(job.carrier), stage_span(attrs(stage="analysis")):
        pass
    with job_trace(job.carrier), stage_span(attrs(stage="assemble")):
        pass

    trace_ids = {format(s.context.trace_id, "032x") for s in telemetry.finished_spans()}
    assert trace_ids == {job.trace_id}


def test_stages_without_the_job_context_root_their_own_trace(telemetry: Telemetry) -> None:
    """The negative control. If this passed as one trace, the test above would prove nothing."""
    start_job_trace(attrs(stage="api"))
    with stage_span(attrs(stage="analysis")):
        pass
    with stage_span(attrs(stage="assemble")):
        pass
    assert len({s.context.trace_id for s in telemetry.finished_spans()}) == 3


def test_job_trace_restores_the_previous_context(telemetry: Telemetry) -> None:
    job = start_job_trace(attrs(stage="api"))
    with job_trace(job.carrier):
        pass
    with stage_span(attrs(stage="analysis")):
        pass
    detached = next(
        s for s in telemetry.finished_spans() if s.attributes["stage"] == "analysis"
    )
    assert detached.parent is None


def test_the_global_propagator_can_read_our_carrier() -> None:
    """A host configured with only a vendor propagator drops inbound HTTP context, and the
    symptom (API spans detached from job spans) is a long way from the cause."""
    assert global_propagator_is_w3c()


# -- saturation: depth AND age ------------------------------------------------- #


def test_the_queue_reports_oldest_ready_age_as_well_as_depth(telemetry: Telemetry) -> None:
    """Depth alone hides the failure it looks most relevant to: dead consumers hold a constant
    depth while nothing progresses."""
    inner = FakeQueue()
    queue = TracedQueue(inner, clock=lambda: inner.now)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    inner.advance(120.0)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "d"})

    points = collect(telemetry)
    assert points[M.QUEUE_DEPTH][-1][0] == 2
    assert points[M.QUEUE_OLDEST_READY_AGE][-1][0] == 120.0


def test_starvation_shows_as_rising_age_with_flat_depth(telemetry: Telemetry) -> None:
    """The signature the alert exists for, asserted directly."""
    inner = FakeQueue()
    queue = TracedQueue(inner, clock=lambda: inner.now)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    depth_before = inner.depth("generate")
    age_before = queue.oldest_ready_age_s("generate", now=inner.now)

    inner.advance(20 * 60)  # consumers dead: nothing dequeued
    assert inner.depth("generate") == depth_before
    assert queue.oldest_ready_age_s("generate", now=inner.now) > age_before


def test_a_delayed_message_is_not_counted_as_starved(telemetry: Telemetry) -> None:
    """A polling step re-enqueues itself with `not_before`; it is waiting by design."""
    inner = FakeQueue()
    queue = TracedQueue(inner, clock=lambda: inner.now)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("poll", {"clip_id": "c"}, delay_s=10.0)
    assert queue.oldest_ready_age_s("poll", now=inner.now) == 0.0


def test_recording_can_be_switched_off(telemetry: Telemetry) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner, record_depth=False)
    with stage_span(attrs(stage="scheduler")):
        queue.enqueue("generate", {"clip_id": "c"})
    assert M.QUEUE_OLDEST_READY_AGE not in collect(telemetry)


def test_the_decorator_still_satisfies_the_queue_protocol() -> None:
    """A decorator that drops a method turns a conforming queue into a non-conforming one — and
    the protocol deliberately has no free default, so the omission would fail `isinstance`."""
    from pfs_contracts.protocols import Queue

    assert isinstance(TracedQueue(FakeQueue()), Queue)
