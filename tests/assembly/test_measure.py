"""The measurement tools, on synthetic frame stacks. Pure numpy — no ffmpeg, no corpus.

These are the instruments the section's claims are made with, so they are tested for *both*
directions: a stall detector that never fires and a cut detector that fires everywhere would both
let a broken film through while producing a clean-looking report.
"""

from __future__ import annotations

import numpy as np
import pytest

from pfs_assembly.measure import (
    brightness_drift,
    compare_cuts,
    decide_shared_trim,
    detect_cuts,
    frame_diffs,
    join_pair_diffs,
    join_score,
    join_stalls,
    stalls_at,
)

from .conftest import synthetic_frames


def test_frame_diffs_has_one_entry_per_consecutive_pair() -> None:
    frames = synthetic_frames(10)
    assert frame_diffs(frames).shape == (9,)


def test_a_duplicated_frame_is_found_at_the_join() -> None:
    frames = synthetic_frames(20).copy()
    frames[10] = frames[9]  # the shared anchor, played twice
    stalls = stalls_at(frames, (10,), window=2)
    assert [s.frame for s in stalls] == [9]
    assert stalls[0].diff == pytest.approx(0.0, abs=1e-6)
    assert stalls[0].timestamp_s(24) == pytest.approx(9 / 24)


def test_a_moving_film_has_no_stalls_at_its_joins() -> None:
    frames = synthetic_frames(40)
    assert stalls_at(frames, (10, 20, 30)) == ()


def test_the_stall_scan_is_targeted_so_a_frozen_end_card_is_not_reported() -> None:
    """An end card's frozen tail is *correct* (`docs/01 §8`). A whole-film scan would report the
    one place a stall is intended and bury the ones that are not."""
    frames = synthetic_frames(40).copy()
    frames[30:] = frames[30]  # a legitimately frozen tail
    assert stalls_at(frames, (10, 20)) == (), "no join is near the frozen tail"
    assert stalls_at(frames, (32,)), "asked about the tail, it answers honestly"


def test_a_hard_cut_is_detected_and_ordinary_motion_is_not() -> None:
    a = synthetic_frames(20, seed=1)
    b = synthetic_frames(20, seed=2) // 3  # a much darker shot
    frames = np.concatenate([a, b])
    assert detect_cuts(frames) == (20,)


def test_an_almost_static_film_does_not_report_a_cut_at_every_flicker() -> None:
    """With a near-zero median diff, a pure ratio test fires on noise. `abs_min` is what stops a
    static film reporting forty cuts."""
    frames = np.full((30, 18, 32), 120, dtype=np.uint8)
    frames[15:] += 1  # one unit of drift, far below any real cut
    assert detect_cuts(frames) == ()


def test_compare_cuts_matches_within_tolerance_and_names_what_is_missing() -> None:
    comparison = compare_cuts((100, 200, 300), (100, 201, 999), tolerance=1)
    assert comparison.matched == ((100, 100), (200, 201))
    assert comparison.missing == (300,)
    assert comparison.spurious == (999,)
    assert comparison.max_error_frames == 1
    assert not comparison.ok


def test_a_perfect_match_reports_zero_error() -> None:
    comparison = compare_cuts((36, 72), (36, 72))
    assert comparison.ok
    assert comparison.max_error_frames == 0
    assert comparison.missing == ()


def test_a_spurious_detection_alone_does_not_fail_the_comparison() -> None:
    """A cut *within* a source clip is real in this corpus — `clip_06` is used twice with 17
    frames removed from its middle — so a detector firing there is being honest about the
    picture. The graded question is whether every planned cut is where it was planned."""
    comparison = compare_cuts((36,), (36, 60))
    assert comparison.ok
    assert comparison.spurious == (60,)


def test_join_score_and_drift_mirror_qcs_definitions() -> None:
    """QC metric 1 is the mean absolute difference; metric 2 is the signed mean-luma change. The
    corpus numbers (2.6-3.7 chained, 12.02/12.94 unchained) are on that basis, so any drift here
    silently invalidates every comparison to them."""
    a = np.full((4, 4), 100, dtype=np.uint8)
    b = np.full((4, 4), 110, dtype=np.uint8)
    assert join_score(a, b) == pytest.approx(10.0)
    assert brightness_drift(a, b) == pytest.approx(10.0)
    assert brightness_drift(b, a) == pytest.approx(-10.0), "the sign is kept"
    mixed = a.copy()
    mixed[0, 0] = 116
    assert join_score(a, mixed) == pytest.approx(1.0)
    assert brightness_drift(a, mixed) == pytest.approx(1.0)


def test_a_join_pair_is_measured_as_exactly_the_pair_spanning_the_cut() -> None:
    """Narrower than `stalls_at` on purpose: a window around the cut also catches the source
    clip's own frozen tail, and two of those are documented accepted flaws in the reference film."""
    frames = synthetic_frames(30).copy()
    frames[12] = frames[11]  # the duplicated shared anchor
    frames[20:22] = frames[19]  # a frozen passage near, but not at, the next cut
    assert join_pair_diffs(frames, (12, 23))[0] == pytest.approx(0.0)
    assert join_pair_diffs(frames, (12, 23))[1] > 1.0
    assert [s.frame for s in join_stalls(frames, (12, 23))] == [12]


def test_a_cut_outside_the_film_is_an_error_not_a_silent_zero() -> None:
    frames = synthetic_frames(10)
    with pytest.raises(ValueError, match="outside"):
        join_pair_diffs(frames, (10,))
    with pytest.raises(ValueError, match="outside"):
        join_pair_diffs(frames, (0,))


def test_the_trim_decision_keeps_a_frame_that_is_not_a_duplicate() -> None:
    """Measured on all 14 chained joins of the reference film, the shared anchor is *not*
    duplicated — the joins land at 2.15-4.16 because the model honours `first_frame` only to about
    3.5. Trimming there removes a real frame, and at one join it costs 7.5 join points."""
    prev_last, first, second = synthetic_frames(3, seed=11)
    decision = decide_shared_trim(prev_last, first, second)
    assert not decision.is_duplicate
    assert not decision.should_trim


def test_the_trim_decision_removes_a_frame_that_is_a_duplicate() -> None:
    frames = synthetic_frames(3, seed=12)
    decision = decide_shared_trim(frames[0], frames[0], frames[2])
    assert decision.is_duplicate
    assert decision.should_trim
    assert decision.join_as_is == pytest.approx(0.0)
    assert decision.cost_of_trimming > 0, "the trimmed join is a real, moving join"
