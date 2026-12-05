"""Segment boundaries — the output all downstream parallelism depends on."""

from __future__ import annotations

import pytest

from pfs_planning.segments import (
    MAX_CLIPS_PER_SEGMENT,
    BoundaryKind,
    longest_segment,
    place_boundaries,
    segment_of_clip,
)


def test_a_short_film_is_one_segment() -> None:
    segments = place_boundaries(4)
    assert len(segments) == 1
    assert segments[0].clip_ordinals == (0, 1, 2, 3)
    assert segments[0].boundary_kind is BoundaryKind.CHAIN_START


def test_no_clips_means_no_segments() -> None:
    assert place_boundaries(0) == ()


def test_segments_partition_every_clip_exactly_once() -> None:
    segments = place_boundaries(23, hard_cut_clips=[7], section_start_clips=[3, 12, 18])
    seen = [c for s in segments for c in s.clip_ordinals]
    assert seen == list(range(23))


def test_a_hard_cut_clip_opens_a_segment_and_the_kind_records_why() -> None:
    """A clip that is itself a deliberate discontinuity has nothing to chain from."""
    segments = place_boundaries(8, hard_cut_clips=[4])
    starts = {s.first_clip: s.boundary_kind for s in segments}
    assert starts[4] is BoundaryKind.HARD_CUT
    assert starts[0] is BoundaryKind.CHAIN_START


def test_a_musical_section_boundary_is_a_chain_start() -> None:
    """The reference film's own boundaries were the bumper cut and the cut-to-black at 0:36 —
    places the music had already changed."""
    segments = place_boundaries(8, section_start_clips=[3])
    assert [s.first_clip for s in segments] == [0, 3]
    assert all(s.boundary_kind is BoundaryKind.CHAIN_START for s in segments)


def test_a_hard_cut_wins_over_a_section_at_the_same_clip() -> None:
    segments = place_boundaries(8, hard_cut_clips=[4], section_start_clips=[4])
    assert len(segments) == 2
    assert segments[1].boundary_kind is BoundaryKind.HARD_CUT


def test_a_boundary_at_clip_zero_is_dropped() -> None:
    """The first clip starts the first segment by definition; recording it as a boundary
    would double-count it."""
    assert len(place_boundaries(5, hard_cut_clips=[0], section_start_clips=[0])) == 1


def test_a_boundary_past_the_end_is_dropped() -> None:
    assert len(place_boundaries(5, section_start_clips=[5, 9])) == 1


def test_the_length_cap_splits_a_long_run() -> None:
    segments = place_boundaries(23, max_clips_per_segment=6)
    assert [s.length for s in segments] == [6, 6, 6, 5]
    assert longest_segment(segments) == 6


def test_a_mechanical_split_is_placed_as_late_as_the_cap_allows() -> None:
    """Every split costs a join (~11.65 instead of ~3), so a run of 7 loses one join at clip
    6 rather than two by being halved."""
    segments = place_boundaries(7, max_clips_per_segment=6)
    assert [s.clip_ordinals for s in segments] == [(0, 1, 2, 3, 4, 5), (6,)]


def test_a_mechanical_split_is_a_chain_start_not_a_hard_cut() -> None:
    segments = place_boundaries(12, max_clips_per_segment=6)
    assert all(s.boundary_kind is BoundaryKind.CHAIN_START for s in segments)


def test_natural_boundaries_are_respected_before_the_cap_applies() -> None:
    segments = place_boundaries(12, hard_cut_clips=[5], max_clips_per_segment=6)
    assert [s.clip_ordinals for s in segments] == [
        (0, 1, 2, 3, 4),
        (5, 6, 7, 8, 9, 10),
        (11,),
    ]


def test_the_reference_split_cuts_wall_clock_about_fourfold() -> None:
    """23 clips into 4-5 segments is the split measured to cut generation wall-clock ~4x."""
    segments = place_boundaries(23, max_clips_per_segment=MAX_CLIPS_PER_SEGMENT)
    assert 4 <= len(segments) <= 5
    assert 23 / longest_segment(segments) >= 3.5


def test_segment_of_clip_finds_the_owner() -> None:
    segments = place_boundaries(10, hard_cut_clips=[4])
    assert segment_of_clip(segments, 0).ordinal == 0
    assert segment_of_clip(segments, 4).ordinal == 1
    with pytest.raises(KeyError):
        segment_of_clip(segments, 99)


def test_longest_segment_of_nothing_is_zero() -> None:
    assert longest_segment([]) == 0


def test_ordinals_are_sequential() -> None:
    segments = place_boundaries(20, hard_cut_clips=[3, 11], section_start_clips=[7])
    assert [s.ordinal for s in segments] == list(range(len(segments)))


def test_invalid_inputs_are_rejected() -> None:
    with pytest.raises(ValueError, match="must not be negative"):
        place_boundaries(-1)
    with pytest.raises(ValueError, match="max_clips_per_segment"):
        place_boundaries(5, max_clips_per_segment=0)


def test_a_cap_of_one_makes_every_clip_its_own_segment() -> None:
    segments = place_boundaries(4, max_clips_per_segment=1)
    assert [s.clip_ordinals for s in segments] == [(0,), (1,), (2,), (3,)]
