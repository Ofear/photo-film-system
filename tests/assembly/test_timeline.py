"""The shared-frame trim and the cut arithmetic. No ffmpeg, no corpus — pure.

These are the tests that decide whether the delivered film has 1-frame stalls, so they are
written as arithmetic rather than as pixels: a stall is an off-by-one, and an off-by-one is
provable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pfs_assembly.timeline import (
    ClipInput,
    Item,
    MusicBed,
    Timeline,
    TimelineError,
    describe,
    plan_timeline,
    timeline_from_cuts,
)
from pfs_contracts.domain import ClipRole
from pfs_contracts.domain.values import ClipCut


def clip(name: str, frames: int = 158, **kwargs) -> ClipInput:
    return ClipInput(source=Path(f"/gen/{name}.mp4"), n_frames=frames, **kwargs)


def test_a_chained_clip_loses_exactly_one_head_frame() -> None:
    timeline = plan_timeline([clip("a", 100), clip("b", 100, chained=True)])
    first, second = timeline.items
    assert first.src_in == 0
    assert first.length == 100
    # The duplicated anchor frame is B's frame 0, so B starts at 1 and is one frame shorter.
    assert second.src_in == 1
    assert second.length == 99
    assert second.shared_frame_trim == 1
    assert timeline.total_frames == 199


def test_an_unchained_clip_keeps_every_frame() -> None:
    timeline = plan_timeline([clip("a", 100), clip("b", 100, chained=False)])
    assert [i.src_in for i in timeline.items] == [0, 0]
    assert timeline.total_frames == 200


def test_a_hard_cut_is_never_trimmed_even_when_flagged_chained() -> None:
    """A deliberate discontinuity shares no anchor frame, so trimming it drops real content.

    Same reasoning as QC suppressing the join metric on a hard cut (`docs/04 §3`): the rule is
    about a duplicated frame, and a hard cut has none to duplicate.
    """
    timeline = plan_timeline(
        [clip("a", 100), clip("b", 100, chained=True, role=ClipRole.HARD_CUT)]
    )
    assert timeline.items[1].src_in == 0
    assert timeline.items[1].shared_frame_trim == 0


def test_the_trim_can_be_switched_off_wholesale() -> None:
    timeline = plan_timeline(
        [clip("a", 100), clip("b", 100, chained=True)], trim_shared_frame=False
    )
    assert timeline.total_frames == 200


def test_an_end_cards_frozen_tail_survives_a_freeze_driven_tail_trim() -> None:
    """`docs/01 §8`: end cards may legitimately be frozen. A tail trim derived from a freeze
    measurement must not reach one, or every film loses its logo card."""
    end_card = clip("card", 120, role=ClipRole.END_CARD, tail_trim=40)
    body = clip("body", 120, tail_trim=40)
    timeline = plan_timeline([body, end_card])
    assert timeline.items[0].length == 80, "a body clip's tail trim applies"
    assert timeline.items[1].length == 120, "an end card's does not"


def test_trimming_more_frames_than_exist_is_an_error_not_a_zero_length_item() -> None:
    with pytest.raises(TimelineError, match="leaves nothing"):
        plan_timeline([clip("a", 1, chained=True, extra_head_trim=1)])


def test_cut_frames_are_the_item_boundaries_and_exclude_the_films_start() -> None:
    timeline = plan_timeline([clip("a", 100), clip("b", 50), clip("c", 25)])
    assert timeline.starts == (0, 100, 150)
    assert timeline.cut_frames == (100, 150)
    assert timeline.total_frames == 175
    assert timeline.cut_seconds == (100 / 24, 150 / 24)


def test_duration_is_frames_over_fps_not_a_sum_of_rounded_seconds() -> None:
    """Twenty-three items of 158 frames is 151.4583s. Summing 6.583s twenty-three times gives
    151.409 — 1.2 frames of drift, which is how a film ends up a frame short of its plan."""
    timeline = plan_timeline([clip(f"c{i}", 158) for i in range(23)])
    assert timeline.total_frames == 23 * 158
    assert timeline.duration_s == pytest.approx(3634 / 24, abs=1e-9)


def test_frame_to_source_maps_a_film_frame_back_to_the_clip_it_came_from() -> None:
    timeline = plan_timeline([clip("a", 100), clip("b", 100, chained=True)])
    item, src = timeline.frame_to_source(0)
    assert item.name == "a.mp4" and src == 0
    item, src = timeline.frame_to_source(99)
    assert item.name == "a.mp4" and src == 99
    item, src = timeline.frame_to_source(100)
    assert item.name == "b.mp4" and src == 1, "the first frame of B is its source frame 1"
    with pytest.raises(TimelineError):
        timeline.frame_to_source(timeline.total_frames)


def test_a_timeline_needs_items_and_a_positive_rate() -> None:
    with pytest.raises(TimelineError):
        Timeline(items=())
    with pytest.raises(TimelineError):
        Timeline(items=(Item(source=Path("x.mp4"), length=10),), fps=0)
    with pytest.raises(TimelineError):
        Item(source=Path("x.mp4"), length=0)
    with pytest.raises(TimelineError):
        Item(source=Path("x.mp4"), src_in=-1, length=5)


def test_music_carries_its_own_start_frame() -> None:
    """The reference film starts its song at frame 730, not at zero. A bed that always starts at
    the film's start is a different film."""
    bed = MusicBed(source=Path("/music/song.mp3"), start_frame=730)
    timeline = plan_timeline([clip("a", 4215)], music=bed)
    assert timeline.music is not None
    assert timeline.music.start_frame == 730
    assert timeline.with_music(None).music is None
    with pytest.raises(TimelineError):
        MusicBed(source=Path("x.mp3"), start_frame=-1)


