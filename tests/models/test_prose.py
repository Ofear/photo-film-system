"""The three gates, and the camera vocabulary.

Every rejected phrasing quoted here is verbatim from a clip that cost real money.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import (
    Amplitude,
    BrightnessClass,
    CameraVerb,
    EntryMode,
    OccluderKind,
    Speed,
)
from pfs_contracts.domain.spec import Occluder, PersonAction
from pfs_contracts.domain.values import (
    CameraMove,
    ConstraintSet,
    PersonFacts,
    ResolvedFrameFacts,
)
from pfs_models import prose

# --------------------------------------------------------------------------- #
# Freeze gate — F1
# --------------------------------------------------------------------------- #


def test_the_one_sentence_that_caused_every_freeze_is_rejected() -> None:
    sent = (
        "The shot settles exactly into the composition, faces, clothing, props and lighting "
        "of the final reference image."
    )
    assert prose.find_freeze_phrase(sent) == "settles exactly into the composition"
    with pytest.raises(prose.ProseViolation, match="freeze phrase"):
        prose.self_check(sent)


def test_the_accepted_landing_passes_the_freeze_gate() -> None:
    """G1/G5's replacement: narrows into Picture 2 *while* everyone is still moving."""
    landing = prose.landing_sentence(
        [
            PersonAction(who="cups", action="still lowering"),
            PersonAction(who="shoulders", action="still shifting"),
            PersonAction(who="one", action="still laughing", covers_group=True),
        ]
    )
    assert prose.find_freeze_phrase(landing) is None
    assert "narrow into the composition of Picture 2 while everyone stays in motion" in landing
    assert landing.endswith("cups still lowering, shoulders still shifting, one still laughing.")


def test_group_clause_is_rendered_last() -> None:
    """Every reference prompt for a crowded photo named a few people, then covered the rest
    with one group clause so nobody was left without an action to hold."""
    items = prose.action_items(
        [
            PersonAction(who="everyone", action="keeps moving", covers_group=True),
            PersonAction(who="one", action="adjusting his hair"),
        ]
    )
    assert items == "one adjusting his hair, everyone keeps moving"


# --------------------------------------------------------------------------- #
# Speech gate — F10
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "offender",
    [
        "who closes his fingers around the stick and leans in mid-sentence with a broad grin",
        "he turns his head sharply to his left and calls out to colleagues somewhere off-frame",
        "a woman turns to answer someone behind her",
        "he keeps talking while the camera settles",
    ],
)
def test_speech_is_rejected_even_though_it_is_the_natural_phrasing(offender: str) -> None:
    """The last two are the important ones. They are `batch_walk.py:38` and `:41` — the prompt
    for clip 11b, which is **not** in the reject manifest and is referenced three times in
    `Dairyco-2026.kdenlive`: it shipped in the delivered film. So the gate now refuses a prompt
    that shipped, which is the correct outcome, not a false positive. Rule 2 is a platform
    invariant; it went unenforced only because nothing was checking.
    """
    with pytest.raises(prose.ProseViolation, match="banned speech verb"):
        prose.self_check(offender)


def test_the_clause_that_forbids_speech_does_not_trip_its_own_gate() -> None:
    """"Nobody speaks and no mouth forms words" necessarily contains "speaks". Stripping the
    sanctioned negations is what lets the gate run on real output at all."""
    prose.self_check(f"He laughs and raises his cup. {prose.NO_SPEECH} {prose.NO_SPEECH_AUDIO}")
    assert prose.find_freeze_phrase(prose.NO_SPEECH) is None


def test_stripping_negations_does_not_open_a_hole() -> None:
    with pytest.raises(prose.ProseViolation, match="banned speech verb"):
        prose.self_check(f"{prose.NO_SPEECH} He then says something to his colleague.")


def test_an_eyeline_is_recognised_as_camera_motivation() -> None:
    assert prose.is_eyeline("lowers his raised thumb and turns to look off to the right")
    assert not prose.is_eyeline("pats the horse's neck")


