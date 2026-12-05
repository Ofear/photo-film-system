"""Capabilities, specs, fakes and conformance.

Every verified MiniMax H3 fact is asserted here, so a future refactor cannot quietly break
an assumption that cost real money to establish.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_contracts import CONTRACT_VERSION
from pfs_contracts.conformance import (
    PolicyEngineConformance,
    QueueConformance,
    StorageConformance,
    VideoModelConformance,
    minimal_clip_spec,
)
from pfs_contracts.domain import (
    EXCLUDING_TONES,
    MINIMAX_H3,
    ClipRole,
    ClipSpec,
    DeviceFamily,
    FailureKind,
    FrameFinding,
    FrameSample,
    GenMode,
    Money,
    PhotoFacts,
    PlatformInvariants,
    QCMetric,
    QCReport,
    QCVerdict,
    Severity,
    Tone,
    TransitionSpec,
)
from pfs_contracts.fakes import (
    BalanceExhausted,
    Behaviour,
    FakeDownloadHang,
    FakePolicyEngine,
    FakeQueue,
    FakeStorage,
    FakeVideoModel,
)
from pfs_contracts.protocols import PolicyEngine, Queue, Storage, VideoModel


def test_contract_version_is_set() -> None:
    assert CONTRACT_VERSION


# --------------------------------------------------------------------------- #
# MiniMax H3 verified facts
# --------------------------------------------------------------------------- #


def test_h3_resolutions_exclude_1080p() -> None:
    """1080P is rejected explicitly by the API. Encoding this stops a planner from ever
    offering it."""
    assert MINIMAX_H3.resolutions == ("768P", "2K")
    assert "1080P" not in MINIMAX_H3.resolutions


def test_h3_duration_range_and_integers() -> None:
    assert MINIMAX_H3.duration_range == (4, 15)
    assert MINIMAX_H3.duration_integer_only


def test_h3_pricing() -> None:
    assert MINIMAX_H3.price_per_second == {"768P": 0.08, "2K": 0.13}


def test_h3_has_no_middle_frame() -> None:
    assert not MINIMAX_H3.middle_frame


def test_h3_supports_chaining() -> None:
    """Chaining needs BOTH anchors. Without last_frame, joins cost ~11.65 instead of ~3 and
    the whole quality thesis collapses."""
    assert MINIMAX_H3.supports_chaining


def test_a_model_without_last_frame_cannot_chain() -> None:
    crippled = MINIMAX_H3.model_copy(update={"last_frame": False})
    assert not crippled.supports_chaining


def test_h3_cancels_queued_tasks_only() -> None:
    """A RUNNING task cannot be cancelled, which is why the stall handler must absorb a
    duplicate charge rather than assuming it can clean up."""
    assert MINIMAX_H3.cancellable_states == frozenset({"queued"})
    assert "running" not in MINIMAX_H3.cancellable_states


def test_h3_failed_task_billing_is_undocumented() -> None:
    """None, not False: documented for the points path but unconfirmed for pay-as-you-go.
    Encoding the uncertainty stops someone assuming a refund that may not exist."""
    assert MINIMAX_H3.charges_failed_tasks is None


def test_h3_text_rules() -> None:
    assert MINIMAX_H3.text_latin_caps_only  # lowercase scrambles
    assert MINIMAX_H3.text_needs_max_res  # Hebrew garbles at 768P


def test_credit_multiplier_derives_from_price() -> None:
    """Metering attempts means the user's price tracks generated seconds; deriving the
    multiplier from vendor price keeps routing savings on our side of the ledger."""
    assert MINIMAX_H3.credit_multiplier("768P") == pytest.approx(1.0)
    assert MINIMAX_H3.credit_multiplier("2K") == pytest.approx(0.13 / 0.08)


def test_cost_scales_with_duration() -> None:
    assert MINIMAX_H3.cost("2K", 10) == Money.from_usd(1.3)


def test_validate_request_catches_every_cap_violation() -> None:
    problems = MINIMAX_H3.validate_request("1080P", 30, GenMode.KEYFRAME)
    assert len(problems) == 2  # resolution + duration


# --------------------------------------------------------------------------- #
# ClipSpec mode exclusivity — a hard API constraint
# --------------------------------------------------------------------------- #


def _transition() -> TransitionSpec:
    return TransitionSpec(
        from_photo="a", to_photo="b", role=ClipRole.BODY, duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION, occluder=None,
    )


def test_keyframe_mode_rejects_reference_inputs(tmp_path: Path) -> None:
    """'reference mode cannot be mixed with first_frame/middle_frame/last_frame; choose one'"""
    f = tmp_path / "f.png"
    f.write_bytes(b"x")
    with pytest.raises(ValueError, match="cannot carry reference"):
        ClipSpec(
            clip_id="c", transition=_transition(), resolution="2K", duration_s=5,
            mode=GenMode.KEYFRAME, first_frame=f, reference_images=[f],
        )


def test_reference_mode_rejects_keyframes(tmp_path: Path) -> None:
    f = tmp_path / "f.png"
    f.write_bytes(b"x")
    with pytest.raises(ValueError, match="cannot carry first_frame"):
        ClipSpec(
            clip_id="c", transition=_transition(), resolution="2K", duration_s=5,
            mode=GenMode.REFERENCE, first_frame=f, reference_video=f,
        )


def test_keyframe_mode_requires_an_anchor() -> None:
    with pytest.raises(ValueError, match="requires at least one"):
        ClipSpec(
            clip_id="c", transition=_transition(), resolution="2K", duration_s=5,
            mode=GenMode.KEYFRAME,
        )


def test_hard_cut_must_not_define_an_occluder() -> None:
    from pfs_contracts.domain import BrightnessClass, EntryMode, Occluder, OccluderKind

    with pytest.raises(ValueError, match="HARD_CUT"):
        TransitionSpec(
            from_photo="a", to_photo="b", role=ClipRole.HARD_CUT, duration_s=5,
            device_family=DeviceFamily.CAMERA_MOTION,
            occluder=Occluder(
                kind=OccluderKind.CLOTH, source_object="coat", entry=EntryMode.FROM_FRAME_EDGE,
                brightness_class=BrightnessClass.BRIGHT,
            ),
        )


# --------------------------------------------------------------------------- #
# platform invariants
# --------------------------------------------------------------------------- #


def test_invariants_are_all_on_and_have_no_setter() -> None:
    """These must not be configurable through ANY path — a tenant switch that disabled them
    would turn this product into a deepfake tool."""
    assert all(PlatformInvariants.as_dict().values())
    assert not hasattr(PlatformInvariants(), "model_config")


# --------------------------------------------------------------------------- #
# fake failure injection — every mode reproduces a real incident
# --------------------------------------------------------------------------- #


def test_fake_reproduces_balance_exhaustion(tmp_path: Path) -> None:
    m = FakeVideoModel(behaviour=Behaviour.BALANCE_ERROR)
    with pytest.raises(BalanceExhausted):
        m.submit(minimal_clip_spec(tmp_path))


def test_fake_reproduces_a_stall_with_frozen_updated_at(tmp_path: Path) -> None:
    """The 47-minute task. A stall detector that ignores updated_at waits forever."""
    m = FakeVideoModel(behaviour=Behaviour.STALL)
    ref = m.submit(minimal_clip_spec(tmp_path))
    stamps = {m.poll(ref).updated_at_external for _ in range(5)}
    assert len(stamps) == 1, "a stalled task must report an unchanging updated_at"
    assert not m.poll(ref).is_terminal


def test_fake_reproduces_the_download_hang(tmp_path: Path) -> None:
    m = FakeVideoModel(behaviour=Behaviour.DOWNLOAD_HANG)
    ref = m.submit(minimal_clip_spec(tmp_path))
    for _ in range(3):
        m.poll(ref)
    with pytest.raises(FakeDownloadHang):
        m.fetch(ref, tmp_path / "out.mp4")


def test_fake_cancel_refuses_a_running_task(tmp_path: Path) -> None:
    m = FakeVideoModel(behaviour=Behaviour.STALL)
    ref = m.submit(minimal_clip_spec(tmp_path))
    m.poll(ref)  # -> RUNNING
    assert m.cancel(ref).outcome.value == "not_cancellable"


def test_fake_cancel_accepts_a_queued_task(tmp_path: Path) -> None:
    m = FakeVideoModel()
    ref = m.submit(minimal_clip_spec(tmp_path))  # still QUEUED, never polled
    assert m.cancel(ref).outcome.value == "cancelled"


def test_fake_is_deterministic(tmp_path: Path) -> None:
    """Same request -> same task id. A test that passes once must pass always."""
    a = FakeVideoModel().submit(minimal_clip_spec(tmp_path))
    b = FakeVideoModel().submit(minimal_clip_spec(tmp_path))
    assert a.external_task_id == b.external_task_id


def test_fake_enforces_caps(tmp_path: Path) -> None:
    """Building against the fake must be impossible in ways the real API would reject."""
    m = FakeVideoModel()
    with pytest.raises(ValueError):
        m.submit(minimal_clip_spec(tmp_path, resolution="1080P"))


def test_fakes_satisfy_their_protocols() -> None:
    assert isinstance(FakeVideoModel(), VideoModel)
    assert isinstance(FakeStorage(), Storage)
    assert isinstance(FakeQueue(), Queue)


# --------------------------------------------------------------------------- #
# the fakes run the SAME conformance suites the real adapters will
# --------------------------------------------------------------------------- #


class TestFakeVideoModelConformance(VideoModelConformance):
    def make_model(self) -> VideoModel:
        return FakeVideoModel()


class TestFakeStorageConformance(StorageConformance):
    def make_storage(self) -> Storage:
        return FakeStorage()


class TestFakeQueueConformance(QueueConformance):
    def make_queue(self) -> Queue:
        return FakeQueue()


def test_delayed_queue_message_becomes_visible_after_advance() -> None:
    q = FakeQueue()
    q.enqueue("t", {"n": 1}, delay_s=10.0)
    assert q.dequeue("t") is None
    q.advance(10.0)
    got = q.dequeue("t")
    assert got is not None and got[1]["n"] == 1


# --------------------------------------------------------------------------- #
# CCRs accepted from S3 and S11
# --------------------------------------------------------------------------- #


def test_platform_invariants_cannot_be_reassigned() -> None:
    """Removing the constructor closed one door and left another open: a plain class's
    attributes stay writable, and `as_dict()` is exactly what an admin screen calls.
    Filed by S11."""
    from pfs_contracts.domain.policy import PlatformInvariants

    for name in ("NEVER_FABRICATE_A_FACE", "NEVER_FABRICATE_SPEECH"):
        with pytest.raises(TypeError):
            setattr(PlatformInvariants, name, False)
        with pytest.raises(TypeError):
            delattr(PlatformInvariants, name)
    assert all(PlatformInvariants.as_dict().values())


def test_photo_facts_carries_tone_without_breaking_existing_construction() -> None:
    """Additive: every existing caller passes no tone and must keep working, while a tone
    that never crossed the type is the false-negative class AC-G-08 forbids."""
    bare = PhotoFacts(photo_id="a", setting="hall")
    assert bare.tone is None and bare.caption == "" and bare.topics == ()
    rich = PhotoFacts(photo_id="b", setting="hall", tone="somber", topics=("memorial",))
    assert rich.tone is Tone.SOMBER


def test_excluding_tones_does_not_contain_celebratory_or_neutral() -> None:
    assert Tone.CELEBRATORY not in EXCLUDING_TONES
    assert Tone.NEUTRAL not in EXCLUDING_TONES
    assert Tone.SOMBER in EXCLUDING_TONES


class TestFakePolicyEngineConformance(PolicyEngineConformance):
    """The fake must pass the same suite the real engine will (AC-C-07)."""

    def make_engine(self) -> FakePolicyEngine:
        return FakePolicyEngine()


def test_fake_policy_engine_satisfies_the_protocol() -> None:
    assert isinstance(FakePolicyEngine(), PolicyEngine)


# --------------------------------------------------------------------------- #
# CCRs cleared from the Wave 1 backlog
# --------------------------------------------------------------------------- #


def test_provider_errors_carry_a_failure_kind_and_billing_answer() -> None:
    """Every branch of the taxonomy changes a BILLING decision (`docs/06 §5.2`), so two sections
    disagreeing about which error occurred is a money bug. A download hang misfiled as an API
    error triggers a regeneration and charges the user twice for a video already on the vendor's
    server."""
    from pfs_contracts.domain.errors import (
        NON_RETRYABLE,
        REFETCH_NOT_REGENERATE,
        BalanceExhausted,
        DownloadStalled,
        InvalidPayload,
        ProviderApiError,
        ProviderError,
    )

    assert BalanceExhausted("402").kind is FailureKind.BALANCE
    assert DownloadStalled("262144").kind is FailureKind.DOWNLOAD
    assert InvalidPayload("bad body").kind is FailureKind.INVALID_PAYLOAD
    assert ProviderApiError("503").kind is FailureKind.API_ERROR

    # Only the download case was actually paid for.
    assert DownloadStalled("x").vendor_charged is True
    for err in (BalanceExhausted("x"), ProviderApiError("x"), InvalidPayload("x")):
        assert err.vendor_charged is False, err.kind

    assert FailureKind.INVALID_PAYLOAD in NON_RETRYABLE, "identical retry fails identically"
    assert FailureKind.BALANCE in NON_RETRYABLE, "a 402 pauses the job, it does not retry"
    assert FailureKind.DOWNLOAD in REFETCH_NOT_REGENERATE
    assert FailureKind.DOWNLOAD not in NON_RETRYABLE, "the fetch itself must be retried"

    # One except clause has to catch all of them, or a new provider failure mode silently escapes.
    for err in (BalanceExhausted(""), DownloadStalled(""), InvalidPayload(""), ProviderApiError("")):
        assert isinstance(err, ProviderError)


def test_the_fakes_reexport_the_same_error_objects() -> None:
    """The class the orchestrator catches must BE the class the real adapter raises."""
    from pfs_contracts.domain import errors
    from pfs_contracts.fakes import BalanceExhausted as FakeBalance

    assert FakeBalance is errors.BalanceExhausted


def test_qc_report_ignores_suppressed_metrics_in_both_severity_and_reasons() -> None:
    """`role == END_CARD` suppresses freeze metrics because the end card's frozen tail is
    intentional (AC-G-05). A suppressed metric is not a failing metric, and it must not reach the
    escalation screen as a reason either."""
    report = QCReport(
        clip_id="clip_23b",
        verdict=QCVerdict.PASS,
        metrics=(
            QCMetric(name="freeze_tail", value=3.0, passed=False, severity=Severity.BLOCKING,
                     suppressed=True, reason="end_card"),
            QCMetric(name="join", value=2.9, passed=True),
        ),
    )
    assert report.is_shippable
    assert report.worst_severity is Severity.COSMETIC
    assert report.reasons == (), "a suppressed metric is not a defect to show the user"


def test_qc_metric_can_say_why_it_failed() -> None:
    """AC-G-01 grades the REASON, not the rejection. clip_16b must fail on `dead_hold_too_long`
    and NOT on `frozen_samples` — same metric family, same severity, and only the reason
    separates a correct verdict from a coincidental one."""
    m = QCMetric(name="freeze", value=0.67, passed=False, severity=Severity.DEGRADING,
                 reason="dead_hold_too_long", detail={"dead_hold_s": 0.67})
    assert m.reason == "dead_hold_too_long"
    assert m.detail["dead_hold_s"] == 0.67


def test_queue_age_is_required_not_defaulted() -> None:
    """A Protocol body is not a free default: a queue omitting this fails isinstance rather than
    silently answering 'nothing is old', which would disable the starvation alert while looking
    healthy."""

    class QueueWithoutAge:
        def enqueue(self, topic, payload, *, delay_s=0.0): return "m1"
        def dequeue(self, topic): return None
        def ack(self, message_id): return None
        def depth(self, topic): return 0

    assert not isinstance(QueueWithoutAge(), Queue)
    assert isinstance(FakeQueue(), Queue)


def test_frame_inspector_shape_is_available_to_qc() -> None:
    """Metrics 9 and 10 need a model over decoded frames. The index and timestamp travel with the
    pixels so a defect is locatable — 'headless at 0.8s', not 'headless somewhere'."""
    sample = FrameSample(index=12, timestamp_s=0.8, frame=None)
    finding = FrameFinding(frame_index=12, timestamp_s=0.8, code="headless_person",
                           severity=Severity.BLOCKING)
    assert (finding.frame_index, finding.timestamp_s) == (sample.index, sample.timestamp_s)


def test_download_stalled_stays_a_timeout_error() -> None:
    """Regression guard on a break I introduced. `DownloadStalled` replaced
    `fakes.FakeDownloadHang`, which was a TimeoutError, and S5 catches it as one. Changing the
    base to RuntimeError alone made the raw error escape S5's handler — so a download hang stopped
    becoming a re-fetch and surfaced as an unhandled failure, which under the repair ladder is one
    step away from a regeneration the user pays for. Both bases are load-bearing."""
    from pfs_contracts.domain.errors import DownloadStalled, ProviderError

    err = DownloadStalled("stalled at 262144 bytes")
    assert isinstance(err, ProviderError), "must carry the FailureKind taxonomy"
    assert isinstance(err, TimeoutError), "must stay catchable by existing timeout handlers"


def test_ambience_kind_is_planning_intent_and_optional() -> None:
    """S4's CCR: WHICH ambience is intent (a production hall does not sound like a restaurant,
    and a human should see the choice at Gate B); HOW it is worded is the compiler's. Values are
    clustered from the 23 shipped prompts rather than invented."""
    from pfs_contracts.domain import AmbienceKind

    spec = TransitionSpec(
        from_photo="a", to_photo="b", role=ClipRole.BODY, duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION, occluder=None,
        soundscape_kind=AmbienceKind.DINING,
    )
    assert spec.soundscape_kind is AmbienceKind.DINING
    assert spec.soundscape == "", "the planner emits structure; the compiler writes the sentence"

    bare = TransitionSpec(
        from_photo="a", to_photo="b", role=ClipRole.BODY, duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION, occluder=None,
    )
    assert bare.soundscape_kind is None, "optional, so nothing built before this breaks"