def test_describe_reports_the_numbers_the_report_quotes() -> None:
    timeline = plan_timeline([clip("a", 100), clip("b", 100, chained=True)])
    text = describe(timeline)
    assert "199 frames" in text
    assert "1 cuts" in text
    assert "trim=1" in text


# --------------------------------------------------------------------------- ClipCut adapter


def test_a_cut_list_converts_to_the_same_arithmetic_as_a_timeline() -> None:
    """`FilmAssembler.assemble_cuts` is a thin adapter, and this is what "thin" has to mean: the
    cut list's `src_in` and `length` become the timeline's, unchanged."""
    timeline = timeline_from_cuts(
        [
            ClipCut(source=Path("/gen/a.mp4"), src_in=0, length=158),
            ClipCut(source=Path("/gen/b.mp4"), src_in=1, length=191),
            ClipCut(source=Path("/gen/card.png"), length=335, is_still=True),
        ],
        fps=24,
    )
    assert [(i.src_in, i.length) for i in timeline.items] == [(0, 158), (1, 191), (0, 335)]
    assert timeline.cut_frames == (158, 349)
    assert timeline.total_frames == 684
    assert timeline.items[2].is_still


def test_a_length_of_none_means_to_the_end_of_the_source() -> None:
    """Resolved through an injected counter, so the fast tier does not decode. The default
    resolver decodes and counts on purpose — a header-derived count is right most of the time,
    which is what makes it dangerous for the one number AC-M1-08 is about."""
    timeline = timeline_from_cuts(
        [ClipCut(source=Path("/gen/a.mp4"), src_in=2, length=None)],
        fps=24,
        resolve_length=lambda _: 100,
    )
    assert timeline.items[0].src_in == 2
    assert timeline.items[0].length == 98, "the trimmed head is not counted twice"


def test_a_still_without_a_length_is_an_error_not_a_one_frame_end_card() -> None:
    with pytest.raises(TimelineError, match="needs an explicit length"):
        timeline_from_cuts(
            [ClipCut(source=Path("/gen/card.png"), is_still=True)],
            fps=24,
            resolve_length=lambda _: 100,
        )


def test_an_empty_cut_list_is_refused() -> None:
    with pytest.raises(TimelineError, match="no cuts"):
        timeline_from_cuts([], fps=24)


def test_a_cut_lists_trim_is_not_reported_as_a_shared_frame_trim() -> None:
    """`src_in > 0` on a cut list is the caller's trim, whatever its reason. Recording it as
    `shared_frame_trim` would claim to know why, and the assembly report distinguishes "we removed
    a duplicated anchor" from "the editor chose frame 70"."""
    timeline = timeline_from_cuts(
        [ClipCut(source=Path("/gen/a.mp4"), src_in=70, length=109)], fps=24
    )
    assert timeline.items[0].src_in == 70
    assert timeline.items[0].shared_frame_trim == 0
