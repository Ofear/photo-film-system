"""The policy port. S11 owns the rules; these tests pin the *shape* and the matching."""

from __future__ import annotations

import pytest

from pfs_analysis.policy_port import (
    CONTENT_BAN_TERMS,
    TOPIC_TERMS,
    NullPolicyEngine,
    PolicyEngine,
    PolicyFlag,
    TopicPolicyEngine,
    flag_excludes,
)
from pfs_analysis.schema import normalize_analysis
from pfs_contracts.conformance import PolicyEngineConformance
from pfs_contracts.domain.enums import Severity
from pfs_contracts.domain.policy import (
    CELEBRATION_FILM,
    BRAND_DAIRY,
    ContentBan,
    ExclusionTopic,
    PolicyPack,
)

from .corpus import RAW_CORPUS


def _facts(asset_id: str):
    """Engines screen `PhotoFacts`, which is what the analysis stage hands them."""
    return normalize_analysis(
        RAW_CORPUS[asset_id], asset_id=asset_id, analyzer_id="fake"
    ).to_photo_facts()


def _made(**raw: object):
    return normalize_analysis(raw, asset_id="x", analyzer_id="v").to_photo_facts()


class TestTopicPolicyEngineConformance(PolicyEngineConformance):
    """The stand-in against the contract's own suite.

    An `xfail(strict=True)` override used to live here: the contract's conformance suite still
    required `tone=None` to auto-exclude, S3 does not own that file, so it filed
    `docs/ccr/unclassified-tone-must-not-exclude.md` and marked the inherited case expected-to-fail
    rather than editing across the boundary. Exactly right.

    S1 has since landed it, and the override is deleted. Worth noting how nearly it rotted: the
    contract case was *renamed* as part of the fix, so the override's `super()` call started
    raising AttributeError — which is still a failure, so the strict xfail stayed satisfied and
    would never have XPASSed. The reminder S3 built in was defeated by a rename, not by the fix
    working. If you leave an xfail pointing at another package's test, pin the behaviour, not the
    method name.
    """


def test_the_stand_in_satisfies_the_contract_protocol() -> None:
    assert isinstance(TopicPolicyEngine(), PolicyEngine)


def test_the_null_engine_is_shape_compatible_and_says_nothing() -> None:
    """It answers the protocol so curation can be tested with policy stubbed out entirely —
    which is how the corpus tests separate the pack's exclusions from curation's own. It reports
    nothing at all, including no unclassified-tone flag, which is what still distinguishes it
    from the stand-in."""
    assert isinstance(NullPolicyEngine(), PolicyEngine)
    assert NullPolicyEngine().evaluate_photo(_made()) == ()


def test_an_unclassified_tone_is_reported_but_does_not_exclude() -> None:
    """**Used to assert** `flag_excludes(flags[0])` — the flag was BLOCKING and `auto_excluded`,
    because `docs/05 §2.1` required an unclassified photo to be excluded.

    Reversed 2026-08-20: our model being unsure about a user's photo is not grounds to drop it.
    The detector and the sentence are unchanged — only the verdict is, which is exactly what
    "keep every detector, keep every flag" means in practice.
    """
    flags = TopicPolicyEngine().evaluate_photo(_made(setting="restaurant"))
    assert [f.rule_id for f in flags] == ["tone_unclassified"]
    assert flags[0].reason == "the tone of this photo could not be classified"
    assert flags[0].severity is Severity.COSMETIC
    assert flags[0].auto_excluded is False
    assert not flag_excludes(flags[0])


def test_engine_reports_the_pack_it_enforced() -> None:
    assert TopicPolicyEngine(pack=BRAND_DAIRY).pack_id == "dairyco-brand"


def test_every_preset_topic_has_vocabulary() -> None:
    """A topic in the pack with no terms is a silent hole: the pack looks configured and
    matches nothing.

    Reads `CELEBRATION_FILM` rather than `PolicyPack()`, which now lists nothing — a loop over an
    empty tuple passes without checking anything, and a test that cannot fail is worse than none.
    """
    assert CELEBRATION_FILM.exclusion_topics
    for topic in CELEBRATION_FILM.exclusion_topics:
        assert TOPIC_TERMS.get(topic), f"exclusion topic {topic!r} has no terms"


def test_a_bare_pack_asks_for_nothing_at_all() -> None:
    """The default is now genuinely empty, so the stand-in has nothing to enforce. Only the
    (non-excluding) unclassified-tone flag can come back."""
    engine = TopicPolicyEngine(pack=PolicyPack())
    for asset_id in ("image139", "image140", "image122", "image1", "image50", "image52"):
        assert engine.evaluate_photo(_facts(asset_id)) == (), asset_id


