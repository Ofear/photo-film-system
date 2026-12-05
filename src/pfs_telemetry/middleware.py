"""Middleware — instrumentation a section adopts by wrapping, not by editing.

Two wrappers, one per boundary the system has:

* `TracingASGIMiddleware` for S9's HTTP surface. Pure ASGI, with **no FastAPI or Starlette
  import**: S12 must build and test without S9's dependencies, and a middleware that needs
  the web framework installed cannot be unit-tested in this package.
* `traced_handler` for S6's queue workers, which continues the job's trace across the hop and
  binds log correlation for the duration of the message.

Both extract W3C context from the inbound carrier. For HTTP that is the request headers, so an
API call made from a job — a webhook, an internal service call — stays in the job's trace
instead of rooting a new one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from opentelemetry.propagate import extract as extract_http
from opentelemetry.trace import SpanKind, Status, StatusCode

from .attributes import A, StageAttrs
from .logs import log_context
from .metrics import M
from .otel import current
from .propagation import consume_span

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable, MutableMapping

    Scope = MutableMapping[str, Any]
    Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
    Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


class TracingASGIMiddleware:
    """Server span per request, plus request-rate and latency metrics.

    `tenant_resolver` is injected because tenancy lives in S9's auth layer and S12 must not
    reach into it. Without a resolver the span still records, with `tenant_id` unset — a
    partially attributed span is more useful than no span, and the API's own handlers can fill
    the gap with `spans.annotate()`.
    """

    def __init__(
        self,
        app: Any,
        *,
        tenant_resolver: Callable[[Scope], str | None] | None = None,
        job_resolver: Callable[[Scope], str | None] | None = None,
    ) -> None:
        self._app = app
        self._tenant_resolver = tenant_resolver
        self._job_resolver = job_resolver

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        telemetry = current()
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])
        }
        parent = extract_http(headers)

        route = scope.get("path", "")
        method = scope.get("method", "GET")
        tenant_id = (self._tenant_resolver(scope) if self._tenant_resolver else None) or "unknown"
        job_id = (self._job_resolver(scope) if self._job_resolver else None) or "-"

        attributes = {
            A.STAGE: "api",
            A.TENANT_ID: tenant_id,
            A.JOB_ID: job_id,
            "http.request.method": method,
            "http.route": route,
        }
        status_holder: dict[str, int] = {}

        async def send_wrapper(message: MutableMapping[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status", 0))
            await send(message)

        tracer = telemetry.tracer()
        with (
            tracer.start_as_current_span(
                f"{method} {route}", context=parent, kind=SpanKind.SERVER, attributes=attributes
            ) as span,
            log_context(tenant_id=tenant_id, job_id=job_id, stage="api"),
        ):
            try:
                await self._app(scope, receive, send_wrapper)
            except BaseException as exc:
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                span.record_exception(exc)
                telemetry.instruments.count(
                    M.STAGE_ERRORS, 1, {A.STAGE: "api", "http.route": route}
                )
                raise
            else:
                status = status_holder.get("status", 0)
                span.set_attribute("http.response.status_code", status)
                if status >= 500:
                    # A 4xx is the client's problem and must not colour the service's error
                    # rate; a 402 in particular is a designed outcome (`docs/06 §5.0`), and
                    # counting it as a server error would make the balance gate look like an
                    # outage on every dashboard.
                    span.set_status(Status(StatusCode.ERROR, f"HTTP {status}"))
                telemetry.instruments.count(
                    M.REQUESTS,
                    1,
                    {"http.route": route, "http.response.status_code": status, A.STAGE: "api"},
                )


def traced_handler(
    stage: str,
    *,
    topic: str,
    attrs_from: Callable[[dict[str, Any]], StageAttrs],
) -> Callable[[Callable[[dict[str, Any]], Any]], Callable[[str, dict[str, Any]], Any]]:
    """Wrap a queue handler so the hop continues the job's trace.

    The wrapped handler receives the payload **without** the trace envelope, so no section
    handles `_trace` itself — and, importantly, so a payload hashed for idempotency is the same
    payload on every retry even though its traceparent is not.

    The returned callable takes `(message_id, envelope)`, which is exactly what
    `Queue.dequeue()` returns, so a worker loop passes the tuple straight through.
    """

    def decorate(fn: Callable[[dict[str, Any]], Any]) -> Callable[[str, dict[str, Any]], Any]:
        def wrapper(message_id: str, envelope: dict[str, Any]) -> Any:
            attrs = attrs_from(envelope).model_copy(update={"stage": stage})
            with (
                consume_span(attrs, envelope, topic=topic, message_id=message_id) as (_, payload),
                log_context(
                    tenant_id=attrs.tenant_id,
                    job_id=attrs.job_id,
                    clip_id=attrs.clip_id,
                    stage=stage,
                ),
            ):
                return fn(payload)

        return wrapper

    return decorate


__all__ = ["TracingASGIMiddleware", "traced_handler"]
