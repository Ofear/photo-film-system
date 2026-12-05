"""The three content matchers, called directly rather than through a spec or a frame."""

from __future__ import annotations

from pfs_contracts.domain.enums import Severity
from pfs_policy import (
    DEGRADING_PHRASES,
    RULE_NEVER_DEGRADE,
    PolicyPackSpec,
    content_ban_flags,
    dignity_flags,
    product_handling_flags,
)
from pfs_policy.lexicon import normalize_phrase


def test_content_ban_flags_name_the_ban_and_the_subject(pack: PolicyPackSpec) -> None:
    flags = content_ban_flags(pack, ["a plate of bacon"], subject_id="clip_01@1s")
    assert len(flags) == 1
    assert flags[0].rule_id == "PACK-CONTENT-BAN:non_kosher_food"
    assert flags[0].subject_id == "clip_01@1s"
    assert flags[0].severity is Severity.BLOCKING  # a ban the TENANT chose still stops


def test_content_ban_flags_can_fire_more_than_once(pack: PolicyPackSpec) -> None:
    flags = content_ban_flags(pack, ["bacon and a glass of wine"], subject_id="s")
    assert {f.rule_id for f in flags} == {
        "PACK-CONTENT-BAN:non_kosher_food",
        "PACK-CONTENT-BAN:alcohol",
    }


def test_content_ban_flags_are_empty_for_clean_text(pack: PolicyPackSpec) -> None:
    assert content_ban_flags(pack, ["cups of yogurt on a tray"], subject_id="s") == ()


def test_product_handling_flags_are_per_rule(pack: PolicyPackSpec) -> None:
    flags = product_handling_flags(
        pack, ["the carton is thrown across the room and spills"], subject_id="s"
    )
    assert {f.rule_id for f in flags} == {
        "PACK-PRODUCT-HANDLING:thrown",
        "PACK-PRODUCT-HANDLING:spilled",
    }


def test_product_handling_flags_ignore_required_verbs(pack: PolicyPackSpec) -> None:
    assert product_handling_flags(pack, ["the milk is poured, the cup raised"], subject_id="s") == ()


def test_a_pack_with_no_handling_rules_flags_nothing(civic_pack: PolicyPackSpec) -> None:
    assert product_handling_flags(civic_pack, ["the box is crushed"], subject_id="s") == ()


def test_dignity_flags_are_pack_independent() -> None:
    """No pack is consulted: this is the invariant, so it holds for every tenant."""
    flags = dignity_flags(["the new hire is humiliated by the group"], subject_id="s")
    assert len(flags) == 1
    assert flags[0].rule_id == RULE_NEVER_DEGRADE
    assert flags[0].overridable is True  # advisory since 2026-08-20: reported, not refused
    assert dignity_flags(["colleagues laughing together"], subject_id="s") == ()


def test_every_degrading_phrase_is_detectable() -> None:
    for phrase in DEGRADING_PHRASES:
        assert dignity_flags([f"a colleague {phrase} in the frame"], subject_id="s"), phrase


def test_normalize_phrase_strips_punctuation_without_padding() -> None:
    assert normalize_phrase("  Bacon-Cheeseburger! ") == "bacon cheeseburger"
