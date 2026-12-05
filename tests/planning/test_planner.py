"""The planner end to end: a curated selection in, a validated route out.

`validate_static` is the oracle. Every assertion about "the plan is good" is an assertion that
the contract's own STATIC rules accept it — not that the planner's own bookkeeping agrees with
itself.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain import (
    MINIMAX_H3,
    BRAND_DAIRY,
    BrightnessClass,
    Capabilities,
    ClipRole,
    CoverageMode,
    DeviceFamily,
)
from pfs_contracts.domain.enums import ValidationPhase
from pfs_contracts.validation import blocking, may_spend
from pfs_contracts.validation.rules import (
    BANNED_OCCLUDERS,
    MAX_ACTION_WORDS,
    MAX_DESCRIPTOR_WORDS,
    MAX_EFFECT_BUDGET_S,
    MAX_FAMILY_SHARE,
    RULES,
    STATIC_CHECKS,
    VARIETY_WINDOW,
)
from pfs_planning.planner import (
    ACKNOWLEDGED,
    FilmPlanner,
    JoinChoice,
    PlanRequest,
    unchained_boundaries,
    validate_plan,
)
from pfs_planning.segments import BoundaryKind

from .conftest import RICH_OBJECTS, photo, reference_photos


def _request(photos, beat_grid, **kwargs) -> PlanRequest:
    return PlanRequest(
        photos=tuple(photos), beat_grid=beat_grid, caps=MINIMAX_H3, **kwargs
    )


@pytest.fixture
def plan(beat_grid):
    return FilmPlanner().plan(_request(reference_photos(24), beat_grid))


# --- the done-when criteria --------------------------------------------- #


def test_every_spec_passes_validate_static_with_zero_violations(plan) -> None:
    """Not merely zero *blocking* violations — zero. Planning that emits violations is
    planning that failed."""
    photos = reference_photos(24)
    found = validate_plan(plan, photos)
    assert found == {}, {k: [v.message for v in vs] for k, vs in found.items()}
    all_violations = [v for vs in found.values() for v in vs]
    assert blocking(all_violations) == []
    assert may_spend(all_violations)


def test_no_family_repeats_within_three_clips(plan) -> None:
    families = [c.spec.device_family.value for c in plan.clips]
    for i, family in enumerate(families):
        window = families[max(0, i - VARIETY_WINDOW) : i]
        assert family not in window, f"clip {i} repeats {family} (window {window})"


def test_the_default_route_is_worth_accepting_unedited(plan) -> None:
    """**AC-M2-20.** The storyboard editor lets the user change any transition; it is only worth
    having if the screen opens with something acceptable. Nobody hand-picks 23 joins.

    Measured on the reference corpus: 23 clips, 5 device families, largest share 26%, and not one
    clip carrying an advisory — so accepting the proposal unedited is a real option, not a
    formality.
    """
    assert len(plan.family_shares) >= 4, plan.family_shares
    assert max(plan.family_shares.values()) <= MAX_FAMILY_SHARE, plan.family_shares
    flagged = [c.ordinal for c in plan.clips if c.needs_acknowledgement]
    assert flagged == [], f"the default proposal asks the user to accept rule breaks: {flagged}"


def test_no_family_exceeds_thirty_five_percent_of_the_film(plan) -> None:
    for family, share in plan.family_shares.items():
        assert share <= MAX_FAMILY_SHARE, f"{family} at {share:.0%}"


def test_every_duration_is_a_legal_integer_for_the_model(plan) -> None:
    lo, hi = MINIMAX_H3.duration_range
    for clip in plan.clips:
        assert isinstance(clip.spec.duration_s, int)
        assert lo <= clip.spec.duration_s <= hi


def test_segments_partition_the_route_and_are_shorter_than_the_film(plan) -> None:
    covered = [o for s in plan.segments for o in s.clip_ordinals]
    assert covered == [c.ordinal for c in plan.clips]
    assert plan.longest_segment_clips < len(plan.clips)


def test_only_the_first_clip_of_each_segment_starts_unchained(plan) -> None:
    """`first_frame` is the only anchor the model honours (~3.5 against `last_frame`'s ~12.3),
    so every other clip must wait on its predecessor's extracted last frame."""
    assert unchained_boundaries(plan) == tuple(s.first_clip for s in plan.segments)


# --- the S4/S5 boundary -------------------------------------------------- #


def test_no_emitted_string_is_prose(plan) -> None:
    """If any string here were destined for a video model, the boundary has leaked. Every one
    is an enum value, a closed-vocabulary token, or verbatim analysis output."""
    from pfs_planning.actions import GROUP_WHO, ActionVerb, PhaseKind

    vocabulary = {v.value for v in ActionVerb} | {GROUP_WHO}
    phase_names = {k.value for k in PhaseKind}
    analysis_strings = set(RICH_OBJECTS) | {"restaurant", "production_hall", "office"}

    for clip in plan.clips:
        spec = clip.spec
        assert spec.soundscape == ""  # S5 owns every word
        for action in spec.people_actions:
            assert action.action in vocabulary
        for phase in spec.phases:
            assert phase.description in phase_names
        if spec.occluder is not None:
            assert spec.occluder.source_object in analysis_strings
        for prop in spec.props_entering:
            assert prop.description in analysis_strings


def test_v12_is_actually_one_of_the_rules_the_plan_is_checked_against(plan) -> None:
    """Guards the guarantee above from being accidental: `validate_plan() == {}` only means
    "V12 clean" while V12 is in the static set. If it were ever moved or renamed, this fails
    loudly instead of the suite quietly passing a weaker check."""
    assert "V12" in STATIC_CHECKS
    assert RULES["V12"].phase is ValidationPhase.STATIC


def test_no_emitted_string_reaches_sentence_length(plan) -> None:
    """V12's caps, asserted directly rather than via the aggregate — 5 words for an action,
    8 for a descriptor or occluder object."""
    for clip in plan.clips:
        for action in clip.spec.people_actions:
            assert len(action.action.split()) <= MAX_ACTION_WORDS
            assert len(action.who.split()) <= MAX_DESCRIPTOR_WORDS
        if clip.spec.occluder is not None:
            assert len(clip.spec.occluder.source_object.split()) <= MAX_DESCRIPTOR_WORDS


def test_analysis_text_carrying_a_speech_verb_is_screened_and_reported(beat_grid) -> None:
    """V6 now scans `who` and `occluder.source_object` because both are copied verbatim out of
    vision output. The planner cannot rewrite them — that would describe nobody real — so it
    declines to name them and says so."""
    people = ("woman answering the phone", "man with beard", "woman in blue apron", "fourth")
    objects = ("coat the man is talking over", *RICH_OBJECTS)
    photos = [
        photo("a", "restaurant", people=people, objects=objects),
        photo("b", "production_hall", people=people, objects=objects),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))

    assert validate_plan(plan, photos) == {}
    assert any("cannot be named" in w for w in plan.warnings)
    for clip in plan.clips:
        assert "answering" not in " ".join(a.who for a in clip.spec.people_actions)
        if clip.spec.occluder is not None:
            assert "talking" not in clip.spec.occluder.source_object


