"""Structured people-actions (V4) and phases (V5), and the S4/S5 boundary they sit on."""

from __future__ import annotations

import pytest

from pfs_contracts.domain import PersonFacts, PhotoFacts
from pfs_contracts.validation import ALLOWED_ACTIONS, find_banned_verb
from pfs_contracts.validation.rules import (
    MAX_ACTION_WORDS,
    MAX_DESCRIPTOR_WORDS,
    MAX_NAMED_ACTIONS,
)
from pfs_planning.actions import (
    CUT_PHASES,
    GROUP_WHO,
    OCCLUDED_PHASES,
    VERB_ROTATION,
    ActionVerb,
    PhaseKind,
    build_people_actions,
    build_phases,
    distinct_people,
    partition_descriptors,
)

from .conftest import photo


def test_no_verb_in_the_vocabulary_can_trip_v6() -> None:
    """Asserted against the validator rather than eyeballed: the point of V6 is that a
    plausible-sounding action ('he calls out to the others') is exactly what a writer reaches
    for."""
    for verb in ActionVerb:
        assert find_banned_verb(verb.value) is None, verb


def test_the_vocabulary_comes_from_the_contracts_sanctioned_list() -> None:
    for verb in ActionVerb:
        assert verb.value in ALLOWED_ACTIONS


def test_an_eyeline_leads_the_rotation() -> None:
    """A whip pan needs motivation but must not fake speech; an eyeline does the same
    narrative work with no fabrication (docs/02 §3)."""
    from pfs_planning.actions import VERB_ROTATION

    assert VERB_ROTATION[0] is ActionVerb.TURNING_TO_LOOK


def test_the_planner_emits_a_token_never_a_sentence() -> None:
    """The S4/S5 boundary: `occluder.kind = CLOTH`, not 'a white coat sweeps across the
    lens'. Every action emitted here is one closed-vocabulary value."""
    actions = build_people_actions(
        photo("a", "office", people=("man in grey basketball t-shirt",)),
        photo("b", "office", people=("man in grey basketball t-shirt",)),
    )
    assert [a.action for a in actions] == [ActionVerb.TURNING_TO_LOOK.value]
    for action in actions:
        assert action.action in {v.value for v in ActionVerb}


def test_who_is_copied_verbatim_from_analysis() -> None:
    actions = build_people_actions(
        photo("a", "office", people=("man in grey basketball t-shirt",)),
        photo("b", "office"),
    )
    assert [a.who for a in actions] == ["man in grey basketball t-shirt"]


# --- V4 ------------------------------------------------------------------ #


def test_distinct_people_does_not_double_count_across_photos() -> None:
    """Summing both photos double-counts anyone appearing in each, which is the common case
    for a transition inside one location."""
    a = photo("a", "office", people=("x", "y"))
    b = photo("b", "office", people=("y", "z"))
    assert distinct_people(a, b) == ("x", "y", "z")


def test_only_visible_faces_count() -> None:
    hidden = PhotoFacts(
        photo_id="a",
        setting="office",
        people=(
            PersonFacts(descriptor="visible one", faces_visible=True),
            PersonFacts(descriptor="back of a head", faces_visible=False),
        ),
    )
    assert distinct_people(hidden, photo("b", "office")) == ("visible one",)


def test_an_empty_photo_needs_no_actions() -> None:
    assert build_people_actions(photo("a", "office"), photo("b", "office")) == ()


@pytest.mark.parametrize("n_people", [1, 2, 3])
def test_up_to_three_people_are_each_named(n_people: int) -> None:
    people = tuple(f"person {i}" for i in range(n_people))
    actions = build_people_actions(
        photo("a", "office", people=people), photo("b", "office", people=people)
    )
    assert len(actions) == n_people
    assert not any(a.covers_group for a in actions)


def test_a_crowd_gets_three_names_plus_one_group_clause() -> None:
    """Beyond three names adherence degrades and the extra names buy nothing, but anyone left
    with no action to hold freezes — which is what clips 13 and 14 did."""
    people = tuple(f"person {i}" for i in range(7))
    actions = build_people_actions(
        photo("a", "office", people=people), photo("b", "office", people=people)
    )
    named = [a for a in actions if not a.covers_group]
    group = [a for a in actions if a.covers_group]
    assert len(named) == MAX_NAMED_ACTIONS
    assert len(group) == 1
    assert group[0].who == GROUP_WHO


def test_the_group_clause_uses_a_collective_gesture() -> None:
    """'everyone patting a shoulder' is nonsense, and a nonsense clause is a clause the model
    drops."""
    from pfs_planning.actions import GROUP_VERB_ROTATION

    assert ActionVerb.PATTING_A_SHOULDER not in GROUP_VERB_ROTATION