# --------------------------------------------------------------------------- #
# Blend gate — F3, F6
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "offender",
    [
        "daylight blooms across the lens and washes the frame pale",
        "as it travels the light brightens into a sunlit restaurant",
        "the world transforms around the camera",
        "the sky it arrives at is continuously and physically connected to the sky it started in",
        "with no seam, no join and no sudden change of sky at any moment",
    ],
)
def test_asking_for_an_outcome_instead_of_a_mechanism_is_rejected(offender: str) -> None:
    """F6's meta-lesson: "no seam" is a requirement, not an instruction. Every fix in the
    reference project supplied a physical process instead."""
    assert prose.find_blend_phrase(offender) is not None
    with pytest.raises(prose.ProseViolation, match="blend phrase"):
        prose.self_check(offender)


# --------------------------------------------------------------------------- #
# Occluders
# --------------------------------------------------------------------------- #


def _occluder(kind: OccluderKind, entry: EntryMode, brightness: BrightnessClass) -> Occluder:
    return Occluder(
        kind=kind, source_object="a white visitor coat", entry=entry, brightness_class=brightness
    )


@pytest.mark.parametrize("kind", [OccluderKind.PARTICLE, OccluderKind.LIGHT])
def test_particles_and_light_get_no_prose_at_all(kind: OccluderKind) -> None:
    """V1 rejects both at Gate B. A compiler that would happily render them anyway is a
    second, silent path back to the confetti dissolve (clip 12) and the light bloom (16)."""
    with pytest.raises(prose.ProseViolation, match="cannot hide a scene change"):
        prose.occluder_sentences(
            _occluder(kind, EntryMode.FROM_FRAME_EDGE, BrightnessClass.BRIGHT),
            effect_budget_s=1.0,
        )


def test_coverage_and_no_hold_are_stated_together_but_separately() -> None:
    """F2 collapsed the two into one clause and caused two cross-dissolves. They are
    independent axes: cover completely, but keep moving."""
    sentences = prose.occluder_sentences(
        _occluder(OccluderKind.CLOTH, EntryMode.FROM_FRAME_EDGE, BrightnessClass.BRIGHT),
        effect_budget_s=1.0,
    )
    text = " ".join(sentences)
    assert "completely fills the entire frame with no background visible at all" in text
    assert "still moving and never holding still for a moment" in text
    assert "The change happens entirely while the white visitor coat fills the lens." in text


def test_a_dark_occluder_carries_the_dead_hold_mitigation() -> None:
    """16b's doorframe worked but produced 0.67s of fully black. The mitigation is the clause
    that made it shippable: the next scene is already in view as the edge clears."""
    text = " ".join(
        prose.occluder_sentences(
            _occluder(
                OccluderKind.ARCHITECTURAL_EDGE, EntryMode.NATIVE_TO_SCENE, BrightnessClass.DARK
            ),
            effect_budget_s=1.0,
        )
    )
    assert prose.DARK_OCCLUDER_MITIGATION in text


def test_a_bright_occluder_does_not() -> None:
    text = " ".join(
        prose.occluder_sentences(
            _occluder(OccluderKind.CLOTH, EntryMode.FROM_FRAME_EDGE, BrightnessClass.BRIGHT),
            effect_budget_s=1.0,
        )
    )
    assert prose.DARK_OCCLUDER_MITIGATION not in text


# --------------------------------------------------------------------------- #
# Camera vocabulary
# --------------------------------------------------------------------------- #


def test_moves_are_english_never_stacked_labels() -> None:
    move = CameraMove(verb=CameraVerb.PUSH_IN, amplitude=Amplitude.SMALL, speed=Speed.SLOW)
    assert prose.move_phrase(move) == "pushes in slowly with small amplitude"
    assert "PUSH_IN" not in prose.move_phrase(move)


