"""Fabricated speech arriving from the *analysis* side.

The leak these tests close is not V6's. V6 scans `PersonAction.action`, which S4 draws from a
closed vocabulary. What reaches the model unchecked is the text S4 copies verbatim out of
`PhotoFacts`:

    pfs_planning/actions.py:137   PersonAction(who=descriptor, ...)   <- our descriptor
    pfs_models/prose.py:507       f"{a.who} {a.action}"               <- into the prompt
    pfs_planning/planner.py:187   Prop(description=source_object)     <- our object name
    pfs_models/prose.py:456       arrivals[...].format(object=...)    <- into the prompt

So `descriptor: "woman answering the phone"` ships a speech verb to the API with nothing in
between to stop it. `SPEECH_STEMS` was rewritten because a bare infinitive shipped in
clip_11b; this is the same failure entering through the vision model's word choice.
"""

from __future__ import annotations

import pytest

from pfs_analysis.schema import normalize_analysis
from pfs_analysis.speech import (
    FALLBACK_DESCRIPTOR,
    cap_words,
    prompt_safe_descriptors,
    prompt_safe_objects,
    scan,
    speech_free,
    speech_hit,
)
from pfs_contracts.validation.banned_verbs import find_banned_verb
from pfs_contracts.validation.rules import MAX_DESCRIPTOR_WORDS

#: Real shapes a VLM produces. Each contains a stem the pre-stem list would have missed in at
#: least one inflection.
LEAKY_DESCRIPTORS = [
    "woman answering the phone",
    "man in grey t-shirt talking to a colleague",
    "woman who turns to answer someone behind her",
    "supervisor explaining the line to two visitors",
    "man mid-sentence at the head of the table",
    "colleague whispering to the woman in red",
    "man calling out across the hall",
]


@pytest.mark.parametrize("text", LEAKY_DESCRIPTORS)
def test_the_scanner_catches_what_a_vlm_actually_writes(text: str) -> None:
    assert speech_hit(text) is not None


@pytest.mark.parametrize("text", LEAKY_DESCRIPTORS)
def test_the_trimmed_text_is_speech_free(text: str) -> None:
    """The property that matters: whatever comes out must pass the contract's own scanner,
    because what comes out is what reaches the model."""
    assert find_banned_verb(speech_free(text)) is None


def test_trimming_keeps_the_visual_part() -> None:
    """"man in grey t-shirt" is what the compiler wanted anyway."""
    assert speech_free("man in grey t-shirt talking to a colleague") == "man in grey t-shirt"
    assert speech_free("woman in red blouse who explains the process") == "woman in red blouse"


def test_dangling_function_words_are_removed() -> None:
    assert speech_free("man in grey t-shirt who talks") == "man in grey t-shirt"
    assert speech_free("woman in yellow dress, and she asks a question") == "woman in yellow dress"


def test_a_clean_descriptor_is_untouched() -> None:
    assert speech_free("man in grey basketball t-shirt") == "man in grey basketball t-shirt"


def test_a_descriptor_that_is_only_speech_trims_to_nothing() -> None:
    assert speech_free("whispering to someone off-frame") == ""


def test_trimming_never_substitutes_a_claim() -> None:
    """Cutting removes an assertion; splicing in "laughing" would invent a fact about a real
    person. `suggest_replacement` returns a repair hint for a human, not a usable phrase."""
    trimmed = speech_free("man in grey t-shirt talking to a colleague")
    assert trimmed in "man in grey t-shirt talking to a colleague"
    assert "laughing" not in trimmed


def test_descriptors_stay_distinct_after_trimming() -> None:
    """V4 counts DISTINCT descriptors and V8 compares descriptor sets, so a collision would
    under-count visible people and switch the anti-freeze rule off."""
    out = prompt_safe_descriptors(
        ["man in white coat talking to a visitor", "man in white coat answering a question"]
    )
    assert len(set(out)) == 2
    assert out[0] == "man in white coat"
    assert out[1] == "another man in white coat"


def test_many_collisions_still_resolve() -> None:
    out = prompt_safe_descriptors(["man in white coat who speaks"] * 6)
    assert len(set(out)) == 6
    assert all(find_banned_verb(d) is None for d in out)


def test_a_wholly_verbal_descriptor_falls_back_rather_than_vanishing() -> None:
    """An empty descriptor would read to V4 as "nobody visible"."""
    out = prompt_safe_descriptors(["whispering to someone", "woman in red blouse"])
    assert out[0] == FALLBACK_DESCRIPTOR
    assert out[1] == "woman in red blouse"


def test_objects_that_are_only_speech_are_dropped() -> None:
    """An object surviving only as a verb is one S4 must not pick as an occluder, and absence
    is how it declines to."""
    assert prompt_safe_objects(["milk carton", "answering machine", "white coat"]) == (
        "milk carton",
        "white coat",
    )


def test_scan_reports_field_and_verb() -> None:
    flags = scan(
        {
            "descriptor": ("woman answering the phone", "man in grey t-shirt"),
            "activity": ("standing",),
        }
    )
    assert flags == ("descriptor:answer",)