def test_a_descriptor_carrying_a_speech_verb_cannot_be_named() -> None:
    """S3's finding: `who="woman answering the phone"` with a sanctioned action satisfied the old
    V6 and still compiled to fabricated speech. V6 now scans `who`, so the planner must not
    name it — and must not rewrite it either, since a rewritten descriptor describes nobody real.
    """
    tainted = photo(
        "a",
        "office",
        people=("woman answering the phone", "man with beard", "woman in blue apron"),
    )
    safe, unsafe = partition_descriptors(tainted, tainted)
    assert unsafe == ("woman answering the phone",)
    assert safe == ("man with beard", "woman in blue apron")

    actions = build_people_actions(tainted, tainted)
    assert find_banned_verb(" ".join(a.who for a in actions)) is None


def test_a_sentence_length_descriptor_cannot_be_named_either() -> None:
    """V12's 8-word cap — the descriptor is copied verbatim into the prompt."""
    long_one = "the woman in the white coat standing by the second stainless tank"
    tainted = photo("a", "office", people=(long_one, "man with beard"))
    safe, unsafe = partition_descriptors(tainted, tainted)
    assert unsafe == (long_one,)
    assert safe == ("man with beard",)


def test_a_dropped_person_is_covered_by_the_group_clause() -> None:
    """Anyone left with no action to hold freezes, so an unnameable person still gets covered
    even when the crowd is under the three-name threshold."""
    tainted = photo("a", "office", people=("woman answering the phone", "man with beard"))
    actions = build_people_actions(tainted, tainted)
    assert [a.covers_group for a in actions] == [False, True]


def test_emitted_strings_stay_inside_the_v12_caps() -> None:
    people = ("man in grey basketball t-shirt", "woman in white coat", "x", "y", "z")
    for offset in range(len(VERB_ROTATION)):
        actions = build_people_actions(
            photo("a", "office", people=people),
            photo("b", "office", people=people),
            rotation_offset=offset,
        )
        for action in actions:
            assert len(action.action.split()) <= MAX_ACTION_WORDS
            assert len(action.who.split()) <= MAX_DESCRIPTOR_WORDS


def test_every_action_continues_to_the_final_frame() -> None:
    actions = build_people_actions(
        photo("a", "office", people=("x", "y", "z", "w")),
        photo("b", "office", people=("x",)),
    )
    assert all(a.continues_to_end for a in actions)


def test_the_rotation_varies_between_clips_but_is_deterministic() -> None:
    args = (photo("a", "office", people=("x",)), photo("b", "office", people=("x",)))
    first = build_people_actions(*args, rotation_offset=0)
    second = build_people_actions(*args, rotation_offset=1)
    assert first[0].action != second[0].action
    assert first == build_people_actions(*args, rotation_offset=0)


# --- V5 ------------------------------------------------------------------ #


def test_the_phase_weights_account_for_the_whole_runtime() -> None:
    for weights in (OCCLUDED_PHASES, CUT_PHASES):
        assert abs(sum(w for _, w in weights) - 1.0) < 1e-9


@pytest.mark.parametrize("duration", range(1, 16))
@pytest.mark.parametrize("has_occluder", [True, False])
def test_phases_always_satisfy_v5(duration: int, has_occluder: bool) -> None:
    """V5 fails on `total_phase_seconds < duration_s`, so three phases of 1.6666s would round
    to 4.99 and fail by a hundredth. The last phase absorbs the remainder."""
    phases = build_phases(duration, has_occluder=has_occluder)
    assert len(phases) >= 3
    assert sum(p.approx_seconds for p in phases) >= duration
    assert all(p.approx_seconds > 0 for p in phases)


def test_an_occluded_clip_gets_the_four_functional_beats() -> None:
    phases = build_phases(8, has_occluder=True)
    assert [p.description for p in phases] == [
        PhaseKind.ESTABLISH.value,
        PhaseKind.OCCLUDE.value,
        PhaseKind.REVEAL.value,
        PhaseKind.LAND.value,
    ]


def test_a_hard_cut_gets_three_beats_and_no_occlude_phase() -> None:
    phases = build_phases(5, has_occluder=False)
    assert [p.description for p in phases] == [
        PhaseKind.ESTABLISH.value,
        PhaseKind.BUILD.value,
        PhaseKind.LAND.value,
    ]


def test_phase_descriptions_are_closed_vocabulary_too() -> None:
    for has_occluder in (True, False):
        for phase in build_phases(6, has_occluder=has_occluder):
            assert phase.description in {k.value for k in PhaseKind}


def test_a_nonpositive_duration_is_rejected() -> None:
    with pytest.raises(ValueError, match="duration_s must be positive"):
        build_phases(0, has_occluder=True)
