"""The device library as data, and selection by fit to the two photos."""

from __future__ import annotations

import pytest

from pfs_contracts.domain import (
    BANNED_DEVICE_FAMILIES,
    BANNED_OCCLUDERS,
    IDENTITY_SAFE_FAMILIES,
    CoverageMode,
    DeviceFamily,
    OccluderKind,
)
from pfs_planning.devices import (
    DEVICE_LIBRARY,
    DEVICES_BY_ID,
    Device,
    RiskLevel,
    SourceRequirement,
    banned_devices,
    devices_in_family,
    eligible_devices,
    is_emittable,
    satisfied_requirements,
    source_object_for,
)

from .conftest import RICH_OBJECTS, photo


def test_every_device_id_is_unique() -> None:
    assert len(DEVICES_BY_ID) == len(DEVICE_LIBRARY)


def test_the_two_banned_devices_are_retained_and_named() -> None:
    """Retained so a selector can reject them explicitly, exactly as OccluderKind keeps
    PARTICLE and LIGHT for V1 to name."""
    banned = {d.device_id: d for d in banned_devices()}
    assert set(banned) == {"confetti_particles", "light_bloom"}
    assert {d.occluder_kind for d in banned.values()} == BANNED_OCCLUDERS


def test_no_selectable_device_carries_a_banned_occluder() -> None:
    for device in DEVICE_LIBRARY:
        if not device.banned:
            assert device.occluder_kind not in BANNED_OCCLUDERS


def test_banned_devices_carry_the_contracts_banned_families() -> None:
    """`DeviceFamily` now names PARTICLE and EFFECT, so `banned` is derived from the family
    rather than flagged per row — a row cannot disagree with the contract."""
    for device in banned_devices():
        assert device.family in BANNED_DEVICE_FAMILIES
    assert DEVICES_BY_ID["confetti_particles"].family is DeviceFamily.PARTICLE
    assert DEVICES_BY_ID["light_bloom"].family is DeviceFamily.EFFECT


def test_no_selectable_device_is_in_a_banned_family() -> None:
    for device in DEVICE_LIBRARY:
        assert device.banned is (device.family in BANNED_DEVICE_FAMILIES)


def test_identity_safe_matches_the_contract_set() -> None:
    for device in DEVICE_LIBRARY:
        expected = device.family in IDENTITY_SAFE_FAMILIES
        assert device.identity_safe is expected


def test_dissolve_risk_dominates_the_risk_score() -> None:
    """Dissolve is the one failure the reference user rejected four times, so a device with
    only a low dissolve risk must sort behind one with a medium freeze risk."""
    warp = DEVICES_BY_ID["scale_warp"]  # dissolve LOW, freeze MEDIUM
    vapour = DEVICES_BY_ID["vapour_pass"]  # dissolve NONE, freeze MEDIUM
    assert vapour.risk_score < warp.risk_score


def test_whip_pan_is_the_zero_risk_device() -> None:
    whip = DEVICES_BY_ID["whip_pan"]
    assert whip.risk_score == 0
    assert (whip.dissolve_risk, whip.dead_hold_risk, whip.freeze_risk) == (
        RiskLevel.NONE,
        RiskLevel.NONE,
        RiskLevel.NONE,
    )


def test_qc_notes_are_carried_as_data() -> None:
    assert DEVICES_BY_ID["vapour_pass"].judge_on_progressive_buildup is True
    assert DEVICES_BY_ID["architectural_edge"].dead_hold_if_dark is True
    assert DEVICES_BY_ID["solid_object_past_lens"].freeze_risk is RiskLevel.HIGH


def test_devices_in_family_excludes_banned() -> None:
    families = {d.family for d in DEVICE_LIBRARY} - BANNED_DEVICE_FAMILIES
    for family in families:
        found = devices_in_family(family)
        assert found
        assert all(not d.banned and d.family is family for d in found)
    for family in BANNED_DEVICE_FAMILIES:
        assert devices_in_family(family) == ()


def test_action_driven_has_no_measured_device_yet() -> None:
    """Left empty on purpose: the risk columns are measurements, so inventing a row would be
    inventing data."""
    assert devices_in_family(DeviceFamily.ACTION_DRIVEN) == ()


# --- requirement satisfaction ------------------------------------------- #


def test_requirements_are_matched_word_by_word_not_by_substring() -> None:
    """'coat' must match 'white visitor coat'. It must NOT be found inside 'coathanger' —
    substring matching is how the deferred matcher once passed 'hand' against 'handbag'."""
    met = satisfied_requirements(
        photo("a", "office", people=("woman in white coat",), objects=("white visitor coat",)),
        photo("b", "office", people=("woman in white coat",), objects=()),
    )
    assert SourceRequirement.FABRIC in met

    not_met = satisfied_requirements(
        photo("a", "office", objects=("coathanger",)),
        photo("b", "office", objects=()),
    )
    assert SourceRequirement.FABRIC not in not_met


def test_a_visible_person_satisfies_the_whip_pan_requirement() -> None:
    """The sanctioned motivation for a whip pan is an eyeline, so the requirement is somebody
    to look — never a line of dialogue."""
    met = satisfied_requirements(
        photo("a", "office", people=("man with beard",)),
        photo("b", "office"),
    )
    assert SourceRequirement.MOTIVATING_GESTURE in met


def test_a_person_whose_face_is_not_visible_does_not_motivate_a_whip_pan() -> None:
    from pfs_contracts.domain import PersonFacts, PhotoFacts

    back_of_head = PhotoFacts(
        photo_id="a",
        setting="office",
        people=(PersonFacts(descriptor="man from behind", faces_visible=False),),
    )
    met = satisfied_requirements(back_of_head, photo("b", "office"))
    assert SourceRequirement.MOTIVATING_GESTURE not in met


