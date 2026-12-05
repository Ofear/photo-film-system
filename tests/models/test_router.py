"""Routing, and the degradation that must never be silent.

The named degradation this section is required to prove: **a model without `last_frame` cannot
chain.** Chaining is the single biggest measured quality win in the project (joins 12.5-17.7 ->
2.6-3.7), so falling back to reference mode is a product-visible regression, not a detail.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pfs_contracts.conformance import minimal_clip_spec, minimal_transition
from pfs_contracts.domain.capabilities import MINIMAX_H3, Capabilities
from pfs_contracts.domain.enums import DeviceFamily, GenMode
from pfs_contracts.domain.spec import ClipSpec
from pfs_contracts.domain.values import ConstraintSet
from pfs_contracts.fakes import FakeVideoModel
from pfs_models import (
    Degradation,
    DegradationKind,
    DegradationRefused,
    NoEligibleModel,
    RoutingPolicy,
    route,
)
from pfs_models.router import CHAINED_JOIN_DIFF, UNCHAINED_JOIN_DIFF

#: A capable model that simply cannot chain. Everything else about it is fine, which is the
#: point: the loss is invisible unless it is surfaced deliberately.
NO_LAST_FRAME = MINIMAX_H3.model_copy(
    update={"last_frame": False, "ref_image_max": 4, "ref_video": True}
)

KEYFRAME_ONLY = MINIMAX_H3.model_copy(
    update={"ref_video": False, "ref_image_max": 0}
)


@dataclass
class StubModel:
    """A `VideoModel` stand-in whose only interesting property is its capabilities."""

    id: str
    caps: Capabilities
    submitted: list[ClipSpec] = field(default_factory=list)

    def submit(self, spec: ClipSpec):  # pragma: no cover - routing never submits
        self.submitted.append(spec)
        raise AssertionError("routing must not submit")

    def poll(self, ref):  # pragma: no cover
        raise NotImplementedError

    def fetch(self, ref, dest):  # pragma: no cover
        raise NotImplementedError

    def cancel(self, ref):  # pragma: no cover
        raise NotImplementedError

    def estimate_cost(self, spec):  # pragma: no cover
        return self.caps.cost(spec.resolution, spec.duration_s)


def chained_spec(tmp_path: Path, **overrides) -> ClipSpec:
    spec = minimal_clip_spec(tmp_path, resolution="2K", duration_s=5)
    return spec.model_copy(update=overrides) if overrides else spec


# --------------------------------------------------------------------------- #
# The no-last_frame degradation
# --------------------------------------------------------------------------- #


def test_a_model_without_last_frame_degrades_loudly_and_is_named(tmp_path: Path) -> None:
    heard: list[Degradation] = []
    decision = route(
        chained_spec(tmp_path),
        [StubModel("no-last-frame", NO_LAST_FRAME)],
        on_degrade=heard.append,
    )

    assert decision.degraded
    assert [d.kind for d in decision.degradations] == [DegradationKind.NO_CHAINING]
    assert heard == list(decision.degradations)
    assert not decision.can_chain


def test_the_degradation_states_the_measured_cost_not_a_vague_warning(tmp_path: Path) -> None:
    """"quality may be lower" is unactionable; "joins cost 11.65 instead of ~3" is."""
    decision = route(chained_spec(tmp_path), [StubModel("no-last-frame", NO_LAST_FRAME)])
    degradation = decision.degradations[0]

    assert degradation.measured_before == CHAINED_JOIN_DIFF
    assert degradation.measured_after == UNCHAINED_JOIN_DIFF
    assert str(UNCHAINED_JOIN_DIFF) in degradation.message
    assert "cannot be chained" in degradation.message


def test_degrading_rewrites_the_request_into_something_the_model_can_run(tmp_path: Path) -> None:
    """Reference mode cannot carry `first_frame`/`last_frame` — the API says "choose one" — so
    the anchors move into `reference_images` and the rewrite is re-validated."""
    spec = chained_spec(tmp_path)
    decision = route(spec, [StubModel("no-last-frame", NO_LAST_FRAME)])

    assert decision.spec.mode is GenMode.REFERENCE
    assert decision.spec.first_frame is None
    assert decision.spec.last_frame is None
    assert decision.spec.reference_images == [spec.first_frame, spec.last_frame]


def test_an_undegraded_model_always_beats_a_degraded_one(tmp_path: Path) -> None:
    """Degradation is a last resort, never a cheaper choice."""
    cheap_but_unchainable = NO_LAST_FRAME.model_copy(
        update={"price_per_second": {"768P": 0.01, "2K": 0.02}}
    )
    decision = route(
        chained_spec(tmp_path),
        [
            StubModel("cheap-no-chain", cheap_but_unchainable),
            StubModel("minimax-h3", MINIMAX_H3),
        ],
    )
    assert decision.model.id == "minimax-h3"
    assert not decision.degraded
    assert decision.can_chain


def test_a_paid_run_can_refuse_to_degrade_at_all(tmp_path: Path) -> None:
    """The user approved a quote on the strength of chained joins; silently spending it on
    11.65-diff joins would be spending their money on a worse product."""
    with pytest.raises(DegradationRefused, match="no_chaining"):
        route(
            chained_spec(tmp_path),
            [StubModel("no-last-frame", NO_LAST_FRAME)],
            RoutingPolicy(allow_degradation=False),
        )


def test_forbidding_unchained_routes_makes_the_model_ineligible(tmp_path: Path) -> None:
    with pytest.raises(NoEligibleModel, match="requires chained joins"):
        route(
            chained_spec(tmp_path),
            [StubModel("no-last-frame", NO_LAST_FRAME)],
            RoutingPolicy(allow_unchained=False),
        )


def test_a_model_with_neither_last_frame_nor_reference_mode_is_ineligible(tmp_path: Path) -> None:
    caps = MINIMAX_H3.model_copy(
        update={"last_frame": False, "ref_video": False, "ref_image_max": 0}
    )
    with pytest.raises(NoEligibleModel, match="cannot serve this clip"):
        route(chained_spec(tmp_path), [StubModel("hopeless", caps)])


# --------------------------------------------------------------------------- #
# Other degradations
# --------------------------------------------------------------------------- #


def test_no_reference_video_degrades_the_style_lock(tmp_path: Path) -> None:
    """Text alone will not reproduce a take you liked: the same prompt regenerated lost a
    deliberate hold and reversed the camera."""
    video = tmp_path / "take.mp4"
    video.write_bytes(b"MP4")
    image = tmp_path / "face.png"
    image.write_bytes(b"IMG")
    spec = ClipSpec(
        clip_id="ref-1",
        transition=minimal_transition(),
        resolution="2K",
        duration_s=15,
        mode=GenMode.REFERENCE,
        reference_video=video,
        reference_images=[image],
    )
    decision = route(spec, [StubModel("no-ref-video", KEYFRAME_ONLY.model_copy(
        update={"ref_image_max": 4, "ref_video": False}
    ))])

    assert [d.kind for d in decision.degradations] == [DegradationKind.NO_STYLE_LOCK]
    assert decision.spec.reference_video is None
    assert "look drift" in decision.degradations[0].message


def test_a_text_clip_forces_max_resolution_and_says_it_costs_more(tmp_path: Path) -> None:
    spec = chained_spec(tmp_path, resolution="768P")
    spec = spec.model_copy(
        update={
            "transition": spec.transition.model_copy(
                update={"constraints": ConstraintSet(no_text=False)}
            )
        }
    )
    decision = route(spec, [StubModel("minimax-h3", MINIMAX_H3)])

    assert decision.spec.resolution == "2K"
    assert DegradationKind.TEXT_RESOLUTION_FORCED in {d.kind for d in decision.degradations}
    assert "Hebrew garbles" in decision.degradations[0].message


def test_a_duration_outside_the_range_is_clamped_and_reported(tmp_path: Path) -> None:
    """The beat grid has to be re-quantized to the model's allowed values, so a clamp that
    nobody hears about becomes a cut that drifts."""
    caps = MINIMAX_H3.model_copy(update={"duration_range": (4, 8)})
    spec = chained_spec(tmp_path, duration_s=12)
    decision = route(spec, [StubModel("short-only", caps)])

    assert decision.spec.duration_s == 8
    clamp = next(d for d in decision.degradations if d.kind is DegradationKind.DURATION_CLAMPED)
    assert clamp.measured_before == 12.0
    assert clamp.measured_after == 8.0


def test_a_silent_model_makes_assembly_responsible_for_ambience(tmp_path: Path) -> None:
    caps = MINIMAX_H3.model_copy(update={"generates_audio": False})
    decision = route(chained_spec(tmp_path), [StubModel("mute", caps)])
    assert DegradationKind.NO_GENERATED_AUDIO in {d.kind for d in decision.degradations}


def test_an_unsupported_resolution_is_substituted_upward(tmp_path: Path) -> None:
    caps = MINIMAX_H3.model_copy(
        update={"resolutions": ("720P", "4K"), "price_per_second": {"720P": 0.05, "4K": 0.3}}
    )
    decision = route(chained_spec(tmp_path, resolution="2K"), [StubModel("other", caps)])
    assert decision.spec.resolution == "4K"
    assert DegradationKind.RESOLUTION_SUBSTITUTED in {d.kind for d in decision.degradations}


# --------------------------------------------------------------------------- #
# Scoring
# --------------------------------------------------------------------------- #


def test_credit_funded_capacity_is_preferred(tmp_path: Path) -> None:
    decision = route(
        chained_spec(tmp_path),
        [StubModel("payg", MINIMAX_H3), StubModel("granted", MINIMAX_H3)],
        RoutingPolicy(credit_funded=frozenset({"granted"})),
    )
    assert decision.model.id == "granted"


def test_measured_quality_per_device_family_beats_price(tmp_path: Path) -> None:
    """Quality per device family is learned from the Prompt Ledger, not configured — and
    routing is per clip, so a whip pan and an end card can go to different models."""
    cheap = MINIMAX_H3.model_copy(update={"price_per_second": {"768P": 0.01, "2K": 0.02}})
    spec = chained_spec(tmp_path)
    decision = route(
        spec,
        [StubModel("cheap", cheap), StubModel("good", MINIMAX_H3)],
        RoutingPolicy(
            quality_by_family={
                ("good", DeviceFamily.CAMERA_MOTION): 0.9,
                ("cheap", DeviceFamily.CAMERA_MOTION): 0.2,
            }
        ),
    )
    assert decision.model.id == "good"


def test_no_evidence_scores_neutral_so_price_decides(tmp_path: Path) -> None:
    cheap = MINIMAX_H3.model_copy(update={"price_per_second": {"768P": 0.01, "2K": 0.02}})
    decision = route(
        chained_spec(tmp_path), [StubModel("expensive", MINIMAX_H3), StubModel("cheap", cheap)]
    )
    assert decision.model.id == "cheap"


def test_no_models_at_all_is_an_error_not_an_empty_result(tmp_path: Path) -> None:
    with pytest.raises(NoEligibleModel):
        route(chained_spec(tmp_path), [])


def test_the_real_fake_routes_undegraded(tmp_path: Path) -> None:
    """Sanity check against the contract's own fake rather than only against local stubs."""
    decision = route(chained_spec(tmp_path), [FakeVideoModel()])
    assert not decision.degraded
    assert decision.can_chain