def test_every_pack_content_ban_has_vocabulary() -> None:
    for ban in BRAND_DAIRY.content_bans:
        assert CONTENT_BAN_TERMS.get(ban), f"content ban {ban!r} has no terms"


@pytest.mark.parametrize(
    ("asset_id", "topic"),
    [
        ("image139", "memorial"),
        ("image140", "memorial"),
        ("image141", "remembrance"),
        ("image122", "military_visit"),
        ("image1", "medical"),
        ("image2", "safety_drill"),
        ("image3", "safety_drill"),
        ("image4", "safety_drill"),
        ("image5", "medical"),
        ("image6", "medical"),
        ("image7", "safety_drill"),
        ("image50", "sensitive_health_cause"),
        ("image52", "ceremony_somber"),
    ],
)
def test_each_exclusion_class_is_flagged_with_its_topic(asset_id: str, topic: str) -> None:
    flags = TopicPolicyEngine().evaluate_photo(_facts(asset_id))
    assert f"exclusion_topic:{topic}" in {f.rule_id for f in flags}


def test_flags_are_blocking_and_auto_excluding() -> None:
    flag = TopicPolicyEngine().evaluate_photo(_facts("image139"))[0]
    assert flag.severity is Severity.BLOCKING
    assert flag.auto_excluded is True
    assert flag_excludes(flag) is True


def test_the_reason_names_what_was_seen() -> None:
    """Gate A shows this string. 'excluded by policy' is not something a user can act on."""
    flag = TopicPolicyEngine().evaluate_photo(_facts("image122"))[0]
    assert "military visit" in flag.reason
    assert "soldier" in flag.reason


def test_an_overridden_flag_no_longer_excludes_but_is_retained() -> None:
    flag = PolicyFlag(
        rule_id="exclusion_topic:memorial",
        severity=Severity.BLOCKING,
        reason="r",
        overridden_by="user-7",
    )
    assert flag_excludes(flag) is False
    assert flag.overridden_by == "user-7"


def test_a_non_blocking_flag_does_not_exclude() -> None:
    flag = PolicyFlag(rule_id="c", severity=Severity.COSMETIC, reason="minor")
    assert flag_excludes(flag) is False


@pytest.mark.parametrize(
    "asset_id",
    ["image53", "image34", "image65", "image113", "image78", "image20", "image147", "image107"],
)
def test_party_photos_are_not_flagged(asset_id: str) -> None:
    assert TopicPolicyEngine().evaluate_photo(_facts(asset_id)) == ()


def test_matching_is_word_level_not_character_level() -> None:
    """'drill' must catch 'cpr drill' and 'cpr drills' but not 'drilled a hole' — the same
    mistake AC-C-03c documents on the validator side."""
    engine = TopicPolicyEngine()
    plural = _made(setting="yard", activity="running drills", tone="neutral")
    assert engine.evaluate_photo(plural)

    inflected = _made(setting="workshop", activity="drilled a mounting hole", tone="neutral")
    assert engine.evaluate_photo(inflected) == ()


def test_on_image_text_is_searched() -> None:
    """The banner is often the only evidence: the people in an awareness-day photo look
    exactly like the people in a party photo."""
    a = _made(
        setting="lawn",
        activity="walking",
        tone="celebratory",
        on_image_text=["BREAST CANCER AWARENESS WALK 2026"],
    )
    assert TopicPolicyEngine().evaluate_photo(a)


def test_a_declared_topic_is_searched_too() -> None:
    """The fallback works from either direction: a VLM that tagged the occasion but described
    it blandly is still caught."""
    a = _made(setting="hall", activity="standing", tone="celebratory", topics=["memorial"])
    assert TopicPolicyEngine().evaluate_photo(a)


def test_people_descriptors_are_searched() -> None:
    a = _made(
        setting="office",
        activity="standing together",
        tone="celebratory",
        people=[{"descriptor": "soldier in olive uniform", "faces_visible": True}],
    )
    assert TopicPolicyEngine().evaluate_photo(a)


def test_content_bans_are_flagged_separately_from_topics() -> None:
    a = _made(
        setting="restaurant",
        activity="eating",
        tone="celebratory",
        objects=["cheeseburger", "bottle of wine"],
    )
    rule_ids = {f.rule_id for f in TopicPolicyEngine().evaluate_photo(a)}
    assert rule_ids == {"content_ban:non_kosher_food", "content_ban:alcohol"}


def test_a_pack_without_a_ban_does_not_enforce_it() -> None:
    """Content bans are tenant policy, not a platform invariant."""
    a = _made(setting="bar", activity="toasting", tone="celebratory", objects=["beer"])
    assert TopicPolicyEngine(pack=PolicyPack()).evaluate_photo(a) == ()
    assert TopicPolicyEngine(pack=BRAND_DAIRY).evaluate_photo(a)


