"""Variety enforcement on family (V7).

The tests that matter are the ones asserting agreement with `rules._v7`: a planner whose
variety rule differs from the validator's either emits violations or silently narrows the
film.
"""

from __future__ import annotations

from pfs_contracts.domain import (
    BrightnessClass,
    ClipRole,
    DeviceFamily,
    EntryMode,
    Occluder,
    OccluderKind,
    PhotoFacts,
    TransitionSpec,
)
from pfs_contracts.validation import PlanContext, validate_static
from pfs_contracts.validation.rules import MAX_FAMILY_SHARE, VARIETY_WINDOW
from pfs_planning.devices import DEVICES_BY_ID
from pfs_planning.variety import VarietyTracker, family_shares


def _spec(family: DeviceFamily) -> TransitionSpec:
    return TransitionSpec(
        from_photo="a",
        to_photo="b",
        role=ClipRole.BODY,
        duration_s=5,
        device_family=family,
        occluder=Occluder(
            kind=OccluderKind.CLOTH,
            source_object="white visitor coat",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
        ),
    )


def _empty_photo(photo_id: str) -> PhotoFacts:
    return PhotoFacts(photo_id=photo_id, setting="office")


def test_a_fresh_tracker_allows_anything() -> None:
    tracker = VarietyTracker()
    assert all(tracker.allows(f) for f in DeviceFamily)


def test_a_family_is_blocked_for_the_next_three_clips() -> None:
    """A window, not an adjacency check: cloth -> liquid -> cloth is three devices and one
    family, and the reference user rejected exactly that."""
    tracker = VarietyTracker()
    tracker.record(DeviceFamily.OBJECT_OCCLUSION)
    for _ in range(VARIETY_WINDOW - 1):
        assert not tracker.allows(DeviceFamily.OBJECT_OCCLUSION)
        tracker.record(DeviceFamily.CAMERA_MOTION)
    assert not tracker.allows(DeviceFamily.OBJECT_OCCLUSION)
    tracker.record(DeviceFamily.ENVIRONMENT)
    assert tracker.allows(DeviceFamily.OBJECT_OCCLUSION)


def test_the_share_cap_is_inert_below_five_clips() -> None:
    """Matches the validator: with 4 clips planned there is no meaningful whole-film share
    yet, and a cap that engaged at clip 2 would make any film of 3 clips unplannable."""
    tracker = VarietyTracker()
    for _ in range(4):
        tracker.record(DeviceFamily.OBJECT_OCCLUSION)
    assert tracker.clips_so_far == 4
    assert not tracker.would_exceed_share(DeviceFamily.OBJECT_OCCLUSION)


def test_the_share_cap_engages_from_the_fifth_clip() -> None:
    tracker = VarietyTracker()
    for family in (
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.CAMERA_MOTION,
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.ENVIRONMENT,
        DeviceFamily.OBJECT_OCCLUSION,
    ):
        tracker.record(family)
    # 3 of 5 already; a 4th would be 4/6 = 67%, far over the 35% cap.
    assert tracker.would_exceed_share(DeviceFamily.OBJECT_OCCLUSION)
    assert tracker.projected_share(DeviceFamily.OBJECT_OCCLUSION) > MAX_FAMILY_SHARE


def test_the_tracker_and_the_validator_agree_exactly() -> None:
    """The load-bearing test. Every family, at every point of a 12-clip history, must get the
    same verdict from `allows` as from `validate_static`."""
    history = [
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.CAMERA_MOTION,
        DeviceFamily.ENVIRONMENT,
        DeviceFamily.ARCHITECTURAL,
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.CONTINUOUS_TRAVEL,
        DeviceFamily.CAMERA_MOTION,
        DeviceFamily.REALITY_WARP,
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.TEMPORAL,
        DeviceFamily.CAMERA_MOTION,
        DeviceFamily.ENVIRONMENT,
    ]
    tracker = VarietyTracker()
    ctx_photos = (_empty_photo("a"), _empty_photo("b"))

    for recorded in history:
        for candidate in DeviceFamily:
            ctx = PlanContext(
                from_facts=ctx_photos[0], to_facts=ctx_photos[1], film=tracker.film_context()
            )
            violations = validate_static(_spec(candidate), ctx)
            validator_ok = not any(v.rule_id == "V7" for v in violations)
            assert tracker.allows(candidate) is validator_ok, (
                f"disagreement on {candidate.value} after {tracker.history}"
            )
        tracker.record(recorded)


