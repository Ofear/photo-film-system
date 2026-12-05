"""Spans, decorators and mid-stage annotation."""

from __future__ import annotations

import pytest
from opentelemetry.trace import SpanKind, StatusCode

from pfs_contracts.domain.enums import FailureKind
from pfs_contracts.domain.errors import (
    BalanceExhausted,
    DownloadStalled,
    InvalidPayload,
    ProviderApiError,
    ProviderError,
    TaskStalled,
)
from pfs_telemetry.attributes import AttributeConventionError, StageAttrs
from pfs_telemetry.metrics import M
from pfs_telemetry.otel import Telemetry
from pfs_telemetry.spans import annotate, clip_span, span_name, stage_span, traced

from .conftest import collect


def attrs(stage: str = "qc", **overrides: object) -> StageAttrs:
    base: dict[str, object] = {"tenant_id": "t", "job_id": "j", "stage": stage}
    return StageAttrs(**{**base, **overrides})  # type: ignore[arg-type]


def test_span_name_stays_low_cardinality() -> None:
    """An id in a span name makes every span its own operation and destroys aggregation."""
    assert span_name("qc") == "qc"
    assert span_name("qc", clip_id="clip-07") == "qc clip"
    assert "clip-07" not in span_name("qc", clip_id="clip-07")


def test_stage_span_records_the_universal_attributes(telemetry: Telemetry) -> None:
    with stage_span(attrs(clip_id="c", attempt=2)):
        pass
    span = telemetry.finished_spans()[0]
    assert span.attributes["tenant_id"] == "t"
    assert span.attributes["job_id"] == "j"
    assert span.attributes["stage"] == "qc"
    assert span.attributes["attempt"] == 2


def test_stage_span_records_the_duration_histogram(telemetry: Telemetry) -> None:
    """A section that adopts the span gets its RED metrics without a second task to forget."""
    with stage_span(attrs()):
        pass
    points = collect(telemetry)[M.STAGE_DURATION]
    assert points[0][1]["stage"] == "qc"
    assert points[0][0] >= 0.0


def test_stage_span_marks_a_failure_and_re_raises(telemetry: Telemetry) -> None:
    with pytest.raises(TimeoutError), stage_span(attrs(stage="poll")):
        raise TimeoutError("task stuck at RUNNING for 47 minutes")

    span = telemetry.finished_spans()[0]
    assert span.status.status_code is StatusCode.ERROR
    assert span.attributes["failure_kind"] == "stalled"
    assert span.events, "the exception must be recorded on the span"
    assert collect(telemetry)[M.STAGE_ERRORS][0][0] == 1


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # Typed, from pfs_contracts.domain.errors — the two failures whose operational response
        # differs are identified by type, not by message matching.
        (BalanceExhausted("insufficient_balance_error (1008)"), FailureKind.BALANCE),
        (DownloadStalled("stalled at 262144 bytes"), FailureKind.DOWNLOAD),
        # Untyped fallbacks, for an HTTP wrapper that has not been mapped yet.
        (TimeoutError("hang"), FailureKind.STALLED),
        (ValueError("bad payload"), FailureKind.INVALID_PAYLOAD),
        (RuntimeError("insufficient_balance_error (1008)"), FailureKind.BALANCE),
        (RuntimeError("something else"), FailureKind.API_ERROR),
    ],
)
def test_failure_kind_maps_to_the_contract_vocabulary(
    telemetry: Telemetry, exc: Exception, expected: FailureKind
) -> None:
    with pytest.raises(type(exc)), stage_span(attrs(stage="submit")):
        raise exc
    assert telemetry.finished_spans()[0].attributes["failure_kind"] == expected.value


def test_a_stalled_download_is_never_classified_as_a_stall(telemetry: Telemetry) -> None:
    """`DownloadStalled` subclasses TimeoutError, so branch order is the whole test. The task
    already succeeded server-side: the response is to resume the download, and calling it a
    stall invites a resubmit that pays twice for one clip."""
    assert isinstance(DownloadStalled("x"), TimeoutError)
    with pytest.raises(DownloadStalled), stage_span(attrs(stage="download")):
        raise DownloadStalled("stalled at 262144 bytes")
    assert telemetry.finished_spans()[0].attributes["failure_kind"] == FailureKind.DOWNLOAD.value


def test_every_emitted_failure_kind_is_a_contract_value(telemetry: Telemetry) -> None:
    allowed = {kind.value for kind in FailureKind}
    for exc in (BalanceExhausted("x"), DownloadStalled("x"), TimeoutError(), ValueError(), OSError()):
        with pytest.raises(type(exc)), stage_span(attrs(stage="submit")):
            raise exc
    for span in telemetry.finished_spans():
        assert span.attributes["failure_kind"] in allowed


def test_stage_span_accepts_extra_convention_checked_attributes(telemetry: Telemetry) -> None:
    with stage_span(attrs(stage="submit"), extra={"queue.topic": "generate"}):
        pass
    assert telemetry.finished_spans()[0].attributes["queue.topic"] == "generate"


