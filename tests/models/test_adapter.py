"""The MiniMax adapter, including the conformance suite it shares with the fake (AC-C-07).

No API key and no network call anywhere in this file: `RecordedTransport` answers with the
response shapes the reference project actually received.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts.conformance import VideoModelConformance, minimal_clip_spec, minimal_transition
from pfs_contracts.domain.capabilities import MINIMAX_H3
from pfs_contracts.domain.enums import CancelOutcome, FailureKind, GenMode, TaskStatus
from pfs_contracts.domain.errors import (
    NON_RETRYABLE,
    BalanceExhausted,
    InvalidPayload,
    ProviderApiError,
    ProviderError,
)
from pfs_contracts.domain.spec import ClipSpec
from pfs_contracts.domain.values import ConstraintSet
from pfs_contracts.fakes import FakeVideoModel
from pfs_models import MiniMaxH3Adapter
from pfs_models.errors import ProviderContractError
from pfs_models.minimax import RecordedTask, RecordedTransport
from pfs_models.minimax.transport import TransportError


def make_adapter(transport: RecordedTransport | None = None) -> MiniMaxH3Adapter:
    return MiniMaxH3Adapter(api_key="not-a-real-key", transport=transport or RecordedTransport())


class TestMiniMaxH3Conformance(VideoModelConformance):
    """The real adapter runs the same suite as `FakeVideoModel`. If the fake passed tests the
    adapter did not, the fake would be a lie every section inherits."""

    def make_model(self) -> MiniMaxH3Adapter:
        return make_adapter()


class TestFakeStillPassesTheSameSuite(VideoModelConformance):
    def make_model(self) -> FakeVideoModel:
        return FakeVideoModel()


# --------------------------------------------------------------------------- #
# Request shape
# --------------------------------------------------------------------------- #


def test_submit_posts_the_verified_endpoint_and_body(tmp_path: Path) -> None:
    """Endpoint and payload come from the scripts that generated the film, not from docs."""
    transport = RecordedTransport()
    adapter = make_adapter(transport)
    adapter.submit(minimal_clip_spec(tmp_path, resolution="2K", duration_s=6))

    url, body = transport.posts[0]
    assert url == "https://api.minimax.io/v2/video_generation"
    assert body["model"] == "MiniMax-H3"
    assert body["resolution"] == "2K"
    assert body["duration"] == 6
    assert body["ratio"] == "adaptive"

    roles = [part.get("role") for part in body["content"]]
    assert roles == [None, "first_frame", "last_frame"]
    assert body["content"][0]["type"] == "text"
    assert body["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_poll_hits_the_verified_query_endpoint(tmp_path: Path) -> None:
    transport = RecordedTransport()
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    adapter.poll(ref)
    assert transport.gets[0] == (
        f"https://api.minimax.io/v2/query/video_generation/{ref.external_task_id}"
    )


def test_reference_mode_sends_a_video_and_images_and_never_a_keyframe(tmp_path: Path) -> None:
    """`reference_video` + `reference_image` do combine; `reference_image` with
    `first_frame` does not — the API says "choose one"."""
    video = tmp_path / "take.mp4"
    video.write_bytes(b"MP4")
    images = []
    for name in ("face.png", "plant.jpeg"):
        path = tmp_path / name
        path.write_bytes(b"IMG")
        images.append(path)

    spec = ClipSpec(
        clip_id="ref-1",
        transition=minimal_transition(),
        resolution="2K",
        duration_s=15,
        mode=GenMode.REFERENCE,
        reference_video=video,
        reference_images=images,
    )
    transport = RecordedTransport()
    make_adapter(transport).submit(spec)

    _url, body = transport.posts[0]
    roles = [part.get("role") for part in body["content"]]
    assert roles == [None, "reference_video", "reference_image", "reference_image"]
    assert body["ratio"] == "16:9"  # reference mode inherits no ratio from anchors


# --------------------------------------------------------------------------- #
# Free local rejection
# --------------------------------------------------------------------------- #


def test_1080p_is_rejected_locally(tmp_path: Path) -> None:
    """768P or 2K only; 1080P is rejected explicitly by the API. Rejecting here costs nothing."""
    with pytest.raises(ValueError, match="1080P"):
        make_adapter().submit(minimal_clip_spec(tmp_path, resolution="1080P"))


@pytest.mark.parametrize("duration", [3, 16])
def test_duration_outside_4_to_15_is_rejected_locally(tmp_path: Path, duration: int) -> None:
    with pytest.raises(ValueError, match="outside supported range"):
        make_adapter().submit(minimal_clip_spec(tmp_path, duration_s=duration))


def test_a_text_bearing_clip_at_draft_resolution_is_rejected_before_spend(tmp_path: Path) -> None:
    """Hebrew garbles at 768P. A text clip at draft resolution is a guaranteed reject, and
    under attempt-based billing the user would pay for it."""
    spec = minimal_clip_spec(tmp_path, resolution="768P")
    spec = spec.model_copy(
        update={
            "transition": spec.transition.model_copy(
                update={"constraints": ConstraintSet(no_text=False)}
            )
        }
    )
    with pytest.raises(ValueError, match="needs '2K' for legible text"):
        make_adapter().submit(spec)


def test_nothing_is_posted_when_the_request_is_rejected_locally(tmp_path: Path) -> None:
    transport = RecordedTransport()
    with pytest.raises(ValueError):
        make_adapter(transport).submit(minimal_clip_spec(tmp_path, resolution="1080P"))
    assert transport.posts == []


# --------------------------------------------------------------------------- #
# Balance
# --------------------------------------------------------------------------- #


def test_402_raises_balance_exhausted_so_the_job_pauses(tmp_path: Path) -> None:
    """Hit three times in the reference project. Nothing is charged, and with chaining a
    mid-chain stop strands the rest of the film — so this pauses rather than fails."""
    transport = RecordedTransport(submit_status=402)
    with pytest.raises(BalanceExhausted, match="1008"):
        make_adapter(transport).submit(minimal_clip_spec(tmp_path))


def test_a_1008_inside_a_200_response_also_raises_balance_exhausted(tmp_path: Path) -> None:
    """MiniMax answers some errors with HTTP 200 and a non-zero `base_resp.status_code`, so a
    status check alone is not enough."""

    class Sneaky(RecordedTransport):
        def post_json(self, url, body, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"base_resp": {"status_code": 1008, "status_msg": "insufficient balance"}}

    with pytest.raises(BalanceExhausted):
        make_adapter(Sneaky()).submit(minimal_clip_spec(tmp_path))


def test_a_missing_task_id_flags_that_the_outcome_is_unknown(tmp_path: Path) -> None:
    """The request was ACCEPTED and then answered in a shape we cannot read, so a generation
    may already be running and billable. `FailureKind` has no member for "outcome unknown",
    which is why this carries an explicit flag (CCR-M-04) — resubmitting on this signal is how
    the user pays twice for one clip."""

    class NoId(RecordedTransport):
        def post_json(self, url, body, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"base_resp": {"status_code": 0}}

    with pytest.raises(ProviderContractError, match="no task_id") as exc:
        make_adapter(NoId()).submit(minimal_clip_spec(tmp_path))

    assert exc.value.may_have_been_charged is True
    assert isinstance(exc.value, ProviderError)
    assert exc.value.kind is FailureKind.API_ERROR
    # `vendor_charged` is derived from `kind`, so it would answer a confident False here.
    # Refusing is the honest answer: the caller must reconcile, not guess.
    with pytest.raises(NotImplementedError):
        _ = exc.value.vendor_charged


def test_an_uninterpretable_poll_response_does_not_claim_a_charge(tmp_path: Path) -> None:
    """A malformed poll costs nothing to re-poll, so the flag stays False."""

    class NoTimestamp(RecordedTransport):
        def get_json(self, url, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"task": {"status": "running"}}

    adapter = make_adapter(NoTimestamp())
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    with pytest.raises(ProviderContractError) as exc:
        adapter.poll(ref)
    assert exc.value.may_have_been_charged is False


# --------------------------------------------------------------------------- #
# Poll
# --------------------------------------------------------------------------- #


def test_poll_maps_every_verified_status(tmp_path: Path) -> None:
    transport = RecordedTransport(
        default_statuses=["queued", "running", "succeeded"],
        tasks={},
    )
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))

    assert adapter.poll(ref).status is TaskStatus.QUEUED
    assert adapter.poll(ref).status is TaskStatus.RUNNING
    final = adapter.poll(ref)
    assert final.status is TaskStatus.SUCCEEDED
    assert final.is_terminal
    assert final.output_url


def test_poll_without_updated_at_is_a_contract_error(tmp_path: Path) -> None:
    """Stall detection depends entirely on the field, so guessing a value would make a
    47-minute stall indistinguishable from progress."""

    class NoTimestamp(RecordedTransport):
        def get_json(self, url, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"task": {"status": "running"}}

    adapter = make_adapter(NoTimestamp())
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    with pytest.raises(ProviderContractError, match="no updated_at"):
        adapter.poll(ref)


def test_an_unknown_status_is_never_silently_treated_as_running(tmp_path: Path) -> None:
    class Weird(RecordedTransport):
        def get_json(self, url, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"task": {"status": "reticulating", "updated_at": "t0"}}

    adapter = make_adapter(Weird())
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    with pytest.raises(ProviderContractError, match="unknown task status"):
        adapter.poll(ref)


# --------------------------------------------------------------------------- #
# Cancel
# --------------------------------------------------------------------------- #


def test_a_queued_task_can_be_cancelled(tmp_path: Path) -> None:
    transport = RecordedTransport()
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))

    result = adapter.cancel(ref)
    assert result.outcome is CancelOutcome.CANCELLED
    assert transport.posts[-1][0].endswith(f"/video_generation/{ref.external_task_id}/cancel")


def test_a_running_task_reports_not_cancellable_rather_than_pretending(tmp_path: Path) -> None:
    """The stall handler chooses between a clean resubmit and absorbing a duplicate charge
    based on this answer, so a lie here costs real money."""
    transport = RecordedTransport(default_statuses=["running"])
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    adapter.poll(ref)

    result = adapter.cancel(ref)
    assert result.outcome is CancelOutcome.NOT_CANCELLABLE
    assert "running" in result.detail
    assert not any(url.endswith("/cancel") for url, _ in transport.posts)


def test_cancelling_a_finished_task_reports_already_terminal(tmp_path: Path) -> None:
    transport = RecordedTransport(default_statuses=["succeeded"])
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))
    adapter.poll(ref)
    assert adapter.cancel(ref).outcome is CancelOutcome.ALREADY_TERMINAL


# --------------------------------------------------------------------------- #
# Cost
# --------------------------------------------------------------------------- #


def test_cost_matches_the_verified_price_list(tmp_path: Path) -> None:
    adapter = make_adapter()
    assert adapter.estimate_cost(minimal_clip_spec(tmp_path, resolution="768P", duration_s=5)) \
        .minor_units == 40  # 5s x $0.08
    assert adapter.estimate_cost(minimal_clip_spec(tmp_path, resolution="2K", duration_s=6)) \
        .minor_units == 78  # 6s x $0.13
    assert MINIMAX_H3.credit_multiplier("2K") == pytest.approx(0.13 / 0.08)


# --------------------------------------------------------------------------- #
# Staged payloads
# --------------------------------------------------------------------------- #


def test_a_staged_payload_is_used_verbatim(tmp_path: Path) -> None:
    """The generation worker compiles with the real `ClipContext` — including the previous
    clip's real ending — and stages it; `submit` must not recompile and lose that."""
    from pfs_contracts.domain.policy import BRAND_DAIRY
    from pfs_contracts.domain.spec import ClipContext

    adapter = make_adapter()
    spec = minimal_clip_spec(tmp_path)
    ctx = ClipContext(
        position_in_film=(7, 23),
        policy=BRAND_DAIRY,
        prev_clip_ending="a corridor of stainless steel doors under cold fluorescent light",
    )
    payload = adapter.compile(spec, ctx)
    adapter.stage(spec.clip_id, payload)
    adapter.submit(spec)

    assert "stainless steel doors" in adapter.payloads[spec.clip_id].prompt
    assert adapter.payloads[spec.clip_id].prompt_sha256 == payload.prompt_sha256