def test_null_engine_approves_everything() -> None:
    assert NullPolicyEngine().evaluate_photo(_facts("image139")) == ()


# -- the richer pack types (ExclusionTopic / ContentBan) ------------------------ #


def test_a_bare_topic_id_still_works() -> None:
    """Keeping the string form valid is what made the contract change additive; the fallback
    lexicon is where detection lives for an id-only topic."""
    engine = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=("memorial",)))
    assert engine.evaluate_photo(_facts("image139"))


def test_pack_keywords_are_added_to_the_fallback_not_substituted_for_it() -> None:
    """A tenant listing keywords means "also these". Reading it as a replacement would
    silently narrow an exclusion the moment a pack gained a lexicon."""
    topic = ExclusionTopic(id="memorial", keywords=("yahrzeit plaque",))
    engine = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=(topic,)))
    assert engine.evaluate_photo(_facts("image139"))  # caught by the fallback term
    supplied_only = _made(
        setting="lobby", activity="standing", tone="neutral", objects=["yahrzeit plaque"]
    )
    assert engine.evaluate_photo(supplied_only)  # caught by the pack's own term


def test_the_packs_reason_is_used_verbatim_with_the_evidence_appended() -> None:
    """Gate A shows this string, and the contract puts `reason` on the topic so no section
    composes the sentence itself. Evidence still travels: an override is only knowing if the
    user can see what triggered it."""
    topic = ExclusionTopic(
        id="memorial",
        reason="excluded because this looks like a remembrance ceremony",
        keywords=("wreath",),
    )
    engine = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=(topic,)))
    flag = engine.evaluate_photo(_facts("image140"))[0]
    assert flag.reason.startswith("excluded because this looks like a remembrance ceremony")
    assert "wreath" in flag.reason


def test_a_topic_tone_fires_without_any_keyword() -> None:
    """`ceremony_somber` is a TONE-only exclusion. Requiring a keyword as well would make it
    depend on the fallback lexicon, which is the false-negative class AC-G-08 forbids."""
    topic = ExclusionTopic(id="ceremony_somber", tones=("ceremonial",), keywords=())
    engine = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=(topic,)))
    bland = _made(setting="hall", activity="standing", tone="ceremonial")
    flag = engine.evaluate_photo(bland)[0]
    assert flag.rule_id == "exclusion_topic:ceremony_somber"
    assert "tone ceremonial" in flag.reason


def test_a_topic_tone_does_not_fire_on_a_permitted_tone() -> None:
    topic = ExclusionTopic(id="ceremony_somber", tones=("ceremonial",))
    engine = TopicPolicyEngine(pack=PolicyPack(exclusion_topics=(topic,)))
    assert engine.evaluate_photo(_made(setting="lawn", activity="dancing", tone="celebratory")) == ()


def test_a_content_ban_combination_catches_the_cheeseburger() -> None:
    """Meat plus dairy is non-kosher while neither half is banned alone — which an id cannot
    express, so the combination is the only way `non_kosher_food` is enforceable at all."""
    ban = ContentBan(
        id="non_kosher_food",
        reason="excluded: meat and dairy together are not kosher",
        combinations=(("beef patty", "cheese slice"),),
    )
    engine = TopicPolicyEngine(pack=PolicyPack(content_bans=(ban,)))

    both = _made(setting="restaurant", activity="eating", tone="celebratory",
                 objects=["beef patty", "cheese slice", "bun"])
    flag = engine.evaluate_photo(both)[0]
    assert flag.rule_id == "content_ban:non_kosher_food"
    assert "beef patty + cheese slice" in flag.reason

    dairy_only = _made(setting="restaurant", activity="eating", tone="celebratory",
                       objects=["cheese slice", "bun"])
    assert engine.evaluate_photo(dairy_only) == ()


def test_a_ban_phrase_and_a_combination_can_both_be_reported() -> None:
    ban = ContentBan(id="alcohol", phrases=("prosecco",), combinations=(("empty", "glasses"),))
    engine = TopicPolicyEngine(pack=PolicyPack(content_bans=(ban,)))
    facts = _made(setting="bar", activity="toasting", tone="celebratory",
                  objects=["prosecco", "empty", "glasses"])
    reason = engine.evaluate_photo(facts)[0].reason
    assert "prosecco" in reason
    assert "empty + glasses" in reason


def test_richer_topics_still_pass_conformance() -> None:
    """The suite must hold for a pack expressed either way."""
    pack = PolicyPack(
        exclusion_topics=(ExclusionTopic(id="memorial", keywords=("wreath",), tones=("somber",)),)
    )
    engine = TopicPolicyEngine(pack=pack)
    assert engine.evaluate_photo(_made(setting="hall"))  # unclassified tone still *reported*
    assert engine.evaluate_photo(_made(setting="hall", activity="dancing", tone="celebratory")) == ()