def test_the_planner_never_self_overrides(plan) -> None:
    """`overrides` is for a human at Gate B with a recorded justification. A planner that can
    write to it turns every invariant into a suggestion."""
    assert all(c.spec.overrides == {} for c in plan.clips)


def test_the_planner_makes_no_opening_claims(plan) -> None:
    """V11 checks claims against the resolved first frame, which does not exist yet. Claiming
    nothing is the only honest thing the planner can do — 19b invented a wooden plaque."""
    assert all(c.spec.opening_claims == [] for c in plan.clips)


def test_no_path_appears_anywhere_in_the_plan(plan) -> None:
    from pathlib import Path

    dumped = plan.model_dump()

    def walk(node) -> None:
        assert not isinstance(node, Path)
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list | tuple):
            for value in node:
                walk(value)

    walk(dumped)


# --- the dissolve rules -------------------------------------------------- #


def test_no_occluder_is_a_banned_kind(plan) -> None:
    """Confetti (clip 12) and a daylight bloom (clip 16) both read as cross-dissolves."""
    for clip in plan.clips:
        if clip.spec.occluder is not None:
            assert clip.spec.occluder.kind not in BANNED_OCCLUDERS


def test_every_occluder_covers_the_full_frame(plan) -> None:
    for clip in plan.clips:
        if clip.spec.occluder is not None:
            assert clip.spec.occluder.coverage is CoverageMode.FULL_FRAME