def test_scan_is_empty_for_clean_text() -> None:
    assert scan({"activity": ("raising glasses",), "objects": ("milk carton",)}) == ()


# -- integration with the analysis row ----------------------------------------- #


def _leaky():
    return normalize_analysis(
        {
            "setting": "restaurant",
            "activity": "explaining the menu to colleagues",
            "tone": "celebratory",
            "objects": ["raised glasses", "answering machine"],
            "people": [
                {"descriptor": "woman answering the phone", "faces_visible": True},
                {"descriptor": "man in grey t-shirt", "faces_visible": True},
            ],
        },
        asset_id="image53",
        analyzer_id="v",
    )


def test_the_stored_row_keeps_the_vlm_wording() -> None:
    """`asset_analysis` is evidence. A normalizer that edited descriptions would make the
    ledger a work of fiction."""
    a = _leaky()
    assert a.people[0].descriptor == "woman answering the phone"
    assert a.activity == "explaining the menu to colleagues"
    assert "answering machine" in a.objects


def test_the_row_records_every_hit() -> None:
    assert set(_leaky().speech_flags) == {
        "activity:explain",
        "descriptor:answer",
        "objects:answer",
    }


def test_a_clean_row_carries_no_flags() -> None:
    a = normalize_analysis(
        {"activity": "raising glasses", "objects": ["milk carton"], "tone": "celebratory"},
        asset_id="i",
        analyzer_id="v",
    )
    assert a.speech_flags == ()


def test_nothing_speech_bearing_crosses_into_photo_facts() -> None:
    """The one assertion that actually protects the film: every string S4 may copy into a
    spec passes the contract's scanner."""
    facts = _leaky().to_photo_facts()
    for text in (facts.caption, *facts.objects, *(p.descriptor for p in facts.people)):
        assert find_banned_verb(text) is None, text


def test_photo_facts_keeps_the_people_and_their_faces() -> None:
    facts = _leaky().to_photo_facts()
    assert len(facts.people) == 2
    assert [p.faces_visible for p in facts.people] == [True, True]
    assert facts.people[0].descriptor == "woman"


def test_transcribed_text_is_flagged_but_not_edited() -> None:
    """`on_image_text` is a transcription, and it does not reach `who` or `source_object`.
    Editing it would falsify what the sign said for no gain; flagging it tells S5 to keep the
    no-text constraint on."""
    a = normalize_analysis(
        {"on_image_text": ["ASK ME ANYTHING"], "tone": "celebratory"},
        asset_id="i",
        analyzer_id="v",
    )
    assert a.speech_flags == ("on_image_text:ask",)
    assert a.to_photo_facts().text_in_image == ("ASK ME ANYTHING",)


def test_scanning_is_strict_not_prompt_mode() -> None:
    """A finished prompt is scanned with `allow_negations=True` so its own no-speech clause
    isn't reported. These are fragments, so the sanctioned-negation exemption must NOT
    apply — a descriptor reading "nobody speaks" is a VLM malfunction worth flagging."""
    assert speech_hit("nobody speaks") is not None
    assert find_banned_verb("nobody speaks", allow_negations=True) is None


# -- V12: the other thing S4 emits without authoring --------------------------- #


def test_long_descriptors_are_capped_to_v12s_limit() -> None:
    """V12 caps `who` and `source_object` at 8 words as the only symptom of "S4 started
    writing prose". S4 copies both out of `PhotoFacts`, so a wordy VLM would raise a prose
    violation against the planner for wording it never chose."""
    long_one = "man in the grey basketball t-shirt standing beside the second stainless tank"
    assert len(long_one.split()) > MAX_DESCRIPTOR_WORDS
    capped = cap_words(long_one)
    assert len(capped.split()) == MAX_DESCRIPTOR_WORDS
    assert capped == "man in the grey basketball t-shirt standing beside"


def test_capping_keeps_the_head() -> None:
    """Discriminating attributes come early: colour and garment before position."""
    assert cap_words("woman in red blouse", limit=3) == "woman in red"


def test_a_short_descriptor_is_untouched_by_capping() -> None:
    assert cap_words("man in grey basketball t-shirt") == "man in grey basketball t-shirt"


def test_photo_facts_never_exceeds_the_v12_caps() -> None:
    a = normalize_analysis(
        {
            "activity": "pouring milk into a tall glass beside the second stainless tank slowly",
            "objects": ["a very long stainless steel milk tank standing at the end of the line"],
            "people": [
                {
                    "descriptor": "man in the grey basketball t-shirt standing by the second tank",
                    "faces_visible": True,
                }
            ],
        },
        asset_id="i",
        analyzer_id="v",
    )
    facts = a.to_photo_facts()
    for text in (facts.caption, *facts.objects, *(p.descriptor for p in facts.people)):
        assert len(text.split()) <= MAX_DESCRIPTOR_WORDS, text


def test_capping_cannot_collapse_two_people_into_one() -> None:
    """Capping is a second way to create a collision, and V4 counts distinct descriptors."""
    out = prompt_safe_descriptors(
        [
            "man in grey basketball t-shirt beside the first tank",
            "man in grey basketball t-shirt beside the second tank",
        ]
    )
    assert len(set(out)) == 2