def test_stage_span_rejects_an_invented_extra_attribute(telemetry: Telemetry) -> None:
    with pytest.raises(AttributeConventionError), stage_span(attrs(), extra={"whatever": 1}):
        pass


def test_stage_span_honours_the_span_kind(telemetry: Telemetry) -> None:
    with stage_span(attrs(stage="api"), kind=SpanKind.SERVER):
        pass
    assert telemetry.finished_spans()[0].kind is SpanKind.SERVER


def test_clip_span_requires_a_clip_id(telemetry: Telemetry) -> None:
    with pytest.raises(ValueError, match="requires clip_id"), clip_span(attrs()):
        pass


def test_clip_span_nests_under_the_stage(telemetry: Telemetry) -> None:
    with stage_span(attrs(stage="plan")), clip_span(attrs(stage="compile", clip_id="c")):
        pass
    spans = {s.name: s for s in telemetry.finished_spans()}
    assert spans["compile clip"].parent.span_id == spans["plan"].context.span_id


def test_traced_wraps_a_function_using_the_attrs_keyword(telemetry: Telemetry) -> None:
    @traced("qc")
    def run_qc(clip_id: str) -> str:
        return clip_id

    assert run_qc(clip_id="c", telemetry_attrs=attrs(stage="plan")) == "c"
    span = telemetry.finished_spans()[0]
    # The decorator's stage wins over whatever the caller's attrs happened to carry.
    assert span.attributes["stage"] == "qc"


def test_traced_does_not_forward_the_attrs_keyword(telemetry: Telemetry) -> None:
    """The wrapped function must not have to accept a telemetry parameter it doesn't want."""

    @traced("qc")
    def strict(clip_id: str) -> str:
        return clip_id

    assert strict(clip_id="c", telemetry_attrs=attrs()) == "c"


def test_traced_supports_an_extractor(telemetry: Telemetry) -> None:
    @traced("download", extract=lambda clip_id: attrs(clip_id=clip_id))
    def fetch(clip_id: str) -> str:
        return clip_id

    assert fetch("clip-09") == "clip-09"
    assert telemetry.finished_spans()[0].attributes["clip_id"] == "clip-09"


def test_traced_runs_uninstrumented_rather_than_failing(telemetry: Telemetry) -> None:
    """The one deliberate silent degradation: a half-adopted decorator must not break a
    caller's production path."""

    @traced("qc")
    def run() -> int:
        return 7

    assert run() == 7
    assert telemetry.finished_spans() == ()


def test_traced_rejects_a_wrong_type_for_the_attrs_keyword(telemetry: Telemetry) -> None:
    @traced("qc")
    def run() -> int:
        return 7

    with pytest.raises(TypeError, match="must be a StageAttrs"):
        run(telemetry_attrs={"tenant_id": "t"})  # type: ignore[arg-type]


def test_traced_rejects_an_unknown_stage_at_decoration_time() -> None:
    with pytest.raises(AttributeConventionError, match="unknown stage"):

        @traced("doing-stuff")
        def run() -> None: ...


def test_annotate_adds_facts_discovered_mid_stage(telemetry: Telemetry) -> None:
    with stage_span(attrs(stage="submit")):
        annotate(external_task_id="task-42", cost_usd=0.65, failure_kind=None)
    span = telemetry.finished_spans()[0]
    assert span.attributes["external_task_id"] == "task-42"
    assert span.attributes["cost_usd"] == 0.65
    assert "failure_kind" not in span.attributes


def test_annotate_outside_a_span_is_a_no_op() -> None:
    annotate(cost_usd=1.0)


def test_annotate_refuses_prompt_content(telemetry: Telemetry) -> None:
    with stage_span(attrs(stage="compile")), pytest.raises(AttributeConventionError):
        annotate(compiled_prompt="the man raises the glass")


def test_the_whole_provider_taxonomy_maps_through_kind(telemetry: Telemetry) -> None:
    """One branch on data, not an isinstance chain: a provider that grows a failure mode does not
    require this function to grow a case."""
    for error, expected in (
        (BalanceExhausted("402"), FailureKind.BALANCE),
        (ProviderApiError("503"), FailureKind.API_ERROR),
        (InvalidPayload("bad body"), FailureKind.INVALID_PAYLOAD),
        (TaskStalled("47 minutes"), FailureKind.STALLED),
        (DownloadStalled("262144"), FailureKind.DOWNLOAD),
    ):
        with pytest.raises(type(error)), stage_span(attrs(stage="submit")):
            raise error
        assert telemetry.finished_spans()[-1].attributes["failure_kind"] == expected.value


def test_a_custom_provider_error_kind_is_honoured(telemetry: Telemetry) -> None:
    """`ProviderError(kind=...)` is the contract's extension point, so it must not be overridden
    by a fallback guess at the message."""
    with pytest.raises(ProviderError), stage_span(attrs(stage="download")):
        raise ProviderError("connection reset", kind=FailureKind.DOWNLOAD)
    assert telemetry.finished_spans()[-1].attributes["failure_kind"] == FailureKind.DOWNLOAD.value