def test_whip_pan_takes_its_direction_from_the_note_and_omits_amplitude() -> None:
    move = CameraMove(
        verb=CameraVerb.WHIP_PAN,
        amplitude=Amplitude.LARGE,
        speed=Speed.VERY_FAST,
        note="whip to the left",
    )
    assert prose.move_phrase(move) == "whips hard to the left at very high speed"


def test_sequential_and_simultaneous_moves_read_differently() -> None:
    """22c's accepted rise was one combined move, not two — splitting it is a different shot."""
    together = prose.camera_sentence(
        [
            CameraMove(verb=CameraVerb.PEDESTAL_UP, ordinal=0),
            CameraMove(verb=CameraVerb.TILT_UP, ordinal=0),
        ],
        motivated_by_eyeline=False,
    )
    assert "together in one smooth continuous move that never stops and never reverses" in together

    sequence = prose.camera_sentence(
        [
            CameraMove(verb=CameraVerb.PUSH_IN, ordinal=0),
            CameraMove(verb=CameraVerb.PULL_OUT, ordinal=1),
        ],
        motivated_by_eyeline=False,
    )
    assert ", then pulls out" in sequence
    assert "together" not in sequence


def test_eyeline_motivation_changes_the_lead() -> None:
    moves = [CameraMove(verb=CameraVerb.WHIP_PAN, speed=Speed.VERY_FAST)]
    assert prose.camera_sentence(moves, motivated_by_eyeline=True).startswith(
        "Following his look the camera"
    )
    assert prose.camera_sentence(moves, motivated_by_eyeline=False).startswith("The camera")


# --------------------------------------------------------------------------- #
# Props, text, constraints
# --------------------------------------------------------------------------- #


def test_a_frame_edge_prop_is_never_claimed_to_be_already_present() -> None:
    """Clip 19 asserted a milk carton on the table and got no milk pour at all, twice: the
    model used the water carafe that really was there."""
    from pfs_contracts.domain.values import Prop

    sentence = prose.prop_sentence(
        Prop(
            description="a blue-and-white checkered Dairyco milk carton",
            entry=EntryMode.FROM_FRAME_EDGE,
            is_brand_product=True,
        )
    )
    assert sentence.startswith("A hand reaches in from the left edge of frame holding")
    assert "held carefully and with pride" in sentence
    assert "nothing is spilled or dropped" in sentence


def test_latin_on_image_text_is_capitalised_and_hebrew_is_left_alone() -> None:
    """CAPITALS render; lowercase scrambled a bib into an invented number."""
    assert prose.caps_latin_quoted("a bib printed with 'dairyco rehovot'") == (
        "a bib printed with 'DAIRYCO REHOVOT'"
    )
    assert prose.caps_latin_quoted("the Hebrew text 'מחלבת רחובות'") == (
        "the Hebrew text 'מחלבת רחובות'"
    )


def test_a_possessive_apostrophe_does_not_upper_case_the_prose_after_it() -> None:
    """English possessives use the same character as a quote, so naive pairing matched from
    "the runner's" to the next real quote and shouted a whole clause at the model."""
    text = "the runner's shoes strike the asphalt, and his bib reads 'dairyco' and 'rehovot'"
    assert prose.caps_latin_quoted(text) == (
        "the runner's shoes strike the asphalt, and his bib reads 'DAIRYCO' and 'REHOVOT'"
    )


def test_end_card_suppresses_the_no_freeze_clause() -> None:
    """A frozen final second is CORRECT on an end card (AC-G-05). Do not fix it."""
    clauses = prose.constraint_clauses(ConstraintSet(), suppress_no_freeze=True)
    assert prose.NO_FREEZE not in clauses
    assert prose.NO_DISSOLVE in clauses


def test_unknown_content_bans_are_dropped_not_guessed() -> None:
    """A ban with no prose is a ban the model never hears; inventing a sentence for an
    unrecognised tenant string would be worse — it would look enforced and not be."""
    clauses = prose.constraint_clauses(
        ConstraintSet(policy_bans=("non_kosher_food", "some_future_ban")),
        suppress_no_freeze=False,
    )
    assert any("non-kosher" in c for c in clauses)
    assert not any("some_future_ban" in c for c in clauses)


