"""Queue-propagated trace context — the piece that makes one job one trace.

A PFS job crosses process boundaries constantly: the API enqueues, the scheduler promotes a
step, a worker submits to the provider, another worker polls it back ten seconds later, QC
runs elsewhere. Without W3C context riding *in the message*, every hop starts a new root
trace and the "one trace per job" property in `docs/07 §2` silently becomes twenty traces
that each look healthy.

The envelope shape is fixed here so producer and consumer cannot disagree::

    {
      "...": "the section's own payload, untouched",
      "_trace": {"traceparent": "00-<trace>-<span>-01", "tracestate": "..."}
    }

`_trace` is a reserved key: a nested dict rather than top-level `traceparent` so a payload
schema can forbid unknown top-level keys and still carry context, and so the whole carrier
can be dropped in one operation when a message is archived.

`TracedQueue` wraps any `pfs_contracts.protocols.Queue` implementation, so a section gets
propagation by *changing what it constructs*, not by editing its enqueue call sites.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from opentelemetry import context as context_api
from opentelemetry.propagate import get_global_textmap
from opentelemetry.trace import SpanKind
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from .attributes import A, StageAttrs
from .metrics import M
from .otel import current
from .spans import stage_span

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable, Iterator, Mapping

    from opentelemetry.context import Context
    from opentelemetry.trace import Span

#: Reserved envelope key. Sections must not use it for payload data.
MESSAGE_TRACE_FIELD: Final = "_trace"

#: W3C keys carried inside the envelope. `tracestate` matters as soon as anything upstream
#: is another vendor's tracer — dropping it loses their sampling decision.
TRACEPARENT: Final = "traceparent"
TRACESTATE: Final = "tracestate"

#: Own propagator instance rather than the global one, so context riding the queue is always
#: W3C regardless of what the host application configured globally. A queue message outlives
#: the process that wrote it; its encoding must not depend on that process's configuration.
_PROPAGATOR = TraceContextTextMapPropagator()


class TraceContextMissing(RuntimeError):
    """A message arrived with no usable W3C context and the consumer demanded one."""


def inject(payload: dict[str, Any], *, context: Context | None = None) -> dict[str, Any]:
    """Return a copy of `payload` carrying the current trace context.

    A copy, not a mutation: the caller's payload is often a pydantic dump that gets reused
    for an idempotency hash, and quietly adding a field that changes every attempt would
    bust that hash on every retry.
    """
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier, context=context)
    enveloped = dict(payload)
    if carrier:
        enveloped[MESSAGE_TRACE_FIELD] = carrier
    return enveloped


def extract(payload: dict[str, Any]) -> Context | None:
    """Recover the producer's context from an envelope, or None if absent."""
    carrier = payload.get(MESSAGE_TRACE_FIELD)
    if not isinstance(carrier, dict) or TRACEPARENT not in carrier:
        return None
    return _PROPAGATOR.extract({k: str(v) for k, v in carrier.items()})


