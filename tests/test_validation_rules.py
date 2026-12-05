"""V1-V11 tests, built from the REAL rejected clips.

Each test names the reference clip it encodes. That matters: rejecting a clip for the wrong
reason means the rule is coincidentally right and will misfire on new material (AC-G-01).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from pfs_contracts.domain import (
    BANNED_DEVICE_FAMILIES,
    ActionPhase,
    BrightnessClass,
    ClipRole,
    CoverageMode,
    DeviceFamily,
    EntryMode,
    FilmContext,
    Occluder,
    OccluderKind,
    PersonAction,
    PersonFacts,
    PhotoFacts,
    Prop,
    ResolvedFrameFacts,
    Severity,
    TransitionSpec,
)
from pfs_contracts.validation import (
    OVERRIDABLE,
    RULES,
    PlanContext,
    auto_repair_v10,
    blocking,
    may_spend,
    validate_deferred,
    validate_static,
)

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def people(*names: str, visible: bool = True) -> tuple[PersonFacts, ...]:
    return tuple(PersonFacts(descriptor=n, faces_visible=visible) for n in names)


def facts(photo_id: str, setting: str, *names: str, objects: tuple[str, ...] = ()) -> PhotoFacts:
    return PhotoFacts(photo_id=photo_id, setting=setting, people=people(*names), objects=objects)


def ctx(
    from_setting: str = "room_a",
    to_setting: str = "room_a",
    from_people: tuple[str, ...] = ("man in grey t-shirt",),
    to_people: tuple[str, ...] = ("man in grey t-shirt",),
    film: FilmContext | None = None,
) -> PlanContext:
    return PlanContext(
        from_facts=facts("a", from_setting, *from_people),
        to_facts=facts("b", to_setting, *to_people),
        film=film or FilmContext(),
    )


def solid_occluder(
    kind: OccluderKind = OccluderKind.CLOTH,
    coverage: CoverageMode = CoverageMode.FULL_FRAME,
) -> Occluder:
    return Occluder(
        kind=kind,
        source_object="white visitor coat",
        entry=EntryMode.FROM_FRAME_EDGE,
        brightness_class=BrightnessClass.BRIGHT,
        coverage=coverage,
    )


def spec(**kw) -> TransitionSpec:
    base = {
        "from_photo": "a",
        "to_photo": "b",
        "role": ClipRole.BODY,
        "duration_s": 5,
        "device_family": DeviceFamily.OBJECT_OCCLUSION,
        "occluder": solid_occluder(),
        "people_actions": [PersonAction(who="man in grey t-shirt", action="laughing")],
    }
    base.update(kw)
    return TransitionSpec(**base)


def ids(violations) -> set[str]:
    return {v.rule_id for v in violations}


# --------------------------------------------------------------------------- #
# rule table hygiene
# --------------------------------------------------------------------------- #


def test_rule_ids_are_contiguous_and_stable() -> None:
    assert sorted(RULES, key=lambda r: int(r[1:])) == [f"V{i}" for i in range(1, 13)]


def test_every_rule_is_overridable_by_a_human() -> None:
    """The rules are ADVICE, and this is the test that pins it.

    This assertion used to be `{"V5", "V7", "V9", "V12"} == OVERRIDABLE`, with the other eight
    called invariants. That was the product deciding for its user. We are not the model: the
    provider enforces its own terms on every request we forward, so a second gate here could only
    block something the model was willing to generate. These twelve encode what went wrong while
    making one film — worth reporting with the evidence, never worth refusing over.
    """
    assert set(RULES) == OVERRIDABLE
    assert all(rule.overridable for rule in RULES.values())


def test_a_clean_spec_passes_and_may_spend() -> None:
    violations = validate_static(spec(), ctx())
    assert violations == []
    assert may_spend(violations)


# --------------------------------------------------------------------------- #
# V1 — particles and light cannot occlude   (clip 12 confetti, clip 16 bloom)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", [OccluderKind.PARTICLE, OccluderKind.LIGHT])
def test_v1_rejects_particles_and_light(kind: OccluderKind) -> None:
    v = validate_static(spec(occluder=solid_occluder(kind=kind)), ctx())
    assert "V1" in ids(v)
    assert blocking(v), "a dissolve is unshippable, not cosmetic"


def test_v1_accepts_motion_blur() -> None:
    """The whip pan is structurally immune to both failure modes: fully opaque so it cannot
    dissolve, always moving so it cannot dead-hold."""
    v = validate_static(
        spec(occluder=solid_occluder(kind=OccluderKind.MOTION_BLUR),
             device_family=DeviceFamily.CAMERA_MOTION),
        ctx(),
    )
    assert "V1" not in ids(v)


# --------------------------------------------------------------------------- #
# V2 — a setting change needs an occluder   (clip 13)
# --------------------------------------------------------------------------- #


def test_v2_requires_occluder_when_setting_changes() -> None:
    v = validate_static(spec(occluder=None), ctx(from_setting="break_room", to_setting="restaurant"))
    assert "V2" in ids(v)


def test_v2_allows_no_occluder_on_a_hard_cut() -> None:
    v = validate_static(
        spec(role=ClipRole.HARD_CUT, occluder=None),
        ctx(from_setting="break_room", to_setting="restaurant"),
    )
    assert "V2" not in ids(v)


# --------------------------------------------------------------------------- #
# V3 — partial coverage is a dissolve
# --------------------------------------------------------------------------- #


def test_v3_requires_full_frame_coverage() -> None:
    v = validate_static(spec(occluder=solid_occluder(coverage=CoverageMode.PARTIAL)), ctx())
    assert "V3" in ids(v)


# --------------------------------------------------------------------------- #
# V4 — every visible person needs an action   (clips 13, 14)
# --------------------------------------------------------------------------- #


def test_v1_rejects_a_banned_device_family_even_with_a_solid_occluder() -> None:
    """A PARTICLE or EFFECT device dissolves regardless of what else is named alongside it.
    Filed by S4: a family the library cannot spell gets rejected by a silent None instead of
    by name."""
    for family in BANNED_DEVICE_FAMILIES:
        v = validate_static(spec(device_family=family), ctx())
        assert "V1" in ids(v), family
        assert blocking(v)


def test_v8_exempts_a_hard_cut() -> None:
    """A cut has no in-between frames, so it cannot erase a head — clip 11's failure was an
    in-view morph. Without this, three consecutive identity changes are unplannable: V7's
    window exhausts the two identity-safe families and the cut the reference film actually
    used twice would itself have been a violation."""
    c = ctx(from_people=("a", "b"), to_people=("c", "d"))
    s = spec(role=ClipRole.HARD_CUT, occluder=None, device_family=DeviceFamily.TEMPORAL)
    assert "V8" not in ids(validate_static(s, c))


def test_v8_still_blocks_an_in_view_morph() -> None:
    """The exemption must not weaken the rule it exempts — clip 11's 0.8s of headless bodies."""
    c = ctx(from_people=("a", "b"), to_people=("c", "d"))
    s = spec(role=ClipRole.BODY, device_family=DeviceFamily.REALITY_WARP)
    assert "V8" in ids(validate_static(s, c))


