"""Middleware: the HTTP boundary and the queue-worker boundary.

The ASGI middleware is tested with a hand-rolled app rather than FastAPI, which is the point of
writing it as pure ASGI: S12 must build and be fully tested without S9's dependencies.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pfs_contracts.fakes import FakeQueue
from pfs_telemetry.attributes import StageAttrs
from pfs_telemetry.logs import current_log_context
from pfs_telemetry.metrics import M
from pfs_telemetry.middleware import TracingASGIMiddleware, traced_handler
from pfs_telemetry.otel import Telemetry
from pfs_telemetry.propagation import TracedQueue, current_carrier
from pfs_telemetry.spans import stage_span

from .conftest import collect


def scope(path: str = "/films", method: str = "POST", headers: list[tuple[bytes, bytes]] | None = None):
    return {"type": "http", "path": path, "method": method, "headers": headers or []}


async def collect_send(messages: list[dict[str, Any]], message: dict[str, Any]) -> None:
    messages.append(message)


def run(middleware: TracingASGIMiddleware, scope_: dict[str, Any]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request"}

    asyncio.run(middleware(scope_, receive, lambda m: collect_send(messages, m)))
    return messages


def app_returning(status: int):
    async def app(scope_, receive, send) -> None:
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    return app


def test_a_request_produces_a_server_span(telemetry: Telemetry) -> None:
    run(TracingASGIMiddleware(app_returning(200)), scope())
    span = telemetry.finished_spans()[0]
    assert span.name == "POST /films"
    assert span.attributes["http.route"] == "/films"
    assert span.attributes["http.response.status_code"] == 200
    assert span.attributes["stage"] == "api"


def test_the_request_counter_records_route_and_status(telemetry: Telemetry) -> None:
    run(TracingASGIMiddleware(app_returning(201)), scope())
    value, attrs = collect(telemetry)[M.REQUESTS][0]
    assert value == 1
    assert attrs["http.route"] == "/films"
    assert attrs["http.response.status_code"] == 201


def test_the_tenant_resolver_is_injected_not_imported(telemetry: Telemetry) -> None:
    """Tenancy lives in S9's auth layer, and S12 must not reach into it."""
    middleware = TracingASGIMiddleware(
        app_returning(200),
        tenant_resolver=lambda s: "tenant-dairyco",
        job_resolver=lambda s: "job-1",
    )
    run(middleware, scope())
    span = telemetry.finished_spans()[0]
    assert span.attributes["tenant_id"] == "tenant-dairyco"
    assert span.attributes["job_id"] == "job-1"


def test_a_missing_resolver_still_records_a_span(telemetry: Telemetry) -> None:
    """A partially attributed span is more useful than no span."""
    run(TracingASGIMiddleware(app_returning(200)), scope())
    assert telemetry.finished_spans()[0].attributes["tenant_id"] == "unknown"


def test_a_4xx_is_not_a_server_error(telemetry: Telemetry) -> None:
    """A 402 is a designed outcome (`docs/06 §5.0`); counting it as a server error would make
    the balance gate look like an outage on every dashboard."""
    from opentelemetry.trace import StatusCode

    run(TracingASGIMiddleware(app_returning(402)), scope())
    span = telemetry.finished_spans()[0]
    assert span.status.status_code is not StatusCode.ERROR
    assert M.STAGE_ERRORS not in collect(telemetry)


def test_a_5xx_marks_the_span_as_failed(telemetry: Telemetry) -> None:
    from opentelemetry.trace import StatusCode

    run(TracingASGIMiddleware(app_returning(503)), scope())
    assert telemetry.finished_spans()[0].status.status_code is StatusCode.ERROR


def test_an_exception_is_recorded_counted_and_re_raised(telemetry: Telemetry) -> None:
    async def boom(scope_, receive, send) -> None:
        raise RuntimeError("handler exploded")

    with pytest.raises(RuntimeError, match="handler exploded"):
        run(TracingASGIMiddleware(boom), scope())

    span = telemetry.finished_spans()[0]
    assert span.events
    assert collect(telemetry)[M.STAGE_ERRORS][0][0] == 1


def test_inbound_http_context_continues_the_callers_trace(telemetry: Telemetry) -> None:
    """A webhook or internal call made from inside a job must stay in the job's trace."""
    with stage_span(StageAttrs(tenant_id="t", job_id="j", stage="deliver")) as span:
        carrier = current_carrier()
        expected = span.get_span_context().trace_id

    headers = [(b"traceparent", carrier["traceparent"].encode())]
    run(TracingASGIMiddleware(app_returning(200)), scope(headers=headers))

    server_span = next(s for s in telemetry.finished_spans() if s.name == "POST /films")
    assert server_span.context.trace_id == expected


def test_non_http_scopes_pass_straight_through(telemetry: Telemetry) -> None:
    called: list[str] = []

    async def app(scope_, receive, send) -> None:
        called.append(scope_["type"])

    async def receive() -> dict[str, Any]:
        return {}

    asyncio.run(TracingASGIMiddleware(app)({"type": "lifespan"}, receive, lambda m: None))
    assert called == ["lifespan"]
    assert telemetry.finished_spans() == ()


# -- queue handler ------------------------------------------------------------- #


def test_traced_handler_continues_the_trace_and_strips_the_envelope(
    telemetry: Telemetry,
) -> None:
    inner = FakeQueue()
    queue = TracedQueue(inner)
    seen: list[dict[str, Any]] = []

    @traced_handler(
        "submit",
        topic="generate",
        attrs_from=lambda payload: StageAttrs(
            tenant_id="t", job_id="j", stage="submit", clip_id=payload["clip_id"]
        ),
    )
    def handle(payload: dict[str, Any]) -> str:
        seen.append(payload)
        return "done"

    with stage_span(StageAttrs(tenant_id="t", job_id="j", stage="scheduler")) as produced:
        queue.enqueue("generate", {"clip_id": "clip-07"})
        expected = produced.get_span_context().trace_id

    message_id, envelope = queue.dequeue("generate")  # type: ignore[misc]
    assert handle(message_id, envelope) == "done"

    # The handler never sees `_trace`, so an idempotency hash over the payload stays stable.
    assert seen == [{"clip_id": "clip-07"}]
    consumer = next(s for s in telemetry.finished_spans() if s.name == "submit receive")
    assert consumer.context.trace_id == expected
    assert consumer.attributes["clip_id"] == "clip-07"


def test_traced_handler_binds_log_correlation_for_the_message(telemetry: Telemetry) -> None:
    captured: list[dict[str, Any]] = []

    @traced_handler(
        "qc",
        topic="qc",
        attrs_from=lambda payload: StageAttrs(
            tenant_id="t", job_id="j", stage="qc", clip_id=payload["clip_id"]
        ),
    )
    def handle(payload: dict[str, Any]) -> None:
        captured.append(current_log_context())

    handle("m1", {"clip_id": "clip-07"})
    assert captured[0] == {
        "tenant_id": "t",
        "job_id": "j",
        "clip_id": "clip-07",
        "stage": "qc",
    }


def test_traced_handler_overrides_the_stage_from_the_decorator(telemetry: Telemetry) -> None:
    @traced_handler(
        "download",
        topic="generate",
        attrs_from=lambda payload: StageAttrs(tenant_id="t", job_id="j", stage="plan"),
    )
    def handle(payload: dict[str, Any]) -> None: ...

    handle("m1", {})
    assert telemetry.finished_spans()[0].attributes["stage"] == "download"
