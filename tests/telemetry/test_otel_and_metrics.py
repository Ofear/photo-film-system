"""Provider setup and the metric instrument registry."""

from __future__ import annotations

import pytest

from pfs_telemetry.metrics import FUNNEL_STEPS, METRIC_NAMES, Instruments, M
from pfs_telemetry.otel import (
    Telemetry,
    current,
    in_memory_telemetry,
    is_configured,
    set_current,
    setup_telemetry,
    use_telemetry,
)

from .conftest import collect


def test_setup_telemetry_builds_a_usable_handle() -> None:
    instance = setup_telemetry("pfs-unit", set_as_current=False)
    try:
        assert isinstance(instance, Telemetry)
        assert instance.service_name == "pfs-unit"
        with instance.tracer().start_as_current_span("x"):
            pass
        assert [s.name for s in instance.finished_spans()] == ["x"]
    finally:
        instance.shutdown()


def test_setup_telemetry_does_not_install_globally_by_default() -> None:
    """A library that always installs globally is a library whose tests lie: the SDK ignores a
    second `set_tracer_provider`, so the first test in the process would own every provider."""
    from opentelemetry import trace as trace_api

    before = trace_api.get_tracer_provider()
    instance = setup_telemetry("pfs-unit-2", set_as_current=False)
    try:
        assert trace_api.get_tracer_provider() is before
    finally:
        instance.shutdown()


def test_resource_attributes_reach_the_span_resource() -> None:
    instance = setup_telemetry(
        "pfs-unit-3", resource_attributes={"deployment.environment": "test"}, set_as_current=False
    )
    try:
        with instance.tracer().start_as_current_span("x"):
            pass
        resource = instance.finished_spans()[0].resource
        assert resource.attributes["service.name"] == "pfs-unit-3"
        assert resource.attributes["deployment.environment"] == "test"
    finally:
        instance.shutdown()


def test_current_raises_when_unconfigured() -> None:
    """Failing at startup beats a section believing it is instrumented when it is not."""
    with use_telemetry(None):  # type: ignore[arg-type]
        set_current(None)
        assert not is_configured()
        with pytest.raises(RuntimeError, match="not configured"):
            current()


def test_use_telemetry_restores_the_previous_handle() -> None:
    outer = in_memory_telemetry("outer")
    set_current(outer)
    inner = in_memory_telemetry("inner")
    with use_telemetry(inner):
        assert current() is inner
    assert current() is outer
    outer.shutdown()
    inner.shutdown()


def test_finished_spans_requires_an_in_memory_exporter() -> None:
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

    instance = setup_telemetry(
        "pfs-unit-4",
        span_processors=[SimpleSpanProcessor(ConsoleSpanExporter())],
        set_as_current=False,
    )
    try:
        with pytest.raises(RuntimeError, match="no in-memory span exporter"):
            instance.finished_spans()
    finally:
        instance.shutdown()


# -- instruments -------------------------------------------------------------- #


def test_every_declared_metric_name_is_namespaced() -> None:
    for name in METRIC_NAMES:
        assert name.startswith("pfs."), name


def test_instruments_reject_an_undeclared_metric(telemetry: Telemetry) -> None:
    """The dashboard cross-check is only meaningful if emission is checked too."""
    instruments = telemetry.instruments
    for emit in (instruments.count, instruments.observe, instruments.gauge):
        with pytest.raises(ValueError, match="unknown metric"):
            emit("pfs.made.up", 1)  # type: ignore[arg-type]


def test_count_observe_and_gauge_all_record(telemetry: Telemetry) -> None:
    telemetry.instruments.count(M.REQUESTS, 2, {"http.route": "/films"})
    telemetry.instruments.observe(M.STAGE_DURATION, 1.5, {"stage": "qc"})
    telemetry.instruments.gauge(M.QUEUE_DEPTH, 7, {"queue.topic": "generate"})

    points = collect(telemetry)
    assert points[M.REQUESTS][0][0] == 2
    assert points[M.STAGE_DURATION][0][0] == 1.5
    assert points[M.QUEUE_DEPTH][0][0] == 7


def test_record_stage_counts_errors_only_when_failed(telemetry: Telemetry) -> None:
    telemetry.instruments.record_stage("qc", 0.5, {"stage": "qc"})
    assert M.STAGE_ERRORS not in collect(telemetry)
    telemetry.instruments.record_stage("qc", 0.5, {"stage": "qc"}, failed=True)
    assert collect(telemetry)[M.STAGE_ERRORS][0][0] == 1


def test_record_generation_counts_a_non_billable_attempt(telemetry: Telemetry) -> None:
    """`docs/03 §1` rule 4: an uncharged attempt still has to be visible, or every rate
    computed from these series has the wrong denominator."""
    telemetry.instruments.record_generation(
        attrs={"model_id": "h3"}, latency_s=12.0, cost_usd=0.0, credits=0.0, billable=False
    )
    points = collect(telemetry)
    assert points[M.GENERATIONS][0][0] == 1
    assert points[M.GENERATIONS][0][1]["billable"] is False
    assert M.CREDITS_CONSUMED not in points


def test_record_qc_tracks_first_attempt_separately(telemetry: Telemetry) -> None:
    telemetry.instruments.record_qc(verdict="pass", attempt=1, attrs={}, passed=True)
    telemetry.instruments.record_qc(verdict="pass", attempt=3, attrs={}, passed=True)
    points = collect(telemetry)
    assert len(points[M.QC_VERDICTS]) == 1
    assert points[M.QC_VERDICTS][0][0] == 2
    # Only the first attempt feeds the master quality metric.
    assert points[M.QC_FIRST_ATTEMPT_PASS][0][0] == 1


def test_record_qc_records_a_first_attempt_failure_as_zero(telemetry: Telemetry) -> None:
    telemetry.instruments.record_qc(verdict="repair", attempt=1, attrs={}, passed=False)
    assert collect(telemetry)[M.QC_FIRST_ATTEMPT_PASS][0][0] == 0


def test_observe_queue_and_provider_balance(telemetry: Telemetry) -> None:
    telemetry.instruments.observe_queue("media", depth=9, oldest_ready_age_s=1200.0)
    telemetry.instruments.observe_provider_balance("minimax", 42.5)
    points = collect(telemetry)
    assert points[M.QUEUE_DEPTH][0][0] == 9
    assert points[M.QUEUE_OLDEST_READY_AGE][0][0] == 1200.0
    assert points[M.PROVIDER_BALANCE_USD][0][0] == 42.5


def test_record_funnel_step(telemetry: Telemetry) -> None:
    telemetry.instruments.record_funnel_step("gate_b_approved", {"tenant_id": "t"})
    value, attrs = collect(telemetry)[M.FUNNEL_STEPS][0]
    assert value == 1
    assert attrs["funnel.step"] == "gate_b_approved"


def test_the_funnel_is_ordered_and_matches_the_spec() -> None:
    """`docs/07 §3.3`. Ordered, because per-stage drop-off is the whole point."""
    assert FUNNEL_STEPS.index("gate_a_approved") < FUNNEL_STEPS.index("gate_b_approved")
    assert FUNNEL_STEPS.index("gate_b_approved") < FUNNEL_STEPS.index("generation_started")
    assert FUNNEL_STEPS[0] == "project_created"
    assert FUNNEL_STEPS[-1] == "shared"


def test_instruments_are_created_once_per_name(telemetry: Telemetry) -> None:
    instruments = Instruments(telemetry.meter_provider.get_meter("t"))
    instruments.count(M.REQUESTS, 1)
    instruments.count(M.REQUESTS, 1)
    assert len(instruments._counters) == 1