def test_v4_flags_a_crowd_with_no_actions() -> None:
    v = validate_static(
        spec(people_actions=[]),
        ctx(from_people=("a", "b", "c"), to_people=("a", "b", "c")),
    )
    assert "V4" in ids(v)


def test_v4_flags_a_crowd_covered_only_by_named_individuals() -> None:
    """Six visible people, three named, nobody covering the rest: the other three have no
    action to hold and freeze on the landing. This is the case the old `min(visible, 3)`
    check waved through."""
    v = validate_static(
        spec(people_actions=[
            PersonAction(who="man in grey t-shirt", action="laughing"),
            PersonAction(who="woman in white coat", action="raising a glass"),
            PersonAction(who="man with beard", action="clinking"),
        ]),
        ctx(from_people=("a", "b", "c"), to_people=("d", "e", "f")),
    )
    assert "V4" in ids(v)


def test_v4_accepts_named_individuals_plus_a_group_clause() -> None:
    """The shape every reference prompt for a crowded photo actually used."""
    v = validate_static(
        spec(people_actions=[
            PersonAction(who="man in grey t-shirt", action="laughing"),
            PersonAction(who="woman in white coat", action="raising a glass"),
            PersonAction(who="man with beard", action="clinking"),
            PersonAction(
                who="everyone",
                action="stays in motion — shoulders shifting, one adjusting his hair",
                covers_group=True,
            ),
        ]),
        ctx(from_people=("a", "b", "c"), to_people=("d", "e", "f")),
    )
    assert "V4" not in ids(v)


