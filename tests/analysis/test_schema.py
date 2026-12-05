"""The normalizer is the section's safety belt: every provider quirk lands here."""

from __future__ import annotations

import pytest

from pfs_analysis.schema import (
    ANALYSIS_JSON_SCHEMA,
    MIN_TONE_CONFIDENCE,
    PersonDescription,
    PhotoAnalysis,
    normalize_analysis,
    parse_tone,
)
from pfs_contracts.domain.enums import EXCLUDING_TONES, Tone
from pfs_contracts.domain.values import PersonFacts


def test_json_schema_offers_exactly_the_contract_tones() -> None:
    """The provider chooses from the contract enum; "unclassified" is our verdict about the
    provider (tone=None), never a value it may return."""
    assert set(ANALYSIS_JSON_SCHEMA["properties"]["tone"]["enum"]) == {t.value for t in Tone}
    assert "unknown" not in ANALYSIS_JSON_SCHEMA["properties"]["tone"]["enum"]


def test_json_schema_asks_for_occasion_topics() -> None:
    """A `PolicyEngine` screens declared topics, so the schema has to ask for them — and has
    to say to tag them even when the photo looks festive."""
    described = ANALYSIS_JSON_SCHEMA["properties"]["topics"]["description"]
    for topic in ("memorial", "military_visit", "safety_drill", "sensitive_health_cause"):
        assert topic in described
    assert "festive" in described


def test_json_schema_requires_the_curation_critical_fields() -> None:
    required = set(ANALYSIS_JSON_SCHEMA["required"])
    assert {"tone", "faces_visible", "people_count", "quality_score"} <= required


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("celebratory", Tone.CELEBRATORY),
        ("Festive", Tone.CELEBRATORY),
        ("SOMBER", Tone.SOMBER),
        ("sombre", Tone.SOMBER),
        ("memorial", Tone.SOMBER),
        ("commemorative", Tone.CEREMONIAL),
        ("medical", Tone.CLINICAL),
        ("training", Tone.CLINICAL),
    ],
)
def test_parse_tone_maps_real_vlm_wording(text: str, expected: Tone) -> None:
    assert parse_tone(text) is expected


@pytest.mark.parametrize("value", ["reflective", "hard to tell", "", None, 3, ["somber"]])
def test_unrecognised_tone_is_none_not_neutral(value: object) -> None:
    """**Used to be justified as the section's most dangerous default**, on the grounds that
    NEUTRAL was permitted in a celebration film while `None` excluded.

    Since the 2026-08-20 reversal neither value excludes anything by itself, and the rule
    survives for a better reason: `None` means *we do not know* and NEUTRAL is a claim the model
    never made. A flag that says "we could not classify this" has to be true, or the user cannot
    act on it. Still must not raise — a surprising label costs a flag, never the film.
    """
    assert parse_tone(value) is None
    assert Tone.NEUTRAL not in EXCLUDING_TONES


def test_low_confidence_tone_is_downgraded_to_unclassified() -> None:
    """A tone the model is unsure of is not a tone. The downgrade is about not overstating what
    we know — it no longer decides anything on its own (`curation.py`)."""
    a = normalize_analysis(
        {"tone": "neutral", "tone_confidence": MIN_TONE_CONFIDENCE - 0.01},
        asset_id="image1",
        analyzer_id="v",
    )
    assert a.tone is None

    b = normalize_analysis(
        {"tone": "neutral", "tone_confidence": MIN_TONE_CONFIDENCE},
        asset_id="image1",
        analyzer_id="v",
    )
    assert b.tone is Tone.NEUTRAL


def test_missing_confidence_trusts_the_stated_tone() -> None:
    a = normalize_analysis({"tone": "celebratory"}, asset_id="i", analyzer_id="v")
    assert a.tone is Tone.CELEBRATORY
    assert a.tone_confidence == 1.0


def test_empty_response_normalizes_to_a_flagged_analysis() -> None:
    """**Used to be `..._to_an_excludable_analysis`**, asserting that a malformed response "must
    not produce an includable photo either". It must now produce exactly that: an includable
    photo whose row honestly says nothing was classified. A broken provider costs the user flags
    to read, not their photos."""
    a = normalize_analysis({}, asset_id="image42", analyzer_id="v")
    assert a.asset_id == "image42"
    assert a.tone is None
    assert a.quality_score == 0.0
    assert a.people == ()


