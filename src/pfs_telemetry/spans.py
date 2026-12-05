"""Instrumentation surface: context managers and decorators.

`docs/08 §3` (S12) says instrument via decorators, middleware and context managers, never by
editing another section's logic inline. So the only thing this module exports is *wrapping*:
nothing here knows what a stage does, only how to name, time, attribute and fail it.

Three entry points, in order of preference:

* `stage_span(attrs)` — a context manager around a block. Use when the span boundary is not
  a whole function, which for the generation worker (submit, then poll many times) it isn't.
* `@traced(stage=...)` — a decorator for the common case where one function *is* one stage.
* `clip_span(...)` — the per-clip child span, so a job's trace is a tree of clips rather
  than a flat list of stages.

Every span records the stage-duration histogram and, on failure, the error counter — so a
section that adopts the span gets its RED metrics for free rather than as a second task it
can forget.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from opentelemetry.trace import SpanKind, Status, StatusCode

from pfs_contracts.domain.enums import FailureKind
from pfs_contracts.domain.errors import ProviderError

from .attributes import A, StageAttrs, validate_attributes, validate_stage
from .otel import current

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable, Iterator, Mapping

    from opentelemetry.trace import Span

P = ParamSpec("P")
R = TypeVar("R")


def span_name(stage: str, *, clip_id: str | None = None) -> str:
    """Span names are low-cardinality: `stage` or `stage clip`, never an id.

    An id in the span name makes every span its own operation, which breaks latency
    aggregation in every backend. Ids belong in attributes.
    """
    return f"{stage} clip" if clip_id else stage


def _failure_kind_for(exc: BaseException) -> str:
    """Map an exception to `pfs_contracts.domain.enums.FailureKind`.

    `ProviderError` carries its own `kind`, so the whole taxonomy is one branch on **data**
    rather than an `isinstance` chain that has to grow every time a provider grows a failure
    mode. It also resolves an ordering trap for free: `DownloadStalled` subclasses
    `TimeoutError` but is NOT a stall — the task already succeeded server-side, so the response
    is to re-fetch, and calling it `stalled` invites a resubmit that pays twice for one clip.

    Deliberately conservative otherwise: anything unrecognised is `api_error` rather than a new
    kind, because `failure_kind` is a dashboard dimension and inventing values per call site is
    how it stops being groupable. Sections with a better answer pass `failure_kind` explicitly.
    """
    if isinstance(exc, ProviderError):
        return exc.kind.value
    message = str(exc).lower()
    # The string forms are what a raw HTTP wrapper surfaces when it has not been mapped to
    # `BalanceExhausted` yet; `1008` in particular is the code the reference project diagnosed
    # three paused chains from.
    if any(token in message for token in ("insufficient_balance", "402", "1008")):
        return FailureKind.BALANCE.value
    if isinstance(exc, TimeoutError):
        return FailureKind.STALLED.value
    if isinstance(exc, ValueError):
        return FailureKind.INVALID_PAYLOAD.value
    return FailureKind.API_ERROR.value


@contextmanager
def stage_span(
    attrs: StageAttrs,
    *,
    kind: SpanKind = SpanKind.INTERNAL,
    extra: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """Open the span for one stage of work.

    Records duration and error metrics, sets `failure_kind` on the span when the block
    raises, and re-raises. It never swallows: telemetry that changes control flow is a
    bug factory.
    """
    telemetry = current()
    attributes = attrs.as_dict()
    if extra:
        extra_attrs = {k: v for k, v in extra.items() if v is not None}
        validate_attributes(extra_attrs)
        attributes.update(extra_attrs)

    tracer = telemetry.tracer()
    started = time.perf_counter()
    failed = False
    with tracer.start_as_current_span(
        span_name(attrs.stage, clip_id=attrs.clip_id), kind=kind, attributes=attributes
    ) as span:
        try:
            yield span
        except BaseException as exc:
            failed = True
            span.set_attribute(A.FAILURE_KIND, _failure_kind_for(exc))
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise
        finally:
            elapsed = time.perf_counter() - started
            telemetry.instruments.record_stage(
                attrs.stage,
                elapsed,
                {A.STAGE: attrs.stage, A.TENANT_ID: attrs.tenant_id},
                failed=failed,
            )


@contextmanager
def clip_span(
    attrs: StageAttrs,
    *,
    extra: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """A per-clip child span. Requires `clip_id` — that is the whole point of it."""
    if not attrs.clip_id:
        raise ValueError("clip_span requires clip_id; use stage_span for job-level work")
    with stage_span(attrs, extra=extra) as span:
        yield span


def traced(
    stage: str,
    *,
    attrs_arg: str = "telemetry_attrs",
    extract: Callable[..., StageAttrs] | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Wrap a function so calling it produces a stage span.

    The attributes have to come from somewhere, and both options are supported because
    neither fits every section:

    * `attrs_arg` — the wrapped function is called with a `StageAttrs` keyword (default
      name `telemetry_attrs`), which the decorator consumes and does not forward. Suits a
      worker whose entry function already receives a job context.
    * `extract` — a callable given the same args, returning `StageAttrs`. Suits a function
      whose signature is fixed by someone else's protocol.

    If neither yields attributes the call runs **uninstrumented rather than failing**. This
    is the one place in the package that degrades silently, and it is deliberate: a
    half-adopted decorator must not break a caller's production path.
    """
    validate_stage(stage)

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        @wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            attrs: StageAttrs | None = None
            if extract is not None:
                attrs = extract(*args, **kwargs)
            elif attrs_arg in kwargs:
                candidate = kwargs.pop(attrs_arg)
                if not isinstance(candidate, StageAttrs):
                    raise TypeError(f"{attrs_arg} must be a StageAttrs, got {type(candidate)}")
                attrs = candidate
            if attrs is None:
                return fn(*args, **kwargs)
            with stage_span(attrs.model_copy(update={"stage": stage})):
                return fn(*args, **kwargs)

        return wrapper

    return decorate


def annotate(**attrs: Any) -> None:
    """Add convention-checked attributes to the span already in progress.

    For facts discovered mid-stage — the external task id after submit, the cost after the
    provider answers, the QC verdict after measurement. Without this, a section either opens
    its span too late (losing the latency) or emits a second span (losing the tree).
    """
    from opentelemetry.trace import get_current_span

    span = get_current_span()
    if not span.is_recording():
        return
    present = {k: v for k, v in attrs.items() if v is not None}
    validate_attributes(present)
    for key, value in present.items():
        span.set_attribute(key, value)


__all__ = ["annotate", "clip_span", "span_name", "stage_span", "traced"]