def test_v4_does_not_demand_a_group_clause_for_a_small_group() -> None:
    """Three people, three names: no remainder to cover, so no group clause required."""
    v = validate_static(
        spec(people_actions=[
            PersonAction(who="a", action="laughing"),
            PersonAction(who="b", action="turning to look"),
            PersonAction(who="c", action="clinking"),
        ]),
        ctx(from_people=("a", "b", "c"), to_people=("a", "b", "c")),
    )
    assert "V4" not in ids(v)


def test_v4_does_not_accept_a_group_clause_alone() -> None:
    """A group clause is coverage for the remainder, not a substitute for naming anyone —
    'everyone keeps moving' with nobody named is how clip 13 read."""
    v = validate_static(
        spec(people_actions=[
            PersonAction(who="everyone", action="stays in motion", covers_group=True),
        ]),
        ctx(from_people=("a", "b", "c"), to_people=("d", "e", "f")),
    )
    assert "V4" in ids(v)


def test_v4_ignores_photos_with_no_visible_faces() -> None:
    """Never fabricate a face — a shot with no visible faces legitimately has no people
    actions to name."""
    c = PlanContext(
        from_facts=PhotoFacts(photo_id="a", setting="hall", people=people("x", visible=False)),
        to_facts=PhotoFacts(photo_id="b", setting="hall", people=people("y", visible=False)),
    )
    assert "V4" not in ids(validate_static(spec(people_actions=[]), c))


# --------------------------------------------------------------------------- #
# V5 — the freeze is IDLE TIME   (14: 41% frozen vs 14b: 0%)
# --------------------------------------------------------------------------- #


def test_v5_flags_long_duration_without_phases() -> None:
    v = validate_static(spec(duration_s=8), ctx())
    assert "V5" in ids(v)


def test_v5_flags_phases_that_do_not_fill_the_runtime() -> None:
    v = validate_static(
        spec(duration_s=8, phases=[ActionPhase(description=f"p{i}", approx_seconds=1.0) for i in range(3)]),
        ctx(),
    )
    assert "V5" in ids(v)


def test_v5_accepts_a_justified_long_clip() -> None:
    v = validate_static(
        spec(duration_s=8, phases=[ActionPhase(description=f"p{i}", approx_seconds=3.0) for i in range(3)]),
        ctx(),
    )
    assert "V5" not in ids(v)


def test_v5_accepts_five_seconds_with_no_phases() -> None:
    assert "V5" not in ids(validate_static(spec(duration_s=5), ctx()))


# --------------------------------------------------------------------------- #
# V6 — never fabricate speech   (clips 14b, 14c)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "action",
    [
        "leans in mid-sentence with a broad grin",   # clip 14b, verbatim
        "calls out to colleagues somewhere off-frame",  # clip 14c, verbatim
        "talking with his hands",
        "says something funny",
    ],
)
def test_v6_rejects_fabricated_speech(action: str) -> None:
    v = validate_static(spec(people_actions=[PersonAction(who="x", action=action)]), ctx())
    assert "V6" in ids(v)
    assert blocking(v)


@pytest.mark.parametrize(
    "action",
    [
        "turns to look off to the right",  # the sanctioned whip-pan motivation
        "laughs with his head tipped back",
        "raises his cup and clinks it",
        "walks toward the door",  # must not trip on 'talks'
        "stalks across the yard",
    ],
)
def test_v6_allows_non_verbal_actions(action: str) -> None:
    assert "V6" not in ids(validate_static(spec(people_actions=[PersonAction(who="x", action=action)]), ctx()))


def test_v6_still_reports_speech_and_a_human_can_proceed_anyway() -> None:
    """Both halves matter. The measurement does not go away -- V6 still finds the speech verb and
    still names it, because "your prompt asks a real colleague to talk" is worth knowing before
    you spend money. What changed is that saying so no longer refuses the job."""
    said = spec(people_actions=[PersonAction(who="x", action="says hello")])
    assert any(x.rule_id == "V6" for x in validate_static(said, ctx()))

    overridden = validate_static(
        spec(people_actions=[PersonAction(who="x", action="says hello")],
             overrides={"V6": "the client recorded this line themselves"}),
        ctx(),
    )
    v6 = next(x for x in overridden if x.rule_id == "V6")
    assert v6.overridden and v6.severity is Severity.COSMETIC
    assert may_spend(overridden)


