"""Metrics 1, 2, 3, 4, 8 and 11."""

from __future__ import annotations

import numpy as np
import pytest

from pfs_contracts.domain import ClipRole, Severity
from pfs_qc.metrics import (
    dead_frame_mask,
    featureless_frame_mask,
    measure_brightness_drift,
    measure_dead_hold,
    measure_freeze,
    measure_join,
    measure_landing,
    measure_mean_motion,
)
from pfs_qc.types import Reason, reason_of

from .conftest import frozen_clip, synthetic_clip


# --- Metric 1: join ----------------------------------------------------------------
def test_join_passes_for_a_chained_frame():
    rng = np.random.default_rng(3)
    prev = rng.uniform(50, 200, size=(180, 320))
    finding = measure_join(prev, prev + 2.0, role=ClipRole.BODY)
    assert finding.passed
    assert finding.value == pytest.approx(2.0)
    assert reason_of(finding) is Reason.OK


def test_join_fails_for_an_unchained_frame():
    rng = np.random.default_rng(4)
    prev = rng.uniform(50, 200, size=(180, 320))
    finding = measure_join(prev, prev + 12.5, role=ClipRole.BODY)
    assert not finding.passed
    assert reason_of(finding) is Reason.JOIN_TOO_HIGH
    assert finding.severity is Severity.DEGRADING


def test_join_is_suppressed_for_a_hard_cut():
    # A deliberate discontinuity has no join to measure. Failing it would be a blanket
    # rule application, which is itself a defect.
    rng = np.random.default_rng(5)
    prev = rng.uniform(0, 255, size=(180, 320))
    finding = measure_join(prev, prev + 90.0, role=ClipRole.HARD_CUT)
    assert finding.suppressed
    assert finding.passed
    assert reason_of(finding) is Reason.SUPPRESSED


def test_join_is_not_measurable_for_the_first_clip():
    finding = measure_join(None, np.zeros((4, 4)), role=ClipRole.OPENER)
    assert finding.suppressed
    assert reason_of(finding) is Reason.NOT_MEASURABLE


# --- Metric 2: brightness drift ----------------------------------------------------
def test_brightness_drift_keeps_its_sign_but_judges_magnitude():
    prev = np.full((10, 10), 100.0)
    darker = measure_brightness_drift(prev, np.full((10, 10), 94.0), role=ClipRole.BODY)
    assert darker.value == pytest.approx(-6.0)
    assert not darker.passed
    assert reason_of(darker) is Reason.BRIGHTNESS_DRIFT_TOO_HIGH
    assert darker.detail["magnitude"] == pytest.approx(6.0)


def test_brightness_drift_passes_within_the_chained_range():
    prev = np.full((10, 10), 100.0)
    finding = measure_brightness_drift(prev, np.full((10, 10), 97.6), role=ClipRole.BODY)
    assert finding.passed


def test_brightness_drift_is_suppressed_for_a_hard_cut():
    prev = np.full((10, 10), 20.0)
    finding = measure_brightness_drift(prev, np.full((10, 10), 220.0), role=ClipRole.HARD_CUT)
    assert finding.suppressed and finding.passed


def test_brightness_drift_is_not_measurable_without_a_previous_frame():
    finding = measure_brightness_drift(None, np.zeros((4, 4)), role=ClipRole.BODY)
    assert reason_of(finding) is Reason.NOT_MEASURABLE


# --- Metric 3: freeze ---------------------------------------------------------------
def test_freeze_passes_on_a_moving_clip():
    clip = synthetic_clip()
    finding = measure_freeze(clip.diffs, fps=clip.fps, role=ClipRole.BODY)
    assert finding.passed
    assert finding.value == 0.0


def test_freeze_catches_a_frozen_tail():
    clip = frozen_clip(30, frozen_from=12)
    finding = measure_freeze(clip.diffs, fps=clip.fps, role=ClipRole.BODY)
    assert not finding.passed
    assert reason_of(finding) is Reason.FROZEN_SAMPLES
    # 30 frames with the last 18 held: 17 zero-diff samples, ~2.8s at fps 6.
    assert finding.value == 17.0
    assert finding.detail["frozen_seconds"] == pytest.approx(17 / 6)


def test_freeze_is_suppressed_for_an_end_card():
    # The end card's frozen tail is intentional (AC-G-05).
    clip = frozen_clip(30, frozen_from=8)
    finding = measure_freeze(clip.diffs, fps=clip.fps, role=ClipRole.END_CARD)
    assert finding.suppressed and finding.passed


def test_freeze_ignores_samples_inside_a_dead_black_run():
    """Two identically black frames are not a freeze -- they are an occluder.

    Without this exclusion a dark-occluder clip reports a freeze it does not have, and is
    then rejected for the wrong reason.
    """
    clip = synthetic_clip(30)
    frames = clip.frames.copy()
    frames[10:18] = 2.0  # a black occluder pass: uniform, identical, zero diff
    std = frames.std(axis=(1, 2))
    diffs = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))

    naive = measure_freeze(diffs, fps=6.0, role=ClipRole.BODY)
    corrected = measure_freeze(
        diffs, fps=6.0, role=ClipRole.BODY, occluded_frames=featureless_frame_mask(std)
    )
    assert not naive.passed
    assert corrected.passed
    assert corrected.value < naive.value


