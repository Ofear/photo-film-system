"""Shared photo builders.

Deliberately shaped like the reference corpus rather than like the code: a dairy company's
celebration film, photos in a restaurant / production hall / office, milk cartons and white
visitor coats as the recurring objects, crowds of more than three people.
"""

from __future__ import annotations

import pytest

from pfs_contracts.domain import MINIMAX_H3, BeatGrid, PersonFacts, PhotoFacts
from pfs_contracts.fakes import FakeAudioAnalyzer


def person(descriptor: str, *, faces_visible: bool = True) -> PersonFacts:
    return PersonFacts(descriptor=descriptor, faces_visible=faces_visible)


def photo(
    photo_id: str,
    setting: str,
    *,
    people: tuple[str, ...] = (),
    objects: tuple[str, ...] = (),
) -> PhotoFacts:
    return PhotoFacts(
        photo_id=photo_id,
        setting=setting,
        people=tuple(person(p) for p in people),
        objects=objects,
    )


#: Objects chosen so several requirement families are satisfiable and variety has room to
#: rotate — a corpus that only ever supports cloth would make V7 trivially unsatisfiable and
#: the variety tests meaningless.
RICH_OBJECTS: tuple[str, ...] = (
    "white visitor coat",
    "cardboard milk carton",
    "doorway",
    "company logo sign",
    "stainless steel vat",
    "birthday cake",
    "overhead steam",
)


@pytest.fixture
def caps():
    return MINIMAX_H3


@pytest.fixture
def beat_grid(tmp_path) -> BeatGrid:
    """From the contracts fake, per docs/08 §1 rule 3 — never another section's code."""
    return FakeAudioAnalyzer().analyze(tmp_path / "track.mp3")


def reference_photos(n: int = 12) -> tuple[PhotoFacts, ...]:
    """`n` photos across three settings, shaped like a real curated set.

    Two colleagues recur through the whole film and two rotate per photo. That is what a
    curated corpus actually looks like — the human picked photos of *their* colleagues at
    *one* event — and it matters for planning: overlapping crowds mean most pairs are exempt
    from V8, which is what leaves the variety window free for device choice rather than for
    identity-safety compliance.
    """
    settings = ("restaurant", "production_hall", "office")
    recurring = ("man in grey basketball t-shirt", "woman in white coat")
    out = []
    for i in range(n):
        setting = settings[i % len(settings)]
        crowd = (*recurring, f"man with beard {i % 4}", f"woman in blue apron {i % 5}")
        out.append(photo(f"img{i:02d}", setting, people=crowd, objects=RICH_OBJECTS))
    return tuple(out)