# --------------------------------------------------------------------------- #
# V7 — variety is per FAMILY, over a WINDOW
# --------------------------------------------------------------------------- #


def test_v7_flags_a_family_used_two_clips_ago() -> None:
    """Adjacency-only checking would pass cloth -> liquid -> cloth, which is exactly the
    'four variations of thing-crosses-lens' the reference user rejected."""
    film = FilmContext(
        recent_families=("object_occlusion", "camera_motion"),
        family_counts={"object_occlusion": 1, "camera_motion": 1},
        total_clips=2,
    )
    v = validate_static(spec(device_family=DeviceFamily.OBJECT_OCCLUSION), ctx(film=film))
    assert "V7" in ids(v)


def test_v7_allows_a_family_outside_the_window() -> None:
    film = FilmContext(
        recent_families=("camera_motion", "architectural", "environment"),
        family_counts={"object_occlusion": 1},
        total_clips=4,
    )
    assert "V7" not in ids(validate_static(spec(device_family=DeviceFamily.OBJECT_OCCLUSION), ctx(film=film)))


def test_v7_flags_whole_film_overuse() -> None:
    film = FilmContext(
        recent_families=("camera_motion", "architectural", "environment"),
        family_counts={"object_occlusion": 5},
        total_clips=10,
    )
    v = validate_static(spec(device_family=DeviceFamily.OBJECT_OCCLUSION), ctx(film=film))
    assert "V7" in ids(v)


def test_v7_is_overridable_by_a_human() -> None:
    film = FilmContext(recent_families=("object_occlusion",), family_counts={}, total_clips=1)
    v = validate_static(
        spec(device_family=DeviceFamily.OBJECT_OCCLUSION, overrides={"V7": "user accepted at Gate B"}),
        ctx(film=film),
    )
    hit = next(x for x in v if x.rule_id == "V7")
    assert hit.overridden and hit.severity is Severity.COSMETIC
    assert may_spend(v)


# --------------------------------------------------------------------------- #
# V8 — never morph different groups in view   (clip 11: 0.8s headless)
# --------------------------------------------------------------------------- #


def test_v8_rejects_in_view_identity_morph() -> None:
    v = validate_static(
        spec(device_family=DeviceFamily.REALITY_WARP),
        ctx(from_people=("staff in white coats",), to_people=("colleagues in party hats",)),
    )
    assert "V8" in ids(v)
    assert blocking(v)


def test_v8_accepts_the_walk_through() -> None:
    """The user's own breakthrough: travel between rooms instead of morphing."""
    v = validate_static(
        spec(device_family=DeviceFamily.CONTINUOUS_TRAVEL),
        ctx(from_people=("staff in white coats",), to_people=("colleagues in party hats",)),
    )
    assert "V8" not in ids(v)


def test_v8_ignores_overlapping_people() -> None:
    v = validate_static(
        spec(device_family=DeviceFamily.REALITY_WARP),
        ctx(from_people=("a", "b"), to_people=("b", "c")),
    )
    assert "V8" not in ids(v)


# --------------------------------------------------------------------------- #
# V9 — people are the subject   (clip 14b)
# --------------------------------------------------------------------------- #


def test_v9_flags_an_oversized_effect_budget() -> None:
    assert "V9" in ids(validate_static(spec(effect_budget_s=4.0), ctx()))


# --------------------------------------------------------------------------- #
# V10 / V11 — DEFERRED: need the resolved first frame   (clip 19, 19b)
# --------------------------------------------------------------------------- #


def test_v10_rejects_a_prop_asserted_into_an_immutable_first_frame() -> None:
    """Clip 19's exact failure, twice: a Dairyco carton described as already on the table was
    not there, so the model used the glass carafe that really was."""
    s = spec(props_entering=[Prop(description="Dairyco milk carton", entry=EntryMode.NATIVE_TO_SCENE)])
    frame = ResolvedFrameFacts(objects_visible=("glass water carafe", "plates"))
    v = validate_deferred(s, frame)
    assert "V10" in ids(v)
    assert blocking(v)


