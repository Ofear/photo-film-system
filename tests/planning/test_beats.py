"""Beat grid, duration quantization, and section boundaries."""

from __future__ import annotations

import pytest

from pfs_contracts.domain import MINIMAX_H3, BeatGrid, Capabilities
from pfs_contracts.fakes import FakeAudioAnalyzer
from pfs_planning.beats import (
    DEFAULT_SECONDS_PER_CLIP,
    analyze_track,
    beat_seconds,
    plan_durations,
    quantize_duration,
    section_boundary_clips,
    snap_to_beat,
)


def test_analyze_track_goes_through_the_contracts_fake(tmp_path) -> None:
    grid = analyze_track(FakeAudioAnalyzer(bpm=90.0), tmp_path / "track.mp3")
    assert isinstance(grid, BeatGrid)
    assert grid.bpm == 90.0


def test_beat_seconds() -> None:
    assert beat_seconds(BeatGrid(bpm=120.0)) == 0.5
    assert beat_seconds(BeatGrid(bpm=60.0)) == 1.0


def test_beat_seconds_rejects_a_dead_track() -> None:
    with pytest.raises(ValueError, match="bpm must be positive"):
        beat_seconds(BeatGrid(bpm=0.0))


def test_snap_to_beat_rounds_to_the_nearest_beat() -> None:
    grid = BeatGrid(bpm=120.0)  # 0.5s per beat
    assert snap_to_beat(4.8, grid) == 5.0
    assert snap_to_beat(4.6, grid) == 4.5


def test_snap_to_beat_never_returns_zero() -> None:
    assert snap_to_beat(0.01, BeatGrid(bpm=120.0)) == 0.5


def test_snap_to_beat_can_snap_to_a_bar() -> None:
    grid = BeatGrid(bpm=120.0)
    assert snap_to_beat(7.0, grid, beats=4) == 8.0


# --- quantization is read from Capabilities, never hardcoded ------------- #


def test_quantize_clamps_to_the_models_range() -> None:
    assert quantize_duration(2.0, MINIMAX_H3) == 4  # H3's floor
    assert quantize_duration(99.0, MINIMAX_H3) == 15  # H3's ceiling
    assert quantize_duration(6.4, MINIMAX_H3) == 6


def test_quantize_always_returns_an_integer() -> None:
    """TransitionSpec.duration_s is an int, so a model that permits fractional durations
    still gets an integer — the extra freedom would have nowhere to live."""
    fractional = MINIMAX_H3.model_copy(update={"duration_integer_only": False})
    value = quantize_duration(6.5, fractional)
    assert isinstance(value, int)


def test_quantize_adapts_to_a_different_vendor() -> None:
    """A planner that hardcodes 4-15 is welded to one vendor (docs/02 §1)."""
    other = Capabilities(
        first_frame=True,
        last_frame=True,
        resolutions=("1080P",),
        duration_range=(2, 6),
        price_per_second={"1080P": 0.05},
    )
    assert quantize_duration(10.0, other) == 6
    assert quantize_duration(1.0, other) == 2


def test_quantize_rejects_an_impossible_range() -> None:
    broken = MINIMAX_H3.model_copy(update={"duration_range": (10, 4)})
    with pytest.raises(ValueError, match="invalid duration_range"):
        quantize_duration(5.0, broken)


# --- duration planning --------------------------------------------------- #


def test_default_clip_is_five_seconds(beat_grid) -> None:
    """CLAUDE.md rule 5: the anti-freeze fix was <=5s. A longer film comes from more photos,
    not from longer clips."""
    plan = plan_durations(beat_grid, 4, MINIMAX_H3)
    assert plan.durations_s == (5, 5, 5, 5)
    assert DEFAULT_SECONDS_PER_CLIP == 5.0


def test_every_duration_is_legal_for_the_model(beat_grid) -> None:
    lo, hi = MINIMAX_H3.duration_range
    for target in (None, 20.0, 60.0, 200.0, 1000.0):
        plan = plan_durations(beat_grid, 11, MINIMAX_H3, target_runtime_s=target)
        assert all(isinstance(d, int) and lo <= d <= hi for d in plan.durations_s)


def test_a_target_runtime_is_hit_when_it_is_reachable(beat_grid) -> None:
    plan = plan_durations(beat_grid, 10, MINIMAX_H3, target_runtime_s=63.0)
    assert plan.total_runtime_s == 63


def test_the_correction_is_spread_rather_than_dumped_on_one_clip(beat_grid) -> None:
    plan = plan_durations(beat_grid, 5, MINIMAX_H3, target_runtime_s=28.0)
    assert plan.total_runtime_s == 28
    assert max(plan.durations_s) - min(plan.durations_s) <= 1


def test_an_unreachable_target_saturates_instead_of_looping(beat_grid) -> None:
    plan = plan_durations(beat_grid, 3, MINIMAX_H3, target_runtime_s=500.0)
    assert plan.durations_s == (15, 15, 15)


def test_starts_are_cumulative(beat_grid) -> None:
    plan = plan_durations(beat_grid, 4, MINIMAX_H3, target_runtime_s=26.0)
    assert plan.starts_s[0] == 0.0
    for i in range(1, len(plan.durations_s)):
        assert plan.starts_s[i] == plan.starts_s[i - 1] + plan.durations_s[i - 1]


def test_plan_durations_rejects_a_film_with_no_clips(beat_grid) -> None:
    with pytest.raises(ValueError, match="n_clips must be positive"):
        plan_durations(beat_grid, 0, MINIMAX_H3)


def test_plan_durations_rejects_a_negative_target(beat_grid) -> None:
    with pytest.raises(ValueError, match="target_runtime_s must be positive"):
        plan_durations(beat_grid, 3, MINIMAX_H3, target_runtime_s=-1.0)


# --- section boundaries -------------------------------------------------- #


def test_section_boundaries_land_on_clip_starts(beat_grid) -> None:
    """The fake's sections are at 0, 15, 45 and 90s; at 5s per clip those are clips 3, 9
    and 18."""
    plan = plan_durations(beat_grid, 20, MINIMAX_H3)
    assert section_boundary_clips(beat_grid, plan) == (3, 9, 18)


def test_clip_zero_is_never_a_boundary(beat_grid) -> None:
    """The film's opening is not a boundary within it, and the 0.0s section start would
    otherwise be counted twice."""
    plan = plan_durations(beat_grid, 6, MINIMAX_H3)
    assert 0 not in section_boundary_clips(beat_grid, plan)


def test_a_section_beyond_the_films_end_is_ignored(beat_grid) -> None:
    plan = plan_durations(beat_grid, 3, MINIMAX_H3)  # 15s of film
    assert section_boundary_clips(beat_grid, plan) == ()


def test_a_section_too_far_from_any_cut_is_not_claimed() -> None:
    grid = BeatGrid(bpm=120.0, section_boundaries_s=(0.0, 12.4))
    plan = plan_durations(grid, 6, MINIMAX_H3)  # clip starts every 5s
    assert section_boundary_clips(grid, plan, tolerance_s=0.5) == ()
    assert section_boundary_clips(grid, plan, tolerance_s=2.5) == (2,)