def test_walk_through_needs_two_different_interiors() -> None:
    inside = satisfied_requirements(
        photo("a", "restaurant", objects=()), photo("b", "production_hall", objects=())
    )
    assert SourceRequirement.TWO_INTERIOR_LOCATIONS in inside

    same_room = satisfied_requirements(
        photo("a", "restaurant"), photo("b", "restaurant")
    )
    assert SourceRequirement.TWO_INTERIOR_LOCATIONS not in same_room

    outdoors = satisfied_requirements(
        photo("a", "rooftop"), photo("b", "car_park")
    )
    assert SourceRequirement.TWO_INTERIOR_LOCATIONS not in outdoors


# --- selection ----------------------------------------------------------- #


def test_eligible_devices_are_filtered_by_what_the_photos_contain() -> None:
    bare = photo("a", "rooftop", people=("man with beard",))
    devices = eligible_devices(bare, photo("b", "rooftop", people=("man with beard",)))
    assert [d.device_id for d in devices] == ["whip_pan"]


def test_eligible_devices_are_safest_first() -> None:
    a = photo("a", "office", people=("man with beard",), objects=("white visitor coat",))
    devices = eligible_devices(a, a)
    assert [d.device_id for d in devices] == ["whip_pan", "cloth_billow"]


def test_identity_change_narrows_to_identity_safe_families() -> None:
    """An in-view morph erased every head for 0.8s in clip 11, so the filter belongs at
    selection time rather than being left to V8 to reject."""
    a = photo("a", "office", people=("man with beard",), objects=("white visitor coat",))
    b = photo("b", "office", people=("woman in blue apron",), objects=("white visitor coat",))

    unfiltered = eligible_devices(a, b)
    assert "whip_pan" in [d.device_id for d in unfiltered]

    filtered = eligible_devices(a, b, identity_change=True)
    assert filtered
    assert all(d.family in IDENTITY_SAFE_FAMILIES for d in filtered)


def test_connective_object_breaks_a_risk_tie() -> None:
    a = photo(
        "a",
        "office",
        people=("man with beard",),
        objects=("white visitor coat", "cardboard milk carton"),
    )
    plain = eligible_devices(a, a)
    nudged = eligible_devices(a, a, connective_object="cardboard milk carton")
    # Same risk tier, so the connective object decides the order within it.
    assert [d.device_id for d in plain if d.risk_score == 2] == [
        "cloth_billow",
        "liquid_flood_drain",
    ]
    assert [d.device_id for d in nudged if d.risk_score == 2] == [
        "liquid_flood_drain",
        "cloth_billow",
    ]


def test_selection_is_deterministic() -> None:
    a = photo("a", "office", people=("man with beard",), objects=("white visitor coat",))
    assert eligible_devices(a, a) == eligible_devices(a, a)


# --- occluder construction ---------------------------------------------- #


def test_source_object_is_copied_verbatim_from_analysis() -> None:
    """The planner selects a description; it never authors one. 'MUST be plausible in the
    source photos' is only checkable if it comes *from* them."""
    a = photo("a", "office", objects=("white visitor coat",))
    assert source_object_for(DEVICES_BY_ID["cloth_billow"], a, a) == "white visitor coat"


def test_a_copied_object_description_is_screened_before_it_is_emitted() -> None:
    """V6 now scans `occluder.source_object`, because the vision model volunteers verbs of its
    own. Copying is still the rule; screening what gets copied is not authoring."""
    tainted = photo("a", "office", objects=("coat the man is talking over", "white coat"))
    assert source_object_for(DEVICES_BY_ID["cloth_billow"], tainted, tainted) == "white coat"


def test_a_sentence_length_object_description_is_screened_too() -> None:
    """V12's 8-word cap: the description is copied verbatim into the prompt."""
    long_one = "a white visitor coat hanging by the second stainless tank"
    assert not is_emittable(long_one)
    tainted = photo("a", "office", objects=(long_one,))
    # Nothing emittable matched, so it falls back to the setting rather than emitting a sentence.
    assert source_object_for(DEVICES_BY_ID["cloth_billow"], tainted, tainted) == "office"


def test_is_emittable_accepts_what_the_planner_actually_produces() -> None:
    for description in RICH_OBJECTS:
        assert is_emittable(description)


def test_source_object_falls_back_to_the_setting_for_an_objectless_device() -> None:
    a = photo("a", "production_hall", people=("man with beard",))
    assert source_object_for(DEVICES_BY_ID["whip_pan"], a, a) == "production_hall"


def test_every_occluder_is_full_frame() -> None:
    """V3 permits PARTIAL only for a HARD_CUT, which by definition has no occluder."""
    for device in DEVICE_LIBRARY:
        occluder = device.build_occluder("white visitor coat")
        if occluder is not None:
            assert occluder.coverage is CoverageMode.FULL_FRAME


def test_a_device_without_an_occluder_kind_builds_nothing() -> None:
    naked = Device(device_id="x", family=DeviceFamily.TEMPORAL, occluder_kind=None)
    assert naked.build_occluder("anything") is None


def test_dark_occluders_are_never_the_default() -> None:
    """Dark architectural edges trade dissolve risk for dead-hold risk: 0.67s of full black.
    Prefer bright or blurred wherever the composition allows."""
    from pfs_contracts.domain import BrightnessClass

    for device in DEVICE_LIBRARY:
        assert device.brightness is not BrightnessClass.DARK


@pytest.mark.parametrize("device", [d for d in DEVICE_LIBRARY if not d.banned])
def test_selectable_devices_declare_a_camera_and_an_occluder(device: Device) -> None:
    assert device.camera, f"{device.device_id} has no camera vocabulary"
    assert device.occluder_kind is not None
    assert isinstance(device.occluder_kind, OccluderKind)