def test_v10_accepts_a_frame_edge_entry() -> None:
    """Clip 20's white coat worked precisely because it entered from the frame edge."""
    s = spec(props_entering=[Prop(description="white visitor coat", entry=EntryMode.FROM_FRAME_EDGE)])
    assert validate_deferred(s, ResolvedFrameFacts(objects_visible=("table",))) == []


def test_v10_accepts_a_prop_that_is_genuinely_present() -> None:
    s = spec(props_entering=[Prop(description="plates", entry=EntryMode.NATIVE_TO_SCENE)])
    assert "V10" not in ids(validate_deferred(s, ResolvedFrameFacts(objects_visible=("plates",))))


def test_v10_auto_repair_rewrites_entry_mode() -> None:
    """V10 fails AFTER Gate B approval, so it auto-repairs rather than blocking a running
    film — and this is the fix that actually worked in production."""
    s = spec(props_entering=[Prop(description="Dairyco milk carton", entry=EntryMode.NATIVE_TO_SCENE)])
    frame = ResolvedFrameFacts(objects_visible=("glass water carafe",))
    assert "V10" in ids(validate_deferred(s, frame))
    repaired = auto_repair_v10(s)
    assert validate_deferred(repaired, frame) == []
    assert all(p.entry is EntryMode.FROM_FRAME_EDGE for p in repaired.props_entering)


def test_v10_matches_on_words_not_characters() -> None:
    """A handbag is not a hand, and a cowboy hat is not a cow. Character-level substring
    matching passed both, which is a false PASS on the rule that cost clip 19 twice."""
    s = spec(props_entering=[Prop(description="hand", entry=EntryMode.NATIVE_TO_SCENE)])
    assert "V10" in ids(validate_deferred(s, ResolvedFrameFacts(objects_visible=("handbag",))))

    s = spec(props_entering=[Prop(description="cow", entry=EntryMode.NATIVE_TO_SCENE)])
    assert "V10" in ids(validate_deferred(s, ResolvedFrameFacts(objects_visible=("cowboy hat",))))


def test_v10_still_matches_a_more_specific_description() -> None:
    """Word-level matching must not become pedantic: the frame listing 'cardboard milk
    carton' does contain the 'milk carton' the spec names."""
    s = spec(props_entering=[Prop(description="milk carton", entry=EntryMode.NATIVE_TO_SCENE)])
    frame = ResolvedFrameFacts(objects_visible=("cardboard milk carton", "plates"))
    assert "V10" not in ids(validate_deferred(s, frame))


def test_v10_auto_repair_returns_a_new_validated_spec() -> None:
    """TransitionSpec is immutable, so the repair is a new object and the planner's original
    proposal survives for the ledger."""
    s = spec(props_entering=[Prop(description="Dairyco milk carton", entry=EntryMode.NATIVE_TO_SCENE)])
    repaired = auto_repair_v10(s)
    assert repaired is not s
    assert s.props_entering[0].entry is EntryMode.NATIVE_TO_SCENE
    assert isinstance(repaired, TransitionSpec)


def test_transition_spec_is_immutable() -> None:
    with pytest.raises(ValidationError):
        spec().people_actions = []


def test_v11_rejects_an_opening_described_from_the_source_photo() -> None:
    frame = ResolvedFrameFacts(objects_visible=("table",), source="source_photo")
    assert "V11" in ids(validate_deferred(spec(), frame))


def test_v11_rejects_unsupported_opening_claims() -> None:
    """19b's landing invented a man holding a wooden plaque that was never in the original."""
    s = spec(opening_claims=["wooden plaque"])
    frame = ResolvedFrameFacts(objects_visible=("long table", "pomegranates"))
    assert "V11" in ids(validate_deferred(s, frame))


# --------------------------------------------------------------------------- #
# the two-phase split itself
# --------------------------------------------------------------------------- #


def test_static_validation_never_runs_deferred_rules() -> None:
    """The heart of the two-phase design: at Gate B the resolved first frame does not exist
    for any clip after the first, so V10/V11 MUST NOT be evaluated there."""
    s = spec(props_entering=[Prop(description="ghost carton", entry=EntryMode.NATIVE_TO_SCENE)],
             opening_claims=["nonexistent object"])
    v = validate_static(s, ctx())
    assert "V10" not in ids(v) and "V11" not in ids(v)


