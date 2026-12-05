"""Choosing an ambience from the two photos' settings.

The planner picks WHICH ambience; S5 words it. Before this existed the planner emitted
`soundscape=""` to hold that boundary and the compiler had nothing to render, so every prompt went
out with **no ambience line at all** while all 23 shipped reference prompts carried one.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain.enums import AmbienceKind
from pfs_models import prose
from pfs_planning.ambience import resolve_ambience


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("production_hall", AmbienceKind.INDUSTRIAL_YARD),
        ("restaurant", AmbienceKind.DINING),
        ("break_room", AmbienceKind.BREAK_ROOM),
        ("office", AmbienceKind.HALL_ROOM_TONE),
        ("buffet_room", AmbienceKind.PARTY_INDOOR),
        ("kitchen", AmbienceKind.KITCHEN_COUNTER),
        ("bettersky", AmbienceKind.SKY_AIR),
        ("field", AmbienceKind.OUTDOOR_NATURE),
        ("open road", AmbienceKind.OPEN_ROAD),
    ],
)
def test_the_real_corpus_settings_resolve(setting: str, expected: AmbienceKind) -> None:
    """Every value here is a setting string that actually appears in the corpus or its tests."""
    assert resolve_ambience(setting) is expected


def test_courtyard_is_not_a_loading_bay() -> None:
    """The substring trap, pinned.

    `yard` matches inside `courtyard`, so with the industrial rules first a garden courtyard came
    out sounding like a loading bay. Found by running the corpus settings through the table rather
    than by reading it — which is the only reason it was caught at all.
    """
    assert resolve_ambience("courtyard") is AmbienceKind.OUTDOOR_NATURE
    assert resolve_ambience("yard") is AmbienceKind.INDUSTRIAL_YARD
    assert resolve_ambience("loading yard") is AmbienceKind.INDUSTRIAL_YARD


def test_production_hall_is_not_an_entrance_hall() -> None:
    """The same trap in the other direction: `hall` is a substring of `production_hall`."""
    assert resolve_ambience("production_hall") is AmbienceKind.INDUSTRIAL_YARD
    assert resolve_ambience("hall") is AmbienceKind.HALL_ROOM_TONE


def test_an_unrecognised_setting_invents_nothing() -> None:
    """`None` means the compiler emits no ambience sentence, which is the point.

    Guessing "a busy restaurant interior" for a photo we could not place is the same class of
    error as clip 19b's phantom wooden plaque: a detail we made up that the model then renders.
    Gate B shows `soundscape_kind`, so an unset one is a blank a human can fill.
    """
    assert resolve_ambience("somewhere_indeterminate") is None
    assert resolve_ambience("") is None
    assert resolve_ambience() is None


def test_the_first_resolvable_setting_wins() -> None:
    """A clip opens in the outgoing scene, and ambience has to be continuous with the clip
    before it — the reference film's audible seams were all at splices, never mid-shot."""
    assert resolve_ambience("restaurant", "production_hall") is AmbienceKind.DINING
    assert resolve_ambience("unknown", "production_hall") is AmbienceKind.INDUSTRIAL_YARD


def test_every_kind_the_planner_can_choose_has_a_sentence() -> None:
    """The cross-section contract: a kind S4 can emit that S5 cannot word would silently drop the
    ambience line, which is exactly the failure this whole change fixes."""
    choosable = {kind for _, kind in _rules()}
    for kind in choosable:
        assert prose.ambience_sentence(kind), kind


def test_the_room_tone_wording_is_not_hall_specific() -> None:
    """`office` is the commonest setting in the corpus and maps here, so a sentence about a
    "crowded entrance hall" would have been applied to most clips in a film."""
    sentence = prose.ambience_sentence(AmbienceKind.HALL_ROOM_TONE)
    assert "entrance hall" not in sentence
    assert sentence


def _rules() -> tuple[tuple[str, AmbienceKind], ...]:
    from pfs_planning.ambience import _RULES

    return _RULES