def strip_trace(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload without the trace envelope.

    Used at the consumer before handing the message to section logic, so no section has to
    know the key exists, and so an idempotency hash over the payload stays stable across
    retries (the traceparent changes every attempt; the work does not).
    """
    return {k: v for k, v in payload.items() if k != MESSAGE_TRACE_FIELD}


def context_ids(payload: dict[str, Any]) -> tuple[str, str] | None:
    """`(trace_id, span_id)` from the envelope as hex, for logs and the operator UI.

    The operator UI needs the trace id of a stuck step without deserialising OTel context,
    and a log line needs it before any span has been started.
    """
    carrier = payload.get(MESSAGE_TRACE_FIELD)
    if not isinstance(carrier, dict):
        return None
    parts = str(carrier.get(TRACEPARENT, "")).split("-")
    if len(parts) != 4:
        return None
    return parts[1], parts[2]


class TracedQueue:
    """A `Queue` decorator that injects context on enqueue and reports saturation.

    Implements the same `pfs_contracts.protocols.Queue` surface, so it substitutes for the real
    thing (or `FakeQueue`) with no call-site change.

    It reports **both** depth and oldest-ready age. Depth alone is the metric that hides the
    failure it looks most relevant to: a queue whose consumers have all died holds a constant
    depth while nothing progresses, so depth is flat, error rate is zero and latency is zero
    because nothing is attempted. Age is the only signal that separates idle from starved.

    Note what this is *not*: the `queue_starvation` alert stays wired to `job_step` age, because
    a step can starve in no queue at all — waiting on a `depends_on` edge that never resolves,
    or a `not_before` no scheduler tick picks up. Broker age misses both. These gauges feed the
    service-health saturation panel.
    """

    def __init__(
        self,
        inner: Any,
        *,
        record_depth: bool = True,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._inner = inner
        self._record_depth = record_depth
        #: Injected so a test advances time explicitly, matching `FakeQueue`'s rule that time is
        #: never read from a clock inside the fake.
        self._clock = clock

    def _record_saturation(self, topic: str) -> None:
        if not self._record_depth:
            return
        instruments = current().instruments
        instruments.gauge(M.QUEUE_DEPTH, self._inner.depth(topic), {A.QUEUE_TOPIC: topic})
        age = self._inner.oldest_ready_age_s(topic, now=(self._clock or time.time)())
        instruments.gauge(M.QUEUE_OLDEST_READY_AGE, age, {A.QUEUE_TOPIC: topic})

    def enqueue(self, topic: str, payload: dict[str, Any], *, delay_s: float = 0.0) -> str:
        message_id = self._inner.enqueue(topic, inject(payload), delay_s=delay_s)
        self._record_saturation(topic)
        return message_id

    def dequeue(self, topic: str) -> tuple[str, dict[str, Any]] | None:
        """Returns the envelope *intact*.

        The consumer must open its span from the carrier before touching the payload, so
        stripping here would throw the context away one line too early. Use
        `consume_span(...)`, which strips it for you.
        """
        return self._inner.dequeue(topic)

    def ack(self, message_id: str) -> None:
        self._inner.ack(message_id)

    def depth(self, topic: str) -> int:
        return self._inner.depth(topic)

    def oldest_ready_age_s(self, topic: str, *, now: float) -> float:
        """Delegated so a `TracedQueue` still satisfies the `Queue` protocol — a decorator that
        drops a method turns a conforming queue into a non-conforming one."""
        return self._inner.oldest_ready_age_s(topic, now=now)


@dataclass(frozen=True)
class JobTrace:
    """The job's root trace context, in a form that can be stored on the job row.

    This exists because "one trace per job, spanning hours" (`docs/07 §2`) cannot be done by
    holding a root span open. A PFS job's stages are dispatched independently by the scheduler
    over hours — analysis now, a poll step ten seconds later, assembly after a human approves
    Gate B two days later. No process lives that long, so there is nothing to hold.

    The answer is to persist the root context and re-attach it: `start_job_trace()` once at job
    creation, store `carrier` beside the job, and every worker wraps its work in
    `job_trace(carrier)`. Stage spans then attach to the job's trace no matter which process,
    which day, or which queue they arrived through.

    Without this, each independently dispatched step roots its own trace and the system produces
    one short healthy-looking trace per step — which is exactly the failure the
    `pfs.trace.context_missing` counter exists to make visible.
    """

    trace_id: str
    carrier: dict[str, str]


def start_job_trace(attrs: StageAttrs, *, name: str = "job") -> JobTrace:
    """Open and immediately close the job's root span, returning its context to persist.

    Closed immediately on purpose: an open span is a live object in one process, and the root
    here has to outlive every process that touches the job. Backends reconstruct the trace's
    span from its children, so a zero-duration root costs nothing but the row it is stored in.
    """
    tracer = current().tracer()
    with tracer.start_as_current_span(name, attributes=attrs.as_dict()) as span:
        carrier: dict[str, str] = {}
        _PROPAGATOR.inject(carrier)
        trace_id = format(span.get_span_context().trace_id, "032x")
    return JobTrace(trace_id=trace_id, carrier=carrier)


@contextmanager
def job_trace(carrier: Mapping[str, str]) -> Iterator[None]:
    """Attach a stored job context, so spans opened inside belong to the job's trace.

    Wrap a worker's handling of one step in this and every `stage_span` inside it lands in the
    right trace with no further plumbing — which is the point: a section should not have to
    think about trace ids to be correctly instrumented.
    """
    extracted = _PROPAGATOR.extract({k: str(v) for k, v in carrier.items()})
    token = context_api.attach(extracted)
    try:
        yield
    finally:
        context_api.detach(token)


def current_carrier() -> dict[str, str]:
    """The active context as a carrier, for persisting on a row or handing to another transport."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier


@contextmanager
def producer_span(
    attrs: StageAttrs,
    topic: str,
    *,
    message_id: str | None = None,
) -> Iterator[Span]:
    """Span for the act of publishing. Optional — `TracedQueue` propagates without it — but
    it gives the trace an explicit hop, which is what makes a lost message visible as a
    producer span with no consumer child rather than as nothing at all."""
    extra: dict[str, Any] = {A.QUEUE_TOPIC: topic}
    if message_id:
        extra[A.QUEUE_MESSAGE_ID] = message_id
    with stage_span(attrs, kind=SpanKind.PRODUCER, extra=extra) as span:
        yield span


@contextmanager
def consume_span(
    attrs: StageAttrs,
    payload: dict[str, Any],
    *,
    topic: str,
    message_id: str | None = None,
    strict: bool = False,
) -> Iterator[tuple[Span, dict[str, Any]]]:
    """Open the consumer side of a queue hop as a child of the producer's span.

    Yields `(span, payload_without_trace_envelope)`.

    On a missing carrier the default is to start a **new root span and count
    `pfs.trace.context_missing`**, not to fail: a dropped traceparent must not stop a job.
    But it is counted, because that counter is the only difference between "tracing works"
    and "tracing produces twenty short healthy-looking traces per job". `strict=True` is for
    tests, which should fail loudly.
    """
    remote = extract(payload)
    if remote is None:
        if strict:
            raise TraceContextMissing(
                f"message on {topic!r} carries no {MESSAGE_TRACE_FIELD}.{TRACEPARENT}; "
                f"publish through TracedQueue or propagation.inject()"
            )
        current().instruments.count(M.TRACE_CONTEXT_MISSING, 1, {A.QUEUE_TOPIC: topic})

    extra: dict[str, Any] = {A.QUEUE_TOPIC: topic}
    if message_id:
        extra[A.QUEUE_MESSAGE_ID] = message_id

    telemetry = current()
    attributes = attrs.as_dict()
    attributes.update(extra)
    tracer = telemetry.tracer()
    # start_as_current_span with an explicit parent context is the whole mechanism: passing
    # `context=remote` is what continues the job's trace instead of rooting a new one.
    with tracer.start_as_current_span(
        f"{attrs.stage} receive",
        context=remote,
        kind=SpanKind.CONSUMER,
        attributes=attributes,
    ) as receive_span:
        yield receive_span, strip_trace(payload)


def global_propagator_is_w3c() -> bool:
    """True when the process's global propagator can read our carrier.

    Worth asserting at startup in a service that also receives HTTP context: a host
    application configured with only a vendor-specific propagator will drop the traceparent
    on incoming requests, and the symptom (API spans detached from job spans) is far from
    the cause.
    """
    fields = get_global_textmap().fields
    return TRACEPARENT in fields


__all__ = [
    "MESSAGE_TRACE_FIELD",
    "TRACEPARENT",
    "TRACESTATE",
    "JobTrace",
    "TraceContextMissing",
    "TracedQueue",
    "consume_span",
    "context_ids",
    "current_carrier",
    "extract",
    "global_propagator_is_w3c",
    "inject",
    "job_trace",
    "producer_span",
    "start_job_trace",
    "strip_trace",
]