def test_deferred_validation_never_runs_static_rules() -> None:
    s = spec(occluder=solid_occluder(kind=OccluderKind.PARTICLE))
    v = validate_deferred(s, ResolvedFrameFacts(objects_visible=("x",)))
    assert "V1" not in ids(v)


def test_every_rule_declares_its_phase_consistently() -> None:
    from pfs_contracts.domain import ValidationPhase
    from pfs_contracts.validation.rules import DEFERRED_CHECKS, STATIC_CHECKS

    for rule_id in STATIC_CHECKS:
        assert RULES[rule_id].phase is ValidationPhase.STATIC
    for rule_id in DEFERRED_CHECKS:
        assert RULES[rule_id].phase is ValidationPhase.DEFERRED
    assert set(STATIC_CHECKS) | set(DEFERRED_CHECKS) == set(RULES), "every rule needs an implementation"


def test_every_rule_has_a_repair_hint() -> None:
    """The repair ladder consumes these; a rule with no hint stalls the ladder."""
    from pfs_contracts.validation.rules import _repair_hint

    for rule_id in RULES:
        assert _repair_hint(rule_id), f"{rule_id} has no repair hint"


# --------------------------------------------------------------------------- #
# V6 stems — the hole S5 found in a clip that SHIPPED (CCR-M-02)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "phrasing",
    [
        # Both of these are in clip_11b's prompt (prompt-scripts/batch_walk.py:38,41).
        # clip_11b is referenced 3x in Dairyco-2026.kdenlive, so it SHIPPED, and the old
        # enumerated verb list passed both: it held "answers"/"answering" but not the bare
        # infinitive after "turns to", and "talking" only as a standalone word.
        "a woman turns to answer someone behind her",
        "everyone keeps talking and moving",
        # Previously known
        "he calls out to colleagues somewhere off-frame",
        "leans in mid-sentence with a broad grin",
        # Inflections the stem must cover without being enumerated
        "she answered him",
        "he is explaining the process",
        "they chat by the window",
        "mid-conversation with a colleague",
    ],
)
def test_v6_catches_speech_including_bare_infinitives(phrasing: str) -> None:
    v = validate_static(spec(people_actions=[PersonAction(who="x", action=phrasing)]), ctx())
    assert "V6" in ids(v), phrasing
    assert blocking(v)


@pytest.mark.parametrize(
    "phrasing",
    [
        "he walks across the hall",       # walks must not trip on talk
        "she stalks the corridor",        # stalks must not trip on talks
        "raising a glass",
        "turning to look off to the right",
        "clinking cups with a colleague",
        "he reaches for the carton",
    ],
)
def test_v6_does_not_fire_on_non_speech(phrasing: str) -> None:
    v = validate_static(spec(people_actions=[PersonAction(who="x", action=phrasing)]), ctx())
    assert "V6" not in ids(v), phrasing


def test_sanctioned_negations_do_not_self_report() -> None:
    """The clause that FORBIDS speech contains a speech stem. Scanning a finished prompt must
    not fail on the sentence that makes the prompt safe — but it must still catch a real leak
    sitting next to that sentence."""
    from pfs_contracts.validation.banned_verbs import find_banned_verb

    safe = "Nobody speaks and no mouth forms words. She laughs and raises her cup."
    assert find_banned_verb(safe, allow_negations=True) is None
    assert find_banned_verb(safe) is not None, "an ACTION must still be scanned strictly"

    leaky = "Nobody speaks. She turns to answer him."
    assert find_banned_verb(leaky, allow_negations=True) == "answer"