def test_people_count_without_descriptors_gets_placeholders() -> None:
    """An empty people tuple reads to V4 as 'nobody visible' and switches off the
    anti-freeze rule. Placeholders keep the count honest."""
    a = normalize_analysis(
        {"people_count": 3, "faces_visible": True}, asset_id="image7", analyzer_id="v"
    )
    assert len(a.people) == 3
    assert all(p.faces_visible for p in a.people)
    assert len({p.descriptor for p in a.people}) == 3
    assert all(p.descriptor.startswith("image7 ") for p in a.people)


def test_descriptors_are_preferred_over_placeholders() -> None:
    a = normalize_analysis(
        {
            "people_count": 1,
            "faces_visible": True,
            "people": [{"descriptor": "man in grey basketball t-shirt", "faces_visible": True}],
        },
        asset_id="image53",
        analyzer_id="v",
    )
    assert a.people == (
        PersonDescription(descriptor="man in grey basketball t-shirt", faces_visible=True),
    )


def test_people_count_never_undercounts_described_people() -> None:
    a = normalize_analysis(
        {"people_count": 1, "people": [{"descriptor": "a", "faces_visible": True},
                                       {"descriptor": "b", "faces_visible": False}]},
        asset_id="i",
        analyzer_id="v",
    )
    assert a.people_count == 2
    assert a.faces_visible is True  # inferred from the described people


def test_string_fields_tolerate_a_bare_string_where_a_list_was_asked_for() -> None:
    a = normalize_analysis(
        {"objects": "milk carton", "on_image_text": None}, asset_id="i", analyzer_id="v"
    )
    assert a.objects == ("milk carton",)
    assert a.on_image_text == ()


def test_out_of_range_and_non_numeric_scores_are_clamped() -> None:
    a = normalize_analysis(
        {"quality_score": 5.0, "aesthetic_score": "not a number"}, asset_id="i", analyzer_id="v"
    )
    assert a.quality_score == 1.0
    assert a.aesthetic_score == 1.0  # falls back to quality, not to zero


def test_aesthetic_defaults_to_quality_when_absent() -> None:
    a = normalize_analysis({"quality_score": 0.6}, asset_id="i", analyzer_id="v")
    assert a.aesthetic_score == 0.6


def test_setting_and_activity_are_case_folded_for_comparison() -> None:
    """V2 compares settings by equality; 'Restaurant' != 'restaurant' would fabricate a
    setting change and demand an occluder that isn't needed."""
    a = normalize_analysis({"setting": " Restaurant "}, asset_id="i", analyzer_id="v")
    assert a.setting == "restaurant"


def test_analysis_is_immutable() -> None:
    a = normalize_analysis({"tone": "celebratory"}, asset_id="i", analyzer_id="v")
    with pytest.raises(Exception, match=r"frozen|immutable"):
        a.tone = Tone.NEUTRAL  # type: ignore[misc]


def test_to_photo_facts_carries_what_the_validators_read() -> None:
    a = normalize_analysis(
        {
            "setting": "restaurant",
            "objects": ["raised glasses"],
            "people": [
                {"descriptor": "woman in red blouse", "faces_visible": True},
                {"descriptor": "man with his back turned", "faces_visible": False},
            ],
        },
        asset_id="image53",
        analyzer_id="v",
    )
    facts = a.to_photo_facts()
    assert facts.photo_id == "image53"
    assert facts.setting == "restaurant"
    assert facts.objects == ("raised glasses",)
    assert [p.descriptor for p in facts.visible_people] == ["woman in red blouse"]


def test_to_photo_facts_carries_what_the_policy_engine_screens() -> None:
    """The protocol screens `PhotoFacts`. An engine that never receives the tone cannot enforce
    a tone rule a tenant asked for, so dropping any of these turns a tone-only exclusion into a
    keyword fallback — the false-negative class AC-G-08 forbids for a `CELEBRATION_FILM` pack."""
    a = normalize_analysis(
        {
            "setting": "courtyard",
            "activity": "wreath laying",
            "tone": "ceremonial",
            "topics": ["Memorial", "ceremony somber"],
            "on_image_text": ["1948-2026"],
        },
        asset_id="image140",
        analyzer_id="v",
    )
    facts = a.to_photo_facts()
    assert facts.tone is Tone.CEREMONIAL
    assert facts.caption == "wreath laying"
    assert facts.topics == ("memorial", "ceremony_somber")
    assert facts.text_in_image == ("1948-2026",)