def test_film_context_reports_clips_so_far_not_the_planned_total() -> None:
    """V7 computes the share the family *would* reach as (count + 1) / (total + 1), so
    `total_clips` must be the count planned so far. Getting this backwards makes the planner
    propose specs its own oracle rejects."""
    tracker = VarietyTracker()
    tracker.record(DeviceFamily.CAMERA_MOTION)
    tracker.record(DeviceFamily.ENVIRONMENT)
    ctx = tracker.film_context()
    assert ctx.total_clips == 2
    assert ctx.recent_families == ("camera_motion", "environment")
    assert ctx.family_counts == {"camera_motion": 1, "environment": 1}


def test_choose_takes_the_safest_allowed_device() -> None:
    tracker = VarietyTracker()
    candidates = [DEVICES_BY_ID["whip_pan"], DEVICES_BY_ID["cloth_billow"]]
    assert tracker.choose(candidates).device_id == "whip_pan"
    tracker.record(DeviceFamily.CAMERA_MOTION)
    assert tracker.choose(candidates).device_id == "cloth_billow"


def test_choose_returns_none_rather_than_the_least_bad_option() -> None:
    """The planner may never self-override an invariant, so an exhausted window has to
    surface as a decision rather than as a quietly emitted violation."""
    tracker = VarietyTracker()
    tracker.record(DeviceFamily.CAMERA_MOTION)
    assert tracker.choose([DEVICES_BY_ID["whip_pan"]]) is None


def test_choose_skips_a_banned_device_which_has_no_family() -> None:
    tracker = VarietyTracker()
    assert tracker.choose([DEVICES_BY_ID["confetti_particles"]]) is None


def test_blocked_reason_names_the_window_or_the_cap() -> None:
    tracker = VarietyTracker()
    tracker.record(DeviceFamily.CAMERA_MOTION)
    assert "within the last" in tracker.blocked_reason(DeviceFamily.CAMERA_MOTION)
    assert tracker.blocked_reason(DeviceFamily.ENVIRONMENT) == ""

    heavy = VarietyTracker()
    for family in (
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.CAMERA_MOTION,
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.ENVIRONMENT,
        DeviceFamily.OBJECT_OCCLUSION,
        DeviceFamily.TEMPORAL,
        DeviceFamily.ARCHITECTURAL,
        DeviceFamily.REALITY_WARP,
    ):
        heavy.record(family)
    # Out of the window, but 3 of 8 already: a 4th would be 44%.
    assert not heavy.repeats_within_window(DeviceFamily.OBJECT_OCCLUSION)
    assert "over the 35% cap" in heavy.blocked_reason(DeviceFamily.OBJECT_OCCLUSION)


def test_family_shares_sums_to_one() -> None:
    shares = family_shares(
        [DeviceFamily.CAMERA_MOTION, DeviceFamily.CAMERA_MOTION, DeviceFamily.ENVIRONMENT]
    )
    assert shares == {"camera_motion": 2 / 3, "environment": 1 / 3}
    assert abs(sum(shares.values()) - 1.0) < 1e-9


def test_family_shares_of_an_empty_film_is_empty() -> None:
    assert family_shares([]) == {}


def test_family_shares_accepts_raw_strings() -> None:
    assert family_shares(["camera_motion"]) == {"camera_motion": 1.0}


def test_counts_are_a_copy_not_the_internal_dict() -> None:
    tracker = VarietyTracker()
    tracker.record(DeviceFamily.TEMPORAL)
    snapshot = tracker.counts()
    snapshot["temporal"] = 99
    assert tracker.counts() == {"temporal": 1}