def test_the_sanctioned_negation_list_covers_the_phrasings_a_writer_actually_uses() -> None:
    """A near-miss phrasing cost a paid scene, and the near-miss was in the LIST, not the prose.

    The ClientCo brief had two people handing over a document, so the no-speech clause was
    written as "NEITHER OF THEM SPEAKS and no mouth moves". Both halves are refusals to
    fabricate speech and both were rejected: "neither of them speaks" was not in the list, so
    the scan saw "speaks", and "no mouth moves" was not in it either, so the scan saw "mouth".
    The compile failed, five scenes of a six-scene film generated, and the sixth did not.

    The list is not a style guide. Any writer, human or model, will reach for whichever negation
    fits the sentence, and a gate that only recognises one wording of a refusal punishes correct
    work. So the coverage below is the test, and a real speech leak beside each one must still
    be caught -- a longer allow-list that stopped catching leaks would be the worse bug.
    """
    from pfs_contracts.validation.banned_verbs import find_banned_verb

    for negation in (
        "NEITHER OF THEM SPEAKS and no mouth moves",
        "Neither of them speaks",
        "Neither speaks",
        "Nobody speaks and no mouth moves",
        "No mouth moves",
        "No mouths move",
        "No mouth opens",
    ):
        assert find_banned_verb(negation, allow_negations=True) is None, negation
        # Strict scanning is unchanged: an ACTION is never allowed to contain a speech stem.
        assert find_banned_verb(negation) is not None, negation
        # And the clause must not blind the scan to a real leak sharing the sentence.
        leak = f"{negation}. The investigator asks her a question."
        assert find_banned_verb(leak, allow_negations=True) == "ask", negation


def test_v6_scans_every_field_that_reaches_the_model(tmp_path=None) -> None:
    """V6 used to scan `action` only, but `who` and `occluder.source_object` are copied
    verbatim out of PhotoFacts — out of a VISION MODEL's word choice, not any section's closed
    vocabulary. So a sanctioned action plus a volunteered descriptor produced a prompt reading
    "woman answering the phone nodding" and passed. Found by S3; same class as the clip that
    shipped, but needing no human author at all."""
    c = ctx()
    speaking_descriptor = spec(
        people_actions=[PersonAction(who="woman answering the phone", action="nodding")]
    )
    assert "V6" in ids(validate_static(speaking_descriptor, c))

    speaking_occluder = spec(
        occluder=Occluder(
            kind=OccluderKind.SOLID_OBJECT,
            source_object="answering machine",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.NEUTRAL,
        )
    )
    assert "V6" in ids(validate_static(speaking_occluder, c))


def test_v6_still_accepts_an_ordinary_descriptor_and_occluder() -> None:
    """The scan must not make normal descriptors unusable — 'white visitor coat' and 'man in
    grey t-shirt' are the real reference phrasings."""
    assert "V6" not in ids(validate_static(spec(), ctx()))


# --------------------------------------------------------------------------- #
# V12 — prose must not leak out of planning   (docs/08 §7 item 2)
# --------------------------------------------------------------------------- #


def test_v12_flags_a_sentence_where_a_token_belongs() -> None:
    """Nothing in the schema distinguished a token from prose, so a planner could start writing
    sentences and every other test would still pass."""
    v = validate_static(
        spec(people_actions=[
            PersonAction(who="man in grey t-shirt",
                         action="he nods warmly at his colleague as the light shifts")
        ]),
        ctx(),
    )
    assert "V12" in ids(v)
    assert not blocking(v), "boundary hygiene is degrading, not unshippable"


def test_v12_accepts_everything_the_planner_actually_emits() -> None:
    """Caps were measured, not guessed: the longest real action is 3 words and the longest real
    descriptor is 5. A rule that flags correct output is worse than no rule."""
    for action in ("laughing", "turning to look", "stays in motion"):
        v = validate_static(
            spec(people_actions=[
                PersonAction(who="man in grey basketball t-shirt", action=action)
            ]),
            ctx(),
        )
        assert "V12" not in ids(v), action


def test_v12_flags_a_described_occluder() -> None:
    v = validate_static(
        spec(occluder=Occluder(
            kind=OccluderKind.CLOTH,
            source_object="a white visitor coat sweeping across the whole lens in slow motion",
            entry=EntryMode.FROM_FRAME_EDGE,
            brightness_class=BrightnessClass.BRIGHT,
        )),
        ctx(),
    )
    assert "V12" in ids(v)


def test_an_override_needs_a_justification_not_just_a_flag() -> None:
    """The one thing an override still costs: a reason on the record.

    Overriding is now always available, which makes the recorded justification the whole audit
    trail -- so an empty `overrides` dict must not silently count as one.
    """
    said = [PersonAction(who="x", action="says hello")]

    justified = validate_static(spec(people_actions=said, overrides={"V6": "recorded"}), ctx())
    assert next(x for x in justified if x.rule_id == "V6").overridden

    unjustified = validate_static(spec(people_actions=said), ctx())
    assert not next(x for x in unjustified if x.rule_id == "V6").overridden