# --------------------------------------------------------------------------- #
# The resolved opening — fix 2 of `a-chained-clip-can-never-be-compiled`
# --------------------------------------------------------------------------- #


def test_the_resolved_opening_names_people_first_then_objects() -> None:
    """People first because they are what a viewer tracks across a join, and the clause is read
    by the model as "what is already on screen"."""
    clause = prose.resolved_opening_clause(
        ResolvedFrameFacts(
            people=(PersonFacts(descriptor="man in grey basketball t-shirt", faces_visible=True),),
            objects_visible=("wooden table", "a steel tank"),
        )
    )
    assert clause == "the man in grey basketball t-shirt, the wooden table and the steel tank"


def test_a_face_that_is_not_visible_is_said_to_be_not_visible() -> None:
    """`CLAUDE.md` rule 1. Naming a person without saying the face is absent is an invitation to
    supply one, and the resolved frame is the only evidence of what is actually there."""
    clause = prose.resolved_opening_clause(
        ResolvedFrameFacts(
            people=(
                PersonFacts(descriptor="a woman in a red coat", faces_visible=False),
                PersonFacts(descriptor="man in a dark jacket", faces_visible=True),
            )
        )
    )
    assert clause == (
        "the woman in a red coat whose face is not visible and the man in a dark jacket"
    )
    # No comma before "whose": with one, the list reads as three items instead of two.
    assert ", whose face" not in clause


def test_a_frame_with_nothing_nameable_still_produces_a_clause() -> None:
    """A full occluder covering the lens is a real and correct frame. Returning "" would leave
    `prev_clip_ending` empty and re-trip `_require_resolved_opening`, which is the whole failure
    this function removes; inventing a surface would be a fabrication."""
    assert prose.resolved_opening_clause(ResolvedFrameFacts()) == prose.NOTHING_NAMEABLE


def test_facts_from_the_source_photo_are_refused() -> None:
    """V11 in prose form. 19b's opening was written from the original photo and H3 landed a man
    holding a wooden plaque that was never in it."""
    with pytest.raises(prose.ProseViolation, match="source_photo"):
        prose.resolved_opening_clause(ResolvedFrameFacts(source="source_photo"))


def test_a_descriptor_carrying_a_speech_stem_is_refused() -> None:
    """The strings are a VISION PROVIDER's output, not ours, and they are pasted into a paid
    prompt. `self_check` scans the finished prompt with `allow_negations=True`, so a descriptor
    like this would walk straight through the one gate meant to catch it."""
    with pytest.raises(prose.ProseViolation, match="speech stem"):
        prose.resolved_opening_clause(
            ResolvedFrameFacts(
                people=(
                    PersonFacts(descriptor="man speaking into a microphone", faces_visible=True),
                )
            )
        )


def test_a_visible_object_carrying_a_blend_phrase_is_refused() -> None:
    """"dissolves into" is ordinary English for describing a frame and a transition-killer in a
    prompt. The gate has to run on the fragment, not only on the finished sentence."""
    with pytest.raises(prose.ProseViolation, match="blend phrase"):
        prose.resolved_opening_clause(
            ResolvedFrameFacts(objects_visible=("a wall that dissolves into the next room",))
        )


def test_a_freeze_phrase_in_a_fact_is_refused() -> None:
    """F1 came from one sentence. It must not re-enter through a frame description."""
    with pytest.raises(prose.ProseViolation, match="freeze phrase"):
        prose.resolved_opening_clause(
            ResolvedFrameFacts(objects_visible=("a shape that settles exactly into the frame",))
        )


def test_one_item_gets_no_conjunction() -> None:
    clause = prose.resolved_opening_clause(ResolvedFrameFacts(objects_visible=("the doorway",)))
    assert clause == "the doorway"
