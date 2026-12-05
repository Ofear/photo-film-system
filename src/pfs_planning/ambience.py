"""Choosing WHICH ambience a clip sits in.

The split, which S4 argued for and won: the planner picks the `AmbienceKind`, the compiler decides
how it is worded. Ambience follows from the two photos — a production hall does not sound like a
restaurant — and it is a creative choice a human should be able to review at Gate B. Leaving the
planner silent would put the decision inside the layer that is only supposed to render one, and
make it invisible at the gate.

`PhotoFacts.setting` is free text from a vision model, so this is keyword resolution rather than a
lookup. Order matters: the most specific match wins, because "production hall" must not be caught
by the generic "hall" rule.

**An unrecognised setting resolves to `None`, and `None` means no ambience sentence** — not a
guessed one. Inventing "a busy restaurant interior" for a photo we could not place is the same
class of error as the phantom wooden plaque in clip 19b: a detail the model will then render.
Gate B shows `soundscape_kind`, so an unset one is a blank a human can fill rather than a wrong
answer they have to notice.
"""

from __future__ import annotations

from pfs_contracts.domain.enums import AmbienceKind

#: Ordered most-specific first. Each entry is (substring, kind).
_RULES: tuple[tuple[str, AmbienceKind], ...] = (
    # Specific compounds before their generic components.
    ("production_hall", AmbienceKind.INDUSTRIAL_YARD),
    ("production hall", AmbienceKind.INDUSTRIAL_YARD),
    ("factory", AmbienceKind.INDUSTRIAL_YARD),
    ("warehouse", AmbienceKind.INDUSTRIAL_YARD),
    ("plant", AmbienceKind.INDUSTRIAL_YARD),
    ("dairy", AmbienceKind.INDUSTRIAL_YARD),
    ("loading", AmbienceKind.INDUSTRIAL_YARD),
    # `courtyard` CONTAINS `yard`, so it has to be resolved before the bare-yard rule below or a
    # garden courtyard comes out sounding like a loading bay. Found by running the real corpus
    # settings through this table rather than by reading it.
    ("courtyard", AmbienceKind.OUTDOOR_NATURE),
    ("yard", AmbienceKind.INDUSTRIAL_YARD),
    ("break_room", AmbienceKind.BREAK_ROOM),
    ("break room", AmbienceKind.BREAK_ROOM),
    ("breakroom", AmbienceKind.BREAK_ROOM),
    ("buffet", AmbienceKind.PARTY_INDOOR),
    ("party", AmbienceKind.PARTY_INDOOR),
    ("celebration", AmbienceKind.PARTY_INDOOR),
    ("restaurant", AmbienceKind.DINING),
    ("canteen", AmbienceKind.DINING),
    ("cafeteria", AmbienceKind.DINING),
    ("dining", AmbienceKind.DINING),
    ("cafe", AmbienceKind.DINING),
    ("kitchen", AmbienceKind.KITCHEN_COUNTER),
    ("counter", AmbienceKind.KITCHEN_COUNTER),
    ("entrance", AmbienceKind.HALL_ROOM_TONE),
    ("lobby", AmbienceKind.HALL_ROOM_TONE),
    ("foyer", AmbienceKind.HALL_ROOM_TONE),
    ("corridor", AmbienceKind.HALL_ROOM_TONE),
    ("hall", AmbienceKind.HALL_ROOM_TONE),
    ("office", AmbienceKind.HALL_ROOM_TONE),
    ("meeting", AmbienceKind.HALL_ROOM_TONE),
    ("training", AmbienceKind.HALL_ROOM_TONE),
    ("road", AmbienceKind.OPEN_ROAD),
    ("street", AmbienceKind.OPEN_ROAD),
    ("asphalt", AmbienceKind.OPEN_ROAD),
    ("running", AmbienceKind.OPEN_ROAD),
    ("garden", AmbienceKind.OUTDOOR_NATURE),
    ("field", AmbienceKind.OUTDOOR_NATURE),
    ("park", AmbienceKind.OUTDOOR_NATURE),
    ("grass", AmbienceKind.OUTDOOR_NATURE),
    ("outdoor", AmbienceKind.OUTDOOR_NATURE),
    ("sky", AmbienceKind.SKY_AIR),
    ("aerial", AmbienceKind.SKY_AIR),
    ("cloud", AmbienceKind.SKY_AIR),
)


def resolve_ambience(*settings: str) -> AmbienceKind | None:
    """The ambience for a clip spanning `settings` (normally the from- and to-photo).

    The FIRST setting that resolves wins, because a clip opens in the outgoing scene and the
    ambience has to be continuous with the clip before it — the reference film's audible seams all
    came from ambience changing at a splice, not mid-shot.
    """
    for setting in settings:
        kind = _resolve_one(setting)
        if kind is not None:
            return kind
    return None


def _resolve_one(setting: str) -> AmbienceKind | None:
    text = setting.strip().lower()
    if not text:
        return None
    for needle, kind in _RULES:
        if needle in text:
            return kind
    return None