def test_freeze_dead_mask_of_the_wrong_length_is_ignored():
    clip = synthetic_clip(20)
    finding = measure_freeze(
        clip.diffs, fps=clip.fps, role=ClipRole.BODY, occluded_frames=np.zeros(3, dtype=bool)
    )
    assert finding.passed


# --- Metric 4: mean motion ---------------------------------------------------------
def test_mean_motion_passes_on_a_moving_clip():
    clip = synthetic_clip(motion=40.0)
    assert measure_mean_motion(clip.diffs, role=ClipRole.BODY).passed


def test_mean_motion_is_cosmetic_when_merely_low():
    clip = synthetic_clip(motion=11.0)
    finding = measure_mean_motion(clip.diffs, role=ClipRole.BODY)
    assert not finding.passed
    assert reason_of(finding) is Reason.LOW_MEAN_MOTION
    assert finding.severity is Severity.COSMETIC


def test_mean_motion_becomes_degrading_when_extreme():
    clip = frozen_clip(30, frozen_from=3, motion=20.0)
    finding = measure_mean_motion(clip.diffs, role=ClipRole.BODY)
    assert not finding.passed
    assert finding.severity is Severity.DEGRADING


def test_mean_motion_is_suppressed_for_an_end_card():
    clip = frozen_clip(30, frozen_from=2)
    assert measure_mean_motion(clip.diffs, role=ClipRole.END_CARD).suppressed


def test_mean_motion_of_a_single_frame_clip_is_zero():
    finding = measure_mean_motion(np.zeros(0), role=ClipRole.BODY)
    assert finding.value == 0.0


# --- Metric 8: landing --------------------------------------------------------------
def test_landing_never_fails_however_far_it_lands():
    # 12-18 is normal and irrelevant when chaining. Failing it would reject accepted work.
    finding = measure_landing(np.zeros((10, 10)), np.full((10, 10), 40.0))
    assert finding.passed
    assert finding.value == pytest.approx(40.0)
    assert finding.severity is Severity.COSMETIC


def test_landing_without_a_target_is_not_measurable():
    assert reason_of(measure_landing(np.zeros((4, 4)), None)) is Reason.NOT_MEASURABLE


# --- Metric 11: dead hold ----------------------------------------------------------
def test_dead_frame_mask_flags_a_uniform_black_frame():
    frames = np.stack([np.full((20, 20), 2.0), np.full((20, 20), 120.0)])
    mask = dead_frame_mask(frames.mean(axis=(1, 2)), frames.std(axis=(1, 2)))
    assert mask.tolist() == [True, False]


def test_dead_frame_mask_spares_a_bright_frame_that_has_content():
    """The end card is bright (luma ~249) but full of structure (std ~28).

    A luma-only test reads its final seconds as a dead hold and flags an accepted clip.
    """
    card = np.full((60, 60), 250.0)
    card[25:35, 25:35] = 0.0  # a small dark logo on a white card
    mask = dead_frame_mask(np.array([card.mean()]), np.array([card.std()]))
    assert card.mean() > 240.0  # bright enough to trip a luma-only test
    assert card.std() > 16.0  # but it carries structure
    assert not mask[0]


def test_dead_hold_passes_a_short_dip():
    frames = np.full((30, 20, 20), 120.0)
    frames[10] = 2.0  # one frame: 0.17s
    finding = measure_dead_hold(frames.mean(axis=(1, 2)), frames.std(axis=(1, 2)), fps=6.0)
    assert finding.passed
    assert finding.value == pytest.approx(1 / 6)


def test_dead_hold_is_degrading_when_extreme():
    frames = np.full((30, 20, 20), 120.0)
    frames[10:14] = 2.0  # 0.67s, the reference clip_16b figure
    finding = measure_dead_hold(frames.mean(axis=(1, 2)), frames.std(axis=(1, 2)), fps=6.0)
    assert not finding.passed
    assert finding.value == pytest.approx(4 / 6)
    assert finding.severity is Severity.DEGRADING
    assert reason_of(finding) is Reason.DEAD_HOLD_TOO_LONG


def test_dead_hold_is_cosmetic_when_only_just_over():
    frames = np.full((30, 20, 20), 120.0)
    frames[10:12] = 2.0  # 0.33s: over 0.25 but under 2x
    finding = measure_dead_hold(frames.mean(axis=(1, 2)), frames.std(axis=(1, 2)), fps=6.0)
    assert not finding.passed
    assert finding.severity is Severity.COSMETIC


def test_dead_hold_is_suppressed_for_a_deliberate_cut_to_black():
    frames = np.full((30, 20, 20), 120.0)
    frames[10:20] = 2.0
    finding = measure_dead_hold(
        frames.mean(axis=(1, 2)),
        frames.std(axis=(1, 2)),
        fps=6.0,
        deliberate_cut_to_black=True,
    )
    assert finding.suppressed and finding.passed