def test_to_photo_facts_passes_an_unclassified_tone_through_as_none() -> None:
    """It must reach the engine as None — not as a placeholder tone the model never gave.

    **Used to read** "because that is the value the contract defines as 'exclude'". The value no
    longer excludes; it is still the value that means *unclassified*, and an engine that receives
    NEUTRAL instead cannot tell the user we were unsure."""
    a = normalize_analysis({"tone": "reflective"}, asset_id="image141", analyzer_id="v")
    assert a.to_photo_facts().tone is None


def test_topics_are_normalized_to_pack_ids() -> None:
    a = normalize_analysis(
        {"topics": ["Safety Drill", "MILITARY-VISIT", " medical "]}, asset_id="i", analyzer_id="v"
    )
    assert a.topics == ("safety_drill", "military_visit", "medical")


def test_topics_tolerate_a_bare_string() -> None:
    a = normalize_analysis({"topics": "memorial"}, asset_id="i", analyzer_id="v")
    assert a.topics == ("memorial",)


def test_missing_topics_are_empty_not_invented() -> None:
    assert normalize_analysis({}, asset_id="i", analyzer_id="v").topics == ()


def test_scores_outside_the_unit_range_are_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match=r"0\.0-1\.0"):
        PhotoAnalysis(asset_id="i", analyzer_id="v", quality_score=1.5)


def test_negative_people_count_is_rejected() -> None:
    with pytest.raises(ValueError, match=">= 0"):
        PhotoAnalysis(asset_id="i", analyzer_id="v", people_count=-1)


def test_text_and_objects_concatenates_both_searchable_fields() -> None:
    a = normalize_analysis(
        {"objects": ["cake"], "on_image_text": ["SHANA TOVA"]}, asset_id="i", analyzer_id="v"
    )
    assert a.text_and_objects == ("cake", "SHANA TOVA")


def test_visible_people_filters_on_faces() -> None:
    a = normalize_analysis(
        {"people": [{"descriptor": "a", "faces_visible": True},
                    {"descriptor": "b", "faces_visible": False}]},
        asset_id="i",
        analyzer_id="v",
    )
    assert [p.descriptor for p in a.visible_people] == ["a"]


def test_box_is_kept_when_well_formed_and_dropped_otherwise() -> None:
    good = normalize_analysis(
        {"people": [{"descriptor": "a", "faces_visible": True, "box": [0.1, 0.2, 0.3, 0.4]}]},
        asset_id="i",
        analyzer_id="v",
    )
    assert good.people[0].box == (0.1, 0.2, 0.3, 0.4)
    bad = normalize_analysis(
        {"people": [{"descriptor": "a", "faces_visible": True, "box": [0.1, 0.2]}]},
        asset_id="i",
        analyzer_id="v",
    )
    assert bad.people[0].box is None


def test_raw_response_is_retained_verbatim() -> None:
    """Re-classifying without re-calling the VLM is the difference between a cheap schema
    change and re-analysing the whole corpus."""
    raw = {"tone": "celebratory", "vendor_extra": {"nsfw": 0.01}}
    a = normalize_analysis(raw, asset_id="i", analyzer_id="v")
    assert a.raw == raw


def test_people_may_be_reported_as_bare_strings() -> None:
    a = normalize_analysis(
        {"faces_visible": True, "people": ["woman in red blouse"]}, asset_id="i", analyzer_id="v"
    )
    assert a.people[0].descriptor == "woman in red blouse"
    assert a.people[0].faces_visible is True


def test_person_description_converts_to_the_contract_type() -> None:
    """The descriptor is what the planner puts in a `PersonAction.who`, so it must survive
    the hop into the contract type unchanged."""
    p = PersonDescription(descriptor="man in grey basketball t-shirt", faces_visible=True)
    facts = p.to_person_facts()
    assert isinstance(facts, PersonFacts)
    assert facts.descriptor == "man in grey basketball t-shirt"
    assert facts.faces_visible is True