def test_no_occluder_is_dark(plan) -> None:
    """A dark architectural edge measured 0.67s of full black. Prefer bright or blurred."""
    for clip in plan.clips:
        if clip.spec.occluder is not None:
            assert clip.spec.occluder.brightness_class is not BrightnessClass.DARK


def test_a_setting_change_always_gets_an_occluder(beat_grid) -> None:
    photos = [
        photo("a", "restaurant", people=("x",), objects=RICH_OBJECTS),
        photo("b", "production_hall", people=("x",), objects=RICH_OBJECTS),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    assert plan.clips[0].spec.occluder is not None


def test_the_effect_budget_never_exceeds_one_second(plan) -> None:
    """People are the subject, effects are not (clip 14b)."""
    assert all(c.spec.effect_budget_s <= MAX_EFFECT_BUDGET_S for c in plan.clips)


# --- identity changes ---------------------------------------------------- #


def test_an_identity_change_uses_an_identity_safe_family(beat_grid) -> None:
    """Clip 11 erased every head for 0.8s by morphing in view."""
    photos = [
        photo("a", "office", people=("man with beard",), objects=RICH_OBJECTS),
        photo("b", "office", people=("woman in blue apron",), objects=RICH_OBJECTS),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    assert plan.clips[0].spec.device_family in {
        DeviceFamily.CONTINUOUS_TRAVEL,
        DeviceFamily.OBJECT_OCCLUSION,
    }
    assert validate_plan(plan, photos) == {}


def test_an_unsatisfiable_identity_change_cuts_instead_of_escalating(beat_grid) -> None:
    """V8 now exempts HARD_CUT, so the answer to "different people and no identity-safe device"
    is the one the reference film used twice: cut. This replaces a `PlanningInfeasible`
    escalation that sent a plannable film to a human."""
    # Bare rooms, so only whip_pan fits — and whip_pan is not identity-safe.
    photos = [
        photo("a", "office", people=("man with beard",)),
        photo("b", "office", people=("woman in blue apron",)),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    assert plan.clips[0].spec.role is ClipRole.HARD_CUT
    assert plan.clips[0].spec.occluder is None
    assert validate_plan(plan, photos) == {}


def test_the_hard_cut_exemption_adds_a_third_option_for_identity_runs(beat_grid) -> None:
    """The case named in the CCR. An identity change may use OBJECT_OCCLUSION or
    CONTINUOUS_TRAVEL, and V7's window blocks each for three clips — so before the exemption a
    run of two was the limit. The cut is now a third option, and three consecutive identity
    changes plan cleanly where the corpus also supports travel."""
    settings = ("restaurant", "production_hall")
    photos = [
        photo(
            f"p{i}",
            settings[i % 2],
            people=(f"stranger {i}",),
            objects=RICH_OBJECTS,
        )
        for i in range(4)
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    assert len(plan.clips) == 3
    assert validate_plan(plan, photos) == {}
    assert ClipRole.HARD_CUT in [c.spec.role for c in plan.clips]


def test_a_long_identity_run_proposes_a_flagged_clip_instead_of_dead_ending(beat_grid) -> None:
    """With only one setting there is no CONTINUOUS_TRAVEL, so a run of three has just
    OBJECT_OCCLUSION and the cut, and the fourth photo has nothing legal left.

    This used to raise `PlanningInfeasible`, described as an escalation for re-curation. It was a
    dead end, not an escalation — the user got no route and nothing to act on, and it fired on
    very nearly every employee film. The planner proposes now (`AC-M2-19`): a full route, with the
    clip that had no legal option carrying the rule it spent so Gate B can show it.
    """
    photos = [
        photo(f"p{i}", "office", people=(f"stranger {i}",), objects=RICH_OBJECTS)
        for i in range(4)
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))

    assert len(plan.clips) == 3, "a route was produced rather than refused"
    flagged = [c for c in plan.clips if c.needs_acknowledgement]
    assert flagged, "nothing was flagged, so the advisory was lost rather than carried"
    assert [v.rule_id for c in flagged for v in c.advisories] == ["V7"], (
        "only variety may be spent this way; anything else is a planner bug, not a proposal"
    )
    assert any("repeating a kind already used" in w for w in plan.warnings), plan.warnings
    # The proposal is still a real clip, not a placeholder: it fits the two photos.
    for clip in flagged:
        assert clip.spec.device_family is not None
        assert clip.spec.occluder is not None or clip.device_id is None


# --- hard cuts and segment boundaries ------------------------------------ #


def test_a_pair_with_no_eligible_device_becomes_a_deliberate_hard_cut(beat_grid) -> None:
    """The planner cuts rather than faking a transition it cannot motivate."""
    photos = [
        photo("a", "rooftop", people=("x",)),
        photo("b", "rooftop", people=("x",)),
        photo("c", "rooftop", people=("x",)),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    roles = [c.spec.role for c in plan.clips]
    assert ClipRole.HARD_CUT in roles
    cut = next(c for c in plan.clips if c.spec.role is ClipRole.HARD_CUT)
    assert cut.spec.occluder is None
    assert cut.device_id is None
    assert cut.spec.device_family is DeviceFamily.TEMPORAL
    assert validate_plan(plan, photos) == {}


def test_a_hard_cut_clip_opens_a_segment(beat_grid) -> None:
    photos = [photo(f"p{i}", "rooftop", people=("x",)) for i in range(3)]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    cuts = {c.ordinal for c in plan.clips if c.spec.role is ClipRole.HARD_CUT}
    starts = {s.first_clip for s in plan.segments if s.boundary_kind is BoundaryKind.HARD_CUT}
    assert cuts == {1}
    assert cuts == starts
    assert not plan.clips[1].chains_from_previous


def test_a_corpus_with_nothing_in_it_repeats_a_family_and_says_so(beat_grid) -> None:
    """Four bare rooms support only a whip pan, so after camera_motion and one hard cut the
    variety window is exhausted and there is nothing legal left.

    Repeating a family and *calling it a plan* would be the failure. Repeating it and **saying
    so** is a proposal: the user sees which rule was spent and can pick a different transition or
    add photos. That is the difference `advisories` carries.
    """
    photos = [photo(f"p{i}", "rooftop", people=("x",)) for i in range(4)]
    plan = FilmPlanner().plan(_request(photos, beat_grid))

    assert len(plan.clips) == 3
    assert any(c.needs_acknowledgement for c in plan.clips)
    # And a *clean* corpus must still produce a clean plan — otherwise this relaxation would have
    # quietly become the planner's normal behaviour rather than its last resort.
    assert not any(
        c.needs_acknowledgement
        for c in FilmPlanner()
        .plan(_request([photo(f"q{i}", "office", people=("x",), objects=RICH_OBJECTS) for i in range(4)], beat_grid))
        .clips
    )


def test_boundaries_land_on_musical_sections_for_a_clean_corpus(plan) -> None:
    """The reference film's boundaries were the bumper cut and the cut-to-black at 0:36 —
    where the music changed. At 5s a clip that is clips 3, 9 and 18."""
    assert {3, 9, 18} <= {s.first_clip for s in plan.segments}


def test_the_length_cap_keeps_the_longest_segment_bounded(beat_grid) -> None:
    plan = FilmPlanner().plan(
        _request(reference_photos(24), beat_grid, max_clips_per_segment=4)
    )
    assert plan.longest_segment_clips <= 4


# --- roles --------------------------------------------------------------- #


def test_the_first_clip_is_the_opener(plan) -> None:
    assert plan.clips[0].spec.role is ClipRole.OPENER


def test_an_end_card_is_opt_in(beat_grid) -> None:
    """A frozen tail is CORRECT for an end card and QC suppresses its freeze metrics, so it is
    never assumed."""
    photos = reference_photos(8)
    without = FilmPlanner().plan(_request(photos, beat_grid))
    assert ClipRole.END_CARD not in [c.spec.role for c in without.clips]

    with_card = FilmPlanner().plan(_request(photos, beat_grid, end_card=True))
    assert with_card.clips[-1].spec.role is ClipRole.END_CARD
    assert validate_plan(with_card, photos) == {}


# --- capability adaptation ----------------------------------------------- #


def test_a_model_without_last_frame_degrades_loudly(beat_grid) -> None:
    """Without `last_frame` a provider cannot chain and joins cost ~11.65 instead of ~3. The
    planner warns; it does not silently produce a worse film."""
    no_chain = MINIMAX_H3.model_copy(update={"last_frame": False})
    request = PlanRequest(
        photos=reference_photos(8), beat_grid=beat_grid, caps=no_chain
    )
    plan = FilmPlanner().plan(request)
    assert any("cannot chain" in w for w in plan.warnings)


def test_a_model_without_audio_or_ref_video_is_flagged(beat_grid) -> None:
    stripped = MINIMAX_H3.model_copy(
        update={"generates_audio": False, "ref_video": False}
    )
    plan = FilmPlanner().plan(
        PlanRequest(photos=reference_photos(8), beat_grid=beat_grid, caps=stripped)
    )
    joined = " ".join(plan.warnings)
    assert "ambience" in joined
    assert "style lock" in joined


def test_durations_adapt_to_a_foreign_models_range(beat_grid) -> None:
    """A planner that hardcodes 4-15s is welded to one vendor."""
    other = Capabilities(
        first_frame=True,
        last_frame=True,
        resolutions=("1080P",),
        duration_range=(2, 6),
        price_per_second={"1080P": 0.05},
    )
    plan = FilmPlanner().plan(
        PlanRequest(photos=reference_photos(10), beat_grid=beat_grid, caps=other)
    )
    assert all(2 <= c.spec.duration_s <= 6 for c in plan.clips)


def test_an_unreachable_target_runtime_is_reported(beat_grid) -> None:
    plan = FilmPlanner().plan(
        _request(reference_photos(4), beat_grid, target_runtime_s=300.0)
    )
    assert any("unreachable" in w for w in plan.warnings)


def test_a_reachable_target_runtime_is_hit_quietly(beat_grid) -> None:
    plan = FilmPlanner().plan(
        _request(reference_photos(12), beat_grid, target_runtime_s=60.0)
    )
    assert plan.total_runtime_s == 60
    assert not any("unreachable" in w for w in plan.warnings)


def test_on_image_text_forces_the_max_resolution(beat_grid) -> None:
    """Hebrew garbles at 768P and renders correctly at 2K."""
    photos = reference_photos(6)
    plain = FilmPlanner().plan(_request(photos, beat_grid))
    texted = FilmPlanner().plan(_request(photos, beat_grid, has_on_image_text=True))
    assert plain.clips[0].resolution_hint == "768P"
    assert texted.clips[0].resolution_hint == "2K"


# --- policy, connective object, determinism ------------------------------ #


def test_policy_content_bans_reach_the_constraint_set(beat_grid) -> None:
    plan = FilmPlanner().plan(
        _request(reference_photos(6), beat_grid, policy=BRAND_DAIRY)
    )
    assert plan.clips[0].spec.constraints.policy_bans == BRAND_DAIRY.content_bans


def test_the_boilerplate_constraints_are_on_by_default(beat_grid) -> None:
    plan = FilmPlanner().plan(_request(reference_photos(6), beat_grid))
    constraints = plan.clips[0].spec.constraints
    assert (
        constraints.no_speech
        and constraints.no_dissolve
        and constraints.no_freeze
        and constraints.no_text
    )


def test_the_connective_object_is_recorded_on_the_route(plan) -> None:
    assert plan.connective_object in RICH_OBJECTS


def test_qc_notes_travel_with_the_clip(beat_grid) -> None:
    """The vapour canary: a cloud interior peaks ~201 against cloth's 213, and a naive
    brightness threshold would reject the clip the reference user called 'perfect'."""
    photos = reference_photos(24)
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    vapour = [c for c in plan.clips if c.device_id == "vapour_pass"]
    assert vapour
    assert all("judge_on_progressive_buildup" in c.qc_notes for c in vapour)


def test_planning_is_deterministic(beat_grid) -> None:
    photos = reference_photos(16)
    first = FilmPlanner().plan(_request(photos, beat_grid))
    second = FilmPlanner().plan(_request(photos, beat_grid))
    assert first == second


def test_a_film_needs_at_least_one_transition(beat_grid) -> None:
    with pytest.raises(ValueError, match="at least two photos"):
        FilmPlanner().plan(_request([photo("a", "office")], beat_grid))


def test_the_smallest_possible_film_is_one_clip(beat_grid) -> None:
    photos = [
        photo("a", "office", people=("x",), objects=RICH_OBJECTS),
        photo("b", "office", people=("x",), objects=RICH_OBJECTS),
    ]
    plan = FilmPlanner().plan(_request(photos, beat_grid))
    assert len(plan.clips) == 1
    assert len(plan.segments) == 1
    assert validate_plan(plan, photos) == {}


def test_validate_plan_rebuilds_the_film_context_independently(plan) -> None:
    """Gate B must not trust the planner's own counters — a variety bug could otherwise hide
    behind the same counter that produced it."""
    photos = reference_photos(24)
    tampered = plan.model_copy(
        update={
            "clips": (
                plan.clips[0],
                plan.clips[1].model_copy(
                    update={
                        "spec": plan.clips[1].spec.model_copy(
                            update={"device_family": plan.clips[0].spec.device_family}
                        )
                    }
                ),
                *plan.clips[2:],
            )
        }
    )
    found = validate_plan(tampered, photos)
    assert 1 in found
    assert any(v.rule_id == "V7" for v in found[1])


# --- the storyboard editor's two inputs (AC-M2-17, AC-M2-18) -------------- #


def test_the_users_running_order_is_used_verbatim(beat_grid) -> None:
    """`AC-M2-17`. The planner's own ordering is good, and it is still only a proposal. A user
    who drags the photos into an order has stated what they want; re-optimising it would make the
    editor decorative."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(4)]
    wanted = ("p2", "p0", "p3", "p1")

    plan = FilmPlanner().plan(_request(photos, beat_grid, photo_order=wanted))

    assert plan.photo_order == wanted
    assert [(c.spec.from_photo, c.spec.to_photo) for c in plan.clips] == [
        ("p2", "p0"),
        ("p0", "p3"),
        ("p3", "p1"),
    ]


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        (("p0", "p1", "nope"), "not in the selection"),
        (("p0", "p0", "p1"), "repeats a photo"),
        (("p0", "p1"), "omits 1 selected photo"),
    ],
)
def test_a_bad_running_order_is_refused_rather_than_repaired(beat_grid, order, expected) -> None:
    """Each of these is silent data loss if it is not raised: a photo that does not exist means
    client and server disagree, a repeat means a photo appears twice, an omission means a photo
    the user still has selected vanishes from their film with nobody saying so."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    with pytest.raises(ValueError, match=expected):
        FilmPlanner().plan(_request(photos, beat_grid, photo_order=order))


def test_a_join_choice_beats_the_planners_own_pick(beat_grid) -> None:
    """No eligibility filter and no variety check. Those rules protect a *proposal*, and a user's
    choice is not one."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    choice = JoinChoice(from_photo="p0", to_photo="p1", device_id="scale_warp")

    plan = FilmPlanner().plan(
        _request(photos, beat_grid, photo_order=("p0", "p1", "p2"), join_choices=(choice,))
    )

    assert plan.clips[0].device_id == "scale_warp"
    assert plan.clips[0].chosen_by_user
    assert not plan.clips[1].chosen_by_user, "an untouched join keeps the planner's proposal"


def test_a_join_choice_may_be_a_deliberate_hard_cut(beat_grid) -> None:
    """`device_id=None` is a real choice, not a missing value — the reference film cut twice."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    plan = FilmPlanner().plan(
        _request(
            photos,
            beat_grid,
            photo_order=("p0", "p1", "p2"),
            join_choices=(JoinChoice(from_photo="p0", to_photo="p1", device_id=None),),
        )
    )
    assert plan.clips[0].device_id is None
    assert plan.clips[0].spec.role is ClipRole.HARD_CUT
    assert plan.clips[0].spec.occluder is None


def test_an_unknown_device_is_refused_instead_of_silently_substituted(beat_grid) -> None:
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    with pytest.raises(ValueError, match="unknown device_id"):
        FilmPlanner().plan(
            _request(
                photos,
                beat_grid,
                join_choices=(
                    JoinChoice(from_photo="p0", to_photo="p1", device_id="teleport"),
                ),
            )
        )


def test_a_choice_that_breaks_a_rule_is_reported_and_kept(beat_grid) -> None:
    """`AC-M2-18`. The same device on two adjacent joins breaks V7. It is not refused — the user
    asked for it — but every objection is computed and carried so the screen can show it before
    they commit."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    same = ("cloth_billow", "cloth_billow")
    choices = tuple(
        JoinChoice(from_photo=f"p{i}", to_photo=f"p{i + 1}", device_id=d)
        for i, d in enumerate(same)
    )

    plan = FilmPlanner().plan(
        _request(photos, beat_grid, photo_order=("p0", "p1", "p2"), join_choices=choices)
    )

    assert [c.device_id for c in plan.clips] == list(same), "the choices were honoured"
    second = plan.clips[1]
    assert [v.rule_id for v in second.advisories] == ["V7"]
    assert second.needs_acknowledgement, "not acknowledged yet, so the screen must still ask"
    assert not second.advisories[0].overridden
    assert any("not yet acknowledged" in w for w in plan.warnings), plan.warnings


def test_acknowledging_a_choice_records_the_users_override_not_the_planners(beat_grid) -> None:
    """The one place `TransitionSpec.overrides` may be written by this module, and it carries a
    decision a human made. `ACKNOWLEDGED` rather than a sentence: the justification became a
    button, so inventing prose here would be inventing a reason nobody gave."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(3)]
    choices = tuple(
        JoinChoice(
            from_photo=f"p{i}", to_photo=f"p{i + 1}", device_id="cloth_billow", acknowledged=True
        )
        for i in range(2)
    )

    plan = FilmPlanner().plan(
        _request(photos, beat_grid, photo_order=("p0", "p1", "p2"), join_choices=choices)
    )

    second = plan.clips[1]
    assert second.spec.overrides == {"V7": ACKNOWLEDGED}
    assert second.advisories[0].overridden, "the violation must come back marked as overridden"
    assert not second.needs_acknowledgement, "already acknowledged; do not ask twice"
    # The first clip broke nothing, so acknowledging it wrote nothing. An override recorded
    # against a rule that never objected would be a lie in the audit trail.
    assert plan.clips[0].spec.overrides == {}


def test_choices_survive_a_reorder_because_they_are_keyed_by_the_two_photos(beat_grid) -> None:
    """The design point, asserted rather than trusted. Ordinals shift when the user reorders;
    keying on them would silently reattach a choice to a different join, which produces a film
    that plays and is wrong."""
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(4)]
    choice = JoinChoice(from_photo="p3", to_photo="p0", device_id="scale_warp")

    first = FilmPlanner().plan(
        _request(photos, beat_grid, photo_order=("p3", "p0", "p1", "p2"), join_choices=(choice,))
    )
    moved = FilmPlanner().plan(
        _request(photos, beat_grid, photo_order=("p1", "p2", "p3", "p0"), join_choices=(choice,))
    )

    assert first.clips[0].device_id == "scale_warp" and first.clips[0].ordinal == 0
    chosen = [c for c in moved.clips if c.chosen_by_user]
    assert len(chosen) == 1
    assert chosen[0].ordinal == 2, "the same join, now third — the choice followed the photos"
    assert (chosen[0].spec.from_photo, chosen[0].spec.to_photo) == ("p3", "p0")


def test_a_choice_for_a_pair_that_is_not_a_join_is_refused_not_dropped(beat_grid) -> None:
    """Found by pointing the web app at the real API and diffing it against the mock: the mock
    refused this and the real path returned 200 with the choice gone
    (`docs/ccr/api-error-bodies-and-a-silently-dropped-join-choice.md` §2).

    The same failure as an omitted photo, one step smaller. The user picked the transition the whole
    editor exists for, nothing objected, and the film does not have it. `_apply_user_order` already
    refused its own version of this; the choice path did not.
    """
    photos = [photo(f"p{i}", "office", people=("ana",), objects=RICH_OBJECTS) for i in range(4)]
    # p3 -> p0 is not adjacent in this order.
    detached = JoinChoice(from_photo="p3", to_photo="p0", device_id="scale_warp")

    with pytest.raises(ValueError, match="not a join in this route"):
        FilmPlanner().plan(
            _request(
                photos,
                beat_grid,
                photo_order=("p0", "p1", "p2", "p3"),
                join_choices=(detached,),
            )
        )

    # And the pair IS a join when the order puts them together, so the check is about the route
    # rather than about the ids.
    plan = FilmPlanner().plan(
        _request(
            photos, beat_grid, photo_order=("p3", "p0", "p1", "p2"), join_choices=(detached,)
        )
    )
    assert plan.clips[0].chosen_by_user
