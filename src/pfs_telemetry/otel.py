"""OpenTelemetry wiring: one `Telemetry` handle carrying tracer, meter and log context.

Design stance from `docs/07 §1`: OTel is the standard for all three signals so the backend
(Application Insights / CloudWatch / Cloud Monitoring / Grafana) stays a swappable choice,
consistent with the provider-agnostic position in `docs/06 §3`. Nothing in this package
imports a vendor exporter — `setup_telemetry` takes the span processor it should use, and the
deployment picks it.

Two things here are deliberate and easy to get wrong:

1. **Providers are objects, not globals, by default.** `install_globally` is opt-in. A test
   suite that mutates the global tracer provider leaks state between tests, and the second
   `set_tracer_provider` call in a process is silently ignored by the OTel SDK — so a
   library that always installs globally is a library whose tests lie.
2. **The tracer is resolved late.** Sections get a decorator or a context manager, never a
   tracer handle at import time, so instrumentation written at import time still lands in
   whatever provider the process ends up configuring.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from opentelemetry import metrics as metrics_api
from opentelemetry import trace as trace_api
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, MetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from .metrics import Instruments

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Iterator

    from opentelemetry.sdk.trace import ReadableSpan

#: Instrumentation scope name. One scope for the whole platform: the useful axis of
#: separation is `service.name` on the resource plus the `stage` attribute, not the scope.
SCOPE_NAME = "pfs"


@dataclass
class Telemetry:
    """Everything a process needs to emit telemetry, resolved once at startup."""

    service_name: str
    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    instruments: Instruments
    span_exporter: InMemorySpanExporter | None = None
    metric_reader: MetricReader | None = None

    def tracer(self) -> trace_api.Tracer:
        return self.tracer_provider.get_tracer(SCOPE_NAME)

    def finished_spans(self) -> tuple[ReadableSpan, ...]:
        """Spans captured so far. Only populated when built with an in-memory exporter —
        that is the test seam, and it is the same code path production uses."""
        if self.span_exporter is None:
            raise RuntimeError(
                "no in-memory span exporter on this Telemetry; use in_memory_telemetry() "
                "for tests or read spans from the configured backend"
            )
        self.tracer_provider.force_flush()
        return tuple(self.span_exporter.get_finished_spans())

    def shutdown(self) -> None:
        self.tracer_provider.shutdown()
        self.meter_provider.shutdown()


@dataclass
class _Current:
    """Module-level holder for the process's telemetry.

    A holder rather than a bare global so `set_current` can be scoped and restored in tests
    without leaving a half-configured provider behind.
    """

    value: Telemetry | None = field(default=None)


_CURRENT = _Current()


def setup_telemetry(
    service_name: str,
    *,
    span_processors: list[SpanProcessor] | None = None,
    metric_readers: list[MetricReader] | None = None,
    resource_attributes: dict[str, str] | None = None,
    install_globally: bool = False,
    set_as_current: bool = True,
) -> Telemetry:
    """Build a `Telemetry` for one process.

    `span_processors` and `metric_readers` are injected so the exporter choice lives in the
    deployment, not here (`docs/07 §1` — the backend stays swappable). Pass nothing and you
    get in-memory capture, which is what the tests and a local run want.
    """
    attributes: dict[str, str] = {"service.name": service_name}
    attributes.update(resource_attributes or {})
    resource = Resource.create(attributes)

    exporter: InMemorySpanExporter | None = None
    if span_processors is None:
        exporter = InMemorySpanExporter()
        span_processors = [SimpleSpanProcessor(exporter)]

    tracer_provider = TracerProvider(resource=resource)
    for processor in span_processors:
        tracer_provider.add_span_processor(processor)

    reader: MetricReader
    if metric_readers is None:
        reader = InMemoryMetricReader()
        metric_readers = [reader]
    else:
        reader = metric_readers[0]

    meter_provider = MeterProvider(metric_readers=metric_readers, resource=resource)

    telemetry = Telemetry(
        service_name=service_name,
        tracer_provider=tracer_provider,
        meter_provider=meter_provider,
        instruments=Instruments(meter_provider.get_meter(SCOPE_NAME)),
        span_exporter=exporter,
        metric_reader=reader,
    )

    if install_globally:
        # Only ever correct once per process, and the SDK ignores a second call. Kept opt-in
        # so importing this package never decides that for the host application.
        trace_api.set_tracer_provider(tracer_provider)
        metrics_api.set_meter_provider(meter_provider)
    if set_as_current:
        _CURRENT.value = telemetry
    return telemetry


def in_memory_telemetry(service_name: str = "pfs-test") -> Telemetry:
    """A `Telemetry` that captures spans and metrics in memory. The test default.

    Does **not** become the current telemetry: constructing a handle and installing it are
    separate acts, and a constructor with an invisible global side effect makes `use_telemetry`
    unable to restore what was there before (it would capture the handle being built as the
    "previous" one). Wrap it in `use_telemetry` to install it.
    """
    return setup_telemetry(service_name, set_as_current=False)


def current() -> Telemetry:
    """The process's telemetry.

    Raises rather than returning a no-op: a section that thinks it is instrumented and is
    not is worse off than one that fails at startup. `setup_telemetry` is one line in every
    entrypoint.
    """
    if _CURRENT.value is None:
        raise RuntimeError(
            "pfs_telemetry is not configured; call setup_telemetry(service_name) in the "
            "process entrypoint before emitting spans"
        )
    return _CURRENT.value


def is_configured() -> bool:
    return _CURRENT.value is not None


def set_current(telemetry: Telemetry | None) -> None:
    _CURRENT.value = telemetry


@contextmanager
def use_telemetry(telemetry: Telemetry) -> Iterator[Telemetry]:
    """Scope a `Telemetry` to a block and restore the previous one after."""
    previous = _CURRENT.value
    _CURRENT.value = telemetry
    try:
        yield telemetry
    finally:
        _CURRENT.value = previous


__all__ = [
    "SCOPE_NAME",
    "Telemetry",
    "current",
    "in_memory_telemetry",
    "is_configured",
    "set_current",
    "setup_telemetry",
    "use_telemetry",
]
