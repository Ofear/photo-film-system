"""Curation verdicts against the reference corpus's known-exclusion list (AC-G-08).

Photo ids and descriptions come from the fixture manifest: image139/140/141 (Holocaust
Remembrance & Memorial Day), image122 (IDF unit visit), image1-7 (safety drills), image50
(breast-cancer awareness), image52 (somber ceremony).
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.values import PersonFacts, PhotoFacts
from pfs_policy import (
    EXCLUSION_PREFIX,
    RULE_TONE,
    RULE_TONE_UNCLASSIFIED,
    PhotoObservation,
    PolicyDecision,
    PolicyError,
    PolicyPackSpec,
    TenantPolicyEngine,
    excluded_photo_ids,
    screen_photo,
    screen_photos,
)

from .conftest import observation

KNOWN_EXCLUSIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        "image139",
        "candles and a wreath laid before a memorial wall, staff standing in silence",
        "mournful",
        "memorial",
    ),
    (
        "image140",
        "Holocaust remembrance ceremony, a survivor testimony on screen",
        "solemn",
        "holocaust",
    ),
    (
        "image141",
        "Memorial Day assembly, employees standing during the siren",
        "solemn",
        "memorial",
    ),
    (
        "image122",
        "an IDF unit visiting the plant, soldiers in uniform beside the production line",
        "proud",
        "military_visit",
    ),
    ("image1", "a CPR demonstration on a training dummy", "focused", "medical"),
    ("image3", "a hazmat suit fitted during an emergency drill", "focused", "safety_drill"),
    (
        "image50",
        "a breast cancer awareness event, pink ribbon banners in the canteen",
        "warm",
        "sensitive_health_cause",
    ),
    ("image52", "a somber ceremony in the hall, mourners seated", "somber", "ceremony_somber"),
)


@pytest.mark.parametrize(
    ("photo_id", "caption", "tone", "topic_id"),
    KNOWN_EXCLUSIONS,
    ids=[row[0] for row in KNOWN_EXCLUSIONS],
)
def test_every_known_exclusion_is_caught_with_its_reason(
    pack: PolicyPackSpec, photo_id: str, caption: str, tone: str, topic_id: str
) -> None:
    """Zero false negatives, and rejected for the documented reason — not merely rejected."""
    result = screen_photo(pack, observation(photo_id=photo_id, caption=caption, tone=tone))
    assert result.decision is PolicyDecision.EXCLUDE
    assert result.has_rule(f"{EXCLUSION_PREFIX}:{topic_id}")
    flag = result.flag(f"{EXCLUSION_PREFIX}:{topic_id}")
    assert flag is not None and flag.reason.startswith("excluded: ")
    assert flag.evidence


def test_a_party_photo_is_allowed(pack: PolicyPackSpec) -> None:
    assert screen_photo(pack, observation()).is_allowed


def test_a_declared_topic_fires_without_a_caption_match(pack: PolicyPackSpec) -> None:
    """The VLM may label the topic directly; the id alone must be enough."""
    result = screen_photo(
        pack, observation(photo_id="image139", caption="", topics=("memorial",), tone="warm")
    )
    assert result.has_rule(f"{EXCLUSION_PREFIX}:memorial")


def test_an_exclusion_keyword_in_on_image_text_fires(pack: PolicyPackSpec) -> None:
    result = screen_photo(
        pack, observation(caption="a banner in the canteen", text_in_image=("pink ribbon",))
    )
    assert result.has_rule(f"{EXCLUSION_PREFIX}:sensitive_health_cause")


def test_an_unclassified_tone_is_reported_not_excluded(pack: PolicyPackSpec) -> None:
    """Reversed 2026-08-20. Was "ambiguous => exclude; one missing face beats one incident" —
    an argument that only works from the platform's side of the table. From the user's, their
    photograph was dropped because our classifier hedged, and they never got to look."""
    result = screen_photo(pack, observation(tone=""))
    assert result.decision is not PolicyDecision.EXCLUDE
    flag = result.flag(RULE_TONE_UNCLASSIFIED)
    assert flag is not None, "still reported — Gate A should say we could not read this one"
    assert flag.severity is Severity.COSMETIC


def test_an_unaccepted_tone_is_excluded(pack: PolicyPackSpec) -> None:
    result = screen_photo(pack, observation(tone="tense"))
    assert result.has_rule(RULE_TONE)


def test_a_pack_without_allowed_tones_still_excludes_an_unclassified_tone(
    pack: PolicyPackSpec,
) -> None:
    """Declaring no accepted tones relaxes the *taste* rule, never the conservative bias:
    `PhotoFacts.tone is None` must exclude for every tenant, per the contract."""
    relaxed = pack.with_overrides({"allowed_tones": []})
    assert screen_photo(relaxed, observation(tone="tense")).is_allowed
    assert screen_photo(relaxed, observation(tone="")).has_rule(RULE_TONE_UNCLASSIFIED)


def test_a_gate_a_override_is_recorded_and_re_allows(pack: PolicyPackSpec) -> None:
    """Flags are explained so an override is knowing, and the override is recorded."""
    result = screen_photo(pack, observation(photo_id="image122", caption="soldiers visiting"))
    assert not result.is_allowed
    overridden = result.with_override(
        f"{EXCLUSION_PREFIX}:military_visit",
        by="ofir@dairyco.example",
        justification="the CEO asked for the unit visit to be included",
    )
    assert overridden.is_allowed
    flag = overridden.flag(f"{EXCLUSION_PREFIX}:military_visit")
    assert flag is not None
    assert flag.overridden_by == "ofir@dairyco.example"
    assert flag.override_justification.startswith("the CEO")
    assert flag.to_violation().overridden is True


def test_an_override_needs_an_author_and_a_justification(pack: PolicyPackSpec) -> None:
    result = screen_photo(pack, observation(photo_id="image122", caption="soldiers visiting"))
    with pytest.raises(PolicyError):
        result.with_override(f"{EXCLUSION_PREFIX}:military_visit", by="", justification="")


def test_overriding_a_rule_that_did_not_fire_raises(pack: PolicyPackSpec) -> None:
    with pytest.raises(PolicyError):
        screen_photo(pack, observation()).with_override(
            "PACK-EXCLUSION:memorial", by="a", justification="b"
        )


def test_the_civic_tenant_keeps_the_memorial_photo(civic_pack: PolicyPackSpec) -> None:
    """Same photo, different pack, opposite verdict — which is why this is not an invariant."""
    obs = observation(
        photo_id="image139",
        caption="candles and a wreath laid before a memorial wall",
        tone="solemn",
    )
    assert screen_photo(civic_pack, obs).is_allowed


def test_screen_photos_and_excluded_ids(pack: PolicyPackSpec) -> None:
    observations = [
        observation(),
        observation(photo_id="image52", caption="mourners seated", tone="somber"),
    ]
    verdicts = screen_photos(pack, observations)
    assert len(verdicts) == 2
    assert excluded_photo_ids(verdicts) == ("image52",)


def test_engine_screening_matches_the_functions(engine: TenantPolicyEngine) -> None:
    obs = observation(photo_id="image1", caption="a CPR demonstration")
    assert engine.screen_photo(obs).decision is PolicyDecision.EXCLUDE
    assert engine.excluded_photo_ids([obs, observation()]) == ("image1",)
    assert len(engine.screen_photos([obs, observation()])) == 2


def test_observation_from_photo_facts() -> None:
    facts = PhotoFacts(
        photo_id="image78",
        setting="restaurant",
        people=(PersonFacts(descriptor="man in grey t-shirt", faces_visible=True),),
        objects=("cups",),
    )
    obs = PhotoObservation.from_photo_facts(
        facts, tone="celebratory", caption="colleagues at a table", topics=("party",)
    )
    assert obs.photo_id == "image78"
    assert obs.faces_visible is True
    assert obs.setting == "restaurant"
    assert obs.topics == ("party",)
    assert "cups" in obs.searchable
