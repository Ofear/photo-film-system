"""Conformance suites: reusable test classes every implementation must pass.

Both the fake AND the real implementation run the same suite (AC-C-07). That is the whole
point — if the fake passes tests the real adapter doesn't, the fake is a lie and every
section that built against it inherits the lie.

Usage in an implementation's own test file:

    from pfs_contracts.conformance import VideoModelConformance
    from my_section.minimax import MiniMaxAdapter

    class TestMiniMax(VideoModelConformance):
        def make_model(self):
            return MiniMaxAdapter(api_key=...)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

import pytest

from ..domain.capabilities import Capabilities
from ..domain.enums import ClipRole, DeviceFamily, GenMode, TaskStatus, Tone
from ..domain.spec import ClipSpec, TransitionSpec
from ..domain.values import PhotoFacts
from ..protocols import PolicyEngine, Queue, Storage, VideoModel


def minimal_transition() -> TransitionSpec:
    """The smallest spec that is still valid. Kept here so every conformance suite and
    every section builds requests the same way."""
    return TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=DeviceFamily.CAMERA_MOTION,
        occluder=None,
    )


def minimal_clip_spec(tmp: Path, *, resolution: str = "768P", duration_s: int = 5) -> ClipSpec:
    first = tmp / "first.png"
    last = tmp / "last.png"
    for p in (first, last):
        p.write_bytes(b"PNG")
    return ClipSpec(
        clip_id="clip-1",
        transition=minimal_transition(),
        resolution=resolution,
        duration_s=duration_s,
        mode=GenMode.KEYFRAME,
        first_frame=first,
        last_frame=last,
    )


class VideoModelConformance(ABC):
    """Behaviour every video provider must exhibit."""

    @abstractmethod
    def make_model(self) -> VideoModel: ...

    # -- identity & capabilities ------------------------------------------ #

    def test_declares_identity_and_caps(self) -> None:
        m = self.make_model()
        assert m.id
        assert isinstance(m.caps, Capabilities)
        assert m.caps.resolutions, "a model must declare at least one resolution"
        lo, hi = m.caps.duration_range
        assert 0 < lo <= hi

    def test_price_covers_every_declared_resolution(self) -> None:
        """A resolution with no price cannot be quoted, and attempt-based billing means an
        unquotable request is unsellable."""
        m = self.make_model()
        for res in m.caps.resolutions:
            assert res in m.caps.price_per_second, f"no price for declared resolution {res}"

    # -- submit ----------------------------------------------------------- #

    def test_submit_returns_ref(self, tmp_path: Path) -> None:
        m = self.make_model()
        spec = minimal_clip_spec(tmp_path, resolution=m.caps.resolutions[0],
                                 duration_s=m.caps.duration_range[0])
        ref = m.submit(spec)
        assert ref.external_task_id
        assert ref.provider_id == m.id

    def test_submit_rejects_unsupported_resolution(self, tmp_path: Path) -> None:
        """Rejecting locally costs nothing; discovering it at the API costs a round trip
        and, on some providers, a charge."""
        m = self.make_model()
        spec = minimal_clip_spec(tmp_path, resolution="NOT_A_RESOLUTION",
                                 duration_s=m.caps.duration_range[0])
        with pytest.raises(ValueError):
            m.submit(spec)

    def test_submit_rejects_out_of_range_duration(self, tmp_path: Path) -> None:
        m = self.make_model()
        too_long = m.caps.duration_range[1] + 1
        spec = minimal_clip_spec(tmp_path, resolution=m.caps.resolutions[0], duration_s=too_long)
        with pytest.raises(ValueError):
            m.submit(spec)

    # -- poll ------------------------------------------------------------- #

    def test_poll_always_reports_updated_at(self, tmp_path: Path) -> None:
        """Stall detection depends entirely on this field. A provider that omits it makes a
        47-minute stall indistinguishable from slow progress."""
        m = self.make_model()
        spec = minimal_clip_spec(tmp_path, resolution=m.caps.resolutions[0],
                                 duration_s=m.caps.duration_range[0])
        ref = m.submit(spec)
        state = m.poll(ref)
        assert state.updated_at_external, "updated_at_external is required, not optional"
        assert isinstance(state.status, TaskStatus)

    def test_poll_eventually_terminal(self, tmp_path: Path) -> None:
        m = self.make_model()
        spec = minimal_clip_spec(tmp_path, resolution=m.caps.resolutions[0],
                                 duration_s=m.caps.duration_range[0])
        ref = m.submit(spec)
        for _ in range(50):
            state = m.poll(ref)
            if state.is_terminal:
                break
        else:
            pytest.fail("task never reached a terminal state within 50 polls")

    # -- cancel ----------------------------------------------------------- #

    def test_cancel_respects_declared_states(self, tmp_path: Path) -> None:
        """`cancel()` must never lie. If caps say only QUEUED is cancellable, cancelling a
        RUNNING task must report NOT_CANCELLABLE rather than pretending to succeed — the
        stall handler chooses between resubmitting and absorbing a duplicate charge based
        on this answer."""
        m = self.make_model()
        spec = minimal_clip_spec(tmp_path, resolution=m.caps.resolutions[0],
                                 duration_s=m.caps.duration_range[0])
        ref = m.submit(spec)
        result = m.cancel(ref)
        assert result.outcome is not None
        if not m.caps.cancellable_states:
            assert result.outcome.value == "not_cancellable"

    # -- cost ------------------------------------------------------------- #

    def test_estimate_cost_scales_with_duration(self, tmp_path: Path) -> None:
        m = self.make_model()
        lo, hi = m.caps.duration_range
        if lo == hi:
            pytest.skip("model supports only one duration")
        res = m.caps.resolutions[0]
        short = m.estimate_cost(minimal_clip_spec(tmp_path, resolution=res, duration_s=lo))
        long = m.estimate_cost(minimal_clip_spec(tmp_path, resolution=res, duration_s=hi))
        assert long.minor_units > short.minor_units


class StorageConformance(ABC):
    @abstractmethod
    def make_storage(self) -> Storage: ...

    def test_roundtrip(self) -> None:
        s = self.make_storage()
        s.put("a/b.txt", b"hello")
        assert s.get("a/b.txt") == b"hello"
        assert s.exists("a/b.txt")

    def test_delete_is_idempotent(self) -> None:
        s = self.make_storage()
        s.put("k", b"v")
        s.delete("k")
        s.delete("k")  # must not raise
        assert not s.exists("k")

    def test_signed_url_requires_existing_key(self) -> None:
        s = self.make_storage()
        with pytest.raises(KeyError):
            s.signed_url("missing")


class _QueueAgeMixin:
    """Age reporting, required of every queue. Kept as a mixin so the assertions live next to
    the reasoning rather than inside a 40-line test method."""

    def test_reports_zero_age_for_an_empty_topic(self) -> None:
        q = self.make_queue()  # type: ignore[attr-defined]
        assert q.oldest_ready_age_s("nothing-here", now=1000.0) == 0.0

    def test_age_grows_with_time_while_depth_stays_flat(self) -> None:
        """The starvation signal. A queue whose consumers have all died holds a CONSTANT depth
        while nothing progresses: depth flat, errors zero, latency zero because nothing is
        attempted. Age is the only thing that separates idle from starved, so a queue whose age
        does not grow cannot support the alert no matter what else it reports."""
        q = self.make_queue()  # type: ignore[attr-defined]
        q.enqueue("t", {"x": 1})
        depth_before = q.depth("t")
        early = q.oldest_ready_age_s("t", now=10.0)
        late = q.oldest_ready_age_s("t", now=900.0)
        assert q.depth("t") == depth_before, "reading age must not consume"
        assert late > early, "age must grow while depth stays flat"


class PolicyEngineConformance(ABC):
    """The real engine must pass exactly this. A fake that is more permissive than reality
    is a lie nine sections inherit — and here the lie would be about which photos are
    allowed into a celebration film."""

    @abstractmethod
    def make_engine(self) -> PolicyEngine: ...

    def _facts(self, **kw: object) -> PhotoFacts:
        return PhotoFacts(photo_id="p", setting="hall", **kw)  # type: ignore[arg-type]

    def test_an_unclassified_tone_is_reported_and_not_excluded(self) -> None:
        """**Reversed 2026-08-20** (`docs/05 §2.1`), and renamed so no caller inherits a case
        whose name asserts the opposite of what it now checks.

        This required `any(f.auto_excluded for f in flags)` — the conservative bias, on the
        grounds that "an unclassified photo is NOT a safe photo". The cost argument only worked
        from the platform's side of the table: from the user's, a photo silently dropped because
        our vision model was unsure is a decision they never got to make on their own photograph.

        So the engine must still *say* it could not classify the tone — that flag is useful on the
        Gate A screen — and must not act on it. Raised by S3, which filed
        `docs/ccr/unclassified-tone-must-not-exclude.md` and marked its inherited case
        `xfail(strict=True)` rather than editing this file. Correct on both counts; that xfail
        should now XPASS and be deleted.
        """
        flags = self.make_engine().evaluate_photo(self._facts(tone=None))
        assert flags, "an unclassifiable tone must still be reported, or Gate A cannot show it"
        assert not any(f.auto_excluded for f in flags), (
            "an unclassified tone must not exclude the photo — report it and let the user decide"
        )

    def test_every_flag_carries_a_human_reason(self) -> None:
        """Gate A must be able to say "excluded: appears to be a memorial ceremony". An
        override the user cannot understand is not a knowing act."""
        engine = self.make_engine()
        for facts in (self._facts(tone=None), self._facts(tone=Tone.SOMBER)):
            for flag in engine.evaluate_photo(facts):
                assert flag.reason.strip(), flag.rule_id
                assert flag.rule_id.strip()

    def test_a_celebratory_photo_is_not_flagged(self) -> None:
        """An engine that excludes everything satisfies every safety test and ships nothing."""
        assert self.make_engine().evaluate_photo(self._facts(tone=Tone.CELEBRATORY)) == ()

    def test_evaluation_does_not_rank(self) -> None:
        """Policy says *may not*; curation says *which*. Verdicts must carry no score, or the
        memorial-photo decision ends up in the ranker."""
        flags = self.make_engine().evaluate_photo(self._facts(tone=Tone.SOMBER))
        for flag in flags:
            assert not hasattr(flag, "score")


class QueueConformance(_QueueAgeMixin, ABC):
    @abstractmethod
    def make_queue(self) -> Queue: ...

    def test_fifo_roundtrip(self) -> None:
        q = self.make_queue()
        q.enqueue("t", {"n": 1})
        q.enqueue("t", {"n": 2})
        assert q.depth("t") == 2
        first = q.dequeue("t")
        assert first is not None and first[1]["n"] == 1

    def test_empty_topic_returns_none(self) -> None:
        q = self.make_queue()
        assert q.dequeue("nothing-here") is None

    def test_delayed_message_is_not_immediately_visible(self) -> None:
        """Polling steps re-enqueue themselves with a delay; if delay is ignored the
        scheduler busy-loops against the provider."""
        q = self.make_queue()
        q.enqueue("t", {"n": 1}, delay_s=10.0)
        assert q.dequeue("t") is None


__all__ = [
    "PolicyEngineConformance",
    "QueueConformance",
    "StorageConformance",
    "VideoModelConformance",
    "minimal_clip_spec",
    "minimal_transition",
]