def test_the_ledger_payload_keeps_paths_not_five_megabytes_of_base64(tmp_path: Path) -> None:
    from pfs_contracts.domain.policy import PolicyPack
    from pfs_contracts.domain.spec import ClipContext

    spec = minimal_clip_spec(tmp_path)
    payload = make_adapter().compile(
        spec, ClipContext(position_in_film=(1, 1), policy=PolicyPack())
    )
    assert spec.first_frame in payload.attachments
    assert "base64" in payload.body["content"][1]["image_url"]["url"]
    assert payload.body_sha256


# --------------------------------------------------------------------------- #
# Error taxonomy — every branch here is a billing decision, not a tidiness one
# --------------------------------------------------------------------------- #


def _transport_raising(status: int | None = None, body: str = "") -> type[RecordedTransport]:
    class Failing(RecordedTransport):
        def post_json(self, url, body_, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            raise TransportError(f"HTTP {status}", status=status, body=body)

    return Failing


def test_a_rejected_body_is_invalid_payload_and_never_retried(tmp_path: Path) -> None:
    """Our compiler's bug. An identical request fails identically, so a retry loop burns
    wall-clock and hides the defect behind an apparent outage."""

    class Broken(RecordedTransport):
        def post_json(self, url, body, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            return {"base_resp": {"status_code": 2013, "status_msg": "invalid params"}}

    with pytest.raises(InvalidPayload) as exc:
        make_adapter(Broken()).submit(minimal_clip_spec(tmp_path))

    assert exc.value.kind is FailureKind.INVALID_PAYLOAD
    assert exc.value.kind in NON_RETRYABLE
    assert exc.value.vendor_charged is False


def test_http_400_is_also_invalid_payload(tmp_path: Path) -> None:
    with pytest.raises(InvalidPayload):
        make_adapter(_transport_raising(400)()).submit(minimal_clip_spec(tmp_path))


def test_a_5xx_is_a_retryable_api_error_that_charged_nothing(tmp_path: Path) -> None:
    with pytest.raises(ProviderApiError) as exc:
        make_adapter(_transport_raising(503)()).submit(minimal_clip_spec(tmp_path))

    assert exc.value.kind is FailureKind.API_ERROR
    assert exc.value.kind not in NON_RETRYABLE
    assert exc.value.vendor_charged is False


def test_402_is_balance_not_an_api_error(tmp_path: Path) -> None:
    """The misclassification that costs money: a 402 filed as an API error retries the chain
    one clip at a time instead of pausing the job."""
    with pytest.raises(BalanceExhausted) as exc:
        make_adapter(_transport_raising(402)()).submit(minimal_clip_spec(tmp_path))

    assert exc.value.kind is FailureKind.BALANCE
    assert exc.value.kind in NON_RETRYABLE
    assert exc.value.vendor_charged is False


def test_every_adapter_error_is_a_provider_error_so_one_except_clause_suffices(
    tmp_path: Path,
) -> None:
    """S6 branches on `.kind`. It must not need a new `except` clause per provider quirk."""
    for transport in (_transport_raising(402)(), _transport_raising(400)(), _transport_raising(503)()):
        with pytest.raises(ProviderError) as exc:
            make_adapter(transport).submit(minimal_clip_spec(tmp_path))
        assert isinstance(exc.value.kind, FailureKind)


def test_a_failed_poll_is_a_retryable_api_error(tmp_path: Path) -> None:
    """A poll that did not answer charges nothing and concludes nothing. Never infer failure
    from it — clip 12's task was still `running` at a 33-minute ceiling and completed."""
    transport = RecordedTransport()
    adapter = make_adapter(transport)
    ref = adapter.submit(minimal_clip_spec(tmp_path))

    class FailingPoll(RecordedTransport):
        def get_json(self, url, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            raise TransportError("HTTP 500", status=500)

    adapter.transport = FailingPoll()
    with pytest.raises(ProviderApiError) as exc:
        adapter.poll(ref)
    assert exc.value.kind is FailureKind.API_ERROR


def test_recorded_task_scripts_an_exact_status_sequence() -> None:
    task = RecordedTask("t", ["queued", "running", "succeeded"])
    assert [task.next_state()["status"] for _ in range(4)] == [
        "queued",
        "running",
        "succeeded",
        "succeeded",
    ]


def test_the_transport_seam_type_never_escapes_the_videomodel_surface(tmp_path: Path) -> None:
    """`TransportError` is a seam type, not a taxonomy member. Every path that can raise it is
    responsible for classifying it, or S6 ends up with an `except` clause per provider quirk."""

    class AlwaysFails(RecordedTransport):
        def post_json(self, url, body, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            raise TransportError("boom", status=503)

        def get_json(self, url, headers, *, timeout_s):  # type: ignore[no-untyped-def]
            raise TransportError("boom", status=503)

    adapter = make_adapter(AlwaysFails())
    spec = minimal_clip_spec(tmp_path)
    with pytest.raises(ProviderError):
        adapter.submit(spec)

    # A cancel that the provider rejects is reported as a result, never raised: the stall
    # handler's next decision depends on the answer, so it must always get one.
    good = make_adapter(RecordedTransport())
    ref = good.submit(spec)
    good.transport = AlwaysFails()
    assert good.cancel(ref).outcome is CancelOutcome.NOT_CANCELLABLE
